"""Req: F128 — 契约表征基线（opencode-agora v3 重写 P0-T1）。

零生产码改动：把既有外部/边缘契约钉进 tests/fixtures/v3_contract_golden.json
与 tests/fixtures/v3_envelope.json，断言逐键一致。Req: F218——v2 live 对照
半面（assemble/httpd 真栈、core.msg F125 纯函数、v2 静态 tools/list 对照）
随 v2 栈删除：契约对照面由 test_v3_contracts/test_v3_server/test_v3_v2_adapter
（golden 消费）与 test_v3_mail（F125 渲染锚）承接；此处保留信封 fixture
复算锚（pattern 样本级 Python re 复算，与 shim 侧同语义）。
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENVELOPE = json.loads(
    (ROOT / "tests" / "fixtures" / "v3_envelope.json").read_text(
        encoding="utf-8"))


class TestEnvelopeFixture(unittest.TestCase):
    """断言⑥：信封 fixture 三形态样本结构完整＋pattern 语义可复算。"""

    def test_fixture_structure_complete(self):
        for key in ("patterns", "boot", "credential_pointer",
                    "credential_token_legacy"):
            self.assertIn(key, ENVELOPE)
        prefixes = {e["expect"]["tid"].split("-")[0] for e in ENVELOPE["boot"]}
        self.assertEqual(prefixes, {"ag", "task", "gt"})  # 三前缀齐备
        for s in ENVELOPE["boot"]:
            self.assertEqual(set(s["expect"]), {"tid", "env"})
        for s in ENVELOPE["credential_pointer"]:
            self.assertEqual(set(s["expect"]), {"tid", "file", "legit"})
        for s in ENVELOPE["credential_token_legacy"]:
            self.assertEqual(set(s["expect"]), {"tid", "token"})

    def _search(self, name, text):
        p = ENVELOPE["patterns"][name]
        flags = re.MULTILINE if "m" in p["flags"] else 0
        m = re.search(p["source"], text, flags)
        self.assertIsNotNone(  # 失配即报样本与 pattern，不裸抛 None.group
            m, f"信封样本与 pattern {name} 失配: {text[:60]!r}")
        return m

    def test_patterns_reparse_every_sample(self):
        for s in ENVELOPE["boot"]:  # Python re 与 Bun 同语义样本级复算
            self.assertEqual(self._search("boot_msg", s["text"]).group(1),
                             s["expect"]["tid"])
            self.assertEqual(self._search("boot_env", s["text"]).group(1),
                             s["expect"]["env"])
        home = ENVELOPE["agora_home"]
        for s in ENVELOPE["credential_pointer"]:
            m = self._search("cred_pointer", s["text"])
            self.assertEqual(m.group(1), s["expect"]["tid"])
            self.assertEqual(m.group(2), s["expect"]["file"])
            want = Path(home, "credentials", f"{s['expect']['tid']}.token")
            self.assertEqual(  # 指针 pin＝只认本尊路径（路径投毒拒读）
                s["expect"]["legit"],
                Path(s["expect"]["file"]) == want)
        for s in ENVELOPE["credential_token_legacy"]:
            m = self._search("cred_token_legacy", s["text"])
            self.assertEqual((m.group(1), m.group(2)),
                             (s["expect"]["tid"], s["expect"]["token"]))


if __name__ == "__main__":
    unittest.main()
