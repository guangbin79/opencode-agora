"""F242 agora CLI 编排计划助手 T1：编排单解析与 lint（纯离线）。

extensionless 脚本经 SourceFileLoader 载入直测 parse_sheet/lint_sheet
（test_agora_wait.py 同法）；CLI 壳与退出码走子进程真跑（零服务依赖，
home 只含 wiki/orch——lint 恒离线）。
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)

TAIL = ("开工纪律：动工前先 post(kind=note, body=开工＋一句话计划)；终态纪律：完工必须 post(kind=done, body=<40位完整commit sha>)；"
        "受阻/超权必须 post(kind=question) 停手；done 前先跑评审环重建锚（.review-loop/.last-reviewed==HEAD＋.review-base 链根，F111）")
_HEAD = "| label | repo | paths | model | verify | tid |\n|---|---|---|---|---|---|"
_REL_HEAD = "| a | b | 关系 | 理由 |\n|---|---|---|---|"


def tail(body): return body + "\n" + TAIL


def page(task_rows=(), rel_rows=(), goal_pairs=(), notes=("- 2026-12-04 10:12 裁决 | 示例",), with_block=True):
    """拼一张编排单：块 → （有关系行才出）关系节 → goals → （notes 非 None 才出）留痕；节间空一行。"""
    parts = []
    if with_block:
        parts.append("<!-- orch:begin -->\n" + "\n".join((_HEAD,) + task_rows) + "\n<!-- orch:end -->")
    if rel_rows:
        parts.append("## 关系\n" + "\n".join((_REL_HEAD,) + rel_rows))
    if goal_pairs:
        parts.append("## goals\n" + "\n\n".join(f"### {lb}\n{text}" for lb, text in goal_pairs))
    if notes is not None:
        parts.append("## 留痕\n" + "\n".join(notes))
    return "\n\n".join(parts) + "\n"


def run_cli(args, home, stdin=None, sid=None):  # Req: F242
    env = dict(os.environ, AGORA_HOME=str(home))
    if sid is not None:
        env["OPENCODE_SESSION_ID"] = sid
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                          capture_output=True, text=True, env=env,
                          cwd=ROOT, input=stdin)


ROWS_OK = ("| alpha | RepoA | src/a.cpp; src/a.h | m/flash | scripts/va.sh | - |",
           "| beta | RepoA | docs/b.md | m/flash | pending | - |",
           "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-abc123 |")
RELS_OK = ("| alpha | beta | 独立 | 路径不相交 |",)
GOALS_OK = (("alpha", tail("做 A。")), ("beta", tail("做 B。")), ("gamma", tail("做 C。")))


class TestParse(unittest.TestCase):
    def test_block_rows_relations_goals_notes(self):  # Req: F242
        s = agora.parse_sheet(page(ROWS_OK, RELS_OK, GOALS_OK))
        self.assertEqual((s["has_block"], s["errors"]), (True, []))
        self.assertEqual([t["label"] for t in s["tasks"]], ["alpha", "beta", "gamma"])
        self.assertEqual(s["tasks"][0]["paths"], ["src/a.cpp", "src/a.h"]); self.assertEqual(s["tasks"][2]["paths"], [])
        self.assertEqual((s["tasks"][0]["tid"], s["tasks"][2]["tid"]), ("", "ag-abc123"))
        self.assertEqual(s["relations"], [{"a": "alpha", "b": "beta", "kind": "独立", "reason": "路径不相交"}])
        self.assertEqual(list(s["goals"]), ["alpha", "beta", "gamma"]); self.assertTrue(s["goals"]["alpha"].endswith("F111）"))
        self.assertEqual(s["notes"], ["2026-12-04 10:12 裁决 | 示例"]); self.assertEqual(s["sections"], ["关系", "goals", "留痕"])

    def test_prose_sheet_and_tids(self):  # Req: F242
        s = agora.parse_sheet("# 只有散文\n\n追记：ag-abc123 merged\n")
        self.assertEqual((s["has_block"], s["tasks"], s["relations"], s["goals"]), (False, [], [], {}))
        self.assertEqual(agora.tids_in_text("# x\nag-abc123 和 ag-def456，不是 ag-后续单"), ["ag-abc123", "ag-def456"])

    def test_crlf_bom_spaces_escapes_unicode(self):  # Req: F242
        row = "| alpha | 仓 A | src/甲 b.cpp \\|x  | m/flash | scripts/va.sh  | - |"
        txt = "\ufeff" + page((row,), (), GOALS_OK[:1]).replace("\n", "\r\n")
        s = agora.parse_sheet(txt)
        self.assertEqual(s["errors"], []); t = s["tasks"][0]
        self.assertEqual((t["repo"], t["paths"], t["verify"], t["tid"]), ("仓 A", ["src/甲 b.cpp|x"], "scripts/va.sh", ""))


class TestLint(unittest.TestCase):
    def codes(self, text): return sorted(f["code"] for f in agora.lint_sheet(agora.parse_sheet(text)))

    def test_clean_sheet_no_findings(self):  # Req: F242
        self.assertEqual(agora.lint_sheet(agora.parse_sheet(page(ROWS_OK, RELS_OK, GOALS_OK))), [])

    def test_e1_e2(self):  # Req: F242
        self.assertIn("E1", self.codes(page(with_block=False)))
        dup = ("| alpha | RepoA | - | m | v.sh | - |",) * 2
        self.assertEqual(self.codes(page(dup, (), (("alpha", tail("x")),))).count("E2"), 2)
        self.assertEqual(self.codes(page(ROWS_OK[:1], (), ())).count("E2"), 1)        # 有行无 goal
        self.assertEqual(self.codes(page((), (), (("alpha", tail("x")),))).count("E2"), 1)   # 有 goal 无行

    def test_e3_e4_e13(self):  # Req: F242
        self.assertEqual(self.codes(page(ROWS_OK[:2], ("| alpha | nope | 独立 | ? |",), GOALS_OK[:2])), ["E3"])
        cyc = ("| alpha | beta | 依赖 | ? |", "| beta | alpha | 依赖 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], cyc, GOALS_OK[:2])), ["E4"])
        bad = ("| alpha | beta | 也许 | ? |", "| alpha | alpha | 独立 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], bad, GOALS_OK[:2])), ["E13", "E13"])

    def test_e6_e7_e9(self):  # Req: F242
        row = ("| alpha | RepoA;RepoB | - | - |  | - |",)
        self.assertEqual(self.codes(page(row, (), (("alpha", tail("x")),))), ["E6", "E7", "E9"])
        pend = ("| alpha | RepoA | - | m | pending | - |",)
        self.assertNotIn("E7", self.codes(page(pend, (), (("alpha", tail("x")),))))

    def test_e8_fixed_tail(self):  # Req: F242
        self.assertIn("E8", self.codes(page(ROWS_OK[:1], (), (("alpha", "做 A。"),))))
        self.assertNotIn("E8", self.codes(page(ROWS_OK[:1], (), (("alpha", tail("做 A。").replace("40位完整", "40 位完整")),))))

    def test_e11_e12(self):  # Req: F242
        overlap = ("| alpha | RepoA | src/a.cpp; src/a.h | m/flash | v.sh | - |", "| beta | RepoA | src/a.h | m/flash | v.sh | - |")
        self.assertEqual(self.codes(page(overlap, ("| alpha | beta | 独立 | ? |",), GOALS_OK[:2])), ["E12"])
        self.assertEqual(self.codes(page(ROWS_OK[:1], (), GOALS_OK[:1]) + "## 后加的节\n"), ["E11"])

    def test_e12_cross_repo_and_fence_pairing(self):  # Req: F242：终闸 ocr 修复锚——E12 限同仓对、围栏 1:1 配对、行尾转义管道非围栏
        cross = ("| alpha | RepoA | docs/api.md | m | v.sh | - |", "| beta | RepoB | docs/api.md | m | v.sh | - |")
        self.assertEqual(self.codes(page(cross, ("| alpha | beta | 独立 | 异仓同路径不碰撞 |",), GOALS_OK[:2])), [])
        self.assertIn("E1", self.codes(page(ROWS_OK[:1], (), GOALS_OK[:1]) + "<!-- orch:end -->\n"))
        self.assertIn("E1", self.codes("<!-- orch:end -->\n" + page(ROWS_OK[:1], (), GOALS_OK[:1])))
        s = agora.parse_sheet(page(("| alpha | RepoA | - | m | v.sh | ag-abc123 \\|",), (), GOALS_OK[:1]))
        self.assertEqual((s["errors"], s["tasks"][0]["tid"]), ([], "ag-abc123|"))
        self.assertIn("E2", self.codes(page(("| - | - | - | - | - | - |",) * 2, (), ())))  # 全 "-" 占位行不再是分隔行，照常 lint


class TestLintCli(unittest.TestCase):
    def write(self, clean, bad=None):  # Req: F242：建只含 wiki/orch 的 home（无 service.json、无 root.token），放 p-20261204.md＝clean、bad-20261204.md＝bad（缺省＝有行无 goal 的页）
        d = Path(tempfile.mkdtemp()) / "wiki" / "orch"
        d.mkdir(parents=True)
        (d / "p-20261204.md").write_text(clean, encoding="utf-8")
        (d / "bad-20261204.md").write_text(bad or page(ROWS_OK[:1], (), ()), encoding="utf-8")
        return d.parent.parent

    def test_exit_codes_offline(self):  # Req: F242
        home = self.write(page(ROWS_OK, RELS_OK, GOALS_OK))
        self.assertEqual(run_cli(["orch", "lint", "p-20261204", "--home", str(home)], home).returncode, 0)
        self.assertEqual(run_cli(["orch", "lint", "bad-20261204", "--home", str(home)], home).returncode, 1)
        r = run_cli(["orch", "lint", "nope-20261204", "--home", str(home)], home)
        self.assertEqual((r.returncode, "agora:" in r.stderr), (2, True))

    def test_json_output(self):  # Req: F242
        home = self.write(page(ROWS_OK, RELS_OK, GOALS_OK))
        r = run_cli(["orch", "lint", "bad-20261204", "--home", str(home), "--json"], home)
        self.assertEqual((r.returncode, json.loads(r.stdout)[0]["code"]), (1, "E2"))
