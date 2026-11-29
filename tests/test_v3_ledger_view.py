"""Req: F215 — 派生平铺视图（LedgerViewService）测试。

四象限锚：正常（UoW 提交→毫秒内 view 反映、稳定路径唯一且内容＝最新版、
消息件 v2 惯例、doctor view_lag 可见）；负路径（视图写失败→记账照常＋
lag 可见陈旧＋恢复自愈；内容毒/对账失败→对象跳过＋checkpoint 冻结＋
陈旧度恒可见、重启对账收敛）；崩溃恢复（写线程中断→重启对账差量重放；
checkpoint 缺失/损坏→全量重建兜底恰一次；重建清扫先于 HEAD 落盘）；
幂等（同 delta 重放内容不变、追平重启零动作）。
"""
import json
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from agorad import compose, gitstore, ledger_view as lv_mod
from agorad.adapter import doctor as doctor_view
from agorad.cutover import message_document
from agorad.domain import Task
from agorad.gitstore import GitStore
from agorad.ledger_view import LedgerViewService
from agorad import serverv3
from tests import test_v3_server as srv
from tests import v3_harness as harness

TID = "ag-view1"


def _view_entries(store):
    """当前 head 树的视图相关 (path, blob) 全集（测试重放/对账用）。"""
    tree = store.tree_paths()
    return [(p, store.blob_bytes(tree[p])) for p in tree
            if (lv_mod._RE_TASK.match(p) or lv_mod._RE_MSG_META.match(p)
                or lv_mod._RE_MSG_BODY.match(p))]


class _ViewBase(unittest.TestCase):
    """git 后端 V3Stack（LedgerView 恒挂）——栈级正常路径面。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = srv.FakeClock()
        self.stack = compose.V3Stack(
            self.home.path, oc=srv.OcStub(), gitx=srv.GitxStub(),
            runner=srv.RunnerStub(), anchor_reader=srv.AnchorStub(),
            clock=self.clock, backend=gitstore.BACKEND)
        self.stack.start()
        self.addCleanup(self.stack.close)
        self.view = self.stack.ledger_view
        self.view_root = Path(self.home.path) / "view"
        self.assertIsNotNone(self.view)

    def _commit_task(self, tid, state, title="t"):
        with self.stack.repo.uow():
            self.stack.storage.upsert_task(Task(
                id=tid, state=state, title=title,
                dispatcher_sid="ses-d1", worker_sid="ses-w1",
                created_ms=self.clock.ms, updated_ms=self.clock.ms))
        return self.stack.storage.get_task(tid)

    def _commit_message(self, tid, body, kind="note"):
        with self.stack.repo.uow():
            return self.stack.storage.insert_message(
                ts_ms=self.clock.ms, task_id=tid, kind=kind,
                from_sid="ses-w1", to_sid="ses-d1", body=body)

    def _wait_head(self, timeout=5.0):
        f = self.view_root / "HEAD"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if f.read_text(encoding="utf-8").strip() == self.stack.storage.head:
                    return True
            except OSError:
                pass
            time.sleep(0.005)
        return False

    def _snapshot(self):
        return {p.relative_to(self.view_root): p.read_bytes()
                for p in self.view_root.rglob("*") if p.is_file()}


class TestIncrementalProjection(_ViewBase):
    """正常象限：稳定路径唯一、内容＝最新版、v2 消息惯例、毫秒跟随。"""

    def test_task_latest_version_single_stable_path(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head(), "首版未跟随")
        f = self.view_root / "tasks" / f"{TID}.json"
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["state"],
                         "todo")
        for state in ("running", "done"):  # 版本堆叠：稳定路径不增新文件
            self._commit_task(TID, state, title=f"t-{state}")
        self.assertTrue(self._wait_head())
        files = sorted((self.view_root / "tasks").glob("*.json"))
        self.assertEqual([p.name for p in files], [f"{TID}.json"])  # 唯一
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "done")  # 内容＝最新版
        self.assertEqual(data["title"], "t-done")
        # 与 canonical 最新版本同源：树内该 id 最大版本对象的 data 面逐键相等
        tree = self.stack.storage.tree_paths()
        latest = max(
            (int(m["v"]), p, m) for p in tree
            if (m := lv_mod._RE_TASK.match(p)) and m["id"] == TID)
        blob = self.stack.storage.blob_bytes(tree[latest[1]])
        self.assertEqual(data, json.loads(blob)["data"])
        self.assertNotIn("version", data)  # 明文面无版本噪声

    def test_message_v2_convention_document(self):
        self._commit_task(TID, "todo")
        msg = self._commit_message(TID, b"hello body")
        self.assertTrue(self._wait_head())
        f = self.view_root / "messages" / f"{msg.id:08d}.md"
        content = f.read_bytes()
        self.assertEqual(content, message_document(msg))  # v2 惯例单源复用
        self.assertTrue(content.startswith(f"id: {msg.id}\n".encode()))
        self.assertIn(b"\nkind: note\n", content)  # 余键字典序 frontmatter
        self.assertIn(b"\ntask: %s\n" % TID.encode(), content)
        self.assertTrue(content.endswith(b"hello body"))

    def test_ms_level_follow_and_queue_lag(self):
        t0 = time.monotonic()
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        # 事件驱动无轮询间隔：注入时钟冻结下排队延迟恒 0（有人为 sleep 即露馅）
        self.assertEqual(self.view.apply_lag_ms, 0)
        # 真实墙上钟宽松上界（CI 抖动护栏；稳态实际亚毫秒~低毫秒）
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(self.view.lag(), {"commits": 0, "seconds": 0.0})

    def test_hook_attached_and_detached_with_lifecycle(self):
        self.assertEqual(self.stack.storage.on_commit, self.view.notify)
        self.stack.close()
        self.assertIsNone(self.stack.storage.on_commit)
        self.stack.close()  # 幂等


class TestAtomicReplace(_ViewBase):
    """原子性：tmp＋rename 路由结构锚＋并发读者永不见半文件。"""

    def test_writes_route_through_atomic_writer_no_residue(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        calls = []
        orig = lv_mod._atomic_write_bytes

        def spy(path, data, **kw):
            calls.append(Path(path))
            return orig(path, data, **kw)

        with mock.patch.object(lv_mod, "_atomic_write_bytes", side_effect=spy):
            self._commit_task(TID, "running")
            self.assertTrue(self._wait_head())
        self.assertTrue(calls)  # 每次落位经原子写面（tmp＋replace 单源）
        leftovers = [p for p in self.view_root.rglob("*.tmp")]
        self.assertEqual(leftovers, [])  # 零残件（含失败面清场）

    def test_reader_never_sees_torn_file(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        stop = threading.Event()
        bad = []

        def reader():
            f = self.view_root / "tasks" / f"{TID}.json"
            while not stop.is_set():
                try:
                    d = json.loads(f.read_text(encoding="utf-8"))
                    if d.get("id") != TID or "state" not in d:
                        bad.append(d)
                except (OSError, ValueError) as exc:
                    bad.append(repr(exc))

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        try:
            for i in range(30):  # 提交期间持续读——半文件即败
                self._commit_task(TID, "running" if i % 2 else "todo")
            self.assertTrue(self._wait_head())
        finally:
            stop.set()
            th.join(timeout=2)
        self.assertEqual(bad, [])


class TestIdempotency(_ViewBase):
    """幂等象限：同 delta（超集）重放内容不变、无重复无漂移。"""

    def test_redelivery_content_unchanged(self):
        self._commit_task(TID, "todo")
        self._commit_message(TID, b"m1")
        self.assertTrue(self._wait_head())
        head = self.stack.storage.head
        before = self._snapshot()
        # 同 delta 重放（当前树全集超集重投——队列真路径）
        applied_before = self.view.applied
        self.view.notify(head, _view_entries(self.stack.storage))
        deadline = time.monotonic() + 5.0
        while (time.monotonic() < deadline
               and self.view.applied <= applied_before):
            time.sleep(0.005)
        self.assertGreater(self.view.applied, applied_before)  # 重放已执行
        after = self._snapshot()
        self.assertEqual(before, after)  # 内容不变
        files = sorted((self.view_root / "messages").glob("*.md"))
        self.assertEqual(len(files), 1)  # 无重复文件


class TestWriteFailure(_ViewBase):
    """负路径象限：视图写失败→记账照常＋lag 可见陈旧＋退避自愈。"""

    def test_view_write_failure_never_affects_accounting(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        head_before = self.stack.storage.head
        boom = OSError("view disk full")
        with mock.patch.object(lv_mod, "_atomic_write_bytes",
                               side_effect=boom):
            self._commit_task(TID, "running")  # 记账照常（不等待不回头）
            self.assertEqual(self.stack.storage.get_task(TID).state,
                             "running")
            self.assertNotEqual(self.stack.storage.head, head_before)
            self._commit_task("ag-view2", "todo")  # 第二笔同样照常
            self.assertEqual(self.stack.storage.get_task("ag-view2").state,
                             "todo")
            lag = self.view.lag()
            self.assertEqual(lag["commits"], 2)  # 陈旧可见可验证
            self.assertGreaterEqual(lag["seconds"], 0.0)
        # 故障清除→退避重试自愈追平（≤1s 退避窗）
        self.assertTrue(self._wait_head(timeout=6))
        self.assertEqual(self.view.lag(), {"commits": 0, "seconds": 0.0})
        data = json.loads(
            (self.view_root / "tasks" / f"{TID}.json").read_text(
                encoding="utf-8"))
        self.assertEqual(data["state"], "running")


class TestDoctorViewLag(_ViewBase):
    """可观测：lag 投影＋doctor 条件键（adapter 单元＋HTTP 装配面）。"""

    def test_lag_positive_when_view_behind(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        self.view.close()  # 停写线程：此后提交不入视图（等价写者亡故）
        self._commit_task(TID, "running")
        lag = self.view.lag()
        self.assertGreaterEqual(lag["commits"], 1)
        self.assertGreaterEqual(lag["seconds"], 0.0)

    def test_adapter_conditional_key(self):
        tasks = {TID: self._commit_task(TID, "todo")}
        kw = dict(now_ms=1000, env_activity=lambda t: 0.0,
                  on_disk=lambda d: False)
        out = doctor_view(tasks, view_lag={"commits": 1, "seconds": 2.0}, **kw)
        self.assertEqual(out["view_lag"], {"commits": 1, "seconds": 2.0})
        out2 = doctor_view(tasks, **kw)  # 缺席＝键不出现（sqlite/无视图）
        self.assertNotIn("view_lag", out2)

    def test_http_doctor_carries_view_lag(self):
        self._commit_task(TID, "todo")
        self.assertTrue(self._wait_head())
        server = serverv3.make_server_v3(self.stack)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/doctor",
            data=b"{}", method="POST",
            headers={"Content-Type": "application/json",
                     "X-Agora-Token": self.stack.root_token})
        with urllib.request.urlopen(req, timeout=15) as r:
            body = json.loads(r.read() or b"{}")
        self.assertEqual(body["view_lag"],
                         {"commits": 0, "seconds": 0.0})


class TestSqliteBoundary(unittest.TestCase):
    """sqlite 后端无 journal 面天然缺席（差分基线零扰动锚）。"""

    def test_sqlite_backend_mounts_no_view(self):
        home = harness.TempAgoraHome()
        self.addCleanup(home.cleanup)
        stack = compose.V3Stack(
            home.path, oc=srv.OcStub(), gitx=srv.GitxStub(),
            runner=srv.RunnerStub(), anchor_reader=srv.AnchorStub(),
            clock=srv.FakeClock())
        stack.start()
        try:
            self.assertIsNone(stack.ledger_view)
            with stack.repo.uow():
                stack.storage.upsert_task(Task(
                    id=TID, state="todo", created_ms=1, updated_ms=2))
            self.assertFalse((Path(home.path) / "view").exists())
        finally:
            stack.close()


class _BareBase(unittest.TestCase):
    """裸 GitStore＋LedgerViewService（对账面零装配耦合）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.state = Path(self.home.path) / "state"
        self.view_root = Path(self.home.path) / "view"

    def _commit(self, st, tid, state, title="t", body=None):
        with st.uow():
            st.upsert_task(Task(id=tid, state=state, title=title,
                                dispatcher_sid="ses-d1", worker_sid="ses-w1",
                                created_ms=1, updated_ms=2))
            if body is not None:
                st.insert_message(ts_ms=1, task_id=tid, kind="note",
                                  from_sid="ses-w1", to_sid="ses-d1",
                                  body=body)

    def _wait_head(self, st, timeout=5.0):
        f = self.view_root / "HEAD"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if f.read_text(encoding="utf-8").strip() == st.head:
                    return True
            except OSError:
                pass
            time.sleep(0.005)
        return False


class TestCrashRecovery(_BareBase):
    """崩溃恢复象限：写线程中断→差量重放；checkpoint 损坏→全量重建恰一次。"""

    def test_writer_interrupt_delta_replay_on_restart(self):
        st = GitStore(self.state)
        lv = LedgerViewService(st, self.home.path)
        lv.start()
        self._commit(st, TID, "todo", body=b"m1")
        self.assertTrue(self._wait_head(st))
        lv.close()  # 写线程中断（写者亡故；此后提交不入视图）
        self._commit(st, TID, "running", title="t2")
        self._commit(st, TID, "done", title="t3")
        st2 = GitStore(self.state)  # 重启等价：新实例重放
        lv2 = LedgerViewService(st2, self.home.path)
        with mock.patch.object(st2, "tree_paths",
                               side_effect=st2.tree_paths) as tp, \
             mock.patch.object(st2, "blob_bytes",
                               side_effect=st2.blob_bytes) as blobs:
            lv2.start()
        self.assertEqual(lv2.rebuilds, 0)  # 差量重放（非全量重建）
        self.assertEqual(tp.call_count, 2)  # checkpoint＋head 两侧树读
        self.assertEqual(blobs.call_count, 2)  # 恰取变更对象（两版任务件）
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st2.head)
        data = json.loads((self.view_root / "tasks" / f"{TID}.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "done")  # 版本折叠＝最新版
        self.assertEqual(data["title"], "t3")
        self.assertTrue((self.view_root / "messages" / "00000001.md")
                        .exists())  # 未变更对象零重写仍完好
        lv2.close()

    def test_checkpoint_corrupt_full_rebuild_once(self):
        st = GitStore(self.state)
        lv = LedgerViewService(st, self.home.path)
        lv.start()
        self._commit(st, TID, "todo", body=b"m1")
        self.assertTrue(self._wait_head(st))
        lv.close()
        # 损坏形态：HEAD 文本垃圾＋顺带抹一枚对象件＋孤儿件各一
        (self.view_root / "HEAD").write_text("not-a-sha\n", encoding="utf-8")
        (self.view_root / "messages" / "00000001.md").unlink()
        (self.view_root / "tasks" / "ag-stale.json").write_text("{}", "utf-8")
        st2 = GitStore(self.state)
        lv2 = LedgerViewService(st2, self.home.path)
        with mock.patch.object(st2, "tree_paths",
                               side_effect=st2.tree_paths) as tp:
            lv2.start()
        self.assertEqual(lv2.rebuilds, 1)  # 全量重建恰一次
        self.assertEqual(tp.call_count, 1)  # 全量路径＝单次树读
        self.assertTrue((self.view_root / "messages" / "00000001.md")
                        .exists())  # 抹掉的对象件补回
        self.assertFalse((self.view_root / "tasks" / "ag-stale.json")
                         .exists())  # 孤儿清扫
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st2.head)
        lv2.close()
        # 追平后再启：快路径零树读零重建零动作
        st3 = GitStore(self.state)
        lv3 = LedgerViewService(st3, self.home.path)
        with mock.patch.object(st3, "tree_paths",
                               side_effect=st3.tree_paths) as tp3:
            lv3.start()
        self.assertEqual(lv3.rebuilds, 0)
        self.assertEqual(tp3.call_count, 0)
        lv3.close()

    def test_checkpoint_bogus_sha_full_rebuild(self):
        st = GitStore(self.state)
        lv = LedgerViewService(st, self.home.path)
        lv.start()
        self._commit(st, TID, "todo")
        self.assertTrue(self._wait_head(st))
        lv.close()
        (self.view_root / "HEAD").write_text("f" * 40 + "\n", encoding="utf-8")
        st2 = GitStore(self.state)
        lv2 = LedgerViewService(st2, self.home.path)
        lv2.start()
        self.assertEqual(lv2.rebuilds, 1)  # 不在历史＝损坏处置（重建收敛）
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st2.head)
        data = json.loads((self.view_root / "tasks" / f"{TID}.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "todo")
        lv2.close()


class TestContentPoisonGap(_BareBase):
    """内容毒象限（评审环 B1/B2 修复锚）：对象跳过＋checkpoint 冻结＋
    陈旧可见＋记账照常＋重启对账收敛。"""

    def test_poison_object_freezes_checkpoint_and_view_follows(self):
        st = GitStore(self.state)
        lv = LedgerViewService(st, self.home.path)
        self.addCleanup(lv.close)  # 断言失败也不留写线程与清理竞速
        lv.start()
        self._commit(st, TID, "todo", body=b"m1")
        self.assertTrue(self._wait_head(st))
        frozen = (self.view_root / "HEAD").read_text(encoding="utf-8").strip()

        orig = lv_mod._render_task

        def poison(data):
            if data.get("state") == "running":  # v2 内容毒（确定性）
                raise ValueError("render poison")
            return orig(data)

        with mock.patch.object(lv_mod, "_render_task", side_effect=poison):
            self._commit(st, TID, "running", body=b"m2")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not lv.gaps:
                time.sleep(0.005)
            self.assertTrue(lv.gaps)  # 毒对象记账（留痕一次）
            # gap 留痕先于同批健康对象落盘（同一 _apply 内）——等写线程
            # 完成该批再断言
            m2 = self.view_root / "messages" / "00000002.md"
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not m2.exists():
                time.sleep(0.005)
        self.assertTrue(m2.exists())  # 同批健康对象照常跟随
        # 记账照常；HEAD 冻结（非队头阻塞）
        self.assertEqual(st.get_task(TID).state, "running")
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), frozen)
        # 毒修复后的健康 v3：文件面照常跟随，HEAD 仍冻结（gaps sticky）
        self._commit(st, TID, "done")
        deadline = time.monotonic() + 5
        f = self.view_root / "tasks" / f"{TID}.json"
        while time.monotonic() < deadline:
            try:
                if json.loads(f.read_text(encoding="utf-8"))["state"] == "done":
                    break
            except OSError:
                pass
            time.sleep(0.005)
        self.assertEqual(json.loads(
            (self.view_root / "tasks" / f"{TID}.json").read_text(
                encoding="utf-8"))["state"], "done")
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), frozen)  # 不越过失败批
        self.assertGreaterEqual(lv.lag()["commits"], 1)  # 陈旧度恒可见
        lv.close()
        # 重启对账收敛：毒仍激活（v2 在树内）——两阶段折叠只解析最大
        # 版本（v3 健康），旧毒对象零解析即痊愈
        st2 = GitStore(self.state)
        lv2 = LedgerViewService(st2, self.home.path)
        self.addCleanup(lv2.close)
        with mock.patch.object(lv_mod, "_render_task", side_effect=poison):
            lv2.start()
        self.assertEqual(lv2.gaps, {})
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st2.head)
        lv2.close()

    def test_reconcile_failure_freezes_checkpoint(self):
        st = GitStore(self.state)
        self._commit(st, TID, "todo", body=b"m1")
        lv = LedgerViewService(st, self.home.path)
        self.addCleanup(lv.close)  # 断言失败也不留写线程
        with mock.patch.object(
                st, "tree_paths",
                side_effect=gitstore.StorageError("git ls-tree boom")):
            lv.start()  # 对账失败→gaps 标记（不拦启动）
        self.assertIn("<reconcile>", lv.gaps)
        # 后续提交：文件面照常跟随、HEAD 永不推（封 checkpoint 撒谎窗）
        self._commit(st, TID, "running", body=b"m2")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (
                self.view_root / "tasks" / f"{TID}.json").exists():
            time.sleep(0.005)
        data = json.loads((self.view_root / "tasks" / f"{TID}.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "running")  # 内容照常跟随
        self.assertFalse((self.view_root / "HEAD").exists())
        lag = lv.lag()  # checkpoint 缺席＝不可判读（非 0/0 新鲜谎言）
        self.assertIsNone(lag["commits"])
        lv.close()
        st2 = GitStore(self.state)  # 重启（树读恢复）→对账收敛
        lv2 = LedgerViewService(st2, self.home.path)
        lv2.start()
        self.assertEqual(lv2.gaps, {})
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st2.head)
        self.assertTrue((self.view_root / "messages" / "00000001.md").exists())
        lv2.close()

    def test_rebuild_sweeps_orphans_before_head_lands(self):
        st = GitStore(self.state)
        lv = LedgerViewService(st, self.home.path)
        self.addCleanup(lv.close)
        lv.start()
        self._commit(st, TID, "todo")
        self.assertTrue(self._wait_head(st))
        lv.close()
        (self.view_root / "HEAD").write_text("not-a-sha\n", encoding="utf-8")
        (self.view_root / "tasks" / "ag-stale.json").write_text("{}", "utf-8")
        st2 = GitStore(self.state)
        lv2 = LedgerViewService(st2, self.home.path)
        with mock.patch.object(
                lv_mod, "_atomic_write_bytes",
                side_effect=OSError("disk full mid-rebuild")):
            lv2.start()  # 重建中途失败
        self.assertEqual(lv2.rebuilds, 1)
        # 清扫先于落位：孤儿已清，HEAD 未落（仍损坏）→重启再重建收敛
        self.assertFalse((self.view_root / "tasks" / "ag-stale.json").exists())
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), "not-a-sha")
        self.assertIn("<reconcile>", lv2.gaps)  # 失败批不被越过
        lv2.close()
        st3 = GitStore(self.state)
        lv3 = LedgerViewService(st3, self.home.path)
        lv3.start()
        self.assertEqual((self.view_root / "HEAD").read_text(
            encoding="utf-8").strip(), st3.head)
        lv3.close()


class TestCommitHookContract(_BareBase):
    """F147 不变量锚：回调失败零影响主事务（记账不回头）。"""

    def test_callback_exception_never_rolls_back_commit(self):
        st = GitStore(self.state)

        def boom(commit, entries):
            raise RuntimeError("view exploded")

        st.on_commit = boom
        with st.uow():
            st.upsert_task(Task(id=TID, state="todo", created_ms=1,
                                updated_ms=2))
        self.assertIsNotNone(st.head)  # 提交照常落账
        self.assertEqual(st.get_task(TID).state, "todo")
        with st.uow():
            st.insert_message(ts_ms=1, task_id=TID, kind="note",
                              from_sid="a", to_sid="b", body=b"x")
        self.assertEqual(len(st.messages_all()), 1)
        # 消费面正常摘挂（视图挂上后照常跟随）
        lv = LedgerViewService(st, self.home.path)
        lv.start()
        self._commit(st, TID, "running")
        self.assertTrue(self._wait_head(st))
        lv.close()


if __name__ == "__main__":
    unittest.main()
