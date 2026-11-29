"""Req: F162, F165 — 故障注入设施测试（opencode-agora v3 P0-T2＋T2b 修复）。

断言清单与裁定见 docs/reqs/opencode-agora.md F162/F165；设施本体＝
tests/v3_harness.py。Req: F218——v2 live 交叉锚段（legacy fixture 五件/
GATE_HEALTH_KEYS AST 写点锚/差分骨架 StubSide-run_diff）随 v2/SQLite 栈
删除（设施与消费者同删）；保留 FaultInjector/TempAgoraHome/崩溃模拟
（guarded_home_copy）三件锚。
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.v3_harness import (
    DIR_MODE, FaultInjected, FaultInjector, TempAgoraHome, digest_tree,
    guarded_home_copy, home_is_complete)


class TestFaultInjector(unittest.TestCase):
    """断言①：命名 failpoint，before/after 两相位，可控异常携上下文。"""

    def test_default_fault_carries_context_and_hit(self):
        inj = FaultInjector().register("copy")
        inj.arm("copy", "before")
        with self.assertRaises(FaultInjected) as cm:
            inj.fire("copy", "before", step="tree", dst="/dst")
        e = cm.exception
        self.assertEqual((e.failpoint, e.phase),
                         ("copy", "before"))
        self.assertEqual(e.context, {"step": "tree", "dst": "/dst"})
        self.assertEqual(inj.hits, [("copy", "before", e.context)])

    def test_custom_exception_instance_raised_as_is(self):
        exc = OSError("disk full")
        inj = FaultInjector().register("io").arm("io", "after", exc=exc)
        with self.assertRaises(OSError) as cm:
            inj.fire("io", "after", path="/x")
        self.assertIs(cm.exception, exc)  # 可控异常＝原样抛

    def test_phases_independent_and_unarmed_noop(self):
        inj = FaultInjector().register("fp").arm("fp", "before")
        self.assertIsNone(inj.fire("fp", "after"))  # after 未装填＝no-op
        self.assertEqual(inj.hits, [])
        with self.assertRaises(FaultInjected):
            inj.fire("fp", "before")
        inj.disarm("fp")
        self.assertIsNone(inj.fire("fp", "before"))  # 撤装填后哑火
        self.assertEqual(len(inj.hits), 1)

    def test_unregistered_name_or_phase_rejected(self):
        inj = FaultInjector().register("fp", phases=("before",))
        with self.assertRaises(ValueError):
            inj.fire("ghost", "before")  # 未注册名＝炸（防拼写哑火）
        with self.assertRaises(ValueError):
            inj.arm("fp", "after")  # 未注册相位＝炸


class TestTempAgoraHome(unittest.TestCase):
    """断言②：tmp AGORA_HOME 骨架＋权限可断言＋退出自动清理。"""

    def test_skeleton_permissions_and_credential(self):
        with TempAgoraHome() as h:
            for d in ("state", "state/messages", "wiki", ".agora", "credentials"):
                self.assertTrue((h.path / d).is_dir(), d)
            self.assertTrue(h.permissions_ok())
            p = h.write_credential("ag-1", "tok")
            self.assertEqual(json.loads(p.read_text()), {"token": "tok"})
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(h.state.stat().st_mode & 0o777, DIR_MODE)
            self.assertTrue(h.permissions_ok())
            path = h.path
        self.assertFalse(path.exists())  # ctx 退出自动清理

    def test_addcleanup_cleanup(self):
        h = TempAgoraHome()
        self.addCleanup(h.cleanup)
        self.assertTrue(h.path.is_dir())


class TestCrashSimulation(unittest.TestCase):
    """断言⑥：failpoint 触发后目标不可用且源目录不变。"""

    def setUp(self):
        self.src = TempAgoraHome()
        self.addCleanup(self.src.cleanup)
        self.src.write_credential("ag-1", "tok")
        page = self.src.wiki / "tasks" / "ag-1.md"
        page.parent.mkdir(parents=True)
        page.write_text("# ag-1\n", encoding="utf-8")
        self.before = digest_tree(self.src.path)
        self.inj = FaultInjector().register("home-copy")
        self.dst_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.dst_root, ignore_errors=True))

    def test_before_fault_target_never_created(self):
        self.inj.arm("home-copy", "before")
        dst = self.dst_root / "h1"
        with self.assertRaises(FaultInjected):
            guarded_home_copy(self.inj, "home-copy", self.src.path, dst)
        self.assertFalse(dst.exists())  # 目标不可用＝未生
        self.assertEqual(digest_tree(self.src.path), self.before)  # 源不变
        self.assertEqual(len(self.inj.hits), 1)

    def test_after_fault_target_incomplete_source_intact(self):
        self.inj.arm("home-copy", "after")
        dst = self.dst_root / "h2"
        with self.assertRaises(FaultInjected):
            guarded_home_copy(self.inj, "home-copy", self.src.path, dst)
        self.assertTrue(dst.exists())
        self.assertFalse(home_is_complete(dst))  # 在盘但不完整＝不可用
        self.assertEqual(digest_tree(self.src.path), self.before)

    def test_clean_copy_completes(self):
        dst = guarded_home_copy(self.inj, "home-copy", self.src.path,
                                self.dst_root / "h3")
        self.assertTrue(home_is_complete(dst))
        self.assertEqual(digest_tree(self.src.path), self.before)


if __name__ == "__main__":
    unittest.main()
