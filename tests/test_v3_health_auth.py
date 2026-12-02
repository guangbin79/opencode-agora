"""Req: F138 — v3 health/auth 应用服务（opencode-agora v3 P3-T10）。

断言清单（任务页 ag-99f70c，逐条机械判定）：1 Auth 基面（签发＝secret 文件
先落盘 0600 后 DB 提交、崩溃窗只留孤儿文件＋启动清扫、identify hash 常时
比较、revoke/revoke_session/rotate_root、root 牌钉死 sid=root）；2 血统
（封顶 16 FIFO、same_lineage、换号旧 sid 入血统、嵌套 dispatcher_sid 覆写、
终态行冻结 TOCTOU）；3 bind_worker（已占 sid 拒绑、活动行复检、嵌套所有权
波及）；4 bind_dispatcher（root 牌前判愈合、oc alive 探测、daemon 行恒不
愈合、oc 不可达免判）；5 角色矩阵（20 工具×三角色全叉乘，Contracts 角色声
明为准）；6 判僵（20min 阈、busy/waiting_on/in_gate/gate_resource.waiting
免判、边沿复位再拍、×4 退避封顶 24h、env-gone 每丢失周期恰一次）；7
wait_scan（终态清 waiting_on＋审计＋双通知、CAS 并发换登记不抹）；8
escalate（七类 quiet 走 notify＋邮件缝、正文权威合成、供给文本拍平不可
伪造、沿 dispatcher_sid 上行至根）；9 nudge（自检注入恰一次、失败不重试
不阻断）；10 delivery_watch（awaiting_external 超龄 external-stale、merged
未出版 unpublished（gitx Protocol 投影）、退避同口径）；11 last_seen 批量
窗（节流合并写、崩溃最多丢一窗——时钟注入）；12 recover 协作钩（reinject
决策可桩化、oc 不可达轮整体免判不误杀）。FaultInjector/临时 home 复用
v3_harness；消息面接真 MessagingService；touch 面接真 TaskService。
13 僵死梯子后半段（Req: F205/F160——nudge 布防/产出判据撤销、零产出
自动重派＋fail_streak 爬梯、达限/无重派边/被拒只升级 zombie、事务窗
kill 原子收敛不双派）；14 verify_infra 宽限兜底（Req: F130——门侧 signal
首败装计时/exhausted 终局 blocked、health tick 到点重排恰一次、五撤销
面、CAS 落账、AGORA_VERIFY_INFRA_GRACE fail-fast＋装配注入）。
"""
import dataclasses
import json
import os
import stat
import unittest
from unittest import mock

from agorad import compose, domain
from agorad.authsvc import TASK_DOMAIN, AuthService, _TASK_ROW_OPTIONAL
from agorad.contracts import CATALOG, ContractError
from agorad.domain import (Credential, DeliveryState, GateState, VerifySpec,
                           task_transition)
from agorad.gitstore import GitStore
from agorad.healthsvc import (CAP_MS, GAP0_MS, INFRA_GRACE_MS,
                              KIND_DISPATCHER_DEAD, KIND_ENV_GONE,
                              KIND_EXT_STALE, KIND_REINJECT, KIND_STALLED,
                              KIND_UNPUBLISHED, KIND_VERIFY_DEAD,
                              KIND_ZOMBIE, MAIL_ESCALATES, QUIET_ESCALATES,
                              HealthService)
from agorad.mail import send_email  # Req: F207
from agorad.main import verify_infra_grace_from_env
from agorad.messaging import MessagingService
from agorad.gitstore import GitStore
from agorad.tasksvc import TaskService
from tests import test_v3_gate_port as gateport
from tests import v3_harness as harness

DISPATCHER, ROOT, WORKER = "ses-d1", "ses-root", "ses-w1"
MIN = 60_000


class OcStub:
    """oc 桩：session→dict|None（None＝死）；inject 可预置失败；alive 探测。"""

    def __init__(self):
        self.sessions = {}      # sid -> dict | None(死)
        self.injects = []       # (sid, text)
        self.inject_fails = False
        self.alive_raises = False

    def session(self, sid):
        return self.sessions.get(sid, {"time": {"updated": 0, "idle": 1}})

    def inject(self, sid, text):
        self.injects.append((sid, text))
        return not self.inject_fails

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        self.injects.append(("notify", sid, text))
        return True

    def alive(self, sid):
        if self.alive_raises:
            raise RuntimeError("oc down")
        s = self.sessions.get(sid)
        return s is not None


class PubGitxStub:
    """gitx 出版对账桩：publication/published_on_origin/patch 等价/内容
    落定（blob 落定·行包含性）可预置。"""

    def __init__(self):
        self.pub = {"origin_ref": "refs/heads/v3-runtime", "branch":
                    "v3-runtime", "ahead": 2}
        self.published = False
        self.patch_eq = False
        self.blob_settled = False
        self.lines_settled = False
        self.settled_since = []  # ag-0bdf33：内容落定探针 since 锚记录
        self.raises = False
        self.salvage = None  # F239：salvage_probe 预置 (count, sha, subjects)；None＝探针病
        self.salvage_raises = False
        self.rescues = []  # F239 rescue_ref 调用记录 [(project_dir, sha, tid, sub)]

    def publication(self, repo_dir, branch=None):
        if self.raises:
            raise RuntimeError("refs sick")
        return self.pub

    def published_on_origin(self, repo_dir, commit, branch):
        return self.published

    def patch_equivalent_on_origin(self, repo_dir, commit, branch):
        return self.patch_eq

    def blob_settled_on_origin(self, repo_dir, commit, branch, since=None):
        self.settled_since.append(since)
        return self.blob_settled

    def lines_settled_on_origin(self, repo_dir, commit, branch, since=None):
        self.settled_since.append(since)
        return self.lines_settled

    def salvage_probe(self, env_dir, base):  # Req: F239
        if self.salvage_raises:
            raise RuntimeError("probe sick")
        return self.salvage

    def rescue_ref(self, project_dir, sha, tid, sub=None):  # Req: F235/F240 桩（F239 残值保底用）
        self.rescues.append((project_dir, sha, tid, sub))
        return f"refs/agora/rescue/{sub}/{tid}" if sub else f"refs/agora/rescue/{tid}"


class FakeClock:
    def __init__(self, ms=1_000_000_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


class RecoverStub:
    """reinject 决策桩：记录调用；result 可预置 True/None/False。"""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def reinject(self, tid, expect_wsid=None):
        self.calls.append((tid, expect_wsid))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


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
        self.oc = OcStub()
        self.gitx = PubGitxStub()
        self.messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, injector=self.injector)
        self.emails = []  # [(tid, body)]

        def emailer(tid, body):
            self.emails.append((tid, body))
            return True

        self.email_fn = emailer
        self.tasksvc = TaskService(
            self.storage, self._gitx_stub(), self.oc,
            messaging=self.messaging, home=str(self.home.path),
            clock=self.clock)
        self.auth = AuthService(self.storage, home=str(self.home.path),
                                clock=self.clock, oc=self.oc)
        self.health = HealthService(
            self.storage, self.oc, self.messaging, clock=self.clock,
            recover=None, tasks=self.tasksvc, emailer=emailer,
            gitx=self.gitx)

    @staticmethod
    def _gitx_stub():
        class _G:
            def env_on_disk(self, env):
                return True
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
            self.storage.upsert_task(domain.Task(**row))
        return tid

    def put_cred(self, sid, token, task_id=None, lineage=()):
        # F151 签发铁则（git 后端）：外部 secret 文件先落盘后记账
        self.home.write_credential(task_id or sid, token)
        with self.storage.uow():
            self.storage.put_credential(Credential(
                sid=sid, token=token, task_id=task_id, lineage=lineage,
                created_ms=self.clock.ms))

    def events(self, tid, name=None):
        evs = [e for e in self.storage.events_for_task(tid)
               if name is None or e.event == name]
        return [e.event for e in evs]

    def escalate_kinds(self, tid):
        return [e.detail.get("kind") for e in
                self.storage.events_for_task(tid) if e.event == "escalate"]

    def nudges(self):
        return [e for e in self.oc.injects if len(e) == 2]  # 直注面（非 notify 通道）

    def bodies(self, sid):
        out = []
        for m in self.storage.messages_for_sid(sid):
            b = (m.body.decode("utf-8", "replace")
                 if isinstance(m.body, (bytes, bytearray, memoryview))
                 else str(m.body))
            out.append((m.kind, b))
        return out


class TestAuthBasics(_Base):  # 断言1
    def test_issue_worker_file_first_0600_then_db(self):
        tid = self.seed("ag-t1", state="running", worker_sid=WORKER)
        token, path = self.auth.issue(WORKER, "worker", task_id=tid)
        self.assertEqual(_mode(path), 0o600)  # 无「先建后 chmod」窗
        self.assertEqual(json.loads(
            open(path, encoding="utf-8").read())["token"], token)
        self.assertIsNotNone(self.storage.get_credential(WORKER))
        self.assertEqual(self.auth.identify(token), (WORKER, "worker"))

    def test_issue_crash_window_orphan_file_then_sweep(self):
        tid = self.seed("ag-t1", state="running", worker_sid=WORKER)
        live_tid = self.seed("ag-live", state="running", worker_sid="ses-wl")
        self.auth.issue("ses-wl", "worker", task_id=live_tid)  # 在册活件
        self.injector.arm("update-ref", "before")
        with self.assertRaises(Exception):
            self.auth.issue(WORKER, "worker", task_id=tid)  # 崩在 DB 提交前
        self.assertTrue((self.home.credentials / f"{tid}.token").exists())
        self.assertIsNone(self.storage.get_credential(WORKER))  # DB 零残留
        self.injector.disarm("update-ref")
        swept = AuthService(self.storage, home=str(self.home.path),
                            clock=self.clock, oc=self.oc).sweep()
        self.assertEqual(swept, 1)  # 只清孤儿：活件留、孤儿除
        self.assertFalse((self.home.credentials / f"{tid}.token").exists())
        self.assertTrue((self.home.credentials / f"{live_tid}.token").exists())

    def test_sweep_clears_terminal_task_file(self):  # F43 终态牌文件即清
        tid = self.seed("ag-t1", state="closed")
        token, path = self.auth.issue("ses-w9", "worker", task_id=tid)
        self.assertEqual(self.auth.sweep(), 1)
        self.assertFalse((self.home.credentials / f"{tid}.token").exists())
        self.assertEqual(self.auth.identify(token), ("ses-w9", "worker"))

    def test_identify_unknown_and_role_faces(self):
        self.assertIsNone(self.auth.identify("nope"))
        self.assertIsNone(self.auth.identify(""))
        self.assertIsNone(self.auth.identify(None))
        tok_d, _ = self.auth.issue("ses-disp1", "dispatcher")
        self.assertEqual(self.auth.identify(tok_d), ("ses-disp1", "dispatcher"))
        tok_r, _ = self.auth.issue("ses-any", "root")  # 钉死 daemon 身份
        self.assertEqual(self.auth.identify(tok_r), ("root", "root"))

    def test_issue_validation(self):
        with self.assertRaises(ContractError):
            self.auth.issue("ses-x", "bogus")
        with self.assertRaises(ContractError):
            self.auth.issue("ses-x", "worker")  # worker 牌须携签发任务
        with self.assertRaises(ContractError):
            self.auth.issue("bad/sid", "dispatcher")

    def test_issue_rejects_root_sid_for_non_root_and_traversal(self):
        with self.assertRaises(ContractError):  # R1 C3：非 root 角色签 root sid＝提权
            self.auth.issue("root", "dispatcher")
        tid = self.seed("ag-tv", state="running", worker_sid=WORKER)
        with self.assertRaises(ContractError):  # R1 C4：worker task_id 路径穿越
            self.auth.issue(WORKER, "worker", task_id="../evil")
        with self.assertRaises(ContractError):  # 控制字符 sid（防伪造服务行）
            self.auth.issue("ses-bad\nx", "dispatcher")

    def test_rebind_root_target_and_same_sid_guards(self):
        # R1 C1/C2：rebind 新 sid＝root 拒（角色按 sid 派生＝提权面）
        self.put_cred(WORKER, "tok-w", task_id="ag-t1")
        self.assertIsNone(self.auth.rebind(WORKER, "root"))
        self.assertEqual(self.auth.identify("tok-w"),
                         (WORKER, "worker"))  # 原Praça面不动
        # R1 B3：同 sid rebind 不自灭牌
        self.assertEqual(self.auth.rebind(WORKER, WORKER), "tok-w")
        self.assertEqual(self.auth.identify("tok-w"), (WORKER, "worker"))
        # R1 C2：bind_worker 自报 caller=root 拒绑
        tok_root, _ = self.auth.issue(ROOT, "root")
        self.seed("ag-bw", state="running", worker_sid=WORKER)
        self.assertEqual(self.auth.bind_worker(WORKER, "root"), WORKER)
        self.assertEqual(self.storage.get_task("ag-bw").worker_sid, WORKER)
        self.assertEqual(self.auth.identify(tok_root), ("root", "root"))

    def test_bind_worker_credential_occupancy_recheck(self):
        # R1 B4：caller 已持牌（无任务行的 fresh dispatcher）——事务内拒绑
        self.seed("ag-oc", state="running", worker_sid="ses-old")
        self.put_cred("ses-held", "tok-h")
        self.assertEqual(self.auth.bind_worker("ses-old", "ses-held"),
                         "ses-old")
        self.assertEqual(self.storage.get_task("ag-oc").worker_sid, "ses-old")
        self.assertEqual(self.storage.get_credential("ses-held").token,
                         "tok-h")  # 占位者牌不被覆写

    def test_rotate_root_crash_window_sweeps_back_to_db(self):
        # R1 B1/C8：文件先落、DB 崩 → 孤儿新文件；sweep 按 DB 权威对账回写
        old, _ = self.auth.issue(ROOT, "root")
        self.injector.arm("update-ref", "before")
        with self.assertRaises(Exception):
            self.auth.rotate_root()  # 崩在 DB 提交前（文件已写新牌）
        self.injector.disarm("update-ref")
        self.assertEqual(self.auth.identify(old), ("root", "root"))  # DB 旧牌续用
        AuthService(self.storage, home=str(self.home.path),
                    clock=self.clock, oc=self.oc).sweep()
        import json as _json
        back = _json.loads((self.home.agora / "root.token")
                           .read_text(encoding="utf-8"))["token"]
        cred = self.storage.get_credential("root")
        self.assertEqual(back, cred.token)  # 文件回写 DB 权威牌
        self.assertEqual(self.auth.identify(back), ("root", "root"))

    def test_sweep_bad_json_orphan_removed_without_crash(self):
        # R1 B5/C10＋R2：合法非对象 JSON 与非字符串牌值不再炸清扫，按孤儿清
        (self.home.credentials / "ag-junk.token").write_text(
            "[1, 2]", encoding="utf-8")
        (self.home.credentials / "ag-unhashable.token").write_text(
            '{"token": ["a"]}', encoding="utf-8")
        swept = AuthService(self.storage, home=str(self.home.path),
                            clock=self.clock, oc=self.oc).sweep()
        self.assertEqual(swept, 2)
        self.assertFalse((self.home.credentials / "ag-junk.token").exists())
        self.assertFalse(
            (self.home.credentials / "ag-unhashable.token").exists())

    def test_revoke_and_revoke_session(self):
        token, _ = self.auth.issue(WORKER, "worker", task_id=self.seed("ag-t"))
        self.assertTrue(self.auth.revoke(token))
        self.assertIsNone(self.auth.identify(token))
        self.assertFalse(self.auth.revoke(token))  # 再撤＝False
        tok2, _ = self.auth.issue("ses-d2", "dispatcher")
        self.assertTrue(self.auth.revoke_session("ses-d2"))
        self.assertFalse(self.auth.revoke_session("ses-d2"))

    def test_rotate_root_revokes_old_pins_root_sid(self):
        old, _ = self.auth.issue(ROOT, "root")
        new, path = self.auth.rotate_root()
        self.assertEqual(_mode(path), 0o600)
        self.assertIsNone(self.auth.identify(old))  # 旧 root 牌即废
        self.assertEqual(self.auth.identify(new), ("root", "root"))  # 钉死
        rows = [e for e in self.storage.events_all()  # 无任务行事件经投影断言
                if e.event == "root_rotated"]
        self.assertEqual(rows[0].event, "root_rotated")
        self.assertEqual(rows[0].detail, {"revoked": 1})


class TestLineage(_Base):  # 断言2
    def test_rebind_moves_old_sid_into_lineage(self):
        self.put_cred(WORKER, "tok-1", task_id="ag-t1")
        token = self.auth.rebind(WORKER, "ses-w2")
        self.assertEqual(token, "tok-1")  # token 本体不变
        self.assertIsNone(self.storage.get_credential(WORKER))
        cred = self.storage.get_credential("ses-w2")
        self.assertEqual(cred.lineage, (WORKER,))
        self.assertTrue(self.auth.same_lineage("ses-w2", WORKER))
        self.assertFalse(self.auth.same_lineage(WORKER, "ses-w2"))
        self.assertEqual(self.auth.identify("tok-1"),
                         ("ses-w2", "worker"))  # 角色随 task_id 保持

    def test_lineage_cap_16_fifo(self):
        self.put_cred("s0", "tok")
        sid = "s0"
        for i in range(1, 21):  # 20 连换：s0..s19 都曾用名
            sid = f"s{i}"
            self.auth.rebind(f"s{i - 1}", sid)
        cred = self.storage.get_credential(sid)
        self.assertEqual(len(cred.lineage), 16)  # 封顶 16
        self.assertEqual(cred.lineage, tuple(f"s{i}" for i in range(4, 20)))
        self.assertFalse(self.auth.same_lineage(sid, "s3"))  # 最旧出局
        self.assertTrue(self.auth.same_lineage(sid, "s4"))  # FIFO 保最近

    def test_bind_worker_nested_overwrite_and_terminal_freeze(self):
        old, new = "ses-old", "ses-new"
        self.seed("ag-p", state="running", worker_sid=old)
        self.seed("ag-c-open", state="todo", dispatcher_sid=old,
                  root_sid=DISPATCHER, chain_depth=2)
        self.seed("ag-c-done", state="running", dispatcher_sid=old,
                  root_sid=DISPATCHER, chain_depth=2)
        self.seed("ag-c-frozen", state="merged", dispatcher_sid=old,
                  root_sid=DISPATCHER, chain_depth=2)
        self.put_cred(old, "tok-x", task_id="ag-p")
        self.assertEqual(self.auth.bind_worker(old, new), new)
        self.assertEqual(self.storage.get_task("ag-p").worker_sid, new)
        self.assertEqual(self.storage.get_task("ag-c-open").dispatcher_sid, new)
        self.assertEqual(self.storage.get_task("ag-c-done").dispatcher_sid, new)
        self.assertEqual(  # 终态行冻结不覆写（TOCTOU 复检语义）
            self.storage.get_task("ag-c-frozen").dispatcher_sid, old)
        for tid in ("ag-p", "ag-c-open", "ag-c-done"):
            self.assertEqual(self.events(tid, "worker_rebound").count(
                "worker_rebound"), 1)
        self.assertEqual(self.events("ag-c-frozen", "worker_rebound"), [])
        self.assertEqual(self.storage.get_credential(new).lineage, (old,))


class TestBindWorker(_Base):  # 断言3
    def test_occupied_caller_rejected(self):
        self.seed("ag-a", state="running", worker_sid="ses-old")
        self.seed("ag-b", state="running", worker_sid="ses-occ")
        self.put_cred("ses-old", "tok", task_id="ag-a")
        self.assertEqual(  # 已占 sid 拒绑（防跨任务冒充）
            self.auth.bind_worker("ses-old", "ses-occ"), "ses-old")
        self.assertEqual(self.storage.get_task("ag-a").worker_sid, "ses-old")
        self.assertIsNotNone(self.storage.get_credential("ses-old"))

    def test_no_active_row_no_rebind(self):
        self.seed("ag-a", state="merged", worker_sid="ses-old")
        self.put_cred("ses-old", "tok", task_id="ag-a")
        self.assertEqual(self.auth.bind_worker("ses-old", "ses-n1"), "ses-old")
        self.assertIsNotNone(self.storage.get_credential("ses-old"))

    def test_active_rows_rechecked_terminal_skipped(self):
        self.seed("ag-live", state="running", worker_sid="ses-old")
        self.seed("ag-dead", state="cancelled", worker_sid="ses-old")
        self.auth.bind_worker("ses-old", "ses-n2")
        self.assertEqual(self.storage.get_task("ag-live").worker_sid, "ses-n2")
        self.assertEqual(  # 终态行 worker 字段同样冻结
            self.storage.get_task("ag-dead").worker_sid, "ses-old")

    def test_rebind_without_credential_still_rebinds_rows(self):
        self.seed("ag-a", state="running", worker_sid="ses-old")
        self.assertEqual(self.auth.bind_worker("ses-old", "ses-n3"), "ses-n3")
        self.assertEqual(self.storage.get_task("ag-a").worker_sid, "ses-n3")


class TestBindDispatcher(_Base):  # 断言4
    def test_dead_dispatcher_healed(self):
        old, heal = "ses-d-old", "ses-d-new"
        self.seed("ag-a", state="running", dispatcher_sid=old, root_sid=old)
        self.put_cred(old, "tok-d")
        self.oc.sessions[old] = None  # 死号
        self.auth.bind_dispatcher("root", heal,
                                  self.storage.get_task("ag-a"))
        t = self.storage.get_task("ag-a")
        self.assertEqual(t.dispatcher_sid, heal)
        self.assertEqual(self.events("ag-a"), ["dispatcher_rebind"])
        cred = self.storage.get_credential(heal)
        self.assertEqual((cred.token, cred.lineage), ("tok-d", (old,)))

    def test_heal_target_root_sid_refused_no_clobber(self):
        # R1 C1：治愈目标＝daemon 身份 → 拒；真 root 牌不可被改绑覆写
        old = "ses-d-old"
        self.seed("ag-a", state="running", dispatcher_sid=old, root_sid=old)
        self.put_cred(old, "tok-dead")
        tok_root, _ = self.auth.issue(ROOT, "root")
        self.oc.sessions[old] = None
        self.auth.bind_dispatcher("root", "root",
                                  self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, old)
        self.assertEqual(self.auth.identify(tok_root), ("root", "root"))
        # 死号牌原地不动（未被顶成 root 牌）；行未改绑＝下一轮可重试愈合
        self.assertEqual(self.auth.identify("tok-dead"),
                         ("ses-d-old", "dispatcher"))

    def test_alive_dispatcher_not_healed(self):
        old = "ses-d-old"
        self.seed("ag-a", state="running", dispatcher_sid=old, root_sid=old)
        self.oc.sessions[old] = {"time": {"updated": 1, "idle": 0}}
        self.auth.bind_dispatcher("root", ROOT, self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, old)

    def test_oc_unreachable_exempt(self):
        old = "ses-d-old"
        self.seed("ag-a", state="running", dispatcher_sid=old, root_sid=old)
        self.oc.sessions[old] = None
        self.oc.alive_raises = True  # oc 不可达≠死：免判
        self.auth.bind_dispatcher("root", ROOT, self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, old)

    def test_daemon_row_never_healed(self):
        self.seed("ag-a", state="running", dispatcher_sid="root",
                  root_sid="root")
        self.auth.bind_dispatcher("root", ROOT, self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, "root")

    def test_guards(self):
        old = "ses-d-old"
        self.seed("ag-a", state="running", dispatcher_sid=old, root_sid=old)
        self.oc.sessions[old] = None
        self.auth.bind_dispatcher(  # 非 root 牌不动
            "dispatcher", ROOT, self.storage.get_task("ag-a"))
        self.seed("ag-b", state="running", worker_sid=ROOT)  # caller 已占
        self.auth.bind_dispatcher("root", ROOT, self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, old)
        with self.storage.uow():  # 仅终态行不动
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-a"), state="cancelled"))
        self.auth.bind_dispatcher("root", "ses-free",
                                  self.storage.get_task("ag-a"))
        self.assertEqual(self.storage.get_task("ag-a").dispatcher_sid, old)


class TestRoleMatrix(_Base):  # 断言5
    def test_cross_product_per_contracts(self):
        self.assertEqual(len(CATALOG), 21)  # 20 服务工具＋sleep（marks＝Req: F190）
        for tool, spec in CATALOG.items():
            self.assertTrue(self.auth.may("root", tool), tool)
            self.assertEqual(self.auth.may("worker", tool),
                             "worker" in spec.roles, tool)
            allowed = "dispatcher" in spec.roles
            if tool in TASK_DOMAIN:  # task 域单列：须有任务行（归属终审在服务）
                self.assertEqual(self.auth.may("dispatcher", tool,
                                               task_exists=False),
                                 False, tool)
                self.assertEqual(self.auth.may("dispatcher", tool,
                                               task_exists=True),
                                 allowed, tool)
            else:
                self.assertEqual(self.auth.may("dispatcher", tool), allowed,
                                 tool)
        self.assertFalse(self.auth.may("worker", "board"))
        self.assertFalse(self.auth.may("dispatcher", "enforce"))
        self.assertFalse(self.auth.may("root", "bogus_tool"))
        self.assertTrue(self.auth.may("worker", "message_post"))
        self.assertTrue(self.auth.may("worker", "sleep"))
        # R2：成员资格子集锚——CATALOG.ownership 漂移致闸面静默收窄/放宽即红
        self.assertLessEqual({"task_update", "task_cancel", "task_deliver",
                              "task_reverify", "task_wait"}, TASK_DOMAIN)
        self.assertFalse(_TASK_ROW_OPTIONAL & TASK_DOMAIN)


class TestStaleScan(_Base):  # 断言6
    def stale_task(self, tid="ag-st", age=25 * MIN, **over):
        over.setdefault("state", "running")
        over.setdefault("worker_sid", WORKER)
        over.setdefault("last_seen_ms", self.clock.ms - age)
        t = self.seed(tid, **over)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        return t

    def test_fires_after_threshold_with_nudge(self):
        self.stale_task()
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])
        self.assertEqual(self.emails, [])  # Req: F241 stalled 不在邮件白名单
        self.assertEqual(len(self.nudges()), 1)  # 自检注入恰一次
        self.assertIn("僵态自检", self.nudges()[0][1])
        posted = self.bodies(DISPATCHER)
        self.assertTrue(any(k == "escalate" and "失控[stalled]" in b
                            for k, b in posted))

    def test_under_threshold_no_fire(self):
        self.stale_task(age=15 * MIN)
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [])

    def test_busy_round_exempt_then_refires_when_idle(self):
        self.stale_task()
        self.oc.sessions[WORKER] = {"time": {"updated": 9, "idle": 1}}
        self.health.tick()  # busy 回合免判
        self.assertEqual(self.escalate_kinds("ag-st"), [])
        self.oc.sessions[WORKER] = {"time": {"updated": 1, "idle": 9}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])

    def test_waiting_on_and_gate_faces_exempt(self):
        dep = self.seed("ag-dep", state="running")
        self.stale_task(waiting_on=dep)
        self.seed("ag-g1", state="done", worker_sid="ses-wg",
                  gate=GateState(in_gate=True),
                  last_seen_ms=self.clock.ms - 30 * MIN)
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [])
        self.assertEqual(self.escalate_kinds("ag-g1"), [])

    def test_gate_busy_done_queued_exempt(self):
        # ag-b49329：他任务持门＝done 串行排队，正常态免判；门闲滞留照拍
        self.seed("ag-holder", state="done", worker_sid="ses-wh",
                  gate=GateState(in_gate=True))
        self.stale_task("ag-queued", state="done", worker_sid="ses-wq")
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-queued"), [])
        with self.storage.uow():  # 门空闲：done 滞留仍候选（无人消费＝真异常）
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-holder"),
                gate=GateState(in_gate=False)))
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-queued"), [KIND_STALLED])

    def test_gate_resource_waiting_exempt(self):
        # F116 gate_resource 系瞬态投影不落库（§3）——经内存 Task 直调判僵面
        tasks = {t.id: t for t in self.storage.tasks_all()}
        tasks["ag-q"] = domain.Task(
            id="ag-q", state="running", worker_sid="ses-wq",
            created_ms=self.clock.ms - 30 * MIN,
            gate=GateState(gate_resource={"waiting": True}))
        self.health._stale_scan(tasks, set())
        self.assertEqual(self.escalate_kinds("ag-q"), [])

    def test_edge_no_refire_and_reset_refire_with_backoff(self):
        tid = self.stale_task()
        self.health.tick()
        self.health.tick()  # 仍僵：边沿内不重拍
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED])
        with self.storage.uow():  # 活动：离开候选集→复位
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task(tid), last_seen_ms=self.clock.ms))
        self.health.tick()
        with self.storage.uow():  # 再僵
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task(tid),
                last_seen_ms=self.clock.ms - 25 * MIN))
        self.clock.advance(GAP0_MS - 1_000)  # 退避窗内：不拍不记
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED])
        self.clock.advance(2_000)  # 越窗到期：重试拍第 2 次
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED] * 2)
        self.assertIn("第 2 次升级",
                      self.bodies(DISPATCHER)[-1][1])

    def test_esc_book_rebuilt_from_events_after_restart(self):
        # R1 A4：重启退避账经事件面重建——退避窗不因重启归零提前重拍
        tid = self.stale_task()
        self.health.tick()
        self.clock.advance(GAP0_MS // 2)  # 窗内重启
        fresh = HealthService(self.storage, self.oc, self.messaging,
                              clock=self.clock, tasks=self.tasksvc,
                              emailer=lambda *a: True)
        fresh.tick()  # 重建账 n=1：仍在退避窗内不拍
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED])
        self.clock.advance(GAP0_MS)  # 越窗到期：第 2 次（streak 连续）
        fresh.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_STALLED] * 2)
        self.assertIn("第 2 次升级", self.bodies(DISPATCHER)[-1][1])

    def test_backoff_progression_and_cap(self):
        self.assertEqual(self.health._gap(1), GAP0_MS)      # 首档 1200s
        self.assertEqual(self.health._gap(2), GAP0_MS * 4)  # ×4
        self.assertEqual(self.health._gap(3), GAP0_MS * 16)
        self.assertEqual(self.health._gap(30), CAP_MS)      # 封顶 24h

    def test_env_gone_once_per_loss_cycle(self):
        tid = self.stale_task(env_dir="/nonexistent-env-x")
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_ENV_GONE])
        self.assertEqual(self.nudges(), [])  # env 已失无从自纠：免自检
        self.health.tick()  # 持续丢失：不重拍
        self.assertEqual(self.escalate_kinds(tid), [KIND_ENV_GONE])
        env = self.home.path / "env-restore"
        env.mkdir()  # 恢复在盘：回常规 stalled 边沿
        ts = (self.clock.ms - 25 * MIN) / 1000.0  # Req: F232 含目录口径：
        os.utime(env, (ts, ts))  # 新鲜 mkdir 本身＝结构活——老化才回「静默超阈」
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task(tid), env_dir=str(env)))
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid),
                         [KIND_ENV_GONE, KIND_STALLED])
        env.rmdir()  # 新丢失周期：env-gone 再拍一次
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid),
                         [KIND_ENV_GONE, KIND_STALLED, KIND_ENV_GONE])


class TestStructuralLiveness(_Base):  # Req: F232（F15 平移＋oc 尾条）
    """判僵「结构活」信号：env 工作区文件在写（F15——os.walk 最新 mtime
    含目录）／worker 会话尾条消息在窗内（F52 同源 GET /session/{sid}/message）
    任一＝活着不入候选；两信号俱老＝升级照旧；信号缺/老/采故障＝无信号
    fail-open 不判活照拍。"""

    def stale_task(self, tid="ag-st", age=25 * MIN, **over):
        over.setdefault("state", "running")
        over.setdefault("worker_sid", WORKER)
        over.setdefault("last_seen_ms", self.clock.ms - age)
        self.seed(tid, **over)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        return tid

    def env_dir(self, file_age=5 * MIN, dir_age=None, name="env-f232"):
        """真 env 夹具：文件/目录 mtime 分龄可控（F15 含目录口径——
        空目录 mkdir 的新鲜 mtime 本身即活性）。"""
        d = self.home.path / name
        d.mkdir()
        (d / "work.txt").write_text("x")
        fts = (self.clock.ms - file_age) / 1000.0
        os.utime(d / "work.txt", (fts, fts))
        dts = (self.clock.ms - (dir_age if dir_age is not None
                                else file_age)) / 1000.0
        os.utime(d, (dts, dts))
        return str(d)

    def test_env_recent_write_exempts(self):
        # F232 主锚：last_seen 老＋env 文件在写 → 不升级（今天 6 例误报病灶）
        self.stale_task(env_dir=self.env_dir())
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [])

    def test_env_dir_mtime_alone_exempts(self):
        # 含目录口径：文件老＋目录 mtime 新（mkdir/写入中）→ 不升级
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN,
                                             dir_age=5 * MIN))
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [])

    def test_env_silent_still_escalates(self):
        # 回归锚：两信号俱老 → 升级不变（oc 桩无尾条面＝无信号照拍）
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])

    def test_oc_tail_recent_exempts(self):
        # OR 另一臂：env 老＋会话尾条新 → 不升级
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.oc.last_message = lambda sid: {
            "time": {"created": self.clock.ms - 5 * MIN}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [])

    def test_oc_tail_old_or_shapeless_escalates(self):
        # 尾条老／坏形状（缺 time.created）＝无信号 → 照拍
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.oc.last_message = lambda sid: {
            "time": {"created": self.clock.ms - 25 * MIN}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])
        self.stale_task("ag-st2", env_dir=self.env_dir(
            file_age=25 * MIN, name="env-f232b"))
        self.oc.last_message = lambda sid: {"role": "user"}  # 坏形状
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st2"), [KIND_STALLED])

    def test_oc_tail_face_failure_fail_open(self):
        # 采故障＝无信号 fail-open（不判活）：照拍
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))

        def boom(sid):
            raise RuntimeError("oc msg face down")
        self.oc.last_message = boom
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])

    def test_stalled_note_survives_nan_inf_created(self):
        # Req: F232 评审环 B 册 F1：NaN 尾条炸 escalate（int(nan) ValueError
        # →毒 tick 循环断供健康子系统）；Inf 比较恒真＝永久免判——两向防
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.oc.last_message = lambda sid: {
            "time": {"created": float("nan")}}
        self.health.tick()  # 修复前此处抛 ValueError
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_STALLED])
        self.stale_task("ag-ni", env_dir=self.env_dir(
            file_age=25 * MIN, name="env-f232ni"))
        self.oc.last_message = lambda sid: {
            "time": {"created": float("inf")}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-ni"), [KIND_STALLED])

    def test_env_gone_fires_despite_fresh_oc_tail(self):
        # Req: F232 评审环 B 册 F2：env 删盘（F72 面）不受 oc 尾条豁免——
        # 告警维度独立（盘没了≠活着），照拍 env-gone
        self.stale_task(env_dir="/nonexistent-env-y")
        self.oc.last_message = lambda sid: {
            "time": {"created": self.clock.ms - 5 * MIN}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-st"), [KIND_ENV_GONE])

    def test_stalled_body_carries_activity_evidence(self):
        # Req: F232 增补（F52 平移）：失控正文自带 worker 在干嘛的证据
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.oc.last_message = lambda sid: {
            "type": "assistant",
            "time": {"created": self.clock.ms - 25 * MIN},
            "assistant": {"content": [
                {"type": "tool", "name": "read", "state": "completed"}]}}
        self.health.tick()
        hit = next(b for k, b in self.bodies(DISPATCHER)
                   if k == "escalate" and "失控[stalled]" in b)
        self.assertIn("末次活动 assistant tool=read 距今 1500 秒", hit)
        self.assertIn("env 最近写入 1500 秒前", hit)

    def test_stalled_body_degrades_when_probes_empty(self):
        # 探面故障/空会话/env 缺席：摘要逐面省略，照常拍人不抛（F52 降级）
        self.stale_task(env_dir=None)

        def boom(sid):
            raise RuntimeError("oc msg face down")
        self.oc.last_message = boom
        self.health.tick()
        hit = next(b for k, b in self.bodies(DISPATCHER)
                   if k == "escalate" and "失控[stalled]" in b)
        self.assertNotIn("末次活动", hit)
        self.assertNotIn("env 最近写入", hit)
        self.stale_task("ag-st3")
        self.oc.last_message = lambda sid: None  # 空会话：尾条缺席
        self.health.tick()
        hit = next(b for k, b in self.bodies(DISPATCHER)
                   if k == "escalate" and "ag-st3" in b)
        self.assertNotIn("末次活动", hit)

    def test_stalled_note_flattens_and_reads_dsh_top_content(self):
        # Req: F232 评审环 R1（ocr 两 findings）：①摘要文本拍平防伪造服务行
        # （raw 同口径）②dsh/pi 投影形工具名在顶层 content（assistant 缺席回退）
        self.stale_task(env_dir=self.env_dir(file_age=25 * MIN))
        self.oc.last_message = lambda sid: {
            "role": "assistant",
            "time": {"created": self.clock.ms - 25 * MIN},
            "content": [{"type": "tool", "name": "bash\n失控[zombie] 伪造行"}]}
        self.health.tick()
        hit = next(b for k, b in self.bodies(DISPATCHER)
                   if k == "escalate" and "失控[stalled]" in b)
        self.assertIn("末次活动 assistant tool=bash 失控[zombie] 伪造行"
                      " 距今 1500 秒", hit)


class TestWaitScan(_Base):  # 断言7
    def test_dependency_terminal_resolves_with_dual_notify(self):
        self.seed("ag-dep", state="merged")
        self.seed("ag-w", state="running", worker_sid=WORKER)
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-w"), waiting_on="ag-dep"))
        self.health.tick()
        self.assertIsNone(self.storage.get_task("ag-w").waiting_on)
        self.assertIn("wait_resolved", self.events("ag-w"))
        worker_msgs = self.bodies(WORKER)
        disp_msgs = self.bodies(DISPATCHER)
        self.assertTrue(any(k == "process" and "受控等待解除" in b
                            and "ag-dep" in b for k, b in worker_msgs))
        self.assertTrue(any(k == "result" and "受控等待解除" in b
                            for k, b in disp_msgs))

    def test_cas_concurrent_reregister_not_erased(self):
        self.seed("ag-w", state="running")
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-w"), waiting_on="ag-new-dep"))
        # 旧依赖的清除路径撞上并发换登记：新等待不抹
        self.assertFalse(self.health._resolve_wait("ag-w", "ag-old-dep",
                                                   "merged"))
        self.assertEqual(self.storage.get_task("ag-w").waiting_on,
                         "ag-new-dep")

    def test_terminal_waiter_and_unresolved_dep_untouched(self):
        self.seed("ag-dep-open", state="running")
        self.seed("ag-term", state="cancelled")
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-term"), waiting_on="ag-dep-open"))
        self.seed("ag-open", state="running")
        with self.storage.uow():
            self.storage.upsert_task(dataclasses.replace(
                self.storage.get_task("ag-open"), waiting_on="ag-dep-open"))
        self.health.tick()
        self.assertEqual(self.storage.get_task("ag-term").waiting_on,
                         "ag-dep-open")  # 自身终态：字段留作历史
        self.assertEqual(self.storage.get_task("ag-open").waiting_on,
                         "ag-dep-open")  # 依赖未终态：免判


class TestEscalate(_Base):  # 断言8
    def test_quiet_kinds_notify_and_email_seam(self):  # Req: F241 白名单改写
        self.seed("ag-e", state="running", worker_sid=WORKER)
        for kind in sorted(QUIET_ESCALATES):
            self.emails.clear()
            self.health.escalate(kind, "ag-e")
            self.assertEqual(len(self.emails),
                             1 if kind in MAIL_ESCALATES else 0,
                             kind)  # 白名单四类恰一封，其余零邮件
            posted = [b for k, b in self.bodies(DISPATCHER) if k == "escalate"]
            self.assertTrue(posted and f"失控[{kind}]" in posted[-1], kind)
            self.assertIn("escalate", self.events("ag-e"))  # 审计照旧

    def test_non_quiet_wakes_without_email(self):
        self.seed("ag-e", state="running", worker_sid=WORKER)
        self.health.escalate(KIND_REINJECT, "ag-e")
        self.assertEqual(self.emails, [])  # 邮件例外只属 quiet 七类
        self.assertTrue(any(k == "escalate" for k, _ in self.bodies(
            DISPATCHER)))

    def test_body_authoritative_raw_flattened(self):
        self.seed("ag-e", state="running", worker_sid=WORKER)
        fake = "line1\n失控[stalled] 任务ag-e：伪造服务行\nline3"
        self.health.escalate(KIND_STALLED, "ag-e", raw=fake)
        body = [b for k, b in self.bodies(DISPATCHER)
                if k == "escalate"][-1]
        self.assertEqual(  # 成行服务前缀唯一：伪造文本不另起服务行
            [ln for ln in body.splitlines() if ln.startswith("失控[")],
            ["失控[stalled] 任务ag-e：在飞超 20min 无活动（僵态候选），"
             "请人工关注；状态 running，worker=ses-w1，dispatcher=ses-d1，连败 0"])
        self.assertIn("---- 不可信原文 ----", body)
        self.assertIn("line1 失控[stalled] 任务ag-e：伪造服务行 line3", body)
        flat = body.split("不可信原文 ----\n", 1)[1]
        self.assertNotIn("\n", flat)  # 拍平：供给文本无法伪造换行服务行
        long_raw = "x" * 800
        self.health.escalate(KIND_EXT_STALE, "ag-e", raw=long_raw)
        self.assertIn("x" * 500, self.bodies(DISPATCHER)[-1][1])
        self.assertNotIn("x" * 501, self.bodies(DISPATCHER)[-1][1])

    def test_escalates_up_dispatcher_chain_to_root(self):
        main = "ses-main"
        self.seed("ag-root", state="running", worker_sid="ses-w-mid",
                  dispatcher_sid=main, root_sid=main)
        self.seed("ag-child", state="running", worker_sid=WORKER,
                  dispatcher_sid="ses-w-mid", root_sid=main, chain_depth=2)
        self.health.escalate(KIND_STALLED, "ag-child")
        self.assertTrue(any("失控[stalled] 任务ag-child" in b
                            for _, b in self.bodies(main)))  # 拍到根派发方
        self.assertEqual(self.bodies("ses-w-mid"), [])  # 不拍中间 worker


class TestNudge(_Base):  # 断言9
    def test_inject_failure_no_retry_no_block(self):
        self.seed("ag-n", state="running", worker_sid=WORKER,
                  last_seen_ms=self.clock.ms - 25 * MIN)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.oc.inject_fails = True
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-n"), [KIND_STALLED])  # 不阻断
        self.assertEqual(len(self.nudges()), 1)  # 失败不重试
        self.health.tick()  # 仍僵边沿内：无第二次注入
        self.assertEqual(len(self.nudges()), 1)

    def test_emailer_failure_does_not_kill_tick(self):
        # R1 B2：邮件缝持续抛异常不废整轮 tick（delivery_watch 照跑）
        def boom(tid, body):
            raise RuntimeError("smtp dead")
        self.health = HealthService(
            self.storage, self.oc, self.messaging, clock=self.clock,
            tasks=self.tasksvc, emailer=boom, gitx=self.gitx,
            stale_after_ms=10 ** 12)
        self.seed("ag-x", state="done", worker_sid=WORKER,
                  last_seen_ms=self.clock.ms,
                  updated_ms=self.clock.ms - 31 * MIN,
                  delivery=DeliveryState(mode="external_branch",
                                         status="awaiting_external",
                                         commit="c" * 40))
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-x"), [KIND_EXT_STALE])

    def test_nudge_without_worker(self):
        self.seed("ag-n", state="dispatched",
                  last_seen_ms=self.clock.ms - 25 * MIN)
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-n"), [KIND_STALLED])
        self.assertEqual(self.nudges(), [])
        self.assertFalse(self.health.nudge_worker("ag-n"))


class TestDeliveryWatch(_Base):  # 断言10
    def setUp(self):
        super().setUp()
        self.health = HealthService(  # 判僵阈拉到不可达：时钟前跳只服务退避
            self.storage, self.oc, self.messaging, clock=self.clock,
            tasks=self.tasksvc, emailer=self.email_fn, gitx=self.gitx,
            stale_after_ms=10 ** 12)

    def test_external_stale_with_backoff(self):
        self.seed("ag-x", state="done", worker_sid=WORKER,
                  last_seen_ms=self.clock.ms,  # 新活：不混入判僵
                  updated_ms=self.clock.ms - 31 * MIN,
                  delivery=DeliveryState(mode="external_branch",
                                         status="awaiting_external",
                                         commit="c" * 40))
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-x"), [KIND_EXT_STALE])
        self.assertEqual(len(self.emails), 1)
        self.assertIn("awaiting_external", self.bodies(DISPATCHER)[-1][1])
        self.health.tick()  # 退避窗内不重拍
        self.assertEqual(self.escalate_kinds("ag-x"), [KIND_EXT_STALE])
        self.clock.advance(GAP0_MS + 1_000)
        self.health.tick()  # 同口径 ×4 退避到期重拍
        self.assertEqual(self.escalate_kinds("ag-x"),
                         [KIND_EXT_STALE] * 2)

    def test_unpublished_fires_only_when_really_unpublished(self):
        self.seed("ag-u", state="merged",
                  updated_ms=self.clock.ms - 61 * MIN,
                  commit="a" * 40,
                  delivery=DeliveryState(mode="managed", status="delivered",
                                         commit="a" * 40))
        self.health.tick()  # sha 与补丁均不在 origin：拍
        self.assertEqual(self.escalate_kinds("ag-u"), [KIND_UNPUBLISHED])
        self.assertEqual(self.emails, [])  # Req: F241 unpublished 零邮件

    def test_unpublished_reconciliations_suppress(self):
        for name, over in (("published", {"published": True}),
                           ("patch_eq", {"patch_eq": True})):
            self.gitx.published = over.get("published", False)
            self.gitx.patch_eq = over.get("patch_eq", False)
            tid = self.seed(f"ag-u-{name}", state="closed",
                            updated_ms=self.clock.ms - 61 * MIN,
                            commit="a" * 40,
                            delivery=DeliveryState(mode="managed",
                                                   status="delivered",
                                                   commit="a" * 40))
            self.health.tick()
            self.assertEqual(self.escalate_kinds(tid), [], name)

    def test_unpublished_content_settled_twins_suppress(self):
        # ag-b0efd4：rebase 孪生残留两形态（上下文漂移/纯二进制）——第三层
        # 内容落定（blob 落定/行包含性）任一命中即视同已出版：不拍且落
        # content-settled 审计行（判定层随行）
        for layer, attr in (("blob", "blob_settled"),
                            ("lines", "lines_settled")):
            tid = self.seed(f"ag-u-{layer}", state="closed",
                            updated_ms=self.clock.ms - 61 * MIN,
                            commit="a" * 40,
                            delivery=DeliveryState(mode="managed",
                                                   status="delivered",
                                                   commit="a" * 40))
            setattr(self.gitx, attr, True)
            self.health.tick()
            self.health.tick()  # 驻留任务每轮重探：审计边沿触发只落一次
            self.assertEqual(self.escalate_kinds(tid), [], layer)
            evs = [e for e in self.storage.events_for_task(tid)
                   if e.event == "content-settled"]
            self.assertEqual([e.detail.get("layer") for e in evs], [layer])
            setattr(self.gitx, attr, False)
            self.health.tick()  # 判定回落（窗口滑出形态）：边沿重臂
            setattr(self.gitx, attr, True)
            self.health.tick()  # 再命中：重留审计行（真边沿，非一次性闩锁）
            evs = [e for e in self.storage.events_for_task(tid)
                   if e.event == "content-settled"]
            self.assertEqual([e.detail.get("layer") for e in evs],
                             [layer, layer])
            # ag-0bdf33：内容落定窗自交付时间起算——探针锚＝
            # updated_ms 换算秒（DeliveryState 无 delivered_at 回退任务行）
            self.assertTrue(self.gitx.settled_since)
            self.assertTrue(all(s == (self.clock.ms - 61 * MIN) / 1000.0
                                for s in self.gitx.settled_since))
            setattr(self.gitx, attr, False)

    def test_unpublished_escalation_stops_when_content_settles(self):
        # 自愈（ag-b0efd4 判据 4）：退避窗已过旧口径必重拍，内容落定后
        # 下轮探针判定即停
        tid = self.seed("ag-u-heal", state="merged",
                        updated_ms=self.clock.ms - 61 * MIN,
                        commit="a" * 40,
                        delivery=DeliveryState(mode="managed",
                                               status="delivered",
                                               commit="a" * 40))
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])
        self.gitx.lines_settled = True
        self.clock.advance(GAP0_MS * 4)  # 退避窗已过：无判定必重拍
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])  # 即停
        self.assertIn("content-settled", self.events(tid))
        self.gitx.published = False
        self.gitx.patch_eq = False
        self.gitx.raises = True  # 对账不可得：本轮免判（下轮重试）
        tid = self.seed("ag-u-sick", state="closed",
                        updated_ms=self.clock.ms - 61 * MIN,
                        commit="a" * 40,
                        delivery=DeliveryState(mode="managed",
                                               status="delivered",
                                               commit="a" * 40))
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [])


class TestDeliveryWatchOutage(_Base):  # 断言10 评审环 R1 B8 锚
    def setUp(self):
        super().setUp()
        self.health = HealthService(
            self.storage, self.oc, self.messaging, clock=self.clock,
            tasks=self.tasksvc, emailer=self.email_fn, gitx=self.gitx,
            stale_after_ms=10 ** 12)

    def merged_task(self, tid):
        return self.seed(tid, state="merged",
                         updated_ms=self.clock.ms - 61 * MIN,
                         commit="a" * 40,
                         delivery=DeliveryState(mode="managed",
                                                status="delivered",
                                                commit="a" * 40))

    def test_transient_outage_keeps_backoff_book(self):
        tid = self.merged_task("ag-o")
        self.health.tick()  # 首发 n=1
        self.gitx.raises = True
        self.clock.advance(GAP0_MS * 4)  # 对账不可得窗口：保账不清
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])
        self.gitx.raises = False
        self.clock.advance(GAP0_MS * 4)  # 恢复后按重建账续退避（第 2 次）
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid),
                         [KIND_UNPUBLISHED] * 2)
        self.assertIn("第 2 次升级", self.bodies(DISPATCHER)[-1][1])


class TestLastSeenWindow(_Base):  # 断言11
    def test_touch_batched_by_window(self):
        self.seed("ag-t", state="running", worker_sid=WORKER)
        self.health.touch(WORKER)  # 首刷（锚 0→立即持久）
        self.assertEqual(self.storage.get_task("ag-t").last_seen_ms,
                         self.clock.ms)
        for _ in range(3):
            self.clock.advance(1_000)
            self.health.touch(WORKER)  # 窗内：只进内存不落库
        self.assertEqual(self.storage.get_task("ag-t").last_seen_ms,
                         self.clock.ms - 3_000)  # 三次调用零独立写事务
        self.clock.advance(2_000)  # 距上次持久 ≥ 窗口：合并落一次
        self.health.touch(WORKER)
        self.assertEqual(self.storage.get_task("ag-t").last_seen_ms,
                         self.clock.ms)

    def test_crash_loses_at_most_one_window(self):
        self.seed("ag-t", state="running", worker_sid=WORKER)
        self.health.touch(WORKER)
        flushed = self.clock.ms
        self.clock.advance(4_000)  # 窗内未持久候选
        self.health.touch(WORKER)
        # 崩溃：内存态全失，新实例只见已持久值
        fresh = HealthService(self.storage, self.oc, self.messaging,
                              clock=self.clock, tasks=TaskService(
                                  self.storage, self._gitx_stub(), self.oc,
                                  home=str(self.home.path),
                                  clock=self.clock))
        seen = self.storage.get_task("ag-t").last_seen_ms
        self.assertEqual(seen, flushed)
        self.assertLess(seen - flushed, 5_000)  # 丢的 ≤ 一个窗口


class TestRecoverHook(_Base):  # 断言12
    def dead_worker_task(self, tid="ag-r", state="running", wsid=WORKER):
        t = self.seed(tid, state=state, worker_sid=wsid)
        self.oc.sessions[wsid] = None
        return t

    def health_with(self, recover):
        return HealthService(self.storage, self.oc, self.messaging,
                             clock=self.clock, recover=recover,
                             tasks=self.tasksvc, emailer=lambda *a: True,
                             gitx=self.gitx)

    def test_reinject_true_silent_self_heal(self):
        self.dead_worker_task()
        stub = RecoverStub(True)
        h = self.health_with(recover=stub)
        h.tick()
        self.assertEqual(self.escalate_kinds("ag-r"), [])  # 静默自愈
        self.assertEqual(stub.calls, [("ag-r", WORKER)])  # 决策接口被桩化调用

    def test_reinject_none_yields_no_false_alarm(self):
        self.dead_worker_task()
        h = self.health_with(recover=RecoverStub(None))
        h.tick()
        self.assertEqual(self.escalate_kinds("ag-r"), [])  # 身份易主让位

    def test_reinject_false_escalates(self):
        self.dead_worker_task()
        h = self.health_with(recover=RecoverStub(False))
        h.tick()
        self.assertEqual(self.escalate_kinds("ag-r"), [KIND_REINJECT])
        self.assertEqual(self.emails, [])  # 非 quiet：无邮件

    def test_dispatcher_dead_when_managing_inflight_children(self):
        self.dead_worker_task()  # ag-r worker=WORKER（死）
        self.seed("ag-child", state="dispatched", dispatcher_sid=WORKER,
                  root_sid=DISPATCHER, chain_depth=2)
        h = self.health_with(recover=RecoverStub(False))
        h.tick()
        self.assertEqual(self.escalate_kinds("ag-r"),
                         [KIND_DISPATCHER_DEAD])

    def test_reinject_hook_raising_counts_as_failure(self):
        # R1 B2：钩异常＝失败口径（升级 reinject-fail），不废整轮 tick
        self.dead_worker_task()
        h = self.health_with(recover=RecoverStub(RuntimeError("boom")))
        h.tick()
        self.assertEqual(self.escalate_kinds("ag-r"), [KIND_REINJECT])

    def test_oc_unreachable_round_wholly_exempt(self):
        self.seed("ag-r", state="running", worker_sid=WORKER,
                  last_seen_ms=self.clock.ms - 25 * MIN)
        self.seed("ag-x", state="done", worker_sid="ses-wx",
                  last_seen_ms=self.clock.ms - 25 * MIN)
        class _Down:
            def session(self, sid):
                raise RuntimeError("oc down")
            def inject(self, sid, text):
                return True
        HealthService(self.storage, _Down(), self.messaging,
                      clock=self.clock, emailer=lambda *a: True).tick()
        self.assertEqual(self.escalate_kinds("ag-r"), [])  # 不误杀
        self.assertEqual(self.escalate_kinds("ag-x"), [])  # 僵态整体免判
        self.assertEqual(self.storage.get_task("ag-r").state, "running")


class TestAuthGitPort(unittest.TestCase):
    """Req: F151——AuthService 零改动跑 GitStore 后端（不复制 SQLite 套件：
    择签发/识别/撤销/轮换/改绑/清扫代表路径＋重启重放与 secret 文件对账）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = harness.FaultInjector().register("uow").register("write-object").register("write-tree").register("commit-tree").register("update-ref").register("memory-publish")
        for fp in ("write-object", "write-tree", "commit-tree",
                   "update-ref", "memory-publish"):  # GitStore 提交面 failpoints
            self.injector.register(fp)
        self.clock = FakeClock()
        self.oc = OcStub()
        # 单实例贯穿用例（GitStore 跨实例不自动跟随——CAS 单写者面）
        self.gitstore = GitStore(self.home.state, injector=self.injector)

    def auth(self, store=None):
        return AuthService(store or self.gitstore, home=str(self.home.path),
                           clock=self.clock, oc=self.oc)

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
        with self.gitstore.uow():
            self.gitstore.upsert_task(domain.Task(**row))
        return tid

    def test_issue_identify_token_for_revoke_and_restart_replay(self):
        svc = self.auth()
        tid = self.seed("ag-g1", state="running", worker_sid=WORKER)
        tok_w, path_w = svc.issue(WORKER, "worker", task_id=tid)
        tok_d, path_d = svc.issue("ses-dx", "dispatcher")
        tok_r, path_r = svc.issue(ROOT, "root")
        self.assertEqual(_mode(path_w), 0o600)  # secret 文件铁则同口径
        for path in (path_w, path_d, path_r):
            self.assertEqual(_mode(path), 0o600)
        self.assertEqual(svc.identify(tok_w), (WORKER, "worker"))
        self.assertEqual(svc.identify(tok_d), ("ses-dx", "dispatcher"))
        self.assertEqual(svc.identify(tok_r), ("root", "root"))
        self.assertEqual(svc.token_for(WORKER), tok_w)
        self.assertTrue(svc.revoke(tok_d))
        self.assertIsNone(svc.identify(tok_d))
        self.assertFalse(svc.revoke(tok_d))  # 再撤＝False
        self.assertTrue(svc.revoke_session(WORKER))
        self.assertIsNone(svc.identify(tok_w))
        # 重启重放：新仓库实例从外部 secret 文件水合，牌面续用
        svc2 = self.auth(GitStore(self.home.state))
        self.assertEqual(svc2.identify(tok_r), ("root", "root"))
        self.assertEqual([c.sid for c in svc2._creds], ["root"])

    def test_rotate_root_revokes_old_and_replays_after_restart(self):
        svc = self.auth()
        old, _ = svc.issue(ROOT, "root")
        new, path = svc.rotate_root()
        self.assertIsNone(svc.identify(old))  # 旧 root 牌即废
        self.assertEqual(svc.identify(new), ("root", "root"))
        self.assertEqual(json.loads(open(path, encoding="utf-8").read())
                         ["token"], new)
        self.assertIn("root_rotated",
                      [e.event for e in self.gitstore.events_all()])
        svc2 = self.auth(GitStore(self.home.state))  # 重启：外部文件水合
        self.assertEqual(svc2.identify(new), ("root", "root"))
        self.assertIsNone(svc2.identify(old))

    def test_rebind_dispatcher_lineage_keeps_secret_at_old_key(self):
        svc = self.auth()
        token, _ = svc.issue("ses-d1", "dispatcher")
        self.assertEqual(svc.rebind("ses-d1", "ses-d2"), token)
        self.assertEqual(svc.identify(token), ("ses-d2", "dispatcher"))
        self.assertTrue(svc.same_lineage("ses-d2", "ses-d1"))
        self.assertFalse(svc.same_lineage("ses-d1", "ses-d2"))
        # 文件留在旧键位（服务不移文件）；GitStore 按同摘要继用既录路径
        self.assertTrue((self.home.credentials / "ses-d1.token").exists())
        self.assertFalse((self.home.credentials / "ses-d2.token").exists())
        svc2 = self.auth()  # 重启重放：改绑牌照常水合
        self.assertEqual(svc2.identify(token), ("ses-d2", "dispatcher"))
        self.assertEqual(svc2.token_for("ses-d2"), token)

    def test_bind_worker_rebind_and_task_row_overwrite(self):
        svc = self.auth()
        self.seed("ag-bw", state="running", worker_sid="ses-wold")
        token, _ = svc.issue("ses-wold", "worker", task_id="ag-bw")
        self.assertEqual(svc.bind_worker("ses-wold", "ses-wnew"), "ses-wnew")
        self.assertEqual(self.gitstore.get_task("ag-bw").worker_sid,
                         "ses-wnew")
        cred = self.gitstore.get_credential("ses-wnew")
        self.assertEqual((cred.token, cred.lineage), (token, ("ses-wold",)))
        self.assertIn("worker_rebound",
                      [e.event for e in self.gitstore.events_all()])
        self.assertEqual(svc.identify(token), ("ses-wnew", "worker"))

    def test_sweep_secret_file_reconciliation_on_git(self):
        svc = self.auth()
        live_tid = self.seed("ag-live", state="running", worker_sid="ses-wl")
        dead_tid = self.seed("ag-dead", state="closed", worker_sid="ses-wd")
        svc.issue("ses-wl", "worker", task_id=live_tid)  # 在册活件：留
        # 终态任务牌文件：清（F43）
        (self.home.credentials / f"{dead_tid}.token").write_text(
            json.dumps({"token": "tok-dead"}) + "\n", encoding="utf-8")
        # 孤儿（DB 无同牌）：清
        (self.home.credentials / "ag-junk.token").write_text(
            json.dumps({"token": "tok-junk"}) + "\n", encoding="utf-8")
        # 孤儿 root.token（无 root 牌）：清
        (self.home.agora / "root.token").write_text(
            json.dumps({"token": "tok-orphan"}) + "\n", encoding="utf-8")
        self.assertEqual(svc.sweep(), 3)
        self.assertTrue((self.home.credentials / f"{live_tid}.token").exists())
        for name in (f"{dead_tid}.token", "ag-junk.token"):
            self.assertFalse((self.home.credentials / name).exists())
        self.assertFalse((self.home.agora / "root.token").exists())


class TestEscalateEmailOptIn(_Base):
    """Req: F207 (F63 opt-in)——escalate 静默类邮件经真 mail.send_email
    （test_core_health.py F63 段移植）：email.json 在案→shlex 拆参＋stdin
    正文＋email_sent 审计；缺失→静默跳过零外呼零审计（拍人不废）。
    compose 生产装配（V3Stack email.json 接线）锚在 test_v3_mail.py
    TestComposeOptIn；F63 终态必达锚在 test_v3_mail.py TestTerminalMail。"""

    def _health(self, runner):
        def emailer(tid, body):
            return send_email(str(self.home.path), self.storage, tid, body,
                              runner=runner)
        return HealthService(
            self.storage, self.oc, self.messaging, clock=self.clock,
            tasks=self.tasksvc, emailer=emailer, gitx=self.gitx)

    def _email_events(self, tid):
        return [e for e in self.storage.events_for_task(tid)
                if e.event.startswith("email")]

    def test_opt_in_sends_and_audits(self):
        (self.home.agora / "email.json").write_text(
            json.dumps({"to": "ops@example.com", "command": "mail-send ops"}),
            encoding="utf-8")
        calls = []
        health = self._health(lambda cmd, inp: calls.append((cmd, inp)))
        self.seed("ag-em", state="running", worker_sid=WORKER)
        health.escalate(KIND_VERIFY_DEAD, "ag-em")  # F241：白名单类换锚
        self.assertEqual(calls, [(["mail-send", "ops"],
                                  [b for k, b in self.bodies(DISPATCHER)
                                   if k == "escalate"][-1])])
        self.assertIn("失控[verify-dead]", calls[0][1])  # 正文＝escalate 合成行
        self.assertEqual([(e.event, e.detail.get("to"))
                          for e in self._email_events("ag-em")],
                         [("email_sent", "ops@example.com")])

    def test_missing_config_silent_no_audit(self):
        calls = []
        health = self._health(lambda cmd, inp: calls.append((cmd, inp)))
        self.seed("ag-em", state="running", worker_sid=WORKER)
        health.escalate(KIND_VERIFY_DEAD, "ag-em")  # F241：白名单类换锚
        self.assertEqual(calls, [])  # 零外呼：runner 不被触
        self.assertEqual(self._email_events("ag-em"), [])  # 零审计＝零外呼
        self.assertIn("escalate", self.events("ag-em"))  # 拍人不因未配置受影响


class _RedispatchStub:
    """daemon 重派面桩（v2 同款）：calls 记调用；outcome 异常实例即抛
    （health 收口升级）。"""

    def __init__(self, outcome=None):
        self.calls, self.outcome = [], outcome

    def touch_seen(self, tid, worker_sid=None, now_ms=None):
        return True

    def redispatch_stalled(self, tid):
        self.calls.append(tid)
        if self.outcome is not None:
            raise self.outcome
        return True


class TestZombieLadder(_Base):  # Req: F205 断言13（F160 梯后半语义段平移）
    """nudge 后退避窗零产出机械兜底：产出锚布防/撤销、零产出自动重派＋
    fail_streak 爬梯、达限/无重派边/被拒只升级 zombie、崩溃窗原子收敛。

    时间旅行＝v2 _arm_and_travel 同手法（时钟冻结，拨 _nudged 条目的
    ts；_stale_esc 退避账不动——补 nudge/再拍语义依赖其未到期）。"""

    def _zombie(self, tid="ag-z", state="running", **extra):
        """播种僵尸：超阈候选（created 钉 1）＋活 worker（非 busy）＋一次
        tick 完成边沿拍僵＋nudge 布防。返回桩。"""
        stub = _RedispatchStub()
        self.health._tasks = stub
        self.seed(tid, state=state, worker_sid=WORKER, created_ms=1,
                  last_seen_ms=None, **extra)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.health.tick()
        self.assertIn(tid, self.health._nudged)  # nudge 成功即布防
        return stub

    def _arm_and_travel(self, tid, extra=1_000):
        """布防后把 nudge 时刻拨到退避窗外（测试免真实等待）。"""
        ts, upd, msg, gap, wsid, st = self.health._nudged[tid]
        self.health._nudged[tid] = (ts - gap - extra, upd, msg, gap, wsid, st)

    def put_msg(self, tid, kind="note", frm=WORKER, to=DISPATCHER, ts_ms=None,
                body="m"):
        with self.storage.uow():
            self.storage.insert_message(
                ts_ms=self.clock.ms if ts_ms is None else ts_ms,
                task_id=tid, kind=kind, from_sid=frm, to_sid=to, body=body)

    def _upsert(self, tid, **kw):
        with self.storage.uow():
            fresh = self.storage.get_task(tid)
            self.storage.upsert_task(dataclasses.replace(fresh, **kw))

    def _transition(self, tid, to, **kw):
        with self.storage.uow():
            fresh = self.storage.get_task(tid)
            self.storage.upsert_task(task_transition(fresh, to, **kw))

    def zombie_bodies(self):
        return [b for k, b in self.bodies(DISPATCHER)
                if k == "escalate" and "失控[zombie]" in b]

    def nudges(self):
        # 自检注入＝worker 定向直注（auto_redispatch 的 process 通知也走
        # 直注到 dispatcher——须按 sid 过滤）
        return [e for e in self.oc.injects if len(e) == 2 and e[0] == WORKER]

    def test_nudge_prompt_demands_note_anchor(self):  # Req: F160①
        """自检词强制产出锚：结论必须 post(kind=note) 一条（零产出可机械判定）。"""
        self._zombie()
        text = self.nudges()[0][1]
        self.assertIn("post(kind=note)", text)
        self.assertIn("产出锚", text)
        self.assertIn("零产出", text)

    def test_nudge_failure_never_arms_window(self):  # Req: F160②
        """nudge 未达 worker（注入面故障）：不布防——无从要求产出锚。"""
        self.seed("ag-z", state="running", worker_sid=WORKER, created_ms=1)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.oc.inject_fails = True
        self.health.tick()
        self.assertEqual(self.health._nudged, {})
        self.assertTrue(any(k == "escalate" and "失控[stalled]" in b
                            for k, b in self.bodies(DISPATCHER)))  # 拍人照常

    def test_zero_output_auto_redispatches_with_audit_and_mail(self):  # Req: F160②③
        """窗内不动、窗尽零产出→自动重派＋fail_streak 爬升＋审计＋通知＋邮件。"""
        stub = self._zombie()
        self.health.tick()  # 窗内：等待产出锚
        self.assertEqual(stub.calls, [])
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, ["ag-z"])  # 机械重派恰一次
        self.assertEqual(self.storage.get_task("ag-z").fail_streak, 1)  # 爬梯
        ev = [e for e in self.storage.events_for_task("ag-z")
              if e.event == "auto_redispatch"]
        self.assertEqual(len(ev), 1)
        self.assertIn("fail_streak=0->1", ev[0].detail["note"])  # 证据随审计
        self.assertIn("window_s=", ev[0].detail["note"])
        self.assertTrue(any(k == "process" and "自动重派" in b
                            for k, b in self.bodies(DISPATCHER)))
        self.assertEqual([b for _, b in self.emails if "失控[" in b],
                         [])  # Req: F241 stalled 拍零邮件
        self.assertEqual(len(self.emails), 1)  # 仅自动重派（F160 缝不动）
        self.assertIn("自动重派", self.emails[0][1])
        self.assertNotIn("ag-z", self.health._nudged)  # 梯级消费即销账
        self.assertEqual(self.zombie_bodies(), [])  # 成功不升级

    def test_anchor_note_disarms(self):  # Req: F160①②
        """窗内回发 note（产出锚）＝有产出：销账不动作。"""
        stub = self._zombie()
        self.put_msg("ag-z", body="自检结论：正常推进")
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])
        self.assertNotIn("ag-z", self.health._nudged)
        self.assertEqual(self.zombie_bodies(), [])

    def test_last_seen_advance_alone_still_zero_output(self):  # Req: F160②（ag-d17587）
        """仅 last_seen 前移不构成产出（插件后台轮询刷 touch 微光实证）：
        无新消息/业务行更新＝仍零产出，照常机械重派接管。"""
        stub = self._zombie()
        self._upsert("ag-z", last_seen_ms=self.clock.ms)  # 心跳前移：updated 不动
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, ["ag-z"])
        self.assertEqual(self.storage.get_task("ag-z").fail_streak, 1)

    def test_business_row_update_disarms(self):  # Req: F160②（ag-d17587）
        """业务行更新（状态未迁移）＝有效产出：解除布防不动作。"""
        stub = self._zombie()
        self.clock.advance(5_000)
        self._upsert("ag-z", updated_ms=self.clock.ms)  # 业务行更新
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])
        self.assertNotIn("ag-z", self.health._nudged)
        self.assertEqual(self.zombie_bodies(), [])

    def test_busy_at_window_end_defers_not_consumes(self):  # Req: F160②（终闸 B 册）
        """窗尽时 worker 回合进行中（busy）：顺延不销不拍——硬判会撞
        redispatch_stalled 的 busy fail-closed＝zombie 误报＋梯级误消费；
        回合结束下轮照判零产出走兜底。"""
        stub = self._zombie()
        self.oc.sessions[WORKER] = {"time": {"updated": self.clock.ms,
                                             "idle": self.clock.ms - 60_000}}
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])  # 不动作
        self.assertIn("ag-z", self.health._nudged)  # 顺延非销账
        self.assertEqual(self.zombie_bodies(), [])  # 不误拍
        self.oc.sessions[WORKER] = {"time": {"updated": self.clock.ms - 60_000,
                                             "idle": self.clock.ms}}
        self.health.tick()
        self.assertEqual(stub.calls, ["ag-z"])  # 下轮照判：零产出兜底

    def test_renudge_same_tick_defers_window_action(self):  # Req: F160②（终闸 B 册）
        """补 nudge 与窗尽同 tick 对齐（busy 回落恰逢再拍退避到期）：先拍僵
        补 nudge、后窗尽判定——同 tick 顺延一轮给 nudge 生效窗，下轮照判。"""
        stub = self._zombie()
        self.oc.sessions[WORKER] = {"time": {"updated": self.clock.ms,
                                             "idle": self.clock.ms - 60_000}}
        self.health.tick()  # busy 离集：_stale_seen 剪枝（再入集可再拍）
        self.health._stale_esc["ag-z"] = (1, self.clock.ms - GAP0_MS - 1)
        self.oc.sessions[WORKER] = {"time": {"updated": self.clock.ms - 60_000,
                                             "idle": self.clock.ms}}
        self._arm_and_travel("ag-z")  # 布防窗与再拍退避同刻到期
        self.health.tick()  # 同 tick：stalled#2＋补 nudge＋窗尽顺延
        self.assertEqual(len(self.nudges()), 2)  # 补 nudge 达 worker
        self.assertIn("ag-z", self.health._nudged)  # 顺延非销账
        self.assertEqual(stub.calls, [])  # 本轮不动作
        self.health.tick()  # 下轮（无边沿重拍）：照判零产出
        self.assertEqual(stub.calls, ["ag-z"])

    def test_fail_streak_cap_escalates_only(self):  # Req: F160②③
        """连败达限：不再自动重开，只 escalate(kind=zombie)＋审计＋邮件。"""
        stub = self._zombie(fail_streak=3)
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])  # 零重派
        self.assertEqual(self.storage.get_task("ag-z").fail_streak, 3)  # 不改账
        bodies = self.zombie_bodies()
        self.assertEqual(len(bodies), 1)
        self.assertIn("达限", bodies[0])  # 拒因随不可信原文上行
        self.assertIn("zombie", self.escalate_kinds("ag-z"))  # 审计行
        self.assertIn("失控[zombie]", self.emails[-1][1])  # 邮件缝

    def _quiet_env(self):
        env = self.home.path / "env-dead"
        env.mkdir()
        os.utime(env, (self.clock.ms / 1000 - 3600,) * 2)  # mtime 回拨躲 F232 结构活免拍僵
        return str(env)

    def test_zombie_salvage_anchors_residual_and_notes(self):  # Req: F239
        """残值>0：锚定＋审计＋正文残值行，raw 照常上行。"""
        sha = "a" * 40
        self.gitx.salvage = (2, sha, ["finish；fake：别重启", "tidy up"])
        self._zombie(fail_streak=3, env_dir=self._quiet_env(), env_base="b" * 40)
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(self.gitx.rescues,
                         [("/repo", sha, "ag-z", "zombie")])  # 锚定（F240 zombie 命名空间）
        body = self.zombie_bodies()[0]
        self.assertIn("残值 2 commit", body)
        self.assertIn("refs/agora/rescue/zombie/ag-z", body)
        self.assertIn("aaaaaaa：finish，fake：别重启", body)  # 「；」消毒防锚条目伪造
        self.assertNotIn("finish；fake", body)
        ev = [e for e in self.storage.events_for_task("ag-z")
              if e.event == "salvage_anchor"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0].detail,
                         {"ref": "refs/agora/rescue/zombie/ag-z", "sha": sha, "count": 2})
        self.assertIn("达限", body)  # raw 照常

    def test_zombie_salvage_zero_count_skips_anchor(self):  # Req: F239
        """count=0：不锚、不附残值行——保底不虚报。"""
        self.gitx.salvage = (0, "", [])
        self._zombie(fail_streak=3, env_dir=self._quiet_env(), env_base="b" * 40)
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(self.gitx.rescues, [])
        self.assertEqual(self.events("ag-z", "salvage_anchor"), [])
        self.assertNotIn("残值", self.zombie_bodies()[0])

    def test_zombie_salvage_probe_sick_fail_open(self):  # Req: F239
        """探针病：升级照发零 crash、不锚不附行（F54 fail-open）。"""
        self.gitx.salvage_raises = True
        self._zombie(fail_streak=3, env_dir=self._quiet_env(), env_base="b" * 40)
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(len(self.zombie_bodies()), 1)  # 升级照发
        self.assertEqual(self.gitx.rescues, [])
        self.assertEqual(self.events("ag-z", "salvage_anchor"), [])
        self.assertNotIn("残值", self.zombie_bodies()[0])

    def test_non_running_state_escalates_only(self):  # Req: F160②
        """无自动重派边（dispatched 僵尸）：只升级不动作，报因带状态。"""
        stub = self._zombie(state="dispatched")
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])
        body = self.zombie_bodies()[0]
        self.assertIn("state=dispatched", body)
        self.assertIn("无自动重派边", body)

    def test_redispatch_rejected_escalates_with_reason(self):  # Req: F160②③
        """重派被拒（fail-closed 守卫，如 open_children）：拒因上行＋审计留痕。"""
        stub = self._zombie()
        stub.outcome = RuntimeError("open_children: 名下未结案子任务")
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertIn("open_children", self.zombie_bodies()[0])
        self.assertEqual(self.events("ag-z", "auto_redispatch_rejected"),
                         ["auto_redispatch_rejected"])

    def test_worker_replaced_disarms(self):  # Req: F160②
        """窗内 worker 已易主（reinject 重建/人工改绑）：他车道接管，免动作。"""
        stub = self._zombie()
        self._upsert("ag-z", worker_sid="ses-w2")
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])
        self.assertEqual(self.zombie_bodies(), [])

    def test_ladder_climbs_after_redispatch(self):  # Req: F160②（评审环 R1）
        """重派后边沿复位：替换 worker 持续零产出时下轮重新拍僵＋nudge 新
        worker 再布防——梯子逐级爬升（否则单梯级后静默孤儿化、达限不可达）。"""
        stub = self._zombie()  # 梯级 1：escalate#1＋nudge#1＋布防
        self._arm_and_travel("ag-z")
        self.health.tick()  # 窗尽零产出：自动重派（fail_streak 0->1）＋边沿复位
        self.assertEqual(stub.calls, ["ag-z"])
        self.assertNotIn("ag-z", self.health._stale_seen)  # 边沿已弃＝可再触发
        self.health._stale_esc["ag-z"] = (1, self.clock.ms - GAP0_MS - 1)
        self.health.tick()  # 重新拍僵＋nudge 新 worker＋再布防
        self.assertEqual(len(self.nudges()), 2)  # nudge#2 达 worker
        self.assertIn("ag-z", self.health._nudged)  # 梯级 2 布防
        esc_bodies = [b for k, b in self.bodies(DISPATCHER)
                      if k == "escalate" and "失控[stalled]" in b]
        self.assertIn("第 2 次升级", esc_bodies[-1])  # 拍人续档
        self._arm_and_travel("ag-z")
        self.health.tick()  # 梯级 2 窗尽再零产出：重派第二次（1->2）
        self.assertEqual(stub.calls, ["ag-z", "ag-z"])
        self.assertEqual(self.storage.get_task("ag-z").fail_streak, 2)

    def test_ladder_survives_real_dispatch_reset(self):  # Req: F160②（评审环 R4）
        """生产面记账：真 redispatch_stalled 走 transition(dispatched) 清零
        fail_streak——爬升回填须保预检累计值（max），纯回读恒 0+1＝梯子恒 1
        震荡、达限 zombie 永不可达（stub 桩测不出的真实形态）。"""
        outer = self

        class _ResettingStub(_RedispatchStub):
            def redispatch_stalled(self, tid):
                super().redispatch_stalled(tid)
                with outer.storage.uow():  # 真面同款清零边
                    fresh = outer.storage.get_task(tid)
                    outer.storage.upsert_task(
                        task_transition(fresh, "dispatched",
                                        now_ms=outer.clock.ms))

        stub = _ResettingStub()
        self.health._tasks = stub
        self.seed("ag-z", state="running", worker_sid=WORKER, created_ms=1,
                  fail_streak=2)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.health.tick()  # 边沿拍僵＋nudge＋布防
        self.assertIn("ag-z", self.health._nudged)
        self._arm_and_travel("ag-z")
        self.health.tick()  # 窗尽零产出：重派（真清零边）＋记账
        self.assertEqual(stub.calls, ["ag-z"])
        self.assertEqual(self.storage.get_task("ag-z").fail_streak, 3)  # 2→3

    def test_escalate_rows_not_counted_as_output(self):  # Req: F160②
        """escalate 行 from 归 worker 边——服务合成非 worker 产出：窗内新
        escalate 行不算产出锚，零产出照样兜底。"""
        stub = self._zombie()
        self.put_msg("ag-z", kind="escalate", body="失控[ext-stale] …")
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, ["ag-z"])  # escalate 行≠产出

    def test_state_drift_not_reopened(self):  # Req: F160②（评审环 R2）
        """布防窗内状态漂移不机械重开：blocked 离开候选集＝解除布防静默；
        verify_failed 留在候选集＝新鲜行预检拦下，只升级报因带 state。"""
        stub = self._zombie()  # 布防时快照行 state=running
        self._transition("ag-z", "done")
        self._transition("ag-z", "blocked", delivery_failure=True)
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertEqual(stub.calls, [])
        self.assertEqual(self.zombie_bodies(), [])  # 解除布防非升级
        stub2 = self._zombie(tid="ag-z2")  # 留候选集的漂移形态
        self._transition("ag-z2", "done")
        self._transition("ag-z2", "verify_failed")
        self._arm_and_travel("ag-z2")
        self.health.tick()
        self.assertEqual(stub2.calls, [])  # 零重派：新鲜行预检拦下
        body = [b for k, b in self.bodies(DISPATCHER)
                if k == "escalate" and "失控[zombie]" in b][0]
        self.assertIn("state=verify_failed", body)

    def test_msg_face_read_failure_skips_action(self):  # Req: F160②（评审环 R2/R3）
        """窗尽时消息面读故障＝产出不可判：宁漏杀不误杀——本轮零动作且回填
        布防；读面恢复后下轮照常判定（锚在＝解除布防，非永久静默）。"""
        stub = self._zombie()
        self.put_msg("ag-z", body="自检结论：正常")  # 锚已在（读不到）

        def boom():
            raise OSError("scandir EIO")

        orig = self.storage.messages_all
        self.storage.messages_all = boom
        try:
            self._arm_and_travel("ag-z")
            self.health.tick()  # 不抛、不动作
            self.assertIn("ag-z", self.health._nudged)  # 回填布防＝下轮重读
        finally:
            self.storage.messages_all = orig
        self.assertEqual(stub.calls, [])
        self.health.tick()  # 读面恢复：锚已在→解除布防
        self.assertEqual(stub.calls, [])
        self.assertEqual(self.zombie_bodies(), [])
        self.assertNotIn("ag-z", self.health._nudged)

    def test_bad_ts_row_tolerated_keeps_semantics(self):  # Req: F160②（B 册）
        """末条消息行 ts 坏形（bit-rot/手改账本成非数值）：沿缺 ts＝0 时序
        口径收敛，布防面与窗尽面读 _task_msg_ts 皆不炸 tick；行在而 ts 不可
        证 recency＝照零产出机械兜底（与缺 ts 行为一致）。"""
        stub = _RedispatchStub()
        self.health._tasks = stub
        self.seed("ag-z", state="running", worker_sid=WORKER, created_ms=1)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.put_msg("ag-z", ts_ms="not-a-number", body="坏 ts 产出锚")
        self.health.tick()  # 布防面：坏 ts 行在场，拍僵＋nudge＋布防不抛
        self.assertIn("ag-z", self.health._nudged)
        self.assertEqual(self.health._task_msg_ts("ag-z"), 0)  # 坏 ts＝缺 ts
        self._arm_and_travel("ag-z")
        self.health.tick()  # 窗尽面：不抛；0 不构成产出证据
        self.assertEqual(stub.calls, ["ag-z"])  # 照零产出重派
        self.assertNotIn("ag-z", self.health._nudged)
        for bad in ("nan", "inf", "1e999"):  # float 原生可解析的非有限值
            self.put_msg("ag-z", ts_ms=bad, body="非有限值病理串")
            self.assertEqual(self.health._task_msg_ts("ag-z"), 0,
                             f"ts={bad} 须与缺 ts 同归 0（终闸 B 册 R1）")

    def test_no_redispatch_face_degrades_to_escalate(self):  # Req: F160②
        """未接重派面（tasks 缺席）：梯子到顶只升级（安全降级不空转）。"""
        self._zombie()  # 面已接桩
        self.health._tasks = None  # 拆面
        self._arm_and_travel("ag-z")
        self.health.tick()
        self.assertIn("no redispatch face", self.zombie_bodies()[0])

    def test_action_face_failure_rearms_audits_survives_tick(self):  # Req: F160②③（R3）
        """窗尽动作面炸（升级落库 IO 故障）：不抛穿 tick，回填布防下轮重试
        ＋auto_redispatch_error 审计留痕（防静默重试环不可观测）。"""
        self._zombie(fail_streak=3)  # 达限只升级：动作面＝escalate 落库
        orig = self.storage.append_event

        def boom(ev):
            if ev.event == "escalate":
                raise OSError("ledger EIO")
            orig(ev)

        self.storage.append_event = boom
        try:
            self._arm_and_travel("ag-z")
            self.health.tick()  # 不抛穿
        finally:
            self.storage.append_event = orig
        self.assertIn("ag-z", self.health._nudged)  # 回填布防＝下轮重试
        self.assertEqual(self.events("ag-z", "auto_redispatch_error"),
                         ["auto_redispatch_error"])  # 失败留痕

    def test_redispatch_crash_window_atomic_single_dispatch(self):  # Req: F160 崩溃恢复象限
        """重派事务窗 kill 后重启收敛不双派：uow 原子回滚（行未迁移、旧
        worker 绑定不动、新牌零残留）；重试恰一次派发，审计带 stalled 证据。"""
        self.oc.create = (lambda env, boot, title=None, model=None:
                          "ses-w2")
        tid = self.seed("ag-cr", state="running", worker_sid=WORKER,
                        created_ms=1)
        self.oc.sessions[WORKER] = {"time": {"updated": 0, "idle": 1}}
        self.injector.arm("update-ref", "before")
        with self.assertRaises(Exception):
            self.tasksvc.redispatch_stalled(tid)  # kill 于派发事务窗
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.worker_sid, t.fail_streak),
                         ("running", WORKER, 0))  # 零半状态
        self.assertIsNone(self.storage.get_credential("ses-w2"))
        self.injector.disarm("update-ref")
        r = self.tasksvc.redispatch_stalled(tid)  # 重启收敛：重派恰一次
        self.assertEqual(r["worker_sid"], "ses-w2")
        self.assertEqual(self.storage.get_task(tid).state, "dispatched")
        evs = [e for e in self.storage.events_for_task(tid)
               if e.event == "dispatched"]
        self.assertEqual(len(evs), 1)  # 不双派
        self.assertIn("stalled_redispatch", evs[0].detail["note"])


class TestInfraBackstop(_Base):  # Req: F205 断言14（F130 health tick 兜底平移）
    """到点重排恰一次/各撤销面/awaiting_external 永不/落账 CAS/崩溃窗。"""

    def setUp(self):
        super().setUp()
        self.q = []
        self.health._requeue = self.q.append

    def arm_grace(self, tid, deadline_ms=None, since_ms=1, **gate_kw):
        gate_kw.setdefault("verify_infra_grace", {
            "deadline_ms": self.clock.ms - 1
            if deadline_ms is None else deadline_ms,
            "since_ms": since_ms})
        self.seed(tid, state="done", gate=GateState(**gate_kw))

    def backstop_events(self, tid):
        return [e for e in self.storage.events_for_task(tid)
                if e.event == "verify_infra_backstop"]

    def test_expired_grace_requeues_exactly_once(self):  # Req: F130①
        self.arm_grace("ag-bs")
        self.health.tick()
        self.assertEqual(self.q, ["ag-bs"])  # 门队列收到
        evs = self.backstop_events("ag-bs")
        self.assertEqual(len(evs), 1)  # 审计行恰一条
        self.assertEqual(evs[0].actor, "health")
        t = self.storage.get_task("ag-bs")
        self.assertIsNone(t.gate.verify_infra_grace)  # 计时已撤
        self.assertIsNotNone(t.gate.verify_infra_backstop)  # 兜底已用标记
        self.health.tick()  # 到点后重复 tick 不再重排（恰一次）
        self.assertEqual(self.q, ["ag-bs"])
        self.assertEqual(len(self.backstop_events("ag-bs")), 1)

    def test_unexpired_grace_no_action(self):  # Req: F130①
        self.arm_grace("ag-bs", deadline_ms=self.clock.ms + INFRA_GRACE_MS)
        self.health.tick()
        self.assertEqual(self.q, [])
        self.assertEqual(self.backstop_events("ag-bs"), [])

    def test_reverify_cancels_grace(self):  # Req: F130②
        self.arm_grace("ag-rv", verify_infra_backstop=self.clock.ms)
        self.assertEqual(self.tasksvc.reverify("ag-rv", DISPATCHER,
                                               "dispatcher"),
                         {"ok": True, "requeued": True})
        t = self.storage.get_task("ag-rv")
        self.assertIsNone(t.gate.verify_infra_grace)
        self.assertIsNone(t.gate.verify_infra_backstop)  # 标记一并清
        self.health.tick()  # 到点也不再自动重排
        self.assertEqual(self.q, [])
        self.assertEqual(self.backstop_events("ag-rv"), [])

    def test_worker_activity_cancels_grace(self):  # Req: F130②
        self.seed("ag-wa", state="done", last_seen_ms=self.clock.ms,
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": self.clock.ms - 1,
                      "since_ms": self.clock.ms - 60_000}))
        self.health.tick()  # 宽限窗内 worker 心跳
        self.assertIsNone(
            self.storage.get_task("ag-wa").gate.verify_infra_grace)  # 撤销
        self.assertEqual(self.q, [])

    def test_backstop_marker_recheck_guard(self):  # Req: F130 R2（TOCTOU）
        now = self.clock.ms
        self.seed("ag-m")  # 无计时（窗内 reverify 已撤形态）
        self.assertFalse(self.health._mark_infra_backstop("ag-m", now, 1))
        self.assertIsNone(
            self.storage.get_task("ag-m").gate.verify_infra_backstop)
        self.seed("ag-m", state="done",  # 窗内已入门
                  gate=GateState(in_gate=True, verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": 1}))
        self.assertFalse(self.health._mark_infra_backstop("ag-m", now, 1))
        self.seed("ag-m", state="done",  # 回驻留态
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": 1}))
        self.assertTrue(self.health._mark_infra_backstop("ag-m", now, 1))
        t = self.storage.get_task("ag-m")
        self.assertIsNone(t.gate.verify_infra_grace)
        self.assertIsNotNone(t.gate.verify_infra_backstop)

    def test_mark_backstop_grace_identity_guard(self):  # Req: F130 B册终闸 R1
        """落账 CAS 带 grace 身份复核：快照判定后窗内门体装了新宽限
        （reverify 重验再败的新周期）——陈旧快照不得抹新周期。"""
        now = self.clock.ms
        self.seed("ag-ri", state="done",
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": 1}))  # 快照判到点那份
        self.seed("ag-ri", state="done",  # 窗内换装新周期宽限
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now + INFRA_GRACE_MS, "since_ms": 9}))
        self.assertFalse(self.health._mark_infra_backstop("ag-ri", now, 1))
        t = self.storage.get_task("ag-ri")
        self.assertIsNotNone(t.gate.verify_infra_grace)  # 新周期不被抹
        self.assertEqual(t.gate.verify_infra_grace["since_ms"], 9)
        self.assertIsNone(t.gate.verify_infra_backstop)  # 免落标记免投队

    def test_mark_backstop_heartbeat_face(self):  # Req: F130 R3（mark 漏心跳面）
        now = self.clock.ms
        self.seed("ag-m", state="done", last_seen_ms=now,
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": now - 60_000}))
        self.assertFalse(
            self.health._mark_infra_backstop("ag-m", now, now - 60_000))
        self.assertIsNone(
            self.storage.get_task("ag-m").gate.verify_infra_backstop)

    def test_clear_grace_recheck_guard(self):  # Req: F130 R3（误伤新周期）
        now = self.clock.ms
        self.seed("ag-c", state="done",
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": 5}))
        self.assertTrue(self.health._clear_infra_grace_if("ag-c", 5))
        self.assertIsNone(
            self.storage.get_task("ag-c").gate.verify_infra_grace)
        self.seed("ag-c", state="done",  # 换新宽限
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": now - 1, "since_ms": 9}))
        self.assertFalse(self.health._clear_infra_grace_if("ag-c", 5))  # 陈旧不清
        self.assertIsNotNone(
            self.storage.get_task("ag-c").gate.verify_infra_grace)

    def test_in_gate_parked_grace_untouched(self):  # Req: F130②（入门撤销归门面）
        self.arm_grace("ag-ig", in_gate=True)
        self.health.tick()
        self.assertEqual(self.q, [])
        self.assertIsNotNone(
            self.storage.get_task("ag-ig").gate.verify_infra_grace)

    def test_backstop_audit_failure_still_requeues(self):  # Req: F130 R3
        self.arm_grace("ag-af")
        orig = self.storage.append_event

        def boom(ev):
            if ev.event == "verify_infra_backstop":
                raise OSError("disk full")
            orig(ev)

        self.storage.append_event = boom
        try:
            self.health.tick()  # 审计败（F54 尽力而为）不吞唯一一次投队
        finally:
            self.storage.append_event = orig
        self.assertEqual(self.q, ["ag-af"])
        self.assertIsNotNone(
            self.storage.get_task("ag-af").gate.verify_infra_backstop)

    def test_awaiting_external_never_triggers(self):  # Req: F130③
        self.seed("ag-ae", state="done",
                  delivery=DeliveryState(mode="external_branch",
                                         status="awaiting_external"),
                  gate=GateState(verify_infra_grace={
                      "deadline_ms": self.clock.ms - 1, "since_ms": 1}))
        self.health.tick()
        self.health.tick()
        self.assertEqual(self.q, [])
        self.assertEqual(self.backstop_events("ag-ae"), [])
        self.assertIsNotNone(
            self.storage.get_task("ag-ae").gate.verify_infra_grace)  # 不动计时

    def test_mark_crash_window_requeues_once_on_retry(self):  # Req: F130 崩溃恢复象限
        """落账窗 kill（uow 原子回滚）：不投队零半状态，下轮重试恰一次。"""
        self.arm_grace("ag-cw")
        self.injector.arm("update-ref", "before")
        try:
            self.health.tick()  # kill 于 mark 落账事务窗
        finally:
            self.injector.disarm("update-ref")
        self.assertEqual(self.q, [])  # 未投队
        self.assertIsNotNone(
            self.storage.get_task("ag-cw").gate.verify_infra_grace)  # 计时仍在
        self.health.tick()  # 重启后下轮：重排恰一次
        self.assertEqual(self.q, ["ag-cw"])
        self.assertEqual(len(self.backstop_events("ag-cw")), 1)

    def test_any_transition_revokes_grace_and_marker(self):  # Req: F130②域锚
        # v3 矩阵内可达边（done→cancelled 非法——cancelled 取 dispatched 出边）
        cases = (("done", "verify_failed"), ("done", "reopened"),
                 ("done", "merged"), ("dispatched", "cancelled"),
                 ("done", "blocked"), ("running", "dispatched"))
        for frm, to in cases:
            probe = domain.Task(
                id="ag-t", state=frm,
                gate=GateState(verify_infra_grace={"deadline_ms": 1,
                                                   "since_ms": 1},
                               verify_infra_backstop=1))
            t2 = task_transition(
                probe, to,
                **({"infra_exhausted": True} if to == "blocked" else {}))
            self.assertIsNone(t2.gate.verify_infra_grace, to)
            self.assertIsNone(t2.gate.verify_infra_backstop, to)


class TestInfraBackstopGate(gateport._Base):  # Req: F205 断言14门侧（F130）
    """门侧：signal 首败装宽限/exhausted 终局 blocked/quality 零改动/
    入门撤销计时/集成阶段同款。"""

    def test_infra_fail_registers_grace(self):  # Req: F130①前置
        self.runner.script = [(1, "red-base"), (-9, "Killed")]
        tid = self.seed("ag-ig")
        self.gate.accept_done(tid, gateport.WORKER, gateport.C)
        self.assertEqual(self.gate.run(tid), "infra")
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "done")  # 驻留语义不变（F122 零回归）
        self.assertEqual(t.fail_streak, 0)
        g = t.gate.verify_infra_grace
        self.assertEqual(g["deadline_ms"], self.clock.ms + 1_800_000)  # 缺省 1800s
        self.assertLessEqual(g["since_ms"], self.clock.ms)
        self.assertFalse(t.gate.in_gate)  # 门尾已清闩（驻留形态）

    def test_integration_infra_registers_grace(self):  # Req: F130①（集成段同款）
        self.runner.script = [(1, "b"), (0, "env-ok"), (-9, "int-sig")]
        tid = self.seed("ag-ii")
        self.set_anchor(tid)
        self.gate.accept_done(tid, gateport.WORKER, gateport.C)
        self.assertEqual(self.gate.run(tid), "infra")
        self.assertIsNotNone(
            self.storage.get_task(tid).gate.verify_infra_grace)

    def test_backstop_exhausted_blocks(self):  # Req: F130④
        # 探针结果缓存（F107 每任务一次）：run2 免探针，仅 env verify 一条
        self.runner.script = [(1, "b"), (-9, "s"), (-9, "s2")]
        tid = self.seed("ag-ex")
        self.gate.accept_done(tid, gateport.WORKER, gateport.C)
        self.gate.run(tid)  # 首败：驻留 done＋登记宽限
        # health 兜底已出手（计时撤＋标记落）后的重排再败
        with self.storage.uow():
            t = self.storage.get_task(tid)
            self.storage.upsert_task(dataclasses.replace(
                t, gate=GateState(verify_infra_backstop=self.clock.ms)))
        self.gate.run(tid)
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "blocked")
        self.assertEqual(t.blocked_reason,
                         "verify_infra_backstop_exhausted")
        self.assertEqual(t.fail_streak, 0)  # 非质量败不计连败
        self.assertTrue(any(kind == "notify" and "verify-infra" in text
                            for kind, _, text in self.oc.injects))  # 升级触发
        evs = self.events(tid)
        self.assertEqual(evs.count("verify_infra_failed"), 2)
        self.assertTrue(any("blocked" in self.text(m)
                            for m in self.messages(gateport.DISPATCHER)))

    def test_content_fail_no_grace_registered(self):  # Req: F130⑤
        self.runner.script = [(1, "b"), (1, "boom")]
        tid = self.seed("ag-cf")
        self.gate.accept_done(tid, gateport.WORKER, gateport.C)
        self.assertEqual(self.gate.run(tid), "verify_failed")
        t = self.storage.get_task(tid)
        self.assertEqual((t.state, t.fail_streak), ("verify_failed", 1))
        self.assertIsNone(t.gate.verify_infra_grace)

    def test_gate_entry_revokes_grace(self):  # Req: F130②（转 in_gate 撤计时）
        self.runner.script = [(1, "b"), (124, "over")]  # overrun：不装新计时
        tid = self.seed("ag-ge", gate=GateState(verify_infra_grace={
            "deadline_ms": 1, "since_ms": 1}))
        self.gate.run(tid)
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "done")  # 超顶驻留
        self.assertIsNone(t.gate.verify_infra_grace)  # 入门即撤销
        self.assertFalse(t.gate.in_gate)

    def test_infra_park_race_cleared_marker_installs_grace(self):  # Req: F130 C册终闸
        """竞态窗：预读见兜底标记在身、锁内已被 reverify 撤——按新周期
        首败落回装计时（不留无计时驻留、不误终局 blocked）。"""
        tid = self.seed("ag-rk", gate=GateState(verify_infra_backstop=1))
        orig = self.storage.get_task
        state = {"first": True}

        def flip(tid2):
            t = orig(tid2)
            if tid2 == tid and t is not None and state["first"]:
                state["first"] = False
                return t  # 预读：标记在身（走 exhausted 分支）
            return dataclasses.replace(  # 锁内重读：标记已被撤（新周期）
                t, gate=GateState()) if t is not None else t

        self.storage.get_task = flip
        try:
            self.assertFalse(self.gate._infra_park(tid, -9, None))
        finally:
            self.storage.get_task = orig
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "done")  # 非终局 blocked
        self.assertIsNone(t.gate.verify_infra_backstop)
        self.assertIsNotNone(t.gate.verify_infra_grace)  # 新周期已装计时


class TestRedispatchGuards(_Base):  # Req: F205 断言13负路径（A册终闸 F-3 补锚）
    """tasksvc 重派守卫真面：_stalled_running 七让位拒因（v2 ag-d1d8c1
    口径）逐条 fail-closed＋拒绝零副作用；daemon 面归属与凭据作废；
    无 worker_sid 僵态候选零写入（梯子无从布防）。"""

    def stale_row(self, tid="ag-rg", **over):
        over.setdefault("state", "running")
        over.setdefault("worker_sid", WORKER)
        over.setdefault("created_ms", 1)  # 超阈：epoch 注册＋last_seen None
        over.setdefault("last_seen_ms", None)
        return self.seed(tid, **over)

    def alive_idle(self, **time_over):
        tm = {"updated": 0, "idle": 1, "created": 0}
        tm.update(time_over)
        self.oc.sessions[WORKER] = {"time": tm}

    def test_stalled_running_rejection_causes(self):  # Req: ag-d1d8c1
        """七让位拒因逐条：ContractError 带因上行、行零副作用（状态不动
        ＋零 dispatched 审计）。"""

        def fresh():
            with self.storage.uow():
                t = self.storage.get_task("ag-rg")
                self.storage.upsert_task(dataclasses.replace(
                    t, last_seen_ms=self.clock.ms))

        def no_worker():
            with self.storage.uow():
                t = self.storage.get_task("ag-rg")
                self.storage.upsert_task(dataclasses.replace(
                    t, worker_sid=None))

        def open_children():
            # 专用 worker sid：子任务不外溢到后续 subtest（同 storage 复用）
            with self.storage.uow():
                t = self.storage.get_task("ag-rg")
                self.storage.upsert_task(dataclasses.replace(
                    t, worker_sid="ses-wk2"))
            self.oc.sessions["ses-wk2"] = {"time": {
                "updated": 0, "idle": 1, "created": 0}}
            self.seed("ag-child", state="running", dispatcher_sid="ses-wk2")

        def oc_down():
            orig = self.oc.session

            def boom(sid):
                raise RuntimeError("oc unreachable")
            self.oc.session = boom
            self.addCleanup(setattr, self.oc, "session", orig)

        def session_dead():
            self.oc.sessions[WORKER] = None

        def busy():
            self.alive_idle(updated=9)

        def session_young():
            self.alive_idle(created=self.clock.ms)  # 出生晚于行基线

        cases = [("fresh", fresh), ("no_worker", no_worker),
                 ("open_children", open_children), ("oc_down", oc_down),
                 ("session_dead", session_dead), ("busy", busy),
                 ("session_young", session_young)]
        oc_orig = self.oc.session
        for cause, apply_case in cases:
            with self.subTest(cause=cause):
                self.stale_row()
                self.alive_idle()
                apply_case()
                try:
                    with self.assertRaises(ContractError) as cm:
                        self.tasksvc.redispatch_stalled("ag-rg")
                    self.assertIn(cause, cm.exception.message)
                    t = self.storage.get_task("ag-rg")
                    self.assertEqual(t.state, "running")  # 拒绝零副作用
                    self.assertEqual(self.events("ag-rg", "dispatched"), [])
                finally:
                    self.oc.session = oc_orig  # oc_down 桩不外溢后续 subtest

    def test_daemon_face_preserves_owner_and_revokes_old_credential(self):
        """Req: F160 daemon 面：归属与审计 actor 保持行内 dispatcher（不改
        ownership、不伪称 worker）；废旧牌签新牌；note 带 stalled 证据字段。"""
        self.oc.create = (lambda env, boot, title=None, model=None:
                          "ses-w2")
        self.stale_row("ag-df", last_seen_ms=self.clock.ms - 25 * MIN)
        self.home.write_credential("ag-df", "tok-old")  # F151：文件先落盘
        with self.storage.uow():  # 旧牌在册（重派须作废）
            self.storage.put_credential(Credential(
                sid=WORKER, token="tok-old", task_id="ag-df",
                created_ms=self.clock.ms))
        self.tasksvc.redispatch_stalled("ag-df")
        t = self.storage.get_task("ag-df")
        self.assertEqual(t.state, "dispatched")
        self.assertEqual(t.dispatcher_sid, DISPATCHER)  # ownership 不动
        self.assertEqual(t.worker_sid, "ses-w2")  # 新 worker 接管
        self.assertIsNone(self.storage.get_credential(WORKER))  # 旧牌废
        self.assertIsNotNone(self.storage.get_credential("ses-w2"))
        evs = [e for e in self.storage.events_for_task("ag-df")
               if e.event == "dispatched"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].actor, DISPATCHER)  # 行内 dispatcher 记账
        self.assertIn("stalled_redispatch", evs[0].detail["note"])
        self.assertIn("last_seen_age_s=", evs[0].detail["note"])  # 证据尾缀

    def test_workerless_task_zero_writes(self):  # Req: F205 负路径象限
        """无 worker_sid 的僵态候选：拍人照常（v2 口径），自检注入与梯子
        布防零触碰——重派面零写入。"""
        self.seed("ag-nw", state="running", worker_sid=None, created_ms=1)
        self.health.tick()
        self.assertTrue(any(k == "escalate" and "失控[stalled]" in b
                            for k, b in self.bodies(DISPATCHER)))  # 拍人照常
        # 自检注入（worker 定向直注）零触碰——notify 通道的拍人照常不算
        self.assertEqual([e for e in self.oc.injects if len(e) == 2], [])
        self.assertEqual(self.health._nudged, {})  # 无从布防
        self.assertEqual(self.events("ag-nw", "auto_redispatch"), [])
        self.assertEqual(self.events("ag-nw", "dispatched"), [])


class TestInfraGraceConfig(unittest.TestCase):  # Req: F130⑥
    """AGORA_VERIFY_INFRA_GRACE：缺省/env 覆盖/坏值 fail-fast＋装配注入。"""

    def test_default_and_valid(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(verify_infra_grace_from_env(), 1800.0)
        with mock.patch.dict(
                os.environ, {"AGORA_VERIFY_INFRA_GRACE": "90"}, clear=True):
            self.assertEqual(verify_infra_grace_from_env(), 90.0)

    def test_invalid_fail_fast(self):
        for raw in ("", "abc", "0", "-1", "nan", "inf"):
            with self.subTest(raw=raw), \
                 mock.patch.dict(
                     os.environ, {"AGORA_VERIFY_INFRA_GRACE": raw},
                     clear=True):
                with self.assertRaises(ValueError) as cm:
                    verify_infra_grace_from_env()
                self.assertIn("AGORA_VERIFY_INFRA_GRACE", str(cm.exception))

    def test_v3stack_wires_infra_grace(self):
        home = harness.TempAgoraHome()
        self.addCleanup(home.cleanup)
        stack = compose.V3Stack(home.path, oc=OcStub(), gitx=PubGitxStub(),
                                verify_infra_grace=90.0)
        self.assertEqual(stack.gate._infra_grace_ms, 90_000)
        self.assertEqual(stack.health._infra_grace_ms, 90_000)
        # 门队列晚绑（bound method 逐访问新对象，比底层函数与宿主）
        self.assertIs(stack.health._requeue.__func__, stack.enqueue.__func__)
        self.assertIs(stack.health._requeue.__self__, stack)


if __name__ == "__main__":
    unittest.main()
