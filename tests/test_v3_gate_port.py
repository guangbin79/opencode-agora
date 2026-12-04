"""Req: F136 — v3 verify/review 门执行体（opencode-agora v3 P3-T9a）。

断言清单（任务页 ag-065b7f，逐条机械判定）：1 accept_done 前置（锚三检＋
F111 链根＋vacuous/子任务闸＋六类结构化拒因＋连败口径）；2 base-red 探针
（F107：红放行/绿硬拒弹回计连败/缓存 reopen 不重跑/豁免/超顶·机械败驻留
路由）；3 env verify 分类（质量红→verify_failed 弹 worker 计连败；126/127
→verify_dead 驻留；signal→verify_infra 不计连败；124→overrun 驻留）；
4 双顶（F36/F51：软顶提醒一次不杀；硬顶 124 驻留；预算 task→profile→global
三级＋服务级硬顶旋钮；排队等待不折预算——时钟注入）；5 门审（F114：缓存
cmd+HEAD 双键/独立 review_fail_streak/三轮分歧 blocked/export 前缀注入/
超顶·死同 verify 分类）；6 集成复跑（F123：AGORA_INTEGRATION_BASE export
前缀/集成红质量口径 reopened/同步冲突不计连败/重放落账）；7 artifact
（F122：每轮 output.log＋meta.json 含 rc/phase/duration_s/bytes/extra、
目录 0700 文件 0600、追加式保留、DB 行＋任务行投影＋事件、sink 败不断门）；
8 门段审计（phase_* 逐点；迁移＋审计＋消息同 UoW 崩溃注入零半态）；
9 崩溃窗（done 残留重排恰一次；FaultInjector verify 前后/结算前后触发
→in_gate/pending_cancel/settle 语义与 tasksvc 一致无悬挂）；10 架构守卫
（test_architecture.py 分层锁＋SQL 圈禁自动覆盖；runner 调用点必在 UoW 外）。
gitx/锚/runner 按桩约定注入；消息面接真 MessagingService；streak 面接真
TaskService（bump_fail_streak 单源复用的活证）。
"""
import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agorad import compose, domain
from agorad.access.gate_resources import GateResources
from agorad.access.gitx import Gitx
from agorad.domain import BaseProbe, Credential, GateState, VerifySpec
from agorad.gateverify import (DiskArtifactSink, DoneReject,
                               GateVerifyService, SpawnTracker, classify_failure,
                               cmd_dead, with_shell_exports)
from agorad.messaging import MessagingService
from agorad.gitstore import GitStore
from agorad.tasksvc import TaskService
from tests import v3_harness as harness

DISPATCHER, WORKER = "ses-d1", "ses-w1"
BRANCH, TIP, E, C = "v3-runtime", "b" * 40, "e" * 40, "c" * 40


class GitxGateStub:
    """gitx 桩：钉死支 tip/可达集/祖先对可预置；ff/rebase 结果可脚本化。"""

    def __init__(self):
        self.branches = {BRANCH}
        self.shas = {BRANCH: TIP}
        self.contained = set()      # {(commit, branch)}
        self.ancestors = set()      # {(ancestor, descendant)}
        self.merge_ff_result = "ok"
        self.rebase_result = "ok"
        self.rebase_head = None     # rebase 后 integration 头（None＝不动）
        self.fail_base_build = False
        self.calls = []
        self.removed_envs = set()
        self._gate_head = None      # integration 树当前头（build→ff→rebase 推进）

    def contains(self, repo, commit, branch=None):
        self.calls.append(("contains", commit, branch or BRANCH))
        return (commit, branch or BRANCH) in self.contained

    def is_ancestor(self, repo, base, commit):
        return (base, commit) in self.ancestors

    def head(self, repo, branch=None):
        if branch is not None:
            return self.shas.get(branch, TIP)
        if repo.endswith("__gate"):
            return self._gate_head or TIP
        return E

    def symref(self, repo):
        return BRANCH

    def build_integration(self, target, integration, branch=None):
        self.calls.append(("build_integration", integration, branch))
        self._gate_head = self.shas.get(branch or BRANCH, TIP)

    def build_integration_at(self, target, integration, base_sha=None):
        self.calls.append(("build_integration_at", integration, base_sha))
        if self.fail_base_build:
            raise RuntimeError(f"bad base {base_sha[:8]}")

    def merge_ff(self, env_dir, target, branch=None):
        self.calls.append(("merge_ff", env_dir, target))
        return self.merge_ff_result

    def rebase_onto(self, env_dir, integration, branch=None, resolver=None):
        self.calls.append(("rebase_onto", env_dir, integration))
        if self.rebase_result == "ok" and self.rebase_head:
            self._gate_head = self.rebase_head
        return self.rebase_result

    def materialize_checkout(self, tree, source):
        return ""

    def remove_integration(self, integration, target):
        self.calls.append(("remove_integration", integration))

    def remove_env(self, env_dir):
        self.calls.append(("remove_env", env_dir))
        self.removed_envs.add(env_dir)


class RunnerStub:
    """runner 桩：按调用序脚本化 (rc, out)；记录 kwargs（预算/软顶观察）；
    调用点必在 UoW 外（断言10）；before 钩子可注入门内副作用（取消排队）。"""

    def __init__(self, script=(), storage=None, before=None):
        self.script = list(script)
        self.calls = []
        self.storage = storage
        self.before = before

    def __call__(self, env_dir, cmd, *, timeout=None, ceiling=None,
                 on_soft=None):
        if self.storage is not None and self.storage._ov is not None:
            raise AssertionError("runner 调用点身处 UoW 写事务内（§4 禁子进程）")
        if self.before is not None:
            self.before(self)
        self.calls.append({"env": env_dir, "cmd": cmd, "timeout": timeout,
                           "ceiling": ceiling, "on_soft": on_soft})
        return self.script.pop(0) if self.script else (0, "")

    def by_env(self, env_dir):
        return [c for c in self.calls if c["env"] == env_dir]

    def kwargs(self):
        return [(c["timeout"], c["ceiling"]) for c in self.calls]


class OcStub:
    def __init__(self):
        self.injects = []

    def create(self, env, boot, title=None, model=None):
        return WORKER

    def inject(self, sid, text, model=None):
        self.injects.append(("wake", sid, text))
        return True

    def inject_silent(self, sid, text):
        self.injects.append(("silent", sid, text))
        return True

    def inject_notify(self, sid, text):
        self.injects.append(("notify", sid, text))
        return True


class FakeClock:
    def __init__(self, ms=1_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


def _mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = (harness.FaultInjector()
                         .register("uow").register("dispatch").register("write-object").register("write-tree").register("commit-tree").register("update-ref").register("memory-publish"))
        self.storage = GitStore(self.home.state,
                               injector=self.injector)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.gitx = GitxGateStub()
        self.oc = OcStub()
        self.messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, injector=self.injector)
        self.tasksvc = TaskService(
            self.storage, self.gitx, self.oc, messaging=self.messaging,
            home=str(self.home.path), clock=self.clock)
        self.runner = RunnerStub(storage=self.storage)
        self.sink = DiskArtifactSink(self.home.state / "gate-artifacts")
        self.gate = GateVerifyService(
            self.storage, self.gitx, self.runner, messaging=self.messaging,
            tasksvc=self.tasksvc,
            anchors=lambda env: self._anchor(env),
            artifacts=self.sink, home=str(self.home.path),
            clock=self.clock, injector=self.injector, verify_timeout=300)
        self._anchor_rows = {}

    def _anchor(self, env):
        return self._anchor_rows.get(env)

    def set_anchor(self, tid, head=C, base=E, clean=True):
        self._anchor_rows[f"/tmp/envs/{tid}"] = (None if head is None else
                                                 {"head": head, "base": base,
                                                  "clean": clean})

    def seed(self, tid, state="done", **over):
        row = dict(id=tid, state=state, title=tid, goal="g",
                   project_dir="/repo", target_branch=BRANCH,
                   env_dir=f"/tmp/envs/{tid}", env_base=E,
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   worker_sid=WORKER, chain_depth=1, created_ms=1,
                   updated_ms=1, commit=C,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        row.update(over)
        task = domain.Task(**row)
        with self.storage.uow():
            self.storage.upsert_task(task)
        return tid

    def requeue(self, tid, commit=C):
        """reopened/verify_failed→running→accept_done 再入門（worker 续修路）。"""
        self.tasksvc.transition(tid, "running", actor=WORKER)
        self.set_anchor(tid, head=commit)
        self.gitx.contained.discard((commit, BRANCH))
        return self.gate.accept_done(tid, WORKER, commit)

    def events(self, tid):
        return [e.event for e in self.storage.events_for_task(tid)]

    def messages(self, sid):
        return self.storage.messages_for_sid(sid)

    @staticmethod
    def text(m):
        return (m.body.decode("utf-8", "replace")
                if isinstance(m.body, (bytes, bytearray)) else str(m.body))

    def green_script(self, probe_rc=1):
        """全绿一轮：探针红→env 绿→（无门审：锚复验）→集成绿。"""
        self.runner.script = [(probe_rc, "base-out"), (0, "env-ok"),
                              (0, "int-ok")]


class TestAcceptDone(_Base):  # 断言1
    def test_accept_flow_and_double_done(self):
        tid = self.seed("ag-a1", state="running")
        self.set_anchor(tid)
        self.assertEqual(self.gate.accept_done(tid, WORKER, C), "accepted")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.commit, t.rebased_from),
                         ("done", C, None))
        self.assertIn("done", self.events(tid))
        self.assertIsInstance(self.gate.accept_done(tid, WORKER, C),
                              DoneReject)  # 二次 done：state 拒

    def test_six_reject_codes_and_streak_scope(self):
        cases = []
        tid = self.seed("ag-a2", state="dispatched")
        cases.append((tid, "state", "dispatched"))
        tid = self.seed("ag-a3", state="running",
                        verify=VerifySpec(state="pending"))
        self.assertNotEqual(self.gate.accept_done(tid, WORKER, C).code,
                            "verify-empty")  # 排序护栏：pending 先于空命令
        cases.append((tid, "verify-unregistered", "running"))
        tid = self.seed("ag-a4", state="running",
                        verify=VerifySpec(cmd="", state="registered",
                                          registered_by=DISPATCHER,
                                          registered_at_ms=1))
        cases.append((tid, "verify-empty", "running"))
        tid = self.seed("ag-a5", state="running")
        cases.append((tid, "body-format", "running"))
        tid = self.seed("ag-a6", state="running")
        self.seed("ag-kid", state="dispatched", dispatcher_sid=WORKER)
        r = self.gate.accept_done(tid, WORKER, C)  # 子任务闸单点（先于循环）
        self.assertEqual((r.code, self.storage.get_task(tid).fail_streak),
                         ("children", 0))
        self.assertIn("done_rejected", self.events(tid))
        self.seed("ag-kid", state="closed", dispatcher_sid=WORKER)  # 结案
        tid = self.seed("ag-a7", state="running")  # 无锚
        cases.append((tid, "anchor", "running"))
        for tid, code, orig in cases:
            r = self.gate.accept_done(tid, WORKER, C if code != "body-format"
                                      else "zz")
            self.assertIsInstance(r, DoneReject, (tid, code))
            self.assertEqual(r.code, code, (tid, r.code))
            t = self.storage.get_task(tid)
            expected = 1 if code == "anchor" else 0  # 锚族计连败，余者不计
            self.assertEqual(t.fail_streak, expected, (tid, code))
            self.assertIn("done_rejected", self.events(tid))
            self.assertEqual(t.state, orig)  # 拒收零状态改写

    def test_anchor_triple_and_f111_chain_root(self):
        tid = self.seed("ag-a8", state="running")
        self.set_anchor(tid, head="d" * 40)  # head≠done sha
        self.assertEqual(self.gate.accept_done(tid, WORKER, C).code, "anchor")
        tid = self.seed("ag-a9", state="running")
        self.set_anchor(tid, base="x" * 40)  # F111 链根漂移
        r = self.gate.accept_done(tid, WORKER, C)
        self.assertEqual(r.code, "anchor")
        self.assertIn("任务起点", r.message)
        tid = self.seed("ag-a10", state="running")
        self.set_anchor(tid, clean=False)  # 评审环未绿
        self.assertEqual(self.gate.accept_done(tid, WORKER, C).code, "anchor")

    def test_review_cmd_skips_anchor_face(self):
        tid = self.seed("ag-a11", state="running", review_cmd="ocr-review")
        self.assertEqual(self.gate.accept_done(tid, WORKER, C), "accepted")

    def test_vacuous_done_and_delivered_exemptions(self):
        tid = self.seed("ag-a12", state="running", commit=None)
        self.set_anchor(tid)
        self.gitx.contained.add((C, BRANCH))  # 空集且无在案交付
        r = self.gate.accept_done(tid, WORKER, C)
        self.assertEqual((r.code, self.storage.get_task(tid).fail_streak),
                         ("vacuous-done", 1))
        tid = self.seed("ag-a13", state="running", commit=C)  # (b) prev==C
        self.set_anchor(tid)
        self.assertEqual(self.gate.accept_done(tid, WORKER, C), "accepted")
        tid = self.seed("ag-a14", state="running")
        self.set_anchor(tid)
        self.gitx.contained.add((C, BRANCH))
        self.gitx.ancestors.add((E, C))  # (a) env HEAD 相对起点前进
        self.assertEqual(self.gate.accept_done(tid, WORKER, C), "accepted")
        tid = self.seed("ag-a15", state="running")
        with self.assertRaises(Exception):
            self.gate.accept_done("ag-none", WORKER, C)  # not_found 契约


class TestBaseProbe(_Base):  # 断言2
    def test_red_releases_full_pipeline(self):
        tid = self.seed("ag-p1")
        self.green_script(probe_rc=1)
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        ev = self.events(tid)
        for phase in ("gate_enter", "phase_base_probe", "phase_verify",
                      "phase_integration", "verify_green"):
            self.assertIn(phase, ev)
        self.assertEqual(len(self.runner.by_env(f"/tmp/envs/{tid}__gate")), 2)
        self.assertEqual(self.storage.get_task(tid).probe.result, "red")

    def test_green_hard_reject_counts_streak(self):
        tid = self.seed("ag-p2")
        self.green_script(probe_rc=0)
        self.assertEqual(self.gate.run(tid), "reopened")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak, t.probe.result),
                         ("reopened", 1, "green"))
        self.assertTrue(any(m.kind == "process" and "base-red" in self.text(m)
                            for m in self.messages(WORKER)))

    def test_cache_green_no_rerun_on_requeue(self):
        tid = self.seed("ag-p3")
        self.green_script(probe_rc=0)
        self.gate.run(tid)
        probe_calls = len(self.runner.by_env(f"/tmp/envs/{tid}__gate"))
        self.assertEqual(self.requeue(tid), "accepted")
        self.green_script(probe_rc=0)
        self.assertEqual(self.gate.run(tid), "reopened")  # 缓存绿仍硬拒
        self.assertEqual(len(self.runner.by_env(f"/tmp/envs/{tid}__gate")),
                         probe_calls)  # 探针零重跑

    def test_exempt_quick_and_missing_base_skip(self):
        tid = self.seed("ag-p4", verify_base_exempt=True)
        self.runner.script = [(0, "env"), (0, "int")]  # 探针豁免＝不消耗
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        self.assertEqual(self.runner.calls[0]["env"], f"/tmp/envs/{tid}")
        tid = self.seed("ag-p5", quick=True)
        self.runner.script = [(0, "env"), (0, "int")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        tid = self.seed("ag-p6", env_base=None)
        self.runner.script = [(0, "env"), (0, "int")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")  # fail-open

    def test_probe_cmd_dead_counts_red(self):
        # ag-d68faf：base 阶段命令死（126/127）＝判别红放行——真死命令由
        # env 阶段 verify_dead 分类兜底（A册 S1 锚）
        tid = self.seed("ag-p9")
        self.runner.script = [(126, "No such file"), (0, "env"), (0, "int")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        self.assertEqual(self.storage.get_task(tid).probe.result, "red")

    def test_overrun_and_build_failure_park(self):
        tid = self.seed("ag-p7")
        self.runner.script = [(124, "slow")]
        self.assertEqual(self.gate.run(tid), "overrun")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak, t.gate.in_gate),
                         ("done", 0, False))  # 驻留＋结算无悬挂
        self.assertIn("base_probe_overrun", self.events(tid))
        self.assertTrue(any(m.kind == "result" for m in
                            self.messages(DISPATCHER)))
        # Req: F144 门入口 milestone（v2 同款）合法到 worker； overrun 不弹
        # worker 的判据＝零 process 类弹回消息
        self.assertFalse([m for m in self.messages(WORKER)
                          if m.kind == "process"])
        tid = self.seed("ag-p8")
        self.gitx.fail_base_build = True
        self.assertEqual(self.gate.run(tid), "probe_failed")
        self.assertEqual(self.storage.get_task(tid).state, "done")
        self.assertIn("base_probe_failed", self.events(tid))


class TestVerifyClassification(_Base):  # 断言3
    def _park_case(self, tid, rc, outcome, evname):
        self.runner.script = [(1, "red-base"), (rc, "boom")]
        self.assertEqual(self.gate.run(tid), outcome)
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("done", 0))
        self.assertIn(evname, self.events(tid))

    def test_quality_red_bounces_and_third_blocks(self):
        tid = self.seed("ag-v1")
        self.runner.script = [(1, ""), (1, "FAIL-tail")]
        self.assertEqual(self.gate.run(tid), "verify_failed")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("verify_failed", 1))
        msgs = self.messages(WORKER)
        self.assertTrue(any(m.kind == "process" and "输出尾部" in self.text(m)
                            and "FAIL-tail" in self.text(m) for m in msgs))
        for _ in range(2):  # 两轮续修再败 → 三连败自动 blocked
            self.assertEqual(self.requeue(tid), "accepted")
            self.runner.script = [(1, ""), (1, "FAIL")]
            self.gate.run(tid)
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("blocked", 3))

    def test_dead_signal_overrun_park(self):
        tid = self.seed("ag-v2")
        self._park_case(tid, 126, "dead", "verify_dead")
        self.assertTrue(any(kind == "notify" and "verify-dead" in text
                            for kind, _, text in self.oc.injects))
        self.assertTrue(any(m.kind == "process" and "命令自身死" in self.text(m)
                            for m in self.messages(WORKER)))
        tid = self.seed("ag-v3")
        self._park_case(tid, -9, "infra", "verify_infra_failed")
        self.assertTrue(any(kind == "notify" and "verify-infra" in text
                            for kind, _, text in self.oc.injects))
        tid = self.seed("ag-v4")
        self._park_case(tid, 124, "overrun", "verify_overrun")
        self.assertTrue(any(m.kind == "result" and "超硬顶" in self.text(m)
                            for m in self.messages(DISPATCHER)))

    def test_runner_exception_is_gate_crash_not_quality(self):
        tid = self.seed("ag-v5")
        def boom(env, cmd, **kw):
            raise RuntimeError("runner blew up")
        self.gate._runner = boom
        self.assertEqual(self.gate.run(tid), "reopened")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak, t.gate.in_gate),
                         ("reopened", 0, False))  # 门内异常不计连败＋零悬挂
        self.assertTrue(any("门内异常" in self.text(m)
                            for m in self.messages(WORKER)))


class TestDualCaps(_Base):  # 断言4
    def test_budget_three_levels_and_ceiling_knob(self):
        tid = self.seed("ag-c1",
                        verify=VerifySpec(cmd="true", state="registered",
                                          registered_by=DISPATCHER,
                                          registered_at_ms=1, timeout_s=111))
        self.green_script()
        self.set_anchor(tid)
        self.gate.run(tid)
        self.assertEqual(self.runner.kwargs()[0], (111, 444))  # task 级：4×
        tid = self.seed("ag-c2")
        self.gate._verify_profiles = {"/repo": {"timeout": 222}}
        self.green_script()
        self.set_anchor(tid)
        self.gate.run(tid)
        self.assertEqual(self.runner.kwargs()[-1], (222, 888))  # profile 级
        tid = self.seed("ag-c3")
        self.gate._verify_profiles = {}  # 前例画像不外溢
        self.gate._verify_ceiling = 999  # 服务级硬顶旋钮（default 源生效）
        self.green_script()
        self.set_anchor(tid)
        self.gate.run(tid)
        self.assertEqual(self.runner.kwargs()[-1], (300, 999))  # global＋旋钮
        tid = self.seed("ag-c4",
                        verify=VerifySpec(cmd="true", state="registered",
                                          registered_by=DISPATCHER,
                                          registered_at_ms=1, timeout_s=50))
        self.green_script()
        self.set_anchor(tid)
        self.gate.run(tid)
        self.assertEqual(self.runner.kwargs()[-1], (50, 200))  # task 压旋钮

    def test_soft_notify_once_and_process_continues(self):
        tid = self.seed("ag-c5")
        def slow_runner(env, cmd, *, timeout=None, ceiling=None, on_soft=None):
            if env.endswith("__gate") and "AGORA_INTEGRATION_BASE" not in cmd:
                return 1, "base-red"  # 探针红（先于 env verify）
            on_soft()
            on_soft()  # runner 自身重复触发：门侧 once-guard 只提醒一次
            return 0, "done-after-soft"
        self.gate._runner = slow_runner
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")  # 软顶不杀：流程照走
        notes = [m for m in self.messages(DISPATCHER)
                 if m.kind == "note" and "超软顶" in self.text(m)]
        self.assertEqual(len(notes), 1)
        self.assertEqual(self.events(tid).count("verify_soft_timeout"), 1)

    def test_queue_wait_does_not_consume_budget(self):
        tid = self.seed("ag-c6", state="done")
        self.clock.advance(9_000_000)  # 排队等待 2.5h（时钟注入）
        self.green_script()
        self.set_anchor(tid)
        self.gate.run(tid)
        self.assertEqual(self.runner.kwargs()[0], (300, 1200))  # 全额预算


class TestReview(_Base):  # 断言5
    def _review_flow(self, tid, review_rc):
        self.runner.script = [(1, ""), (0, ""), (review_rc, "REVIEW-RED"),
                              (0, "")]
        self.set_anchor(tid)

    def test_green_caches_cmd_head(self):
        tid = self.seed("ag-r1", review_cmd="ocr .")
        self._review_flow(tid, 0)
        self.assertEqual(self.gate.run(tid), "green")
        t = self.storage.get_task(tid)
        self.assertEqual((t.gate.review_cache["cmd"],
                          t.gate.review_cache["commit"],
                          t.gate.review_cache["ok"], t.gate.review_fail_streak),
                         ("ocr .", E, True, 0))
        self.assertIn("gate_reviewed", self.events(tid))
        calls = [c for c in self.runner.calls if "AGORA_REVIEW_BASE" in c["cmd"]]
        self.gate.run(tid)  # 再跑：缓存命中零重审
        self.assertEqual(len([c for c in self.runner.calls
                              if "AGORA_REVIEW_BASE" in c["cmd"]]), len(calls))
        self.assertIn("gate_review_cached", self.events(tid))

    def test_export_prefix_exact_shape(self):
        tid = self.seed("ag-r2", review_cmd="cd x && ocr")
        self._review_flow(tid, 0)
        self.gate.run(tid)
        review_cmds = [c["cmd"] for c in self.runner.calls
                       if "AGORA_REVIEW_BASE" in c["cmd"]]
        self.assertEqual(review_cmds,
                         [f"export AGORA_REVIEW_BASE={E}; cd x && ocr"])

    def test_red_independent_streak_and_blocked_at_three(self):
        tid = self.seed("ag-r3", review_cmd="ocr .")
        for i, expect in enumerate((1, 2, 3)):
            # 首轮探针实跑；reopen 重排队后探针缓存命中＝脚本少一发
            self.runner.script = ([(1, "")] if i == 0 else []) + \
                [(0, ""), (1, "REVIEW-RED")]
            self.set_anchor(tid)
            outcome = self.gate.run(tid)
            t = self.storage.get_task(tid)
            if expect < 3:
                self.assertEqual(outcome, "reopened")
                self.assertEqual((t.gate.review_fail_streak, t.fail_streak),
                                 (expect, 0))  # 独立计数：不烧质量连败
                self.requeue(tid)
            else:
                self.assertEqual(outcome, "blocked")
                self.assertEqual(
                    (t.state, t.gate.review_fail_streak, t.fail_streak),
                    ("blocked", 3, 0))
                self.assertTrue(any(
                    e.event == "blocked"
                    and (e.detail or {}).get("note") == "review_disagreement"
                    for e in self.storage.events_for_task(tid)))
                self.assertTrue(any("三轮分歧" in self.text(m)
                                    for m in self.messages(DISPATCHER)))

    def test_overrun_and_dead_park_without_streak(self):
        tid = self.seed("ag-r4", review_cmd="ocr .")
        self._review_flow(tid, 124)
        self.assertEqual(self.gate.run(tid), "overrun")
        self.assertEqual(self.storage.get_task(tid).gate.review_fail_streak, 0)
        tid = self.seed("ag-r5", review_cmd="ocr .")
        self._review_flow(tid, 127)
        self.assertEqual(self.gate.run(tid), "dead")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.gate.review_fail_streak), ("done", 0))
        self.assertTrue(any(kind == "notify" and "verify-dead" in text
                            for kind, _, text in self.oc.injects))

    def test_missing_env_base_passes_with_audit(self):
        tid = self.seed("ag-r6", review_cmd="ocr .", env_base=None)
        self.runner.script = [(0, "env"), (0, "int")]  # 探针跳过（无 base）
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        self.assertIn("review_base_unavailable", self.events(tid))


class TestIntegration(_Base):  # 断言6
    def test_green_export_prefix_and_meta_extra(self):
        tid = self.seed("ag-i1")
        self.green_script()
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        int_cmds = [c["cmd"] for c in self.runner.by_env(f"/tmp/envs/{tid}__gate")
                    if "AGORA_INTEGRATION_BASE" in c["cmd"]]
        self.assertEqual(int_cmds, [f"export AGORA_INTEGRATION_BASE={TIP}; true"])
        metas = self._meta_by_phase(tid, "integration_verify")
        self.assertEqual(metas[0]["extra"], {"integration_base": TIP})
        self.assertIn(("build_integration", f"/tmp/envs/{tid}__gate", BRANCH),
                      self.gitx.calls)

    def test_red_is_quality_reopened(self):
        tid = self.seed("ag-i2")
        self.runner.script = [(1, ""), (0, ""), (2, "INTEGRATION-FAIL")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "reopened")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("reopened", 1))
        self.assertTrue(any(m.kind == "process"
                            and "集成 verify 失败" in self.text(m)
                            for m in self.messages(WORKER)))

    def test_sync_conflict_bounces_without_streak(self):
        tid = self.seed("ag-i3")
        self.gitx.merge_ff_result = "non-ff"
        self.gitx.rebase_result = "conflict"
        self.runner.script = [(1, ""), (0, "")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "reopened")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("reopened", 0))
        self.assertTrue(any("同步冲突" in self.text(m)
                            for m in self.messages(WORKER)))

    def test_rebase_replay_bookkeeping(self):
        tid = self.seed("ag-i4")
        R = "9" * 40
        self.gitx.merge_ff_result = "non-ff"
        self.gitx.rebase_head = R  # ff 失败→rebase 重放出新头 R≠before
        self.runner.script = [(1, ""), (0, ""), (1, "REBASE-RED")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "reopened")
        t = self.storage.get_task(tid)
        self.assertEqual((t.commit, t.rebased_from), (R, C))  # 先落库再验证
        self.assertIn("rebased", self.events(tid))
        self.assertTrue(any(m.kind == "process"
                            and "rebase 后集成 verify 失败" in self.text(m)
                            for m in self.messages(WORKER)))

    def test_overrun_and_dead_park_at_integration(self):
        # A册 S2 锚：集成阶段 124/命令死同 verify 分类——驻留 done、不计
        # 连败、路由派发方（signal 分支经 classify_failure 纯函数单测兜底）
        tid = self.seed("ag-i5")
        self.runner.script = [(1, ""), (0, ""), (124, "slow")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "overrun")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("done", 0))
        self.assertIn("verify_overrun", self.events(tid))
        tid = self.seed("ag-i6")
        self.runner.script = [(1, ""), (0, ""), (127, "dead")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "dead")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("done", 0))
        self.assertIn("verify_dead", self.events(tid))
        self.assertTrue(any(kind == "notify" and "verify-dead" in text
                            for kind, _, text in self.oc.injects))

    def _meta_by_phase(self, tid, phase):
        out = []
        for d in (self.home.state / "gate-artifacts" / tid).iterdir():
            if phase in d.name:
                out.append(json.loads((d / "meta.json").read_text()))
        return out


class TestArtifact(_Base):  # 断言7
    def _full_review_flow(self, tid):
        self.runner.script = [(1, "base"), (0, "env"), (0, "rev"),
                              (0, "int")]
        self.set_anchor(tid)
        return self.gate.run(tid)

    def test_files_meta_permissions_and_retention(self):
        tid = self.seed("ag-t1", review_cmd="ocr .")
        self.assertEqual(self._full_review_flow(tid), "green")
        root = self.home.state / "gate-artifacts" / tid
        phases = sorted(d.name.rsplit("-", 1)[0].split("T")[-1]
                        for d in root.iterdir())
        for d in root.iterdir():
            self.assertEqual(_mode(d), 0o700)
            self.assertEqual(_mode(d / "output.log"), 0o600)
            self.assertEqual(_mode(d / "meta.json"), 0o600)
            meta = json.loads((d / "meta.json").read_text())
            for key in ("rc", "phase", "duration_s", "bytes", "cmd", "extra"):
                self.assertIn(key, meta)
            self.assertEqual(meta["tid"], tid)
        self.assertEqual(len(phases), 4)  # base_probe/verify/review/integration
        rows = self.storage.artifacts_for_task(tid)
        self.assertEqual(len(rows), 4)  # DB 行逐轮落账
        self.assertEqual(self.storage.get_task(tid).gate.gate_artifact.path,
                         rows[0].path)  # 任务行投影＝最新一条
        self.assertIn("gate_artifact_written", self.events(tid))
        n_before = len(list(root.iterdir()))
        self.runner.script = []  # 探针/门审缓存命中：仅 env＋integration 复跑
        self.assertEqual(self.gate.run(tid), "green")  # green 驻留 done 可重排
        self.assertEqual(len(list(root.iterdir())), n_before + 2)  # 追加式保留

    def test_sink_failure_does_not_break_gate(self):
        tid = self.seed("ag-t2")
        class BrokenSink:
            def record(self, *a, **kw):
                raise OSError("disk full")
        self.gate._artifacts = BrokenSink()
        self.runner.script = [(1, ""), (1, "FAIL")]
        self.assertEqual(self.gate.run(tid), "verify_failed")  # 分类照路由
        self.assertIn("gate_artifact_write_failed", self.events(tid))
        self.assertIsNone(self.storage.get_task(tid).gate.gate_artifact)


class TestAuditUow(_Base):  # 断言8
    def test_phase_events_sequence(self):
        tid = self.seed("ag-m1", review_cmd="ocr .")
        self.runner.script = [(1, ""), (0, ""), (0, ""), (0, "")]
        self.set_anchor(tid)
        self.gate.run(tid)
        ev = self.events(tid)
        i = (ev.index("phase_base_probe"), ev.index("phase_verify"),
             ev.index("phase_review"), ev.index("phase_integration"),
             ev.index("verify_green"))
        self.assertEqual(i, tuple(sorted(i)))  # 逐点有序落 events

    def test_transition_audit_message_same_uow_zero_half_state(self):
        tid = self.seed("ag-m2")
        self.runner.script = [(1, ""), (1, "FAIL")]
        self.injector.arm("update-ref", "before")  # 写完、COMMIT 前
        with self.assertRaises(harness.FaultInjected):
            self.gate.run(tid)
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "done")  # 零半态：迁移回滚
        self.assertNotIn("verify_failed", self.events(tid))
        self.assertEqual([m for m in self.messages(WORKER)
                          if m.kind == "process"], [])
        self.injector.disarm("update-ref")
        self.assertEqual(self.gate.run(tid), "verify_failed")  # 重放完整成功
        self.assertEqual(self.storage.get_task(tid).fail_streak, 1)


class TestCrashWindow(_Base):  # 断言9
    def test_landed_residue_settles_exactly_once(self):
        tid = self.seed("ag-w1")
        self.gitx.contained.add((C, BRANCH))  # 权威已含交付（崩溃残留形态）
        self.home.write_credential(tid, "tok")
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=WORKER, token="tok", task_id=tid))
        self.assertEqual(self.gate.run(tid), "merged")
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "closed")  # merged→closed 一事务收口
        self.assertIsNone(self.storage.get_credential(WORKER))  # 撤牌
        self.assertIn(f"/tmp/envs/{tid}", self.gitx.removed_envs)  # 回收
        n_events = len(self.events(tid))
        self.assertEqual(self.gate.run(tid), "skip")  # 重排恰一次：无重复迁移
        # Req: F144 skip 路径同占道（v2 run_guarded 同位）——唯车道审计三行
        # （wait/acquire/release）新增，迁移/门体事件零重复
        self.assertEqual(len(self.events(tid)), n_events + 3)

    def test_cancel_queued_in_gate_settles_at_tail(self):
        tid = self.seed("ag-w2")
        self.runner = RunnerStub(storage=self.storage, before=lambda r: (
            self.tasksvc.cancel(tid, DISPATCHER, "dispatcher")))
        self.gate._runner = self.runner
        self.runner.script = [(1, ""), (0, ""), (0, "")]  # 全绿但排队取消
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")  # verify 结果不被取消吞
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.cancel_reason), ("cancelled", None))
        self.assertFalse(t.gate.pending_cancel)  # 排队消费零残留
        self.assertIsNone(self.storage.get_credential(WORKER))
        self.assertIn(f"/tmp/envs/{tid}", self.gitx.removed_envs)
        self.assertTrue(any("cancelled at gate tail" in self.text(m)
                            for m in self.messages(DISPATCHER)))

    def test_settle_crash_before_keeps_queue_then_settles(self):
        tid = self.seed("ag-w3")
        self.runner = RunnerStub(storage=self.storage, before=lambda r: (
            self.tasksvc.cancel(tid, DISPATCHER, "dispatcher")))
        self.gate._runner = self.runner
        self.runner.script = [(1, ""), (0, ""), (0, "")]
        self.set_anchor(tid)
        self.injector.arm("settle", "before")
        with self.assertRaises(harness.FaultInjected):
            self.gate.run(tid)
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.gate.in_gate, t.gate.pending_cancel),
                         ("done", True, True))  # 崩溃窗：队列与门闩原样保留
        self.injector.disarm("settle")
        self.runner.script = [(0, ""), (0, "")]  # 探针缓存：直接 env/integration
        self.assertEqual(self.gate.run(tid), "green")
        self.assertEqual(self.storage.get_task(tid).state, "cancelled")

    def test_verify_crash_leaves_no_dangling_latch(self):
        tid = self.seed("ag-w4")
        self.runner.script = [(1, ""), (0, "")]
        self.set_anchor(tid)
        self.injector.arm("verify", "before")
        self.assertEqual(self.gate.run(tid), "reopened")  # 门内崩弹回（捕获）
        t = self.storage.get_task(tid)
        self.assertEqual((t.gate.in_gate, t.gate.gate_env), (False, None))
        self.assertIn("remove_integration",
                      [c[0] for c in self.gitx.calls])  # 回收面已走
        self.injector.disarm("verify")
        self.requeue(tid)
        self.runner.script = [(0, ""), (0, "")]  # 探针缓存命中
        self.assertEqual(self.gate.run(tid), "green")  # 重排完整续跑

    def test_settle_matches_tasksvc_parked_cancel_semantics(self):
        # 等价锚：门尾结算行与 tasksvc 驻留直结同形（撤牌/回收/终态消息）
        tid = self.seed("ag-w5")
        self.home.write_credential(tid, "tok")
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=WORKER, token="tok", task_id=tid))
        with self.storage.uow():
            fresh = self.storage.get_task(tid)
            self.storage.upsert_task(domain.dataclasses.replace(
                fresh, gate=GateState(in_gate=True, pending_cancel=True,
                                      pending_cancel_reason="superseded")))
        self.runner.script = [(1, ""), (0, "")]
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.cancel_reason), ("cancelled",
                                                      "superseded"))
        self.assertFalse(self.home.credentials.joinpath(f"{tid}.token").exists())


class TestPureHelpers(unittest.TestCase):  # 断言3/5/6 分类与注入单源
    def test_classify_failure_taxonomy(self):
        self.assertEqual(classify_failure(0), "green")
        self.assertEqual(classify_failure(124), "overrun")
        self.assertEqual(classify_failure(126), "command_dead")
        self.assertEqual(classify_failure(127), "command_dead")
        self.assertEqual(classify_failure(2, "x: No such file or directory"),
                         "command_dead")
        self.assertEqual(classify_failure(1, "No such file or directory"),
                         "content_failed")  # 文案不独立触发
        self.assertEqual(classify_failure(-9), "signal")
        self.assertEqual(classify_failure(137), "signal")   # SIGKILL
        self.assertEqual(classify_failure(139), "signal")   # SIGSEGV
        self.assertEqual(classify_failure(2, "usage"), "content_failed")
        self.assertEqual(classify_failure(None, "", error=RuntimeError("x")),
                         "runner_exception")
        self.assertTrue(cmd_dead(126))
        self.assertFalse(cmd_dead(1))

    def test_with_shell_exports_prefix_and_validation(self):
        self.assertEqual(with_shell_exports("cd x && pytest", {"K": "v"}),
                         "export K=v; cd x && pytest")  # 非 VAR=x cmd 形态
        self.assertEqual(with_shell_exports("c", {}), "c")
        with self.assertRaises(ValueError):
            with_shell_exports("c", {"1BAD": "v"})
        with self.assertRaises(ValueError):
            with_shell_exports("c", {"K": "a b"})
        with self.assertRaises(ValueError):
            with_shell_exports("c", {"K": "x;y"})


class TestUowOutsideRunner(_Base):  # 断言10（runner 调用点必在事务外）
    def test_runner_never_called_inside_uow(self):
        tid = self.seed("ag-x1")
        self.green_script()
        self.set_anchor(tid)
        self.assertEqual(self.gate.run(tid), "green")  # 桩内逐调用断言 _depth


# ---- Req: F206 F112/F116 门并行＋门看门狗（v2 test_gate_resource.py 与
# test_gate_watchdog.py A 类锚平移；stale 免判锚已在位
# test_v3_health_auth.py test_gate_resource_waiting_exempt——引用不复制） ----


def _wait_until(fn, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.02)
    return False


def _acquire_async(resources, repo):
    """后台线程取锁（跨对象并发扮多 gate 进程）；box["handle"]＝成功。"""
    box = {}

    def run():
        try:
            box["handle"] = resources.acquire(repo)
        except BaseException as e:  # noqa: BLE001——失败也是观测面
            box["error"] = e
        box["done"] = True

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return box, th


def _proc_alive(pid):
    """/proc 存在且非僵尸＝活（孤儿被收杀后可能短暂僵尸态——僵尸即已死）。"""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


class TestSlotSemantics(unittest.TestCase):  # Req: F206 F116 模块级
    """槽闸模块级语义（真文件真锁；max/序/崩溃回收）——v2
    TestSlotSemantics 平移（access/gate_resources 本 v2/v3 共用单源）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agora-f206-slot-"))
        self.repo_a = self.tmp / "repoA"
        self.repo_a.mkdir()
        (self.tmp / "repoB").mkdir()
        (self.tmp / "repoC").mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_limit1_cross_repo_serializes(self):  # Req: F116 a
        res = GateResources(self.tmp, 1)
        h1 = res.acquire(self.repo_a)
        box, th = _acquire_async(res, self.tmp / "repoB")
        self.assertFalse(_wait_until(lambda: box.get("done"), 0.5),
                         "limit=1 时异仓第二路不得先行")
        h1.release()
        th.join(5)
        self.assertIn("handle", box, f"释放后第二路必须取到锁（{box}）")
        box["handle"].release()

    def test_limit2_two_parallel_third_waits(self):  # Req: F116 b
        res = GateResources(self.tmp, 2)
        h1 = res.acquire(self.repo_a)
        h2 = res.acquire(self.tmp / "repoB")
        self.assertIsNotNone(h1.slot)
        self.assertIsNotNone(h2.slot)
        self.assertNotEqual(h1.slot, h2.slot, "并行两路须占不同槽")
        box, th = _acquire_async(res, self.tmp / "repoC")
        self.assertFalse(_wait_until(lambda: box.get("done"), 0.5),
                         "limit=2 时第三路必须等待")
        h1.release()
        th.join(5)
        self.assertIn("handle", box)
        box["handle"].release()
        h2.release()

    def test_same_repo_serial_across_objects_even_limit_high(self):  # c
        r1, r2 = GateResources(self.tmp, 3), GateResources(self.tmp, 3)
        h1 = r1.acquire(self.repo_a)
        box, th = _acquire_async(r2, self.repo_a)
        self.assertFalse(_wait_until(lambda: box.get("done"), 0.5),
                         "同仓恒串行——全局 limit 再高也不可并行")
        h1.release()
        th.join(5)
        self.assertIn("handle", box)
        box["handle"].release()

    def test_slot_reusable_after_holder_process_killed(self):  # d
        slot = self.tmp / ".agora" / "gate" / "slot-0.lock"
        slot.parent.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen(
            ["python3", "-c",
             "import fcntl, time\n"
             f"fh = open({str(slot)!r}, 'a+b')\n"
             "fcntl.flock(fh.fileno(), fcntl.LOCK_EX)\n"
             "print('locked', flush=True)\n"
             "time.sleep(300)"],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            res = GateResources(self.tmp, 1)
            box, th = _acquire_async(res, self.tmp / "repoB")
            self.assertFalse(_wait_until(lambda: box.get("done"), 0.5),
                             "持有进程活着时槽不得复用")
            holder.kill()
            holder.wait(5)
            th.join(5)
            self.assertIn("handle", box,
                          "持有进程被杀后槽必须立即可复用（内核回收 flock）")
            box["handle"].release()
        finally:
            if holder.poll() is None:
                holder.kill()

    def test_repo_lock_in_git_common_dir(self):  # Req: F116（真 git 仓锚定）
        repo = self.tmp / "gitrepo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo,
                       check=True)
        res = GateResources(self.tmp, 1)
        h = res.acquire(repo)
        try:
            self.assertTrue((repo / ".git" / "agora-gate.lock").is_file(),
                            "repo 锁须落 git common dir（跨实例同仓共享）")
        finally:
            h.release()

    def test_bad_limit_rejected(self):  # Req: F116（模块构造防线）
        for bad in (0, -1, "2", 1.5, True):
            with self.assertRaises(ValueError):
                GateResources(self.tmp, bad)


class TestGateMaxEnv(unittest.TestCase):  # Req: F206 F116 旋钮（compose 装配面）
    """AGORA_GATE_MAX_CONCURRENT 解析：缺省 1、合法生效、坏值 fail-fast
    （错误带变量名与原值——v2 TestGateMaxEnv 平移，解析件归 compose）。"""

    def test_default_is_1(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            self.assertEqual(compose.gate_max_concurrent_from_env(), 1)

    def test_valid_value(self):
        with mock.patch.dict(os.environ, {"AGORA_GATE_MAX_CONCURRENT": "3"}):
            self.assertEqual(compose.gate_max_concurrent_from_env(), 3)

    def test_bad_values_fail_fast_with_name(self):
        for bad in ("0", "-2", "abc", "2.5", ""):
            with mock.patch.dict(os.environ,
                                 {"AGORA_GATE_MAX_CONCURRENT": bad}):
                with self.assertRaises(ValueError) as cm:
                    compose.gate_max_concurrent_from_env()
                self.assertIn("AGORA_GATE_MAX_CONCURRENT", str(cm.exception))
                self.assertIn(bad, str(cm.exception),
                              "错误信息须带原值（合法域可判读）")


class TestLaneResources(_Base):  # Req: F206 F116 门级真闸（v2 GateResourceTest 平移）
    """门级真资源闸：waiting 投影＋fail_streak 冻结＋看门狗预算获锁起算＋
    同仓串行＋事件字段与幂等释放＋审计病不悬挂＋投影不落盘。"""

    def setUp(self):
        super().setUp()
        self.tmp_res = Path(tempfile.mkdtemp(prefix="agora-f206-res-"))
        self.addCleanup(shutil.rmtree, self.tmp_res, ignore_errors=True)
        self.gate_release = threading.Event()
        self.runner_calls = []

    def _gate(self, max_concurrent, runner):
        # SerialRepo＋RLock＝生产装配形（compose.V3Stack 同款）：车道线程/
        # 看门狗定时器线程并发 uow 经全局写锁串行——裸 Storage 无锁会嵌套炸
        store = compose.SerialRepo(self.storage, threading.RLock())
        self.gate = GateVerifyService(
            store, self.gitx, runner, messaging=self.messaging,
            tasksvc=self.tasksvc, anchors=lambda env: self._anchor(env),
            home=str(self.home.path), clock=self.clock, verify_timeout=60,
            resources=GateResources(self.tmp_res, max_concurrent))
        return self.gate

    def _block_runner(self, block_envs):
        release, calls = self.gate_release, self.runner_calls

        def runner(env_dir, cmd, *, timeout=None, ceiling=None,
                   on_soft=None):
            calls.append((str(env_dir), time.monotonic()))
            if any(str(env_dir).startswith(str(b)) for b in block_envs):
                release.wait(10)  # 指定 env 门内挂起
            return 0, "pass"

        return runner

    def _run_async(self, tid, deadline=None):
        box = {}

        def run():
            try:
                box["outcome"] = self.gate.run_guarded(tid,
                                                       deadline=deadline)
            except BaseException as e:  # noqa: BLE001
                box["error"] = e

        th = threading.Thread(target=run, daemon=True)
        th.start()
        return box, th

    def _seed_lr(self, tid, repo):
        self.seed(tid, env_base=None, project_dir=repo)  # 无 base 探针（v2 同）
        self.set_anchor(tid)

    def test_waiting_observable_and_fail_streak_frozen(self):  # a/f
        self._seed_lr("ag-lr1", "/repoA-lr")
        self._seed_lr("ag-lr2", "/repoB-lr")
        env1 = "/tmp/envs/ag-lr1"
        self._gate(1, self._block_runner([env1]))
        box1, th1 = self._run_async("ag-lr1")
        self.assertTrue(_wait_until(
            lambda: any(c[0] == env1 for c in self.runner_calls)),
            "ag-lr1 应先进门跑 verify")
        box2, th2 = self._run_async("ag-lr2")
        self.assertTrue(_wait_until(lambda: (self.gate.lane_projection(
            "ag-lr2") or {}).get("waiting")),
            "limit=1 排队中任务行必须呈现 gate_resource.waiting")
        t2 = self.storage.get_task("ag-lr2")
        self.assertEqual(t2.state, "done",
                         "排队任务状态仍为 done（门队列语义）")
        self.assertEqual(t2.fail_streak, 0, "排队期间不计 fail_streak")
        self.assertEqual([c for c in self.runner_calls if c[0] != env1],
                         [], "ag-lr2 不得在获锁前跑 verify")
        self.gate_release.set()
        th1.join(10)
        th2.join(10)
        self.assertNotIn("error", box1, box1)
        self.assertNotIn("error", box2, box2)
        self.assertEqual(box1["outcome"], "green")
        self.assertEqual(box2["outcome"], "green")
        proj = self.gate.lane_projection("ag-lr2")
        self.assertFalse(proj["waiting"])
        self.assertIn("acquired_at", proj)

    def test_watchdog_budget_starts_after_acquire(self):  # f  Req: F248
        self._seed_lr("ag-lr3", "/repoA-lr")
        self._seed_lr("ag-lr4", "/repoB-lr")
        self._gate(1, self._block_runner(["/tmp/envs/ag-lr3"]))
        orig_run = self.gate._run

        def stub_body(tid, t):
            if tid == "ag-lr4":
                return "green"  # 门体桩立返——获锁后 overrun 路径不存在
            return orig_run(tid, t)

        self.gate._run = stub_body
        box1, th1 = self._run_async("ag-lr3")
        self.assertTrue(_wait_until(lambda: self.runner_calls),
                        "ag-lr3 应先进门跑 verify")
        # deadline=0.5s 但 ag-lr4 需排队 >0.5s——排队不占预算则不得 overrun
        box2, th2 = self._run_async("ag-lr4", deadline=0.5)
        self.assertTrue(_wait_until(lambda: (self.gate.lane_projection(
            "ag-lr4") or {}).get("waiting")),
            "ag-lr4 应仍在排队")
        entered = time.monotonic()  # 已入队——自此真实过 deadline 再断言
        self.assertTrue(_wait_until(
            lambda: time.monotonic() - entered > 0.5),
            "ag-lr4 排队须真实超过 deadline")
        self.assertNotIn("gate_overrun", self.events("ag-lr4"),
                         "排队超 deadline 不计预算——此刻不得 overrun")
        self.gate_release.set()
        th1.join(10)
        th2.join(10)
        self.assertNotIn("error", box2, box2)
        self.assertEqual(box2["outcome"], "green",
                         "排队时间不得计入看门狗（预算获锁后起算）")
        self.assertNotIn("gate_overrun", self.events("ag-lr4"))

    def test_same_repo_serial_at_gate_level(self):  # c
        self._seed_lr("ag-lr5", "/repoA-lr")
        self._seed_lr("ag-lr6", "/repoA-lr")
        self._gate(3, self._block_runner(["/tmp/envs/ag-lr5"]))
        box1, th1 = self._run_async("ag-lr5")
        _wait_until(lambda: self.runner_calls)
        box2, th2 = self._run_async("ag-lr6")
        self.assertTrue(_wait_until(lambda: (self.gate.lane_projection(
            "ag-lr6") or {}).get("waiting")),
            "同仓第二路必须等 repo 锁（呈现 waiting）")
        self.assertEqual([c for c in self.runner_calls
                          if c[0] != "/tmp/envs/ag-lr5"], [],
                         "同仓不得并行进门")
        self.gate_release.set()
        th1.join(10)
        th2.join(10)
        self.assertNotIn("error", box1, box1)
        self.assertNotIn("error", box2, box2)
        self.assertEqual(box2["outcome"], "green")

    def test_events_recorded_with_fields_once_each(self):  # 可观测＋幂等
        tid = "ag-lr7"
        self._seed_lr(tid, "/repoA-lr")
        self._gate(1, self._block_runner([]))
        box, th = self._run_async(tid)
        th.join(10)
        self.assertNotIn("error", box, box)
        names = self.events(tid)
        for expected in ("gate_resource_wait", "gate_resource_acquire",
                         "gate_resource_release"):
            self.assertIn(expected, names)
            self.assertEqual(names.count(expected), 1,
                             f"{expected} 恰一次（lane release 幂等）")
        by_name = {e.event: e for e in self.storage.events_for_task(tid)
                   if e.event.startswith("gate_resource")}
        acq = by_name["gate_resource_acquire"]
        self.assertEqual(acq.task, tid)
        self.assertEqual(acq.detail.get("repo"), "/repoA-lr")
        self.assertEqual(acq.detail.get("limit"), 1)
        self.assertIn("slot", acq.detail)
        self.assertIn("duration", acq.detail)
        self.assertIn("duration", by_name["gate_resource_release"].detail)

    def test_wait_audit_failure_no_ghost_waiting(self):  # 评审轮1锚
        tid = "ag-lr8"
        self._seed_lr(tid, "/repoA-lr")
        self._gate(1, self._block_runner([]))
        orig = self.storage.append_event

        def boom(ev):
            if ev.event == "gate_resource_wait":
                raise OSError("ledger io")
            return orig(ev)

        with mock.patch.object(self.storage, "append_event", boom):
            with self.assertRaises(OSError):
                self.gate.run_guarded(tid)
        self.assertFalse((self.gate.lane_projection(tid) or {})
                         .get("waiting"),
                         "wait 审计败也必须清 waiting 投影——不留幽灵排队")

    def test_release_audit_failure_does_not_mask_success(self):  # 评审轮1锚
        tid = "ag-lr9"
        self._seed_lr(tid, "/repoA-lr")
        self._gate(1, self._block_runner([]))
        orig = self.storage.append_event

        def boom(ev):
            if ev.event == "gate_resource_release":
                raise OSError("ledger io")
            return orig(ev)

        with mock.patch.object(self.storage, "append_event", boom):
            outcome = self.gate.run_guarded(tid)  # 释放面观测尽力而为
        self.assertEqual(outcome, "green", "释放面病不得掩门体结果")

    def test_unlock_failure_swallowed_not_masking(self):
        # 评审环 W1：flock 解锁/句柄关闭病不外抛——不置换门体原发结果
        # （docstring 承诺面的 handle 半边；事件面已另有锚）
        class BadHandle:
            repo, limit, slot = "/repoA-lr", 1, 0

            def release(self):
                raise OSError("EIO unlock boom")

        tid = "ag-lr11"
        self._seed_lr(tid, "/repoA-lr")
        self._gate(1, self._block_runner([]))
        res = {"repo": "/repoA-lr", "handle": BadHandle(), "limit": 1,
               "t0": time.monotonic(), "acquired_at": time.time()}
        self.gate._lane_release(tid, res)  # 不外抛即承诺成立
        self.assertFalse((self.gate.lane_projection(tid) or {})
                         .get("waiting"))

    def test_projection_not_persisted_on_reload(self):
        tid = "ag-lr10"
        self._seed_lr(tid, "/repoA-lr")
        self._gate(1, self._block_runner([]))
        box, th = self._run_async(tid)
        th.join(10)
        self.assertIsNotNone(self.gate.lane_projection(tid))  # 内存投影在
        reopened = GitStore(self.home.state)
        try:
            fresh = reopened.get_task(tid)
            self.assertIsNone(
                fresh.gate.gate_resource if fresh is not None else None,
                "F116 瞬态投影不得随行落盘（重启 done 残留重排重建）")
        finally:
            reopened.close()


class TestSpawnTracker(unittest.TestCase):  # P0-1 登记簿语义（v2 平移）
    def test_kill_all_marks_and_kills_registered_group(self):
        tracker = SpawnTracker()
        tracker.activate()
        proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
        tracker.add(proc.pid)
        tracker.kill_all()
        self.assertTrue(tracker.killed())
        proc.wait(timeout=5)
        self.assertEqual(proc.returncode, -signal.SIGKILL)  # 整组 SIGKILL

    def test_foreign_thread_spawn_not_registered(self):
        """非门线程（HTTP 并发 _git）不入册——看门狗不误杀门外进程
        （同机多 worktree 常态：他任务的进程组永不入本域册）。"""
        tracker = SpawnTracker()
        tracker.activate()
        proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
        threading.Thread(target=tracker.add, args=(proc.pid,)).start()
        time.sleep(0.2)
        tracker.kill_all()
        time.sleep(0.2)
        self.assertIsNone(proc.poll())  # 门外进程不被收杀
        proc.kill()
        proc.wait()

    def test_killed_tracker_maps_runner_to_124(self):
        """看门狗已收杀：runner 让位 124 分类（不伪装 rc=0/质量败）。"""
        tracker = SpawnTracker()
        tracker.activate()
        tracker.kill_all()  # 模拟看门狗先于进程退出触发
        with tempfile.TemporaryDirectory() as tmp:
            rc, out = compose.subprocess_runner(tmp, "printf ok", timeout=5,
                                                ceiling=10, tracker=tracker)
        self.assertEqual(rc, 124)
        self.assertIn("看门狗", out)

    def test_stale_generation_kill_rejected(self):
        """评审环 W2：cancel 输给已触发回调——迟到 kill_thread 只认当前
        域代号，同线程复用后的下一任务域不被陈旧看门狗跨任务误杀。"""
        tracker = SpawnTracker()
        tracker.activate()
        stale_gen = tracker.generation()
        tracker.deactivate()
        tracker.activate()  # 同线程下一任务域（单调代号必增）
        proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
        tracker.add(proc.pid)
        tracker.kill_thread(threading.get_ident(), stale_gen)  # 迟到回调
        time.sleep(0.2)
        self.assertIsNone(proc.poll(), "新域进程组不得被陈旧看门狗收杀")
        self.assertFalse(tracker.killed())  # 也不置 killed 标
        tracker.kill_thread(threading.get_ident(),
                            tracker.generation())  # 当代号照杀
        proc.wait(timeout=5)
        self.assertEqual(proc.returncode, -signal.SIGKILL)


class TestGitPhaseOverrun(unittest.TestCase):  # R1 blocker 回归（v2 平移）
    """门体挂在 gitx 阶段（_git 形态）被看门狗收杀——run() 异常路径让位
    （spawns.killed），终局 blocked/gate_overrun，绝不误弹 reopened 弹回
    worker。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.gitx = GitxGateStub()
        self.oc = OcStub()
        self.messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock)
        self.tasksvc = TaskService(
            self.storage, self.gitx, self.oc, messaging=self.messaging,
            home=str(self.home.path), clock=self.clock)
        self.tracker = SpawnTracker()

    def test_git_phase_kill_routes_blocked_not_reopened(self):
        class HangingGitx(GitxGateStub):
            """build_integration 挂在子进程组上（_git 阶段 wedge 确定性
            替身）：直接子进程退出、孙进程持管道；看门狗杀组解链后 raise
            （start_new_session 镜像 access.gitx._git 真实契约——pid 即
            pgid，看门狗 killpg 才收得到孙进程）。"""

            def __init__(self, tracker):
                super().__init__()
                self._tk = tracker

            def build_integration(self, target, integration, branch=None):
                proc = subprocess.Popen(
                    ["bash", "-c", "sleep 300 & exit 0"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
                self._tk.add(proc.pid)
                try:
                    proc.communicate()  # 孙进程持管道：直到看门狗杀组
                finally:
                    self._tk.discard(proc.pid)
                raise RuntimeError("git: killed by watchdog")

        tid = "ag-go1"
        row = dict(id=tid, state="done", title=tid, goal="g",
                   project_dir="/repo", target_branch=BRANCH,
                   env_dir="/tmp/envs/ag-go1", env_base=None,
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   worker_sid=WORKER, chain_depth=1, created_ms=1,
                   updated_ms=1, commit="a" * 40,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        with self.storage.uow():
            self.storage.upsert_task(domain.Task(**row))
        gate = GateVerifyService(
            compose.SerialRepo(self.storage, threading.RLock()),
            HangingGitx(self.tracker), RunnerStub(script=[]),
            messaging=self.messaging, tasksvc=self.tasksvc,
            anchors=lambda env: {"head": "a" * 40, "clean": True},
            home=str(self.home.path), clock=self.clock, verify_timeout=5,
            spawn_tracker=self.tracker)
        gate.run_guarded(tid, deadline=0.5)
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "blocked")  # 绝不 reopened 弹回 worker
        self.assertEqual(t.delivery.status, "failed")
        self.assertEqual(t.delivery.error, "gate_overrun")
        events = self.events_of(tid)
        self.assertIn("gate_overrun", events)
        self.assertNotIn("reopened", events)

    def events_of(self, tid):
        return [e.event for e in self.storage.events_for_task(tid)]


class _StackOcStub:
    """V3Stack 集成段 oc 全脸桩（test_v3_server.OcStub 同形——F206 看门
    狗/车道池集成件不依赖真 OC）。"""

    def create(self, env, boot, title=None, model=None):
        return "ses-stack-w"

    def inject(self, sid, text, model=None):
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True

    def session(self, sid):
        return {"time": {"updated": 0, "idle": 0}}

    def alive(self, sid):
        return True

    def probe(self):
        return {"oc_version": "stub-oc"}

    def models(self):
        return ["prov/a"]


def _git(args, cwd):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r


class _StackBase(unittest.TestCase):
    """V3Stack 集成夹具（Req: F206）：真 Gitx＋缺省真 runner（登记簿同
    域）＋stub oc/锚——v2 test_gate_watchdog 用 assemble+make_server 的
    v3 对位（车道池＋看门狗全链）。种子行 delivery=None＝legacy 路径（门
    绿驻留 done——交付收口归 test_v3_gate_delivery 管理面）。"""

    GATE_DEADLINE = None  # 子类注入秒级看门狗（v2 make_server 同缝）

    def setUp(self):
        self.sandbox = Path(tempfile.mkdtemp(prefix="agora-f206-stack-"))
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.proj = self._repo("proj")
        self.oc = _StackOcStub()
        self.gitx = Gitx()
        self.stack = self._stack()

    def _repo(self, name):
        d = self.sandbox / name
        d.mkdir(parents=True)
        _git(["init", "-q", "-b", "master"], d)
        _git(["config", "user.email", "t@t"], d)
        _git(["config", "user.name", "t"], d)
        _git(["commit", "--allow-empty", "-m", "init"], d)
        return d

    def _stack(self, **over):
        kw = dict(oc=self.oc, gitx=self.gitx,
                  anchor_reader=lambda env: {"head": self._head(env),
                                             "clean": True},
                  gate_deadline=self.GATE_DEADLINE)
        kw.update(over)
        stack = compose.V3Stack(self.home.path, **kw)
        stack.start()
        self.addCleanup(stack.close)
        return stack

    @staticmethod
    def _head(repo):
        return _git(["rev-parse", "HEAD"], repo).stdout.strip()

    def _seed(self, tid, cmd, repo, branch="master"):
        """真 env worktree＋空提交（contains=False 走完整门链）→done 行。
        env_base=None＝免 base 探针（v2 test_gate_watchdog 同口径）。"""
        env = self.gitx.build_env(str(repo), tid, branch)
        _git(["commit", "--allow-empty", "-m", f"task {tid}"], env)
        task = domain.Task(
            id=tid, state="done", title=tid, goal="g",
            project_dir=str(repo), target_branch=branch, env_dir=env,
            env_base=None, dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
            worker_sid=WORKER, chain_depth=1, created_ms=1, updated_ms=1,
            commit=self._head(env),
            verify=VerifySpec(cmd=cmd, state="registered",
                              registered_by=DISPATCHER, registered_at_ms=1))
        # 写锁内串行（§4）：裸 storage.uow 与门线程的 repo.uow 竞非线程安全
        # 的 _depth 会假报「UoW 不可嵌套」——_seed 常在前一任务门结算仍在
        # 途时调用（ag-9410f3 门内 verify 首例实证），一律经 SerialRepo 走
        with self.stack.repo.uow():
            self.stack.repo.upsert_task(task)
        return env

    def _events(self, tid):
        return [e.event for e in self.stack.storage.events_for_task(tid)]


class TestGateWatchdogStack(_StackBase):  # P0-1 崩溃/毒丸/收车集成（v2 平移）
    # 评审环 A-册 Finding-2 根因修复：1.0s 类级硬顶在满载机上会误杀健康
    # 门链（多 git plumbing＋verify 超秒）——仅 wedge 测试需要秒级，本类
    # 30s 负载容限
    GATE_DEADLINE = 30.0

    def test_gate_crashed_audited_and_queue_survives(self):
        """门体崩溃：①毒丸（除籍任务）——v3 sqlite 事件行 FK 级联随任务行
        灭，gate_crashed 走 stderr 兜底（v2 JSONL 可持久属实现差）；分发/
        车道线程存活＝队列续行（真实任务照常过门）。②在册任务门内崩——
        gate_crashed 审计行落账，同任务重排续行。"""
        # ① 毒丸：除籍 tid 被处置（stderr 留痕）不炸消费面
        self.stack.enqueue("t-nope")
        self._seed("ag-ok1", "true", self.proj)
        self.stack.enqueue("ag-ok1")
        self.assertTrue(
            _wait_until(lambda: "verify_green" in self._events("ag-ok1"),
                        timeout=30),
            "毒丸后分发/车道线程存活：真实任务未过门")
        # ② 在册任务门内崩（wait 审计病注入）：gate_crashed 落账＋车道存活
        self._seed("ag-cr1", "true", self.proj)
        orig = self.stack.storage.append_event

        def boom(ev):
            if ev.event == "gate_resource_wait":
                raise OSError("ledger io")
            return orig(ev)

        with mock.patch.object(self.stack.storage, "append_event", boom):
            self.stack.enqueue("ag-cr1")
            # 负载容限 30s（A 册评审 Finding-2：满载机器上首轮观测到
            # 1/8 超时——栈构建＋线程起跑与断言轮询竞争）
            self.assertTrue(_wait_until(
                lambda: any(e == "gate_crashed"
                            for e in self._events("ag-cr1")),
                timeout=30), "门体崩溃审计行未落账")
        # 车道线程存活：撤注入后同任务重排（state 仍 done）续行过门
        self.stack.enqueue("ag-cr1")
        self.assertTrue(
            _wait_until(lambda: "verify_green" in self._events("ag-cr1"),
                        timeout=30),
            "崩溃后车道线程未续行同任务")

    def test_no_repo_task_routes_to_gate(self):
        # 评审环 OCR-2：F159 无仓任务（project_dir=None）照路由过门——
        # v2 None 键车道同款（gateverify 对空 repo 自跳车道面照跑门体）；
        # 不得误诊 task not found 卡死 done
        env = self.gitx.build_env(str(self.proj), "ag-nr1")
        _git(["commit", "--allow-empty", "-m", "task ag-nr1"], env)
        task = domain.Task(
            id="ag-nr1", state="done", title="ag-nr1", goal="g",
            project_dir=None, target_branch=None, env_dir=env,
            env_base=None, dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
            worker_sid=WORKER, chain_depth=1, created_ms=1, updated_ms=1,
            commit=self._head(env),
            verify=VerifySpec(cmd="true", state="registered",
                              registered_by=DISPATCHER, registered_at_ms=1))
        with self.stack.repo.uow():  # 活栈写锁内串行（同 _seed——评审环轮3）
            self.stack.repo.upsert_task(task)
        self.stack.enqueue("ag-nr1")
        self.assertTrue(
            _wait_until(lambda: "gate_enter" in self._events("ag-nr1"),
                        timeout=30),
            "无仓任务未入门槛体（误诊 task not found 卡死 done）")
        self.assertFalse(
            [e for e in self.stack.storage.events_for_task("ag-nr1")
             if e.event == "gate_crashed"],
            "无仓任务不得落 gate_crashed 误诊")

    def test_lane_creation_failure_keeps_dispatcher_alive(self):
        # 评审环 W3：线程创建病（资源耗尽形态）留痕不杀分发线程——
        # 撤注入后同任务照常过门（队列不停摆）
        self._seed("ag-lc1", "true", self.proj)

        class BoomThread:
            def __init__(self, *a, **k):
                raise RuntimeError("can't start new thread")

        with mock.patch.object(threading, "Thread", BoomThread):
            self.stack.enqueue("ag-lc1")
            self.assertTrue(_wait_until(
                lambda: any(e == "gate_crashed"
                            for e in self._events("ag-lc1")),
                timeout=10), "车道创建病未留痕")
        self.stack.enqueue("ag-lc1")
        self.assertTrue(
            _wait_until(lambda: "verify_green" in self._events("ag-lc1"),
                        timeout=30),
            "分发线程被车道创建病杀死：同任务未过门")

    def test_close_retires_lane_threads(self):
        # 评审环 S1/OCR-1：close 哨兵排空——车道线程消费哨兵退出，
        # per-stack 线程不泄漏（分发线程名恰为 "v3-gate"，车道带路径后缀）
        self._seed("ag-cc1", "true", self.proj)
        self.stack.enqueue("ag-cc1")
        self.assertTrue(
            _wait_until(lambda: "verify_green" in self._events("ag-cc1"),
                        timeout=30))
        lanes = [t for t in threading.enumerate()
                 if t.name.startswith("v3-gate-")]
        self.assertTrue(lanes, "车道线程应在册")
        self.stack.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline \
                and any(t.is_alive() for t in lanes):
            time.sleep(0.05)
        self.assertFalse(any(t.is_alive() for t in lanes),
                         "close 后车道线程应消费哨兵退出（不泄漏）")


class TestGateWatchdogWedge(_StackBase):  # P0-1 wedge 集成四联（v2 平移）
    GATE_DEADLINE = 1.0  # 秒级硬顶：wedge 形态必需（t1 挂死 300s 孙进程）

    def test_watchdog_kills_orphan_group_unblocks_queue(self):
        # t1＝挂死步：直接子进程即刻退出、孙进程 sleep 持 stdout 管道
        # （wedge 形态）；runner 预算缺省 300s——看门狗 1.0s 先触发。
        env1 = self._seed("ag-wd1",
                          "sleep 300 & echo $! > grandchild.pid; exit 0",
                          self.proj)
        self._seed("ag-wd2", "true", self.proj)  # t2＝健康步：同仓同车道排队
        self.stack.enqueue("ag-wd1")
        self.stack.enqueue("ag-wd2")
        # (c) 车道续行：t2 走完整门（legacy 行绿——verify_green 落审计）
        self.assertTrue(
            _wait_until(lambda: "verify_green" in self._events("ag-wd2"),
                        timeout=30),
            "wedged t1 未解卡：t2 从未走完门")
        # (b) t1 终局 blocked＋delivery failed error=gate_overrun
        t1 = self.stack.storage.get_task("ag-wd1")
        self.assertEqual(t1.state, "blocked")
        self.assertEqual(t1.delivery.status, "failed")
        self.assertEqual(t1.delivery.error, "gate_overrun")
        self.assertIn("gate_overrun", self._events("ag-wd1"))
        # (a) 看门狗在注入 deadline 量级触发（1.0s ＜ runner 硬顶 1200s）
        overrun = [e for e in self.stack.storage.events_for_task("ag-wd1")
                   if e.event == "gate_overrun"]
        self.assertEqual(len(overrun), 1)
        # (d) 孙进程被进程组杀净（孤儿已死，无 300s 残留）
        pidfile = Path(env1) / "grandchild.pid"
        self.assertTrue(_wait_until(pidfile.exists, timeout=10))
        grandchild = int(pidfile.read_text().strip())
        self.assertTrue(_wait_until(lambda: not _proc_alive(grandchild),
                                    timeout=10),
                        f"孙进程 {grandchild} 未被进程组收杀")


class TestLanePool(_StackBase):  # Req: F206 F112 车道池（compose 装配面）
    """两仓并行（槽≥2 握手互证）＋同仓恒串行——v2 TestGateLanes 断言面的
    V3Stack 级对位。"""

    def setUp(self):
        with mock.patch.dict(os.environ,
                             {"AGORA_GATE_MAX_CONCURRENT": "2"}):
            super().setUp()

    def test_cross_repo_parallel_with_two_slots(self):
        repo_b = self._repo("projB")
        marks = self.sandbox / "marks"
        marks.mkdir()
        # 双向握手：各自先落自己的标记再等对方标记——串行即双双超时红
        a = (f"touch {marks}/A; i=0; "
             f"while [ ! -f {marks}/B ] && [ $i -lt 100 ]; do "
             f"sleep 0.05; i=$((i+1)); done; [ -f {marks}/B ]")
        b = (f"touch {marks}/B; i=0; "
             f"while [ ! -f {marks}/A ] && [ $i -lt 100 ]; do "
             f"sleep 0.05; i=$((i+1)); done; [ -f {marks}/A ]")
        self._seed("ag-pp1", a, self.proj)
        self._seed("ag-pp2", b, repo_b)
        self.stack.enqueue("ag-pp1")
        self.stack.enqueue("ag-pp2")
        for tid in ("ag-pp1", "ag-pp2"):
            self.assertTrue(
                _wait_until(lambda t=tid: "verify_green" in self._events(t),
                            timeout=30),
                f"{tid} 未过门——跨仓应并行（槽=2）")

    def test_same_repo_serializes(self):
        marks = self.sandbox / "marks2"
        marks.mkdir()
        s1 = f"touch {marks}/start; sleep 1.2; touch {marks}/done"
        s2 = f"[ -f {marks}/done ]"  # 仅在 s1 verify 完成后才绿
        self._seed("ag-ss1", s1, self.proj)
        self._seed("ag-ss2", s2, self.proj)
        self.stack.enqueue("ag-ss1")
        self.stack.enqueue("ag-ss2")
        for tid in ("ag-ss1", "ag-ss2"):
            self.assertTrue(
                _wait_until(lambda t=tid: "verify_green" in self._events(t),
                            timeout=30),
                f"{tid} 未过门")
        # 同仓恒串行（槽=2 也不放宽）：s2 的 verify 只能在 s1 verify 落
        # done 标记后起步——若并行则 s2 红弹（verify_green 缺席即上方已败）

    def test_stack_startup_rejects_bad_knob(self):
        with mock.patch.dict(os.environ,
                             {"AGORA_GATE_MAX_CONCURRENT": "abc"}):
            with self.assertRaises(ValueError):
                compose.V3Stack(self.home.path, oc=self.oc, gitx=self.gitx)


if __name__ == "__main__":
    unittest.main()
