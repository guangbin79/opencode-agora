"""Req: F219 — wiki_write 前缀守卫（path 勿带 wiki/ 前缀）。

背景：wiki_write 的 path 以 wiki 根为基，调用方带 wiki/ 前缀传参即双层
嵌套（落 wiki/wiki/…），2026-11-26 与 2026-11-29 三度复发（判例三行见
docs/reqs/entries/F219.md）。守卫＝词法前缀判定（path=="wiki" 或以
"wiki/" 开头，字符串前缀比较不用正则），与 wiki/tasks/ 服务独占前缀
拒绝同款 forbidden 错误面；守卫先于路径 resolve 与任何落盘。只锚 v3 面。

B1 path="wiki/reported.md" → 拒写（403 forbidden；拒因含「勿带 wiki/
   前缀」并指路 wiki 根为基）；裸 "wiki" 同拒；零落盘
B2 path="wiki/tasks/x.md" → 仍拒（双前缀形态）
B3 正常相对 path（probe/x.md）append 与 overwrite 各一侧行为不变（写入
   成功可读回）
B4 path="wikipedia/x.md" → 不受前缀守卫影响（正常写入）
B5 归一化绕过形 "./wiki/x.md"、"probe/../wiki/x.md" → 仍拒（ocr/对抗
   双源收敛 finding：词法判定可被 ./ 与 .. 折叠绕过仍双层嵌套——
   resolve 后落点首段 wiki 同判，与 tasks 守卫同法）
"""
import unittest

from tests.test_v3_server import _Base as V3Base


class TestV3WikiPrefixGuard(V3Base):  # Req: F219（v3 栈：/v3 正名面）
    def _w(self, path, body):
        return self.call("v3/wiki_write", {"path": path, **body}, self.root)

    def _r(self, path):
        return self.call("v3/wiki_read", {"path": path}, self.root)

    def test_b1_wiki_prefix_rejected_no_landing(self):
        st, r = self._w("wiki/reported.md", {"text": "x"})
        self.assertEqual(st, 403)
        self.assertEqual(r["error"]["code"], "forbidden")
        self.assertIn("勿带 wiki/ 前缀", r["error"]["message"])
        self.assertIn("wiki 根为基", r["error"]["message"])
        st, _ = self._w("wiki", {"text": "x"})  # 裸 "wiki"＝首段即命中
        self.assertEqual(st, 403)
        for probe in ("wiki/reported.md", "reported.md"):  # 零落盘
            st, _ = self._r(probe)
            self.assertEqual(st, 404, probe)

    def test_b2_wiki_tasks_double_prefix_still_rejected(self):
        st, r = self._w("wiki/tasks/x.md", {"text": "x"})
        self.assertEqual(st, 403)
        self.assertEqual(r["error"]["code"], "forbidden")

    def test_b3_normal_paths_append_and_overwrite(self):
        st, r = self._w("probe/x.md", {"text": "base\n"})
        self.assertEqual((st, r), (200, {"ok": True}))
        st, r = self._w("probe/x.md", {"text": "added\n", "mode": "append"})
        self.assertEqual((st, r), (200, {"ok": True}))
        st, r = self._r("probe/x.md")
        self.assertEqual((st, r["text"]), (200, "base\nadded\n"))
        st, r = self._w("probe/x.md", {"text": "over\n"})
        self.assertEqual((st, r), (200, {"ok": True}))
        _, r = self._r("probe/x.md")
        self.assertEqual(r["text"], "over\n")

    def test_b4_wikipedia_prefix_not_affected(self):
        st, r = self._w("wikipedia/x.md", {"text": "ok"})
        self.assertEqual((st, r), (200, {"ok": True}))
        st, r = self._r("wikipedia/x.md")
        self.assertEqual((st, r["text"]), (200, "ok"))

    def test_b5_normalization_bypass_forms_rejected(self):  # Req: F219
        for path in ("./wiki/x.md", "probe/../wiki/x.md"):
            st, r = self._w(path, {"text": "x"})
            self.assertEqual((st, r["error"]["code"]), (403, "forbidden"),
                             path)
            self.assertIn("勿带 wiki/ 前缀", r["error"]["message"], path)
        st, _ = self._r("wiki/x.md")  # 零落盘
        self.assertEqual(st, 404)


if __name__ == "__main__":
    unittest.main()
