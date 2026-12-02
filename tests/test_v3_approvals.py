"""Req: F210 — v3 approvals 服务（opencode-agora v3 Phase 2-T16，设计 §7）。

断言清单（任务页 ag-724763，逐条机械判定）：
1 契约校验：business_action 1-256 可打印必填；reason ≤2000 可打印；
  timeout_seconds 1-24h（缺省 30min 归 contracts）；approval_key ≤200；
  task 须存在且在案（缺 task 400）；终态任务拒收（409）；每 session ≤8
  pending；approval_key 幂等（(task,key) 命名空间——同键同载荷返原
  approval、异载荷 409；timer 同款口径）。
2 权限：request＝worker 限本任务、dispatcher 归属终审、root 放行（timer
  F145 同口径）；reply＝任务归属 dispatcher 或 root（worker 永拒）；
  越权拒＋auth_denied 审计。
3 状态机：request→pending＋WAKE 通知 dispatcher；reply→resolving（记
  attempted_decision）→approved/rejected＋消息回流 requester（信封首行带
  approval id）；reject 同 session 连带 rejected_sibling；过期（pending/
  resolving 过 deadline）→expired＋连带 expired_sibling；孤儿五类 reason
  （task_cancel/worker_rebind/session_deleted 自动检测；oc_restart/
  backend_unavailable 显式 orphan()）。
4 崩溃恢复：resolving 窗 kill（failpoint）→新服务实例 sweep 对账——按
  attempted_decision 补落终态恰一次、消息 dedup 不双投、零双落账；
  resolving 无 attempted_decision 回 pending 可重试。
5 幂等：同键重发返原 approval；同 decision reply 重放幂等返原行；异
  decision 重放 409 不伪造。
6 git 对象族：objects/approvals/<bucket>/<id>/<v>.json 版本族落盘＋重放
  实体还原＋族闭合 fail-closed（坏头/错型/坏 JSON 拒开）。
7 /v3 端点真接线（501 占位清零——test_v3_server/test_v3_timers 断言随本
  单翻转）；gitcutover ledger approvals 投影（test_v3_git_cutover 断言
  随本单翻转）。
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from agorad import approvalsvc, compose, contracts, serverv3
from agorad.access import gitx as access_gitx
from agorad.domain import Approval, ApprovalState, Credential, Task
from agorad.messaging import MessagingService
from agorad.gitstore import GitStore
from agorad.approvalsvc import (ApprovalService, EV_DENIED,
                                 SESSION_PENDING_MAX)
from tests import v3_harness as harness
from tests.test_v3_server import AnchorStub, C, GitxStub, RunnerStub

DISPATCHER, WORKER, WORKER2, ROOT = "ses-d1", "ses-w1", "ses-w2", "root"
REPLY_WINDOW = ("approval_reply", "after")  # 崩窗：resolving 已落、终态未落

# Req: F225 危险工具门 spec 绑定样例（bash git push / mcp-shell argv 两形）
SPEC_BASH_PUSH = {"tool": "bash", "input": {"command": "git push origin main"}}
SPEC_SHELL_PUSH = {"tool": "shell_shell_execute",
                   "input": {"command": ["git", "push"]}}


def mk_task(tid="ag-t01", **over):
    base = dict(id=tid, state="running", title="t", goal="g", root_sid=ROOT,
                dispatcher_sid=DISPATCHER, worker_sid=WORKER, created_ms=1,
                updated_ms=2)
    base.update(over)
    return Task(**base)


class OcStub:
    """OC 桩（test_v3_timers 同款单测内联形态）。"""

    def __init__(self, mode=None):
        self.calls, self.mode = [], mode

    def _rec(self, channel, sid, text):
        self.calls.append((channel, sid, text))
        if self.mode == "raise":
            raise RuntimeError("oc down")
        return self.mode != "false"

    def inject(self, sid, text, model=None):
        return self._rec("inject", sid, text)

    def inject_silent(self, sid, text):
        return self._rec("silent", sid, text)

    def inject_notify(self, sid, text):
        return self._rec("notify", sid, text)


class FakeClock:
    def __init__(self, ms=1_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


class _SvcBase(unittest.TestCase):
    """服务级基座：真 Storage＋真 Messaging（OC 桩）＋注入钟＋failpoints。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = (harness.FaultInjector()
                         .register("uow").register("dispatch").register("write-object").register("write-tree").register("commit-tree").register("update-ref").register("memory-publish")
                         .register("approval_request")
                         .register("approval_reply"))
        self.clock = FakeClock()
        self.oc = OcStub()
        self.storage = GitStore(self.home.state,
                               injector=self.injector)
        self.addCleanup(self.storage.close)
        self.repo = compose.SerialRepo(self.storage, threading.RLock())
        self.messaging = MessagingService(
            self.repo, self.oc, home=str(self.home.path),
            clock=self.clock, injector=self.injector)
        self.svc = ApprovalService(self.repo, self.messaging,
                                   clock=self.clock, injector=self.injector)
        self.seed_cred(WORKER)
        self.seed_cred(DISPATCHER)

    # ---- 助手 ----

    def seed_task(self, tid="ag-t01", **over):
        with self.storage.uow():
            self.storage.upsert_task(mk_task(tid, **over))
        return tid

    def seed_cred(self, sid, task_id=None):
        tok = f"tok-{sid}"
        # F151 铁则：外部 secret 先落盘（三形态同 gitstore._secret_path：
        # root→.agora/root.token、worker→credentials/<task_id>、
        # dispatcher→credentials/<sid>）
        if sid == "root":
            (self.home.agora / "root.token").write_text(
                json.dumps({"token": tok}) + "\n", encoding="utf-8")
        else:
            self.home.write_credential(task_id or sid, tok)
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=sid, token=f"tok-{sid}", task_id=task_id, created_ms=1))

    def drop_cred(self, sid):
        with self.storage.uow():
            self.storage.delete_credential(sid)

    def req(self, tid="ag-t01", ba="deploy-prod", reason="上生产",
            timeout=None, key=None, spec=None, actor=WORKER, role="worker"):
        params = {"task": tid, "business_action": ba}
        if reason is not None:
            params["reason"] = reason
        if timeout is not None:
            params["timeout_seconds"] = timeout
        if key is not None:
            params["approval_key"] = key
        if spec is not None:  # Req: F225 spec 绑定（危险工具门 hash 面）
            params["spec"] = spec
        return self.svc.request(actor, role, params)

    def check(self, aid, tid="ag-t01", spec=None):
        """Req: F225 查询腿助手（spec 缺省＝登记原 spec）。"""
        return self.svc.check(aid, tid, spec or SPEC_BASH_PUSH)

    def reply_ok(self, aid):
        self.reply(aid, "approve")

    def reply(self, aid, decision="approve", reason=None, actor=DISPATCHER,
              role="dispatcher"):
        return self.svc.reply(actor, role, aid, decision, reason)

    def messages(self, to_sid):
        return [m for m in self.storage.messages_all()
                if m.to_sid == to_sid]

    def events(self, name):
        return [e for e in self.storage.events_all() if e.event == name]


class TestContractValidation(_SvcBase):  # 断言1

    def test_business_action_required_and_bounds(self):
        self.seed_task()
        for bad in ("", " " * 257, "a\nb"):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(ba=bad)
            self.assertEqual(cm.exception.code, "invalid_argument", repr(bad))

    def test_reason_bounds(self):
        self.seed_task()
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(reason="r" * 2001)
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_timeout_bounds_and_default(self):
        self.seed_task()
        for bad in (0, -5, 86401):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(timeout=bad)
            self.assertEqual(cm.exception.code, "invalid_argument",
                             repr(bad))
        r = self.req(timeout=86400)
        self.assertEqual(r["deadline_ms"], self.clock.ms + 86_400_000)
        r = self.req()
        self.assertEqual(r["deadline_ms"],
                         self.clock.ms
                         + contracts.APPROVAL_TIMEOUT_DEFAULT_S * 1000)

    def test_approval_key_bounds(self):
        self.seed_task()
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(key="k" * 201)
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_task_must_exist_and_be_present(self):
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(tid="ag-nope")
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(contracts.ContractError) as cm:
            self.svc.request(WORKER, "worker", {"business_action": "x"})
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_undispatched_task_rejected_structured(self):
        # OCR round2：未派发任务无 dispatcher 收件人——结构化 409 非 500
        # （root 是唯一能到此的请求者——permit 放行任何非终态任务）
        self.seed_task(state="todo", dispatcher_sid=None, worker_sid=None)
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(actor=ROOT, role="root")
        self.assertEqual(cm.exception.code, "conflict")

    def test_terminal_task_rejected(self):
        for state in ("merged", "closed", "cancelled"):
            self.seed_task(state=state)
            with self.assertRaises(contracts.ContractError) as cm:
                self.req()
            self.assertEqual(cm.exception.code, "conflict", state)

    def test_max_pending_per_session(self):
        self.seed_task()
        for i in range(SESSION_PENDING_MAX):
            self.assertIn("approval", self.req(ba=f"act-{i}"))
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(ba="act-over")
        self.assertEqual(cm.exception.code, "conflict")

    def test_key_idempotent_same_payload_returns_original(self):
        self.seed_task()
        first = self.req(key="k1", ba="deploy")
        again = self.req(key="k1", ba="deploy")
        self.assertEqual(first["approval"], again["approval"])
        self.assertEqual(len(self.storage.approvals_all()), 1)

    def test_key_idempotent_returns_current_state(self):
        self.seed_task()
        first = self.req(key="k1")
        self.reply(first["approval"], "reject")
        again = self.req(key="k1")
        self.assertEqual(again["approval"], first["approval"])
        self.assertEqual(again["status"], "rejected")

    def test_key_retry_at_full_pending_returns_original(self):
        self.seed_task()
        first = self.req(key="k1")
        for i in range(SESSION_PENDING_MAX - 1):
            self.req(ba=f"act-{i}")
        again = self.req(key="k1")
        self.assertEqual(again["approval"], first["approval"])

    def test_key_conflict_on_different_payload(self):
        self.seed_task()
        self.req(key="k1", ba="deploy")
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(key="k1", ba="rollback")
        self.assertEqual(cm.exception.code, "conflict")

    def test_key_namespace_scoped_per_task(self):
        self.seed_task("ag-t01")
        self.seed_task("ag-t02")
        a = self.req(tid="ag-t01", key="k1")
        b = self.req(tid="ag-t02", key="k1")
        self.assertNotEqual(a["approval"], b["approval"])


class TestPermissions(_SvcBase):  # 断言2

    def test_request_matrix(self):
        self.seed_task("ag-own")
        self.seed_task("ag-other", worker_sid=WORKER2,
                       dispatcher_sid="ses-d2")
        self.assertIn("approval", self.req(tid="ag-own"))
        self.assertIn("approval",
                      self.req(tid="ag-own", actor=DISPATCHER,
                               role="dispatcher"))
        self.assertIn("approval",
                      self.req(tid="ag-other", actor=ROOT, role="root"))
        for actor, role, tid in ((WORKER, "worker", "ag-other"),
                                 (WORKER2, "worker", "ag-own"),
                                 (DISPATCHER, "dispatcher", "ag-other")):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(tid=tid, actor=actor, role=role)
            self.assertEqual(cm.exception.code, "forbidden", (actor, tid))

    def test_request_denial_audited(self):
        self.seed_task("ag-own")
        self.seed_task("ag-other", worker_sid=WORKER2)
        with self.assertRaises(contracts.ContractError):
            self.req(tid="ag-other")
        self.assertTrue(self.events(EV_DENIED))

    def test_reply_matrix(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.assertIn("status", self.reply(aid, "approve", actor=ROOT,
                                           role="root"))
        aid2 = self.req(ba="act2")["approval"]
        with self.assertRaises(contracts.ContractError) as cm:
            self.reply(aid2, actor=WORKER, role="worker")
        self.assertEqual(cm.exception.code, "forbidden")
        aid3 = self.req(ba="act3")["approval"]
        with self.assertRaises(contracts.ContractError):
            self.reply(aid3, actor=WORKER2, role="dispatcher")
        self.assertGreaterEqual(len(self.events(EV_DENIED)), 2)


class TestFullChain(_SvcBase):  # 正常路径（断言3）

    def test_request_registers_and_notifies_dispatcher(self):
        self.seed_task()
        r = self.req(reason="上生产", key="k1")
        aid = r["approval"]
        self.assertEqual(r["status"], "pending")
        ap = self.storage.get_approval(aid)
        self.assertEqual(ap.requester_sid, WORKER)
        self.assertEqual(ap.backend, "protocol")
        self.assertEqual(ap.question, "deploy-prod")
        self.assertEqual(ap.metadata["approval_key"], "k1")
        self.assertIsNone(ap.attempted_decision)
        self.assertTrue(self.events("approval_created"))
        [ask] = self.messages(DISPATCHER)
        self.assertEqual(ask.kind, "approval")
        self.assertEqual(ask.dedup_key, f"approval-ask:{aid}")
        self.assertTrue(ask.body.decode("utf-8").startswith(
            f"[agora] approval {aid}"))

    def test_reply_approve_full_chain(self):
        self.seed_task()
        aid = self.req()["approval"]
        r = self.reply(aid, "approve", reason="准了")
        self.assertEqual(r, {"approval": aid, "status": "approved"})
        ap = self.storage.get_approval(aid)
        self.assertIs(ap.state, ApprovalState.APPROVED)
        self.assertEqual(ap.attempted_decision, "approved")
        self.assertEqual(ap.resolved_ms, self.clock.ms)
        [ev] = self.events("approval_decided")
        self.assertEqual(ev.detail["approval"], aid)
        [dec] = self.messages(WORKER)
        self.assertEqual(dec.kind, "approval")
        self.assertEqual(dec.dedup_key, f"approval:{aid}")
        self.assertIn(b"approve", dec.body)
        self.assertEqual(self.oc.calls[-1][1], WORKER)  # WAKE 通道注入

    def test_reply_reject_records_reason(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.reply(aid, "reject", reason="风险太高")
        ap = self.storage.get_approval(aid)
        self.assertIs(ap.state, ApprovalState.REJECTED)
        self.assertIn("风险太高".encode("utf-8"),
                      self.messages(WORKER)[0].body)

    def test_reply_wins_over_unswept_deadline(self):
        self.seed_task()
        aid = self.req(timeout=60)["approval"]
        self.clock.advance(120_000)  # 过线但未扫——reply 优先（设计 §7）
        r = self.reply(aid, "approve")
        self.assertEqual(r["status"], "approved")

    def test_reply_replay_same_decision_idempotent(self):
        self.seed_task()
        aid = self.req()["approval"]
        first = self.reply(aid, "approve")
        again = self.reply(aid, "approve")
        self.assertEqual(first, again)
        self.assertEqual(len(self.messages(WORKER)), 1)  # 不双投

    def test_reply_conflict_on_different_decision(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.reply(aid, "approve")
        with self.assertRaises(contracts.ContractError) as cm:
            self.reply(aid, "reject")
        self.assertEqual(cm.exception.code, "conflict")

    def test_reply_not_found(self):
        self.seed_task()
        with self.assertRaises(contracts.ContractError) as cm:
            self.reply("ap-nope")
        self.assertEqual(cm.exception.code, "not_found")


class TestSiblings(_SvcBase):  # 同 session 连带（断言3）

    def test_reject_cascades_rejected_sibling(self):
        self.seed_task()
        a1 = self.req(ba="act-1")["approval"]
        a2 = self.req(ba="act-2")["approval"]
        self.reply(a1, "reject")
        self.assertIs(self.storage.get_approval(a2).state,
                      ApprovalState.REJECTED_SIBLING)
        bodies = [m.body.decode("utf-8") for m in self.messages(WORKER)]
        self.assertTrue(any(f"approval {a2} rejected_sibling" in x
                            for x in bodies))
        [ev] = self.events("approval_decided")
        self.assertEqual(ev.detail["siblings"], [a2])
        # OCR round2：兄弟通知须在线注入（非只落账等 pull）
        self.assertTrue(any(
            c[1] == WORKER and f"approval {a2} rejected_sibling" in c[2]
            for c in self.oc.calls))

    def test_expiry_cascades_expired_sibling(self):
        self.seed_task()
        a1 = self.req(ba="act-1", timeout=60)["approval"]
        a2 = self.req(ba="act-2", timeout=3600)["approval"]
        self.clock.advance(120_000)
        self.svc.sweep()
        self.assertIs(self.storage.get_approval(a1).state,
                      ApprovalState.EXPIRED)
        self.assertIs(self.storage.get_approval(a2).state,
                      ApprovalState.EXPIRED_SIBLING)
        # OCR round2：连带过期通知须在线注入
        self.assertTrue(any(
            c[1] == WORKER and f"approval {a2} expired_sibling" in c[2]
            for c in self.oc.calls))


class TestExpiry(_SvcBase):  # 断言3

    def test_pending_expires_after_deadline(self):
        self.seed_task()
        aid = self.req(timeout=60)["approval"]
        self.assertEqual(self.svc.sweep(), 0)  # 未到线零动作
        self.clock.advance(61_000)
        self.assertEqual(self.svc.sweep(), 1)
        ap = self.storage.get_approval(aid)
        self.assertIs(ap.state, ApprovalState.EXPIRED)
        self.assertEqual(ap.resolved_ms, self.clock.ms)
        self.assertTrue(self.events("approval_expired"))
        [dec] = self.messages(WORKER)
        self.assertIn(b"expired", dec.body)
        self.assertEqual(self.svc.sweep(), 0)  # 幂等：二扫零进展

    def test_resolving_expires_at_deadline(self):
        self.seed_task()
        aid = self.req(timeout=60)["approval"]
        with self.storage.uow():  # 手工落 resolving 无 decision（崩窗残态）
            ap = self.storage.get_approval(aid)
            self.storage.upsert_approval(Approval(
                **{**vars(ap), "state": ApprovalState.RESOLVING}))
        self.clock.advance(61_000)
        self.svc.sweep()
        self.assertIs(self.storage.get_approval(aid).state,
                      ApprovalState.EXPIRED)


class TestOrphans(_SvcBase):  # 孤儿五类（断言3）

    def test_task_terminal_orphans_task_cancel(self):
        self.seed_task()
        aid = self.req()["approval"]
        with self.storage.uow():
            self.storage.upsert_task(mk_task(state="cancelled"))
        self.assertEqual(self.svc.sweep(), 1)
        ap = self.storage.get_approval(aid)
        self.assertIs(ap.state, ApprovalState.ORPHANED)
        self.assertEqual(ap.orphan_reason, "task_cancel")
        self.assertTrue(self.events("approval_orphaned"))

    def test_worker_rebind_orphans(self):
        self.seed_task()
        aid = self.req()["approval"]
        with self.storage.uow():
            self.storage.upsert_task(mk_task(worker_sid=WORKER2))
        self.svc.sweep()
        self.assertEqual(self.storage.get_approval(aid).orphan_reason,
                         "worker_rebind")

    def test_session_deleted_orphans(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.drop_cred(WORKER)
        self.svc.sweep()
        self.assertEqual(self.storage.get_approval(aid).orphan_reason,
                         "session_deleted")
        self.assertIn(b"orphaned", self.messages(WORKER)[0].body)

    def test_task_cancel_wins_over_session_deleted(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.drop_cred(WORKER)
        with self.storage.uow():
            self.storage.upsert_task(mk_task(state="merged"))
        self.svc.sweep()
        self.assertEqual(self.storage.get_approval(aid).orphan_reason,
                         "task_cancel")

    def test_explicit_orphan_oc_restart_and_backend_unavailable(self):
        self.seed_task()
        a1 = self.req(ba="act-1")["approval"]
        a2 = self.req(ba="act-2")["approval"]
        self.assertEqual(self.svc.orphan(WORKER, "oc_restart"), 2)
        self.assertEqual(self.storage.get_approval(a1).orphan_reason,
                         "oc_restart")
        self.assertEqual(self.storage.get_approval(a2).orphan_reason,
                         "oc_restart")
        a3 = self.req(ba="act-3")["approval"]
        self.svc.orphan(WORKER, "backend_unavailable")
        self.assertEqual(self.storage.get_approval(a3).orphan_reason,
                         "backend_unavailable")
        self.assertEqual(len(self.events("approval_orphaned")), 3)

    def test_orphan_invalid_reason_rejected(self):
        self.seed_task()
        with self.assertRaises(ValueError):
            self.svc.orphan(WORKER, "bogus_reason")

    def test_root_requester_not_orphaned_by_sweep(self):
        # OCR round1：root 请求者不在任务归属面但 daemon 身份不 rebind——
        # sweep 不得把 root 请求的 pending 误判 worker_rebind 静默孤儿化
        # （root 牌生产恒在——本测试如实 seed 后判 sweep 零孤儿）
        self.seed_task()
        self.seed_cred(ROOT)
        aid = self.req(actor=ROOT, role="root")["approval"]
        self.assertEqual(self.svc.sweep(), 0)
        self.assertIs(self.storage.get_approval(aid).state,
                      ApprovalState.PENDING)

    def test_key_idempotent_with_empty_reason(self):
        # OCR round1：reason="" 幂等载荷归一（空串↔None 同键同载荷）
        self.seed_task()
        first = self.req(reason="", key="k1")
        again = self.req(reason="", key="k1")
        self.assertEqual(first["approval"], again["approval"])
        self.assertEqual(len(self.storage.approvals_all()), 1)


class TestCrashRecovery(_SvcBase):  # 崩窗（断言4）

    def test_crash_before_reply_uow_zero_residue(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.injector.arm("approval_reply", "before")
        with self.assertRaises(harness.FaultInjected):
            self.reply(aid, "approve")
        self.assertIs(self.storage.get_approval(aid).state,
                      ApprovalState.PENDING)  # uow 原子：零残留
        self.injector.disarm("approval_reply")
        self.assertEqual(self.reply(aid, "approve")["status"], "approved")

    def test_crash_in_resolving_window_reconciled_exactly_once(self):
        self.seed_task()
        aid = self.req()["approval"]
        self.injector.arm(*REPLY_WINDOW)
        with self.assertRaises(harness.FaultInjected):
            self.reply(aid, "approve")  # resolving 已落、终态未落
        self.injector.disarm("approval_reply")
        # 重启对账：新服务实例（同仓）sweep 补落终态恰一次
        svc2 = ApprovalService(self.repo, self.messaging, clock=self.clock)
        self.assertEqual(svc2.sweep(), 1)
        ap = self.storage.get_approval(aid)
        self.assertIs(ap.state, ApprovalState.APPROVED)
        self.assertTrue(self.events("approval_reconciled"))
        resolution = [m for m in self.messages(WORKER)
                      if m.dedup_key == f"approval:{aid}"]
        self.assertEqual(len(resolution), 1)  # 不双投
        self.assertEqual(svc2.sweep(), 0)  # 不双落账：二扫零进展
        self.assertEqual(len(self.events("approval_decided")), 1)

    def test_resolving_without_decision_backs_to_pending(self):
        self.seed_task()
        aid = self.req()["approval"]
        with self.storage.uow():
            ap = self.storage.get_approval(aid)
            self.storage.upsert_approval(Approval(
                **{**vars(ap), "state": ApprovalState.RESOLVING}))
        self.svc.sweep()
        self.assertIs(self.storage.get_approval(aid).state,
                      ApprovalState.PENDING)  # 可重试
        self.assertTrue(self.events("approval_reconciled"))

    def test_crash_before_request_uow_zero_residue(self):
        self.seed_task()
        self.injector.arm("approval_request", "before")
        with self.assertRaises(harness.FaultInjected):
            self.req()
        self.injector.disarm("approval_request")
        self.assertEqual(self.storage.approvals_all(), [])  # 零半写
        self.assertEqual(self.messages(DISPATCHER), [])


class TestGitStoreFamily(unittest.TestCase):  # git 对象族（断言6）

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.store = harness.make_store(self.home, "git")
        self.addCleanup(self.store.close)
        self.repo = compose.SerialRepo(self.store, threading.RLock())
        self.messaging = MessagingService(
            self.repo, self.oc, home=str(self.home.path),
            clock=self.clock)
        self.svc = ApprovalService(self.repo, self.messaging,
                                   clock=self.clock)

    def _seed(self):
        # 凭据外部 secret 先落盘（git put_credential fail-closed 铁则）
        for sid, tok in ((WORKER, "tok-w"), (DISPATCHER, "tok-d")):
            self.home.write_credential(sid, tok)
        with self.store.uow():
            self.store.upsert_task(mk_task())
            self.store.put_credential(Credential(
                sid=WORKER, token="tok-w", created_ms=1))
            self.store.put_credential(Credential(
                sid=DISPATCHER, token="tok-d", created_ms=1))

    def test_full_chain_on_git_backend_replays(self):
        self._seed()
        r = self.svc.request(WORKER, "worker", {
            "task": "ag-t01", "business_action": "deploy", "reason": "r"})
        aid = r["approval"]
        self.svc.reply(DISPATCHER, "dispatcher", aid, "approve")
        self.assertIs(self.store.get_approval(aid).state,
                      ApprovalState.APPROVED)
        # 重开重放：实体还原（族闭合）
        self.store.close()
        st2 = harness.make_store(self.home, "git")
        self.addCleanup(st2.close)
        ap = st2.get_approval(aid)
        self.assertIsNotNone(ap)
        self.assertIs(ap.state, ApprovalState.APPROVED)
        self.assertEqual(ap.attempted_decision, "approved")

    def test_objects_family_paths_and_versions(self):
        self._seed()
        r = self.svc.request(WORKER, "worker", {
            "task": "ag-t01", "business_action": "deploy"})
        aid = r["approval"]
        self.svc.reply(DISPATCHER, "dispatcher", aid, "approve")
        obs = harness.GitJournalObserver(self.home.state)
        paths = obs.paths()
        fam = [p for p in paths if p.startswith("objects/approvals/")]
        self.assertEqual(len(fam), 3, fam)  # pending/resolving/approved 三版
        self.assertTrue(all(p.endswith(".json") for p in fam))
        self.assertTrue(all(f"/{aid}/" in p for p in fam))
        self.assertTrue(obs.additions_only())

    def test_replay_family_closure_fail_closed(self):
        from tests.test_v3_gitstore import _head_files, _mutate_head
        self._seed()
        self.svc.request(WORKER, "worker", {
            "task": "ag-t01", "business_action": "deploy"})
        files = _head_files(self.home.state)
        [ap_path] = [p for p in files if p.startswith("objects/approvals/")]
        obj = json.loads(
            harness.GitJournalObserver(self.home.state).blob(
                files[ap_path]))
        obj["id"] = "ap-other"  # 内容 id 与路径 id 不符
        _mutate_head(self.home.state, {ap_path: json.dumps(obj).encode()})
        with self.assertRaises(Exception):  # JournalCorruptionError 族
            harness.make_store(self.home, "git")
        # 坏 JSON 同族拒开
        _mutate_head(self.home.state, {ap_path: b"<<<not json"})
        with self.assertRaises(Exception):
            harness.make_store(self.home, "git")


class _ServerOc:

    def create(self, env, boot, title=None, model=None):
        return WORKER

    def inject(self, sid, text, model=None):
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True

    def session(self, sid):
        return {"model": None}

    def alive(self, sid):
        return True

    def probe(self):
        return {}

    def models(self):
        return []


class _HttpBase(unittest.TestCase):
    """HTTP 级基座（test_v3_timers 同款装配，压缩版）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = FakeClock()
        self.oc = _ServerOc()
        self.runner = RunnerStub()
        self.gitx = GitxStub()
        self.anchors = AnchorStub()
        self.stack = compose.V3Stack(
            self.home.path, oc=self.oc, gitx=self.gitx, runner=self.runner,
            anchor_reader=self.anchors, clock=self.clock)
        self.runner.storage = self.stack.storage
        self.stack.start()
        self.addCleanup(self.stack.close)
        self.server = serverv3.make_server_v3(self.stack)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self._shutdown)
        self.root = self.stack.root_token

    def _shutdown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, path, body=None, token=None, method="POST"):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Agora-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/{path}",
            data=json.dumps(body or {}).encode() if method == "POST" else None,
            headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def mk(self, goal="g"):
        s, b = self.call("task_create", {"goal": goal,
                                         "project_dir": "/repo",
                                         "verify_cmd": "true"}, self.root)
        self.assertEqual(s, 200, b)
        return b["task"]

    def dispatch(self, tid):
        s, b = self.call("task_dispatch", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        row = self.stack.storage.get_task(tid)
        s, b = self.call("cred_for_sid", {"sid": row.worker_sid})
        self.assertEqual(s, 200, b)
        return row.worker_sid, b["token"]


class TestHttpEndpoints(_HttpBase):  # 断言7

    def test_approval_request_reply_wired_full_chain(self):
        tid = self.mk()
        wsid, wtok = self.dispatch(tid)
        s, b = self.call("v3/approval_request",
                         {"task": tid, "business_action": "deploy",
                          "reason": "上生产", "timeout_seconds": 1800},
                         wtok)
        self.assertEqual(s, 200, b)
        self.assertEqual(b["status"], "pending")
        aid = b["approval"]
        self.assertIn(aid, self.stack.repo.approvals_all()[0].id)
        [ask] = [m for m in self.stack.storage.messages_all()
                 if m.kind == "approval" and m.to_sid != wsid]
        self.assertIn(f"[agora] approval {aid}".encode(),
                      ask.body)  # WAKE 通知 dispatcher（root）
        s, b = self.call("v3/approval_reply",
                         {"approval_id": aid, "decision": "approve"},
                         self.root)
        self.assertEqual((s, b["approval"], b["status"]),
                         (200, aid, "approved"))
        s, b = self.call("check_mail", {}, wtok)
        self.assertEqual(s, 200, b)
        joined = json.dumps(b, ensure_ascii=False)
        self.assertIn(f"approval {aid} approve", joined)

    def test_approval_endpoints_not_501(self):
        tid = self.mk()
        s, b = self.call("v3/approval_request",
                         {"task": tid, "business_action": "x"}, self.root)
        self.assertNotEqual(s, 501)
        s, b = self.call("v3/approval_reply",
                         {"approval_id": "ap-nope", "decision": "approve"},
                         self.root)
        self.assertEqual((s, b["error"]["code"]), (404, "not_found"))

    def test_approval_bad_payload_400(self):
        s, b = self.call("v3/approval_request", {"reason": "x"}, self.root)
        self.assertEqual((s, b["error"]["code"]),
                         (400, "invalid_argument"))

    def test_catalog_description_synced(self):
        s, b = self.call("v3/tools", method="GET")
        tools = {t["name"]: t for t in b["tools"]}
        for name in ("approval_request", "approval_reply"):
            self.assertIn(name, tools)
            self.assertIn("审批", tools[name]["description"])
        self.assertEqual(
            len([n for n in tools if n in contracts.CATALOG]),
            len(contracts.CATALOG))  # 目录零占位


class TestSpecBinding(_SvcBase):  # Req: F225 危险工具审批闸——spec 绑定＋查询腿
    """四象限：正常（登记→批准→match）/负路径（形状 400、hash/任务不匹配、
    伪造无门——match 恒服务权威计算）/崩溃恢复（查询读现值无缓存面）/幂等
    （同键同 spec 返原行；查询只读可重放）。"""

    def setUp(self):
        super().setUp()
        self.seed_task()

    def test_request_with_spec_stored_in_metadata(self):
        row = self.req(spec=SPEC_BASH_PUSH)
        ap = self.storage.get_approval(row["approval"])
        self.assertEqual(ap.metadata["spec"], SPEC_BASH_PUSH)  # 白名单 +spec 键

    def test_request_spec_shape_validated(self):
        for bad in ("not-a-dict", {}, {"tool": 7, "input": {}},
                    {"tool": "bash"}, {"input": {"command": "x"}},
                    {"tool": "bash", "input": "not-a-dict"}):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(spec=bad)
            self.assertEqual(cm.exception.code, "invalid_argument")
            self.assertIn("spec", cm.exception.message)

    def test_request_spec_too_large_rejected(self):
        huge = {"tool": "bash", "input": {"command": "x" * 5000}}
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(spec=huge)
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_key_idempotent_same_spec_returns_original(self):
        first = self.req(key="k1", spec=SPEC_BASH_PUSH)
        again = self.req(key="k1", spec=SPEC_BASH_PUSH)
        self.assertEqual(first["approval"], again["approval"])
        self.assertEqual(len(self.storage.approvals_all()), 1)

    def test_key_conflict_on_different_spec(self):
        self.req(key="k1", spec=SPEC_BASH_PUSH)
        with self.assertRaises(contracts.ContractError) as cm:
            self.req(key="k1", ba="deploy-prod", spec=SPEC_SHELL_PUSH)
        self.assertEqual(cm.exception.code, "conflict")

    def test_check_approved_matching_spec_true(self):
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.reply_ok(aid)
        row = self.check(aid)
        self.assertEqual((row["approval"], row["status"], row["match"]),
                         (aid, "approved", True))
        self.assertEqual(row["task"], "ag-t01")

    def test_check_pending_status_reported_match_null_safe(self):
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        row = self.check(aid)  # 未批准：状态权威回放（门拒因分流依据）
        self.assertEqual(row["status"], "pending")
        self.assertTrue(row["match"])  # match＝纯绑定判定（放行须 status 并立，门侧合成）

    def test_check_hash_mismatch_false(self):
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.reply_ok(aid)
        other = {"tool": "bash", "input": {"command": "git push origin dev"}}
        self.assertFalse(self.check(aid, spec=other)["match"])

    def test_check_task_mismatch_false(self):
        self.seed_task("ag-t02")
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.reply_ok(aid)
        self.assertFalse(self.check(aid, tid="ag-t02")["match"])

    def test_check_normalizes_env_prefix_not_whitespace(self):
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.reply_ok(aid)
        resent = {"tool": "bash", "input": {
            "command": "AGORA_APPROVAL=ap-x  git push origin main",
            "_approval": "ap-x"}}
        self.assertTrue(self.check(aid, spec=resent)["match"])  # 前缀剥（含紧邻空白）
        # 无空白折叠（评审 C 册 low：引号内空白差异＝不同调用——按字面精确绑定）
        spaced = {"tool": "bash", "input": {
            "command": "git push  origin main"}}
        self.assertFalse(self.check(aid, spec=spaced)["match"])
        quoted = {"tool": "bash", "input": {"command": 'rm "my  file.txt"'}}
        aid2 = self.req(ba="rm", spec=quoted)["approval"]
        self.reply_ok(aid2)
        self.assertFalse(self.check(aid2, spec={
            "tool": "bash", "input": {"command": 'rm "my file.txt"'}})["match"])

    def test_ask_body_carries_spec_preview(self):
        """评审 C 册 medium：批准方所见即 hash 所绑——ask 消息附 spec 预览行。"""
        self.req(spec=SPEC_BASH_PUSH)
        [ask] = [m for m in self.messages(DISPATCHER) if m.kind == "approval"]
        body = ask.body.decode() if isinstance(ask.body, bytes) else ask.body
        self.assertIn("business_action: deploy-prod", body)
        self.assertIn("spec: bash git push origin main", body)

    def test_request_spec_input_values_printable(self):
        for bad in ({"tool": "bash", "input": {"command": "a\nb"}},
                    {"tool": "bash", "input": {"command": ["x", "y\x1b"]}},
                    {"tool": "bash", "input": {"nested": {"k": "v\x00"}}}):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(spec=bad)
            self.assertEqual(cm.exception.code, "invalid_argument")

    def test_key_conflict_on_numeric_representation(self):
        """评审 B 册 medium：_same_payload 与 check 同走 canonical——1 vs 1.0/
        True vs 1 是异载荷（409 非「同载荷返原行」软死锁）。"""
        a = {"tool": "bash", "input": {"command": "x", "n": 1}}
        b = {"tool": "bash", "input": {"command": "x", "n": 1.0}}
        c = {"tool": "bash", "input": {"command": "x", "n": True}}
        self.req(key="kn", ba="act", spec=a)
        for other in (b, c):
            with self.assertRaises(contracts.ContractError) as cm:
                self.req(key="kn", ba="act", spec=other)
            self.assertEqual(cm.exception.code, "conflict")

    def test_aid_enlarged_entropy(self):
        """评审 C 册 low：/approval_check 无鉴权信息面——aid 64-bit 提高不可猜面。"""
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.assertRegex(aid, r"^ap-[0-9a-f]{16}$")  # token_hex(8)＝64 bit（原 24 bit）

    def test_check_legacy_approval_without_spec_false(self):
        aid = self.req()["approval"]  # F210 存量无 spec：match 恒 false（安全向）
        self.reply_ok(aid)
        self.assertFalse(self.check(aid)["match"])

    def test_check_unknown_approval_404(self):
        with self.assertRaises(contracts.ContractError) as cm:
            self.check("ap-nope")
        self.assertEqual(cm.exception.code, "not_found")

    def test_check_reads_live_state_no_drift(self):
        """崩溃恢复象限：查询面无缓存——状态变化即时回放（门侧零本地态）。"""
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.assertEqual(self.check(aid)["status"], "pending")
        self.reply_ok(aid)
        self.assertEqual(self.check(aid)["status"], "approved")  # 现值

    def test_check_repeat_idempotent(self):
        aid = self.req(spec=SPEC_BASH_PUSH)["approval"]
        self.reply_ok(aid)
        rows = [self.check(aid) for _ in range(3)]  # 同引用重复查询
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[1], rows[2])

    def test_request_spec_normalized_at_check_only(self):
        """登记侧存原文（审计面）；规范化只在 check 比对时发生。"""
        raw = {"tool": "bash", "input": {"command": "git push origin main"}}
        aid = self.req(spec=raw)["approval"]
        ap = self.storage.get_approval(aid)
        self.assertEqual(ap.metadata["spec"]["input"]["command"],
                         "git push origin main")  # 原文存档


class TestApprovalCheckFace(_HttpBase):  # Req: F225 /approval_check 插件拉取面
    """/approval_check（legacy 根路由，/cred_for_sid、/gate_deny 同位：信息面
    无鉴权——插件判定路径持牌不可靠，回环单用户模型）——门上 hash 绑定的
    服务权威查询端点；坏形状 400、未知 404。"""

    def _approved(self):
        tid = self.mk()
        wsid, wtok = self.dispatch(tid)
        s, b = self.call("v3/approval_request", {
            "task": tid, "business_action": "push main",
            "spec": {"tool": "bash", "input": {"command": "git push"}}},
            wtok)
        self.assertEqual(s, 200, b)
        aid = b["approval"]
        s, b = self.call("v3/approval_reply",
                         {"approval_id": aid, "decision": "approve"},
                         self.root)
        self.assertEqual(s, 200, b)
        return tid, aid

    def test_face_unauth_query_approved_match(self):
        tid, aid = self._approved()
        s, b = self.call("approval_check", {  # 无 token（插件拉取面）
            "approval": aid, "task": tid, "spec": SPEC_BASH_PUSH2})
        self.assertEqual(s, 200, b)
        self.assertEqual((b["approval"], b["status"], b["task"], b["match"]),
                         (aid, "approved", tid, True))

    def test_face_hash_mismatch(self):
        tid, aid = self._approved()
        s, b = self.call("approval_check", {
            "approval": aid, "task": tid,
            "spec": {"tool": "bash", "input": {"command": "git push dev"}}})
        self.assertEqual(s, 200, b)
        self.assertFalse(b["match"])

    def test_face_unknown_404(self):
        s, b = self.call("approval_check", {
            "approval": "ap-nope", "task": "ag-x", "spec": SPEC_BASH_PUSH2})
        self.assertEqual((s, b["error"]),  # legacy 面错误形＝plain message
                         (404, "approval ap-nope 不存在"))

    def test_face_bad_shape_400(self):
        tid, aid = self._approved()
        for bad in ({"approval": "", "task": tid, "spec": SPEC_BASH_PUSH2},
                    {"approval": aid, "task": "", "spec": SPEC_BASH_PUSH2},
                    {"approval": aid, "task": tid},
                    {"approval": aid, "task": tid, "spec": "x"}):
            s, b = self.call("approval_check", bad)
            self.assertEqual(s, 400, bad)


SPEC_BASH_PUSH2 = {"tool": "bash", "input": {"command": "git push"}}


class _F236(_SvcBase):
    """Req: F236 公共座：真 git env_dir（tracked.txt 入 index）＋段判定接线。"""

    def setUp(self):
        super().setUp()
        self.svc = approvalsvc.ApprovalService(
            self.repo, self.messaging, clock=self.clock,
            injector=self.injector,
            seg_ok=access_gitx.untracked_seg_ok)  # 生产判定缝接线

    def mk_env(self):
        d = tempfile.mkdtemp(prefix="agora-f236-")
        self.addCleanup(shutil.rmtree, d, True)
        subprocess.run(["git", "init", "-q", d], check=True,
                       capture_output=True)
        open(d + "/tracked.txt", "w").write("x")
        subprocess.run(["git", "-C", d, "add", "tracked.txt"], check=True,
                       capture_output=True)
        return d

    spec = staticmethod(lambda cmd, tool="bash": {"tool": tool, "input":
                                                  {"command": cmd}})


class TestAutoApprove(_F236):  # Req: F236 断言 A——untracked-rm 机械豁免

    def test_untracked_rm_auto_approved(self):
        self.seed_task(env_dir=self.mk_env())
        r = self.req(spec=self.spec("rm -rf build egg-info"))
        self.assertEqual(r["status"], "approved")
        ap = self.storage.get_approval(r["approval"])
        self.assertIs(ap.state, ApprovalState.APPROVED)
        self.assertEqual(self.events("approval_auto_approved")[0].detail
                         .get("note"), "untracked-rm")
        self.assertEqual(self.storage.approvals_by_status(
            ApprovalState.PENDING.value), [])
        self.assertEqual(self.storage.timers_all(), [])  # 零定时器
        [note] = self.messages(WORKER)  # worker 即时收批文（零等待）
        self.assertIn(b"approved", note.body)

    def test_mixed_segments_and_tracked_target(self):
        env = self.mk_env()
        self.seed_task(env_dir=env)
        self.assertEqual(self.req(spec=self.spec(
            "git status; rm -f junk.tmp"))["status"], "approved")
        self.seed_task("ag-t02", env_dir=env)
        for cmd in ("git reset --hard; rm junk",  # 非白名单段
                    "rm -f tracked.txt"):  # tracked 目标转人审
            self.assertEqual(self.req(tid="ag-t02", spec=self.spec(cmd))
                             ["status"], "pending", cmd)
        self.assertEqual(len(self.events("approval_auto_approved")), 1)

    def test_dangerous_shapes_goes_human(self):
        self.seed_task(env_dir=self.mk_env())
        for cmd in ("rm $(ls)", "rm -rf build/*", "rm ~/x", "rm /etc/passwd"):
            self.assertEqual(self.req(spec=self.spec(cmd))["status"],
                             "pending", cmd)
        self.assertEqual(self.req(spec=self.spec(
            ["rm", "x"], tool="shell_shell_execute"))["status"], "pending")

    def test_review_bypass_shapes_goes_human(self):
        # Req: F236 复审环 C 册 6 findings＋B1 回归锚——构造绕过面一律转人审
        env = self.mk_env()
        for i, cmd in enumerate((
                "rm junk & git reset --hard",  # 单 & 截段逃逸
                "rm -rf$(touch /tmp/x) build",  # 旗标内命令替换
                'AGORA_APPROVAL="$(bash /tmp/x)" git status',  # 赋值剥除伪装
                "rm junk <(id>/tmp/x)",  # 进程替换
                "rm {docs/reqs,junk}",  # 花括号展开（tracked 误判 untracked）
                "git --foo=<(id>/tmp/x) status",  # git 旗标替换
                "rm -rf .git", "rm sub/.git",  # .git 永不入 index
                "git show --output=docs/x.md HEAD")):  # B1：带值旗标写面
            tid = f"ag-bp{i:02d}"  # 逐命令新任务＋deny 结案——绕过 pending 上限
            self.seed_task(tid, env_dir=env)
            r = self.req(tid=tid, spec=self.spec(cmd))
            self.assertEqual(r["status"], "pending", cmd)
            self.reply(r["approval"], "reject")  # 结案防 pending 上限外溢

    def test_symlink_escape_goes_human(self):
        # Req: F236 复审 B2——untracked symlink 穿逃 env 的 rm 目标转人审
        env = self.mk_env()
        outside = tempfile.mkdtemp(prefix="agora-f236-out-")
        self.addCleanup(shutil.rmtree, outside, True)
        open(outside + "/victim.log", "w").write("x")
        os.symlink(outside, env + "/latest")
        self.seed_task(env_dir=env)
        self.assertEqual(self.req(spec=self.spec(
            "rm -f latest/victim.log"))["status"], "pending")

    def test_judge_sick_fails_open_to_human(self):
        self.seed_task()  # env_dir 缺失
        self.assertEqual(self.req(spec=self.spec("rm junk"))["status"],
                         "pending")
        self.seed_task("ag-t02", env_dir=self.mk_env())
        with mock.patch.object(access_gitx.subprocess, "run",
                               side_effect=OSError("git down")):  # git 病
            self.assertEqual(self.req(tid="ag-t02",
                                      spec=self.spec("rm junk"))["status"],
                             "pending")


class _MailerStub:  # 邮件桩（未配 email.json 的真实缝在 compose 装配 None）
    def __init__(self):
        self.calls = []
    __call__ = lambda self, tid, body: self.calls.append((tid, body))


class TestApprovalMail(_F236):  # Req: F241——审批邮件面降噪（即时邮件删除，
    # 未决拍人替代；F236 过期/失联补拍与 auto 零邮件保留）

    def _svc_with(self, mailer, seg_ok=access_gitx.untracked_seg_ok):
        self.svc = ApprovalService(self.repo, self.messaging,
                                   clock=self.clock, injector=self.injector,
                                   mailer=mailer, seg_ok=seg_ok)

    def test_request_zero_immediate_mail(self):  # Req: F241 断言a
        stub = _MailerStub()
        self._svc_with(stub)
        self.seed_task()
        self.req(timeout=600)
        self.assertEqual(stub.calls, [])  # 即时零邮件（F236 腿被 F241 替代）
        self.assertEqual(len(self.messages(DISPATCHER)), 1)  # WAKE 照发

    def test_stale_nag_exactly_once(self):  # Req: F241 断言b
        stub = _MailerStub()
        self._svc_with(stub)
        self.seed_task()
        r = self.req(timeout=600, ba="deploy-prod")
        self.clock.advance(contracts.APPROVAL_STALE_NAG_MS + 1_000)
        self.svc.sweep()
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(stub.calls[0][0], "ag-t01")
        self.assertIn("审批未决", stub.calls[0][1])
        self.assertIn("180s 无人批", stub.calls[0][1])
        self.assertIn("deploy-prod", stub.calls[0][1])  # ba 前 200 字
        self.assertEqual(len(self.events("approval_stale_nag")), 1)
        self.assertEqual(self.events("approval_stale_nag")[0].actor, "agorad")
        ap = self.storage.get_approval(r["approval"])
        self.assertEqual((ap.metadata or {}).get("stale_nagged"), 1)  # 持久标记
        self.clock.advance(30_000)
        self.svc.sweep()
        self.assertEqual(len(stub.calls), 1)  # 不重复拍
        self.assertEqual(len(self.events("approval_stale_nag")), 1)

    def test_approved_before_stale_zero_mail(self):  # Req: F241 断言c
        stub = _MailerStub()
        self._svc_with(stub)
        self.seed_task()
        r = self.req(timeout=600)
        self.reply(r["approval"], "approve")
        self.clock.advance(contracts.APPROVAL_STALE_NAG_MS + 1_000)
        self.svc.sweep()
        self.assertEqual(stub.calls, [])  # 已决不拍

    def test_expiry_precedes_stale_single_mail(self):  # Req: F241 断言d
        stub = _MailerStub()
        self._svc_with(stub)
        self.seed_task()
        self.req(timeout=60)  # deadline 60s＜未决阈 180s——同 sweep 双过线
        self.clock.advance(contracts.APPROVAL_STALE_NAG_MS + 1_000)
        self.svc.sweep()
        self.assertEqual(len(stub.calls), 1)  # 恰一封过期补拍
        self.assertIn("审批已过期", stub.calls[0][1])
        self.assertEqual(self.events("approval_stale_nag"), [])  # 无未决双拍

    def test_auto_approved_zero_mail(self):  # Req: F236 断言保留（F241 边界）
        stub = _MailerStub()
        self._svc_with(stub)
        self.seed_task(env_dir=self.mk_env())
        self.req(spec=self.spec("rm -rf build egg-info"))
        self.assertEqual(stub.calls, [])


if __name__ == "__main__":
    unittest.main()
