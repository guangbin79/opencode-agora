"""Req: F213 — 崩溃窗矩阵（v3+git 后端，Phase 3 差分收官交付物3）。

五窗逐一 kill-9 语义（复用既有 FaultInjector failpoint 机制——本仓既定
崩溃注入 idiom：failpoint 相位炸＝进程死于该点，UoW 已提交/已回滚的盘上
状态即崩点现场；重启＝同 home 全新 V3Stack.start()（生产启动序全恢复面：
messaging.recover／recover.startup／gate.recover／timers.catch_up／
approvals.sweep／done 残留重排））→ 收敛断言（恰一次/零双账/终态一致）。
git 后端＝切换后唯一权威账本（journal 重放即重启恢复），矩阵跑于其上。

窗清单（任务页 ag-bc1f05 交付物3，对照计划「测试总验收矩阵」崩溃恢复象限）：
W1 timer firing 前后——timer_fire before（提交前：零残留）/timer_firing
   after（消息已提交、fired 未落：重启 scan 对账恰一次，不产第二消息）
W2 outbox inflight——dispatch after（OC 已回、receipt 未落账：重启
   messaging.recover inflight→pending，拉取补送 at-least-once 恰一次）
W3 门内——verify before（门内 verify 执行点 kill：done+in_gate 残留，
   重启 done 重排重跑 verify 幂等收敛 closed，advance 恰一次）
W4 交付 CAS 窗——publish after（advance 已落地、落账前：门内崩弹回
   reopened；重启重受理由 vacuous 放行直收口——advance 不双推、merged
   恰一次）
W5 审批 resolving 窗——approval_reply after（resolving 已落、终态未落：
   重启 sweep 对账补落 approved 恰一次，决议消息不双投）

外物（git 仓/OC/verify runner/时钟）以共享桩建模——崩溃只杀栈，外部世界
（git 目标支已含 commit、OC 会话）跨重启存续，与生产 kill -9 语义一致。
"""
import dataclasses
import time
import unittest

from agorad import compose, domain
from agorad.domain import DeliveryState, Task, TimerState, VerifySpec
from tests import v3_harness as harness
from tests.test_v3_gate_delivery import (BRANCH, C, DISPATCHER, E, TIP,
                                         WORKER, FakeClock, GitxDeliveryStub,
                                         OcStub, RunnerStub)

# 服务域 failpoints＋gitstore 写路域（TestUsageProjection 同集）——
# git 后端注入器须全注册（fire 拒未注册名防拼写哑火）
_FP_ALL = ("uow", "dispatch", "timer_fire", "timer_firing", "verify",
           "publish", "approval_request", "approval_reply",
           "write-object", "write-tree", "commit-tree", "update-ref",
           "memory-publish")


class GitCrashBase(unittest.TestCase):
    """git 后端全栈基座：V3Stack(backend="git")＋共享外物桩（gitx/oc/
    runner/钟跨重启存续）＋注入 failpoint。重启＝同 home 再起 V3Stack。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = FakeClock()
        self.gitx = GitxDeliveryStub()  # 外物：目标支/可达集跨栈共享
        self.oc = OcStub()
        self.runner = RunnerStub()
        self._anchor_rows = {}
        self._stacks = []

    def stack(self, injector=None):
        stack = compose.V3Stack(
            str(self.home.path), oc=self.oc, gitx=self.gitx,
            runner=self.runner, clock=self.clock,
            anchor_reader=lambda env: self._anchor_rows.get(env),
            injector=injector, backend="git",
            verify_timeout=300, lock_wait_s=0)
        stack.start()
        self._stacks.append(stack)
        return stack

    def tearDown(self):
        for stack in reversed(self._stacks):  # 后起先关：新栈先停再关崩点栈
            try:
                stack.close()
            except Exception:
                pass

    def injector(self):
        inj = harness.FaultInjector()
        for name in _FP_ALL:
            inj.register(name)
        return inj

    def seed(self, stack, tid, state="running", delivery="managed", **over):
        dl = {"managed": DeliveryState(mode="managed", status="pending",
                                       target_branch=BRANCH),
              "none": None}[delivery]
        row = dict(id=tid, state=state, title=tid, goal="g",
                   project_dir="/repo", target_branch=BRANCH,
                   env_dir=f"/tmp/envs/{tid}", env_base=E,
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   worker_sid=WORKER, chain_depth=1, created_ms=1,
                   updated_ms=1, commit=C,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1),
                   delivery=dl)
        row.update(over)
        with stack.storage.uow():
            stack.storage.upsert_task(Task(**row))
        return tid

    def set_anchor(self, tid, head=C, base=E, clean=True):
        if head is not None:
            self._anchor_rows[f"/tmp/envs/{tid}"] = {"head": head,
                                                     "base": base,
                                                     "clean": clean}

    def green_script(self):
        self.runner.script = [(1, "base-out"), (0, "env-ok"),
                              (0, "int-ok")]

    def advances(self):
        return [c for c in self.gitx.calls
                if c[0] == "advance_local_target"]

    def events(self, stack, tid, name):
        return [e for e in stack.storage.events_for_task(tid)
                if e.event == name]

    def messages(self, stack):
        return stack.storage.messages_all()

    def wait_closed(self, stack, tid, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            t = stack.storage.get_task(tid)
            if t is not None and t.state == "closed":
                return t
            time.sleep(0.02)
        t = stack.storage.get_task(tid)
        raise AssertionError(
            f"{tid} 未收敛 closed（state={t and t.state} "
            f"delivery={t and t.delivery})")


class TestW1TimerFiring(GitCrashBase):
    """W1 timer firing 前后：提交前零残留／提交后重启对账恰一次。"""

    def _mk_timer(self, stack, tid):
        return stack.timers.create(
            DISPATCHER, "dispatcher",
            {"task": tid, "target": "worker", "after_seconds": 10,
             "body": "醒一醒"})["timer"]

    def test_w1a_crash_before_firing_zero_residue_then_restart_fires(self):
        inj = self.injector()
        s1 = self.stack(inj)
        tid = self.seed(s1, "ag-w1a")
        self._mk_timer(s1, tid)
        self.clock.advance(20_000)  # 到期
        inj.arm("timer_fire", "before")
        with self.assertRaises(harness.FaultInjected):
            s1.timers.scan()
        # 崩点现场：提交前——timer 恒 PENDING、零消息、零 fired 事件
        tm = s1.storage.timers_all()[0]
        self.assertIs(tm.state, TimerState.PENDING)
        self.assertEqual(self.messages(s1), [])
        self.assertEqual(self.events(s1, tid, "timer_fired"), [])
        s2 = self.stack()  # 重启：catch_up 启动补发（零 failpoint）
        self.assertEqual([m.kind for m in self.messages(s2)], ["timer"])
        tm = s2.storage.timers_all()[0]
        self.assertIs(tm.state, TimerState.FIRED)  # 收敛：恰一次触发
        self.assertEqual(len(self.events(s2, tid, "timer_fired")), 1)

    def test_w1b_crash_after_message_commit_reconciles_exactly_once(self):
        inj = self.injector()
        s1 = self.stack(inj)
        tid = self.seed(s1, "ag-w1b")
        self._mk_timer(s1, tid)
        self.clock.advance(20_000)
        inj.arm("timer_firing", "after")  # 消息已提交、fired 未落
        with self.assertRaises(harness.FaultInjected):
            s1.timers.scan()
        tm = s1.storage.timers_all()[0]
        self.assertIs(tm.state, TimerState.FIRING)  # 崩点：firing 残留
        self.assertEqual(len(self.messages(s1)), 1)
        s2 = self.stack()  # 重启：start() 序 scan 对账（catch_up 内含）
        tm = s2.storage.timers_all()[0]
        self.assertIs(tm.state, TimerState.FIRED)
        self.assertEqual(len(self.messages(s2)), 1)  # 不产第二消息
        self.assertTrue(self.events(s2, tid, "timer_reconciled"))
        self.assertEqual(len(self.events(s2, tid, "timer_fired")), 1)


class TestW2OutboxInflight(GitCrashBase):
    """W2 outbox inflight：OC 已回、receipt 未落账——重启 recover 归位＋
    拉取补送 at-least-once（消息恒一条）。"""

    def test_w2_crash_after_oc_reply_redelivered_once_on_pull(self):
        inj = self.injector()
        s1 = self.stack(inj)
        tid = self.seed(s1, "ag-w2")
        s1.timers.create(DISPATCHER, "dispatcher",
                         {"task": tid, "target": "worker",
                          "after_seconds": 10, "body": "醒一醒"})
        self.clock.advance(20_000)
        inj.arm("dispatch", "after")
        with self.assertRaises(harness.FaultInjected):
            s1.timers.scan()
        msg = self.messages(s1)[0]
        self.assertEqual(s1.storage.get_receipt(msg.id).status, "inflight")
        s2 = self.stack()  # 重启：messaging.recover inflight→pending
        self.assertEqual(s2.storage.get_receipt(msg.id).status, "pending")
        pulled = s2.messaging.pull(WORKER)  # 补拉送达（at-least-once）
        self.assertEqual([m.id for m in pulled], [msg.id])
        self.assertEqual(s2.storage.get_receipt(msg.id).status, "delivered")
        self.assertEqual(len(self.messages(s2)), 1)  # 消息恒一条
        self.assertEqual(s2.messaging.pull(WORKER), [])  # 拉取即送达不重交


class TestW3GateInflight(GitCrashBase):
    """W3 门内：kill -9 残留面（done＋in_gate 落盘——v2 transport F-4 同
    idiom；in-process failpoint 会被门体崩捕获面弹回 reopened＝非 kill 形
    态，故直播种 SIGKILL 后的盘上残留态）——重启 done 残留重排恰一次，
    verify 幂等重跑收敛 closed、advance 恰一次。"""

    def test_w3_kill_in_gate_residue_requeue_converges_closed_once(self):
        s1 = self.stack()  # 崩点前栈：构造残留态（真实 kill 后的盘面）
        tid = self.seed(s1, "ag-w3", state="done",
                        gate=domain.GateState(in_gate=True))
        self.set_anchor(tid)
        self.green_script()
        t = s1.storage.get_task(tid)
        self.assertEqual((t.state, t.gate.in_gate), ("done", True))
        s2 = self.stack()  # 重启：done 残留重排→门重跑（零 failpoint）
        t = self.wait_closed(s2, tid)
        self.assertEqual(t.delivery.status, "delivered")
        self.assertEqual(t.delivery.local_status, "synced")
        self.assertEqual(len(self.events(s2, tid, "merged")), 1)  # 恰一次
        self.assertEqual(len(self.advances()), 1)  # advance 不双推


class TestW4DeliveryCAS(GitCrashBase):
    """W4 交付 CAS 窗：advance 已落地、落账前——门内崩弹回 reopened；重启
    重受理由 vacuous 放行直收口（advance 恰一次、merged 恰一次）。"""

    def test_w4_crash_after_advance_settles_exactly_once(self):
        inj = self.injector()
        s1 = self.stack(inj)
        tid = self.seed(s1, "ag-w4", state="done")
        self.set_anchor(tid)
        self.green_script()
        inj.arm("publish", "after")  # advance 已落地、落账前崩溃窗
        self.assertEqual(s1.gate.run(tid), "reopened")  # 门内崩弹回（捕获面）
        self.assertEqual(s1.storage.get_task(tid).state, "reopened")
        self.assertEqual(len(self.advances()), 1)  # 目标支已推进恰一次
        self.assertIn((C, BRANCH), self.gitx.contained)  # 崩点残留：已含
        s2 = self.stack()  # 重启（reopened 不自动重排——worker 重申报）
        s2.tasks.transition(tid, "running", actor=WORKER)
        self.set_anchor(tid, head=C)
        self.assertEqual(s2.gate.accept_done(tid, WORKER, C), "accepted")
        s2.gate.run(tid)  # vacuous 放行→landed 探针直收口
        t = self.wait_closed(s2, tid)
        self.assertEqual((t.state, t.delivery.status), ("closed", "delivered"))
        self.assertEqual(t.delivery.origin_ahead, 0)  # F213 出版对账落账
        self.assertEqual(len(self.advances()), 1)  # CAS：不双推
        self.assertEqual(len(self.events(s2, tid, "merged")), 1)  # 恰一次


class TestW5ApprovalResolving(GitCrashBase):
    """W5 审批 resolving 窗：resolving 已落、终态未落——重启 sweep 对账
    补落 approved 恰一次，决议消息不双投。"""

    def test_w5_crash_in_resolving_sweep_settles_exactly_once(self):
        inj = self.injector()
        s1 = self.stack(inj)
        tid = self.seed(s1, "ag-w5")
        aid = s1.approvals.request(
            DISPATCHER, "dispatcher",
            {"task": tid, "business_action": "deploy-prod",
             "reason": "上生产"})["approval"]
        inj.arm("approval_reply", "after")  # resolving 已落、终态未落
        with self.assertRaises(harness.FaultInjected):
            s1.approvals.reply(DISPATCHER, "dispatcher", aid, "approve")
        self.assertIn(s1.storage.get_approval(aid).state.value,
                      ("resolving", "approved"))  # 崩点：resolving 残留
        s2 = self.stack()  # 重启：start() 序 approvals.sweep 对账
        self.assertEqual(s2.storage.get_approval(aid).state.value, "approved")
        self.assertEqual(len(self.events(s2, tid, "approval_decided")), 1)
        resolution = [m for m in self.messages(s2)
                      if m.dedup_key == f"approval:{aid}"]
        self.assertEqual(len(resolution), 1)  # 决议消息不双投
        self.assertEqual(s2.approvals.sweep(), 0)  # 二扫零进展：不双落账


if __name__ == "__main__":
    unittest.main()
