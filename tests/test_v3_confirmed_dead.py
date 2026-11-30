"""Req: F231 — 确认死立即唤醒（判死探针 harness 路由＋tick 快道＋dispatch 旁路）。

四象限（任务页 ag-7ecd68）：
①正常——oc 世代失配→tick 即判死（reinject 即调、免 20min 静默边/nudge）＋
  dispatch 放行重派（新世代随派落行、旧牌作废、收割顺跑）；dsh 容器
  exited→同快道（terminate_env 容器收割）。
②负路径——同世代静默→梯子不变（20min 边照旧拍僵＋nudge；深潜 busy 拒派
  保护不变）；世代不可得/探针面缺席→免判 fail-open；open_children 让位
  保护不变（确认死不废子链防线）。
③崩溃恢复——判死证据全在任务行（探针零内存态）：换新 HealthService 实例
  照判（agorad 重启语义）。
④幂等——reinject 改绑回写新世代后二轮 tick 不再判死；旁路重派恰一次
  （行世代回写当前世代）。
附：oc 世代读取（发现面同源 service.json 身份对）＋dsh/pi 容器探针
（fake docker 四态：exited/running/无名/坏 bin）＋HarnessRouter 路由
（harness 分流＋收割面 terminate_env）＋确定性容器名（--name 落 _argv）。
"""
import dataclasses
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agorad.access import oc as ocmod
from agorad.access.dsh import Dsh, HarnessRouter
from agorad.access.pi import Pi
from agorad.authsvc import AuthService
from agorad.compose import Recover
from agorad.contracts import ContractError
from agorad.domain import Task, VerifySpec
from agorad.gitstore import GitStore
from agorad.healthsvc import KIND_REINJECT, KIND_STALLED, HealthService
from agorad.messaging import MessagingService
from agorad.tasksvc import TaskService
from tests import v3_harness as harness

DISPATCHER, WORKER = "ses-d1", "ses-ow1"  # 旧 worker 恒异于桩 create 序号 ses-wN
MIN = 60_000


class OcFace:
    """oc/HarnessRouter 同形桩：世代＋判死探针面（Req: F231）＋create/session。

    gen＝当前 oc 服务世代（None＝发现面不可得→免判）；confirmed 预置覆写
    （缺省按「行记世代 vs 当前世代」比对——dsh 容器态测试用它预演路由结果）。
    record＝session() 恒回的会话记录（懒加载活记录形：重启后 oc 照回记录，
    这正是 F231 要修的「记录在＝活」假象）。"""

    def __init__(self, gen="g1", record=None):
        self.gen = gen
        self.record = record
        self.confirmed = None
        self.created = []
        self.injects = []
        self.terminated_env = []   # (harness, env_dir)——收割面调用记录
        self.probed_harnesses = []

    def generation(self):
        return self.gen

    def confirmed_dead(self, harness, worker_gen=None, env_dir=None):
        self.probed_harnesses.append(harness)
        if self.confirmed is not None:
            return self.confirmed
        return bool(self.gen) and bool(worker_gen) and self.gen != worker_gen

    def terminate_env(self, harness, env_dir):
        self.terminated_env.append((harness, env_dir))
        return True

    def create(self, env, boot, title=None, model=None, harness=None):
        sid = f"ses-w{len(self.created) + 1}"
        self.created.append((sid, env))
        return sid

    def session(self, sid):
        if self.record is not None:
            return self.record
        # 懒加载活记录（F231 事故形）：重启后记录仍在、时间域陈旧
        return {"time": {"created": 1, "updated": 999, "idle": 0}}

    def inject(self, sid, text, model=None):
        self.injects.append((sid, text))
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True

    def terminate(self, sid):
        return False

    def messages(self, sid):
        return []


class IdleOc(OcFace):
    """session 回 idle 形记录（updated<idle）——非 busy 深潜静默形。"""

    def session(self, sid):
        return {"time": {"created": 1, "updated": 1, "idle": 2}}


class LegacyOc:
    """F231 前老桩形：无世代/判死探针面（getattr 免判路径的负象限）。"""

    def session(self, sid):
        return {"time": {"created": 1, "updated": 999, "idle": 0}}

    def inject(self, sid, text):
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True


class RecoverStub:
    """reinject 决策桩：记录调用；result 可预置 True/None/False。"""

    def __init__(self, result):
        self.result, self.calls = result, []

    def reinject(self, tid, expect_wsid=None):
        self.calls.append((tid, expect_wsid))
        return self.result


class RebindRecover:
    """Req: F231 幂等象限：成功即改绑行（worker_sid 换新＋worker_gen 回写
    当前世代）——真 Recover 落账语义的最小镜像。"""

    def __init__(self, store, oc):
        self.calls = []
        self.store, self.oc = store, oc

    def reinject(self, tid, expect_wsid=None):
        self.calls.append((tid, expect_wsid))
        fresh = self.store.get_task(tid)
        if fresh is None or fresh.worker_sid != expect_wsid:
            return None  # 身份易主让位（真 Recover CAS 同形）
        with self.store.uow():
            row = self.store.get_task(tid)
            self.store.upsert_task(dataclasses.replace(
                row, worker_sid="ses-w9", worker_gen=self.oc.gen,
                updated_ms=row.updated_ms))
        return True


class FakeClock:
    def __init__(self, ms=1_000_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = (harness.FaultInjector()
                         .register("uow").register("dispatch")
                         .register("write-object").register("write-tree")
                         .register("commit-tree").register("update-ref")
                         .register("memory-publish"))
        self.storage = GitStore(self.home.state, injector=self.injector)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.oc = OcFace()
        self.messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, injector=self.injector)
        self.tasksvc = TaskService(
            self.storage, self._gitx_stub(), self.oc,
            messaging=self.messaging, home=str(self.home.path),
            clock=self.clock)

    @staticmethod
    def _gitx_stub():
        class _G:
            def env_on_disk(self, env):
                return True

            def head(self, env, branch=None):
                return "b" * 40
        return _G()

    def seed(self, tid, **over):
        row = dict(id=tid, state="todo", title=tid, goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, created_ms=self.clock.ms,
                   updated_ms=self.clock.ms,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        row.update(over)
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))
        return tid

    def put_worker_cred(self, tid, sid, token):
        """F151 签发铁则（git 后端）：secret 文件先落盘后记账。"""
        self.home.write_credential(tid, token)
        with self.storage.uow():
            self.storage.put_credential(_cred(sid, token, tid))

    def health_with(self, oc=None, recover=None):
        return HealthService(
            self.storage, oc or self.oc, self.messaging, clock=self.clock,
            recover=recover, tasks=self.tasksvc, emailer=None, gitx=None)

    def escalate_kinds(self, tid):
        return [e.detail.get("kind") for e in
                self.storage.events_for_task(tid) if e.event == "escalate"]

    def dispatch_note(self, tid):
        for e in self.storage.events_for_task(tid):
            if e.event == "dispatched":
                return (e.detail or {}).get("note") or ""
        return ""


# ---- ① 正常象限：世代失配→tick 快道＋dispatch 旁路 ----


class TestTickFastPath(_Base):
    def test_gen_mismatch_wakes_immediately(self):
        """Q1：oc 重启（世代 g1→g2）＋懒加载记录在——tick 即判死 reinject，
        免 20min 静默边、免 nudge（last_seen 全新鲜＝慢通道必不动作）。"""
        tid = self.seed("ag-t1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.oc.gen = "g2"
        rec = RecoverStub(True)
        self.health_with(recover=rec).tick()
        self.assertEqual(rec.calls, [(tid, WORKER)])  # 秒级唤醒
        self.assertEqual(self.escalate_kinds(tid), [])  # 零拍人
        self.assertEqual(self.oc.injects, [])  # 死目标零 nudge

    def test_gen_mismatch_reinject_fail_escalates_reinject(self):
        """Q1：确认死＋重建失败→升级 reinject-fail（非 stalled 慢通道）。"""
        tid = self.seed("ag-t2", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.oc.gen = "g2"
        self.health_with(recover=RecoverStub(False)).tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_REINJECT])


class TestDispatchBypass(_Base):
    def test_running_gen_mismatch_redispatch_allowed(self):
        """Q1：running＋世代失配（会话记录 busy 形亦不挡）→放行重派：
        新 worker 绑定、新世代随派落行、旧牌作废、审计注明确认死。"""
        tid = self.seed("ag-d1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.put_worker_cred(tid, WORKER, "old-token")
        self.oc.gen = "g2"
        res = self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "dispatched")
        self.assertEqual(t.worker_sid, res["worker_sid"])
        self.assertNotEqual(t.worker_sid, WORKER)
        self.assertEqual(t.worker_gen, "g2")  # 新世代落行（幂等锚）
        self.assertIsNone(self.storage.get_credential(WORKER))  # 旧牌作废
        self.assertIn("confirmed_dead", self.dispatch_note(tid))
        self.assertEqual(self.oc.probed_harnesses, ["opencode"])

    def test_stalled_dsh_redispatch_harvests_old_container(self):
        """B 册 W1：stalled（容器活但零进展）重派＝前代 worker 随重派终止
        （oc F223 终止面语义对等）——不清名则 --name 硬冲突致 F160 梯子
        对 dsh 永久卡死。"""
        tid = self.seed("ag-w1", state="running", worker_sid="session-w1",
                        harness="dsh", env_dir="/tmp/envs/ag-w1",
                        created_ms=self.clock.ms - 40 * MIN,
                        last_seen_ms=self.clock.ms - 40 * MIN)
        self.oc.record = {"time": {"created": 1, "updated": 1, "idle": 2}}
        res = self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(tid).state, "dispatched")
        self.assertEqual(self.oc.terminated_env, [("dsh", "/tmp/envs/ag-w1")])
        self.assertIn("worker_sid", res)

    def test_busy_dsh_still_rejected_without_harvest(self):
        """W1 陪锚：busy 拒派先于收割（闸语义零变化——收割只在放行重派时）。"""
        tid = self.seed("ag-w1b", state="running", worker_sid="session-w1b",
                        harness="dsh", env_dir="/tmp/envs/ag-w1b",
                        last_seen_ms=self.clock.ms)
        self.oc.confirmed = False  # 容器 running：探针不判死
        self.oc.record = {"time": {"created": 1, "updated": 99, "idle": 1}}
        with self.assertRaises(ContractError) as cm:
            self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertIn("busy", cm.exception.message)
        self.assertEqual(self.oc.terminated_env, [])

    def test_running_dsh_container_exited_redispatch_with_harvest(self):
        """Q1：dsh running＋容器 exited→放行重派＋容器收割顺跑（杀无活物）。"""
        tid = self.seed("ag-d2", state="running", worker_sid="session-abc",
                        harness="dsh", env_dir="/tmp/envs/ag-d2",
                        last_seen_ms=self.clock.ms)
        self.oc.confirmed = True  # 容器 exited（路由探针预置）
        self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(tid).state, "dispatched")
        self.assertEqual(self.oc.terminated_env, [("dsh", f"/tmp/envs/{tid}")])
        self.assertIn("confirmed_dead", self.dispatch_note(tid))

    def test_dispatch_records_gen_on_fresh_dispatch(self):
        """Q1：常规派发即落 oc 世代（判死证据随派入行）。"""
        tid = self.seed("ag-d3")
        self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(tid).worker_gen, "g1")

    def test_dispatch_non_oc_records_no_gen(self):
        """Q1：dsh 派发行不记世代（容器探针不走世代面）。"""
        tid = self.seed("ag-d4", harness="dsh")
        self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertIsNone(self.storage.get_task(tid).worker_gen)


# ---- ② 负路径：梯子不变／fail-open／让位保护 ----


class TestLadderUnchanged(_Base):
    def test_same_gen_silent_keeps_slow_ladder(self):
        """Q2：同世代静默（深潜）→不判死；20min 边照旧拍僵＋nudge。"""
        self.oc = IdleOc()
        tid = self.seed("ag-n1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        rec = RecoverStub(True)
        h = self.health_with(oc=self.oc, recover=rec)
        h.tick()
        self.assertEqual(rec.calls, [])
        self.assertEqual(self.escalate_kinds(tid), [])
        self.clock.advance(21 * MIN)  # 跨 20min 静默边
        h.tick()
        self.assertEqual(rec.calls, [])  # 仍不判死（记录在＝活）
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED])
        self.assertTrue(self.oc.injects)  # nudge 自检照旧（F15 深潜保护）

    def test_busy_same_gen_dispatch_rejected(self):
        """Q2：深潜 busy（同世代不判死）→running 拒派保护不变。"""
        tid = self.seed("ag-n2", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        with self.assertRaises(ContractError) as cm:
            self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertIn("busy", cm.exception.message)
        self.assertEqual(self.oc.terminated_env, [])  # 非确认死零收割

    def test_confirmed_dead_open_children_still_yields(self):
        """Q2：确认死不废子链防线——open_children 让位 reinject 车道（其有
        改绑语义）不直通重派（重派丢所有权）。"""
        tid = self.seed("ag-n3", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.seed("ag-n3-child", dispatcher_sid=WORKER, worker_sid=None)
        self.oc.gen = "g2"
        with self.assertRaises(ContractError) as cm:
            self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertIn("open_children", cm.exception.message)

    def test_legacy_face_without_probe_fail_open(self):
        """Q2：探针面缺席（F231 前桩形/显式 URL 部署）→免判不炸。"""
        self.oc = LegacyOc()
        tid = self.seed("ag-n4", state="running", worker_sid=WORKER,
                        last_seen_ms=self.clock.ms)
        rec = RecoverStub(True)
        self.health_with(oc=self.oc, recover=rec).tick()
        self.assertEqual(rec.calls, [])
        self.assertEqual(self.escalate_kinds(tid), [])


# ---- ③ 崩溃恢复：探针零内存态（证据在任务行） ----


class TestCrashRecovery(_Base):
    def test_new_service_instance_still_judges_dead(self):
        """Q3：agorad 重启（新 HealthService 内存零状态）照判——判死证据
        全在任务行＋发现面，无内存依赖。"""
        tid = self.seed("ag-c1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.oc.gen = "g2"
        rec1 = RecoverStub(True)
        self.health_with(recover=rec1).tick()
        self.assertEqual(rec1.calls, [(tid, WORKER)])
        rec2 = RecoverStub(True)
        self.health_with(recover=rec2).tick()  # 新实例、同账本
        self.assertEqual(rec2.calls, [(tid, WORKER)])


# ---- ④ 幂等：恰一次唤醒 ----


class TestIdempotence(_Base):
    def test_tick_after_rebind_judges_dead_exactly_once(self):
        """Q4：reinject 改绑回写新世代后，二轮 tick 不再判死（恰一次）。"""
        tid = self.seed("ag-i1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.oc.gen = "g2"
        rec = RebindRecover(self.storage, self.oc)
        h = self.health_with(recover=rec)
        h.tick()
        h.tick()
        self.assertEqual(rec.calls, [(tid, WORKER)])

    def test_bypass_redispatch_then_probe_clean(self):
        """Q4：旁路重派落当前世代后行判死恒假（再派走正常闸）。"""
        tid = self.seed("ag-i2", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        self.oc.gen = "g2"
        self.tasksvc.dispatch(tid, DISPATCHER, "dispatcher")
        t = self.storage.get_task(tid)
        self.assertFalse(self.oc.confirmed_dead("opencode", t.worker_gen,
                                                t.env_dir))


# ---- 附：oc 世代读取（发现面同源） ----


class TestOcGeneration(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="oc-gen-t-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "state"
        (self.state / "opencode").mkdir(parents=True)

    def _write(self, obj):
        (self.state / "opencode" / "service.json").write_text(
            json.dumps(obj), encoding="utf-8")

    def test_generation_reads_service_json_identity(self):
        self._write({"id": "uuid-1", "pid": 42, "url": "http://x",
                     "password": "pw"})
        self.assertEqual(ocmod.generation(state_home=self.state), "uuid-1/42")
        self._write({"id": "uuid-2", "pid": 42})  # 重启换实例
        self.assertEqual(ocmod.generation(state_home=self.state), "uuid-2/42")
        self._write({"id": "uuid-1", "pid": 43})  # 换进程
        self.assertEqual(ocmod.generation(state_home=self.state), "uuid-1/43")

    def test_generation_missing_or_bad_fail_open(self):
        self.assertIsNone(ocmod.generation(state_home=self.tmp / "nowhere"))
        (self.state / "opencode" / "service.json").write_text(
            "{bad json", encoding="utf-8")
        self.assertIsNone(ocmod.generation(state_home=self.state))
        self._write({"url": "http://x", "password": "pw"})  # 无身份键
        self.assertIsNone(ocmod.generation(state_home=self.state))
        # 合法非对象 JSON（[] / 42）＝损坏面同 None（fail-open 承诺）
        for bad in ("[]", "42", '"x"'):
            (self.state / "opencode" / "service.json").write_text(
                bad, encoding="utf-8")
            self.assertIsNone(ocmod.generation(state_home=self.state), bad)

    def test_oc_generation_binds_to_discovered_url(self):
        """Req: F231 误杀闸：显式 URL 部署（实例绑定点≠发现面 URL）＝发现面
        非本实例世代源——免判 None；无关本地 serve 重启不得误判远端活会话。"""
        self._write({"id": "uuid-1", "pid": 42, "url": "http://127.0.0.1:1",
                     "password": "pw"})
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)}):
            self.assertEqual(ocmod.Oc("http://127.0.0.1:1", "pw").generation(),
                             "uuid-1/42")  # 绑定＝发现面：可比对
            self.assertIsNone(ocmod.Oc("http://127.0.0.1:2", "pw").generation())
            # 发现面缺席（纯显式 URL 部署）＝免判
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME":
                                              str(self.tmp / "empty")}):
                self.assertIsNone(
                    ocmod.Oc("http://127.0.0.1:2", "pw").generation())

    def test_oc_instance_generation_reads_env_discovery(self):
        self._write({"id": "uuid-1", "pid": 42, "url": "http://x",
                     "password": "pw"})
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)}):
            self.assertEqual(ocmod.Oc("http://x", "pw").generation(),
                             "uuid-1/42")

    def test_worker_generation_guard_for_stub_faces(self):
        self.assertEqual(ocmod.worker_generation(OcFace(gen="g9")), "g9")
        self.assertIsNone(ocmod.worker_generation(LegacyOc()))
        self.assertIsNone(ocmod.worker_generation(None))
        raising = OcFace()
        raising.generation = lambda: (_ for _ in ()).throw(
            RuntimeError("x"))  # 发现面读失免判
        self.assertIsNone(ocmod.worker_generation(raising))


# ---- 附：HarnessRouter 判死探针路由＋收割面 ----


class _HarnessStub:
    def __init__(self, dead=False):
        self.dead = dead
        self.probed = []
        self.terminated = []

    def container_dead(self, env_dir):
        self.probed.append(env_dir)
        return self.dead

    def terminate_env(self, env_dir):
        self.terminated.append(env_dir)
        return True


class TestRouterProbe(unittest.TestCase):
    def test_oc_gen_comparison_routes_via_generation_face(self):
        r = HarnessRouter(OcFace(gen="g2"), None, None)
        self.assertTrue(r.confirmed_dead("opencode", "g1", "/e"))
        self.assertFalse(r.confirmed_dead("opencode", "g2", "/e"))
        self.assertFalse(r.confirmed_dead("opencode", None, "/e"))

    def test_oc_gen_unavailable_fail_open(self):
        r = HarnessRouter(OcFace(gen=None), None, None)
        self.assertFalse(r.confirmed_dead("opencode", "g1", "/e"))
        r2 = HarnessRouter(LegacyOc(), None, None)
        self.assertFalse(r2.confirmed_dead("opencode", "g1", "/e"))
        self.assertIsNone(r2.generation())

    def test_dsh_pi_routed_by_harness(self):
        dsh, pi = _HarnessStub(dead=True), _HarnessStub(dead=False)
        r = HarnessRouter(OcFace(gen="g1"), dsh, pi)
        self.assertTrue(r.confirmed_dead("dsh", None, "/env-1"))
        self.assertFalse(r.confirmed_dead("pi", None, "/env-1"))
        self.assertEqual(dsh.probed, ["/env-1"])
        self.assertEqual(pi.probed, ["/env-1"])

    def test_unconfigured_harness_fail_open(self):
        r = HarnessRouter(OcFace(gen="g1"), None, None)
        self.assertFalse(r.confirmed_dead("dsh", None, "/env-1"))

    def test_terminate_env_routes_by_harness(self):
        dsh = _HarnessStub()
        r = HarnessRouter(OcFace(gen="g1"), dsh, None)
        self.assertTrue(r.terminate_env("dsh", "/env-1"))
        self.assertEqual(dsh.terminated, ["/env-1"])
        self.assertFalse(r.terminate_env("opencode", "/env-1"))


# ---- 附：dsh/pi 容器探针（fake docker）＋确定性容器名 ----


def _shq(path):
    return "'" + str(path).replace("'", "'\\''") + "'"


class TestDshContainerProbe(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dsh-f231-t-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "agora-home"
        self.home.mkdir()
        self.env_dir = self.tmp / "env"
        self.env_dir.mkdir()

    def _dsh(self):
        return Dsh(repo_root=str(self.tmp), image="test-img",
                   home=str(self.home), spawn=lambda *a, **k: None)

    def _fake_docker(self, status, rc=0):
        """fake docker：inspect 回预设 status；参数落文件供断言。"""
        args_path = self.tmp / "docker-args"
        script = self.tmp / "fake-docker"
        script.write_text(
            "#!/bin/sh\necho \"$@\" > " + _shq(args_path) + "\n"
            + (f"echo {status}\n" if rc == 0 else "")
            + f"exit {rc}\n", encoding="utf-8")
        script.chmod(0o755)
        return script, args_path

    def test_container_dead_states(self):
        for status, expected in (("exited", True), ("dead", True),
                                 ("running", False)):
            script, _ = self._fake_docker(status)
            with mock.patch.dict(os.environ,
                                 {"AGORA_DSH_DOCKER": str(script)}):
                self.assertEqual(
                    self._dsh().container_dead(str(self.env_dir)),
                    expected, status)
        script, _ = self._fake_docker("x", rc=1)  # 无名容器（--rm 已回收）
        with mock.patch.dict(os.environ, {"AGORA_DSH_DOCKER": str(script)}):
            self.assertFalse(self._dsh().container_dead(str(self.env_dir)))
        with mock.patch.dict(os.environ,
                             {"AGORA_DSH_DOCKER": str(self.tmp / "no-bin")}):
            self.assertFalse(self._dsh().container_dead(
                str(self.env_dir)))  # 坏 bin（daemon 不可达）免判

    def test_container_dead_probes_deterministic_name(self):
        script, args_path = self._fake_docker("exited")
        with mock.patch.dict(os.environ, {"AGORA_DSH_DOCKER": str(script)}):
            self._dsh().container_dead(str(self.env_dir))
        argv = args_path.read_text(encoding="utf-8").split()
        self.assertEqual(argv[:3], ["inspect", "--format", "{{.State.Status}}"])
        self.assertTrue(argv[3].startswith("agora-dsh-"))  # 确定性名

    def test_terminate_env_removes_container(self):
        script, args_path = self._fake_docker("x")
        with mock.patch.dict(os.environ, {"AGORA_DSH_DOCKER": str(script)}):
            self.assertTrue(self._dsh().terminate_env(str(self.env_dir)))
        argv = args_path.read_text(encoding="utf-8").split()
        self.assertEqual(argv[:2], ["rm", "-f"])
        self.assertTrue(argv[2].startswith("agora-dsh-"))

    def test_argv_carries_deterministic_name(self):
        dsh = self._dsh()
        argv = dsh._argv(str(self.env_dir),
                         str(self.env_dir / ".dsh-worker-home"),
                         str(self.home))
        name = argv[argv.index("--name") + 1]
        self.assertTrue(name.startswith("agora-dsh-"))
        argv2 = dsh._argv(str(self.env_dir),
                          str(self.env_dir / ".dsh-worker-home"),
                          str(self.home))
        self.assertEqual(argv2[argv2.index("--name") + 1], name)  # 同 env 同名
        other = self.tmp / "env2"
        other.mkdir()
        argv3 = dsh._argv(str(other), str(other / ".dsh-worker-home"),
                          str(self.home))
        self.assertNotEqual(argv3[argv3.index("--name") + 1], name)


class TestPiContainerProbe(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pi-f231-t-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env_dir = self.tmp / "env"
        self.env_dir.mkdir()

    def _pi(self):
        return Pi(repo_root=str(self.tmp), home=str(self.tmp),
                  spawn=lambda *a, **k: None)

    def _fake_docker(self, status):
        script = self.tmp / "fake-docker"
        script.write_text(
            "#!/bin/sh\necho " + status + "\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        return script

    def test_container_dead_exited_true_running_false(self):
        with mock.patch.dict(os.environ,
                             {"AGORA_PI_DOCKER":
                              str(self._fake_docker("exited"))}):
            self.assertTrue(self._pi().container_dead(str(self.env_dir)))
        with mock.patch.dict(os.environ,
                             {"AGORA_PI_DOCKER":
                              str(self._fake_docker("running"))}):
            self.assertFalse(self._pi().container_dead(str(self.env_dir)))

    def test_argv_carries_pi_container_name(self):
        pi = self._pi()
        pi_home = self.env_dir / ".pi-worker-home"
        argv = pi._argv(str(self.env_dir), str(pi_home), str(self.tmp),
                        "glm-gptload/glm-5.3")
        name = argv[argv.index("--name") + 1]
        self.assertTrue(name.startswith("agora-pi-"))


# ---- 附：authsvc bind_worker 换号清世代证据（ocr 轮 2 采纳④） ----


class TestBindWorkerGen(_Base):
    def test_rebind_clears_stale_generation(self):
        """换号自愈改绑 worker_sid 但不知新会话世代——行留旧世代＝下轮
        误杀活 rebound worker（假阳性）。清 worker_gen=None＝免判回落
        慢通道（前代行同款），待下轮 dispatch/reinject 重记。"""
        from agorad.authsvc import AuthService
        tid = self.seed("ag-b1", state="running", worker_sid=WORKER,
                        worker_gen="g1", last_seen_ms=self.clock.ms)
        auth = AuthService(self.storage, home=str(self.home.path),
                           clock=self.clock, oc=self.oc)
        self.put_worker_cred(tid, WORKER, "tok-b1")
        self.assertEqual(auth.bind_worker(WORKER, "ses-new9"), "ses-new9")
        self.assertIsNone(self.storage.get_task(tid).worker_gen)


# ---- 附：Recover reinject 落新世代 ----


class TestRecoverGen(_Base):
    def _recover(self):
        self.auth = AuthService(self.storage, home=str(self.home.path),
                                clock=self.clock, oc=self.oc)
        return Recover(self.storage, self.oc, self._gitx_stub(), self.auth,
                       self.messaging, home=str(self.home.path),
                       clock=self.clock)

    def test_reinject_harvests_live_orphan_container(self):
        """B 册 W2：agorad 重启后注册表空、旧容器仍活——reinject create 前
        清名（不清则逐 tick 名冲突永久失败，EOF 悬挂窗内不可自愈）。"""
        tid = self.seed("ag-w2", state="running", worker_sid="session-w2",
                        harness="dsh", env_dir="/tmp/envs/ag-w2")
        self.assertTrue(self._recover().reinject(tid))
        self.assertEqual(self.oc.terminated_env, [("dsh", "/tmp/envs/ag-w2")])
        self.assertNotEqual(self.storage.get_task(tid).worker_sid,
                            "session-w2")  # 新 worker 接管

    def test_reinject_records_current_gen(self):
        tid = self.seed("ag-r1", state="running", worker_sid=WORKER,
                        worker_gen="g1", env_dir="/tmp/envs/ag-r1")
        self.oc.gen = "g2"
        self.assertTrue(self._recover().reinject(tid))
        self.assertEqual(self.storage.get_task(tid).worker_gen, "g2")

    def test_reinject_non_oc_records_no_gen(self):
        tid = self.seed("ag-r2", state="running", worker_sid="session-x",
                        harness="dsh", env_dir="/tmp/envs/ag-r2")
        self.assertTrue(self._recover().reinject(tid))
        self.assertIsNone(self.storage.get_task(tid).worker_gen)


def _cred(sid, token, task_id):
    from agorad.domain import Credential
    return Credential(sid=sid, token=token, task_id=task_id, created_ms=1)


if __name__ == "__main__":
    unittest.main()
