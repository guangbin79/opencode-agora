"""F242 agora CLI 编排计划助手 T1：编排单解析与 lint（纯离线）。

extensionless 脚本经 SourceFileLoader 载入直测 parse_sheet/lint_sheet
（test_agora_wait.py 同法）；CLI 壳与退出码走子进程真跑（零服务依赖，
home 只含 wiki/orch——lint 恒离线）。
"""
import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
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


class WikiStub:
    """最小服务桩（F243）：/v3/wiki_read、/v3/wiki_write（CAS）、/v3/board
    {"task": tid}。pages={"orch/x.md": 文本}；tasks={tid: 任务行}；reqs 记录
    每个请求的 {"path","body","headers"}；stale_hash=True 时 wiki_read 返回
    过期 hash（模拟并发改动）。url() 给 base。"""

    def __init__(self, pages=None, tasks=None):
        self.pages = dict(pages or {})
        self.tasks = dict(tasks or {})
        self.reqs = []
        self.stale_hash = False
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path.lstrip("/")
                outer.reqs.append({"path": path, "body": body, "headers": dict(self.headers)})
                status, obj = outer.route(path, body)
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.srv.server_address[1]

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def route(self, path, body):
        if path in ("wiki_read", "v3/wiki_read"):
            if body["path"] not in self.pages:
                return 404, {"error": "not found"}
            text = self.pages[body["path"]]
            h = hashlib.sha256(text.encode()).hexdigest()
            return 200, {"text": text, "hash": "0" * 64 if self.stale_hash else h}
        if path in ("wiki_write", "v3/wiki_write"):
            cur = self.pages.get(body["path"], "")
            eh = body.get("expected_hash")
            if eh is not None and eh != hashlib.sha256(cur.encode()).hexdigest():
                return 409, {"error": {"code": "conflict", "message": "expected_hash 不匹配"}}
            if body.get("mode") == "append" and body["text"]:
                if cur and not cur.endswith("\n"):
                    cur += "\n"
                self.pages[body["path"]] = cur + body["text"]
            else:
                self.pages[body["path"]] = body["text"]
            return 200, {"ok": True}
        if path in ("board", "v3/board") and body.get("task"):
            if body["task"] not in self.tasks:
                return 404, {"error": "not found"}
            return 200, {"task": self.tasks[body["task"]]}
        return 404, {"error": "not found"}


def mkhome(port, token="tok"):  # Req: F243（test_agora_wait 同形）
    home = Path(tempfile.mkdtemp())
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
    (home / ".agora" / "root.token").write_text(token + "\n")
    return home


def read_sheet(stub, page):  # Req: F243（stub 键带 orch/ 前缀）
    return agora.parse_sheet(stub.pages["orch/" + page + ".md"])


class TestPageEdits(unittest.TestCase):
    def test_upsert_relation(self):  # Req: F243
        txt = page(ROWS_OK[:2], (), GOALS_OK[:2])                       # 没有关系节
        out = agora.upsert_relation(txt, "beta", "独立", "alpha", "路径不相交")
        self.assertEqual(agora.parse_sheet(out)["relations"], [{"a": "alpha", "b": "beta", "kind": "独立", "reason": "路径不相交"}])
        out2 = agora.upsert_relation(out, "alpha", "依赖", "beta", "b 用 a 的接口")
        self.assertEqual(agora.parse_sheet(out2)["relations"], [{"a": "alpha", "b": "beta", "kind": "依赖", "reason": "b 用 a 的接口"}])
        out3 = agora.upsert_relation(out2, "alpha", "依赖", "beta", "路径 src/a|b")
        self.assertEqual(agora.parse_sheet(out3)["relations"][0]["reason"], "路径 src/a|b")  # R2 C-S2：字面管道转义往返
        ab = page(("| a | R | - | m | v.sh | - |", "| b | R | - | m | v.sh | - |"),
                  (), (("a", tail("x")), ("b", tail("y"))))
        out4 = agora.upsert_relation(ab, "a", "依赖", "b", "?")
        self.assertEqual(len(agora.parse_sheet(out4)["relations"]), 1)  # R3 ocr：a/b 对勿删表头行

    def test_set_tid(self):  # Req: F243
        out = agora.set_tid(page(ROWS_OK, RELS_OK, GOALS_OK), "alpha", "ag-111111")
        self.assertEqual([t["tid"] for t in agora.parse_sheet(out)["tasks"]], ["ag-111111", "", "ag-abc123"])
        hdr = page(("| label | RepoX | - | m | v.sh | - |",), (), (("label", tail("x")),))
        out = agora.set_tid(hdr, "label", "ag-999999")  # R2 B-F1：任务恰名 label 勿写进表头行
        self.assertEqual([t["tid"] for t in agora.parse_sheet(out)["tasks"]], ["ag-999999"])
        with self.assertRaises(ValueError):
            agora.set_tid(out, "nope", "ag-222222")

    def test_with_note_payload_and_e11_guard(self):  # Req: F243
        line = agora.note_line("裁决", "采纳评审#1", 1796350320)        # 2026-12-04 10:12 本地时间
        self.assertEqual(line, "- 2026-12-04 10:12 裁决 | 采纳评审#1")
        self.assertEqual(agora.with_note(page(ROWS_OK[:1], (), GOALS_OK[:1]), line), line + "\n")
        bare = page(ROWS_OK[:1], (), GOALS_OK[:1], notes=None)
        self.assertEqual(agora.with_note(bare, line), "\n## 留痕\n" + line + "\n")
        self.assertEqual(agora.with_note("# 散文单\nag-abc123", line), "\n" + line + "\n")
        with self.assertRaises(ValueError):
            agora.with_note(bare + "## 后加的节\n", line)


class TestWriteCli(unittest.TestCase):
    def setUp(self):
        self.stub = WikiStub()
        self.home = mkhome(self.stub.port)
        self.addCleanup(self.stub.srv.server_close)  # R2 B-F2：监听 socket 用毕即释

    def writes(self):
        return [q for q in self.stub.reqs if q["path"] == "v3/wiki_write"]

    def test_new_rejects_bad_topic_date_title(self):  # Req: F243（R2 C-S1/S3：页名面校验；R3 ocr：日历/会话 id）
        self.assertEqual(run_cli(["orch", "new", "../x", "--date", "20261204"], self.home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "2026-12-04"], self.home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20269999"], self.home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20261204", "--title", "a\n## 留痕"], self.home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20261204"], self.home, sid="ses\nx").returncode, 2)
        self.assertFalse(self.writes())

    def test_new_skeleton_and_refuse_existing(self):  # Req: F243
        r = run_cli(["orch", "new", "demo", "--title", "演示", "--date", "20261204"], self.home)
        self.assertEqual((r.returncode, self.stub.pages["orch/demo-20261204.md"].rstrip().endswith("## 留痕")), (0, True))
        w = self.writes()[0]["body"]
        self.assertEqual((w["mode"], w["expected_hash"]), ("overwrite", agora._EMPTY_SHA))
        self.assertEqual(run_cli(["orch", "new", "demo", "--date", "20261204"], self.home).returncode, 2)
        self.assertEqual(len(self.writes()), 1)

    def test_new_from_stdin_lint_gate(self):  # Req: F243
        ok = run_cli(["orch", "new", "demo", "--from", "-"], self.home, stdin=page(ROWS_OK[:1], (), GOALS_OK[:1]))
        self.assertEqual(ok.returncode, 0)
        bad = run_cli(["orch", "new", "bad", "--from", "-"], self.home, stdin=page(ROWS_OK[:1], (), ()))
        self.assertEqual((bad.returncode, "orch/bad" in " ".join(self.stub.pages)), (1, False))

    def test_relate_single_and_batch(self):  # Req: F243
        self.stub.pages["orch/p.md"] = page(ROWS_OK[:2], (), GOALS_OK[:2])
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "依赖", "beta", "b 用 a"], self.home).returncode, 0)
        r = run_cli(["orch", "relate", "p", "--from", "-"], self.home, stdin="alpha | 串行 | beta | 改同一文件\n")
        self.assertEqual((r.returncode, [x["kind"] for x in read_sheet(self.stub, "p")["relations"]]), (0, ["串行"]))
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "也许", "beta"], self.home).returncode, 2)
        n = len(self.writes())
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "依赖", "beta", "两\n行"], self.home).returncode, 2)  # R2 C-W2：换行拒写
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "依赖", "nope", "?"], self.home).returncode, 2)      # R3 ocr：E3 先验
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "依赖", "alpha", "?"], self.home).returncode, 2)     # R3 ocr：自环先验
        self.assertEqual(run_cli(["orch", "relate", "p", "alpha", "依赖", "beta", "?", "--from", "file"], self.home).returncode, 2)  # R3 ocr：伪造 --from
        self.assertEqual(len(self.writes()), n)

    def test_bind_precheck_cas_and_exit3(self):  # Req: F243
        self.stub.pages["orch/p.md"] = page(ROWS_OK, RELS_OK, GOALS_OK)
        self.stub.tasks = {"ag-111111": {"state": "todo", "project_dir": "/x/RepoA"},
                           "ag-333333": {"state": "todo", "project_dir": "/x/Other"}}
        r = run_cli(["orch", "bind", "p", "alpha=ag-111111", "gamma=ag-333333"], self.home)
        self.assertEqual((r.returncode, self.writes()), (2, []))          # gamma 的仓不符：一个都不写
        self.stub.stale_hash = True
        self.assertEqual(run_cli(["orch", "bind", "p", "alpha=ag-111111"], self.home).returncode, 2)
        self.assertEqual(read_sheet(self.stub, "p")["tasks"][0]["tid"], "")
        self.stub.stale_hash = False
        self.stub.pages["orch/p.md"] = page(ROWS_OK[:1], (), ())            # gamma 行之外：alpha 缺 goal（E2）
        r = run_cli(["orch", "bind", "p", "alpha=ag-111111"], self.home)
        self.assertEqual((r.returncode, read_sheet(self.stub, "p")["tasks"][0]["tid"]), (3, "ag-111111"))

    def test_note_append(self):  # Req: F243
        self.stub.pages["orch/p.md"] = page(ROWS_OK[:1], (), GOALS_OK[:1])
        r = run_cli(["orch", "note", "p", "--type", "偏离", "改由 b 先做"], self.home)
        self.assertEqual((r.returncode, self.stub.pages["orch/p.md"].endswith("| 改由 b 先做\n")), (0, True))
        self.assertEqual((self.writes()[0]["body"]["mode"], "expected_hash" in self.writes()[0]["body"]), ("append", True))
        n = len(self.writes())
        self.assertEqual(run_cli(["orch", "note", "p", "--type", "偏离", "a\n- 伪造行"], self.home).returncode, 2)  # R2 C-W1：换行拒写
        self.assertEqual(len(self.writes()), n)

    def test_orch_family_never_writes_ledger_and_missing_dirs(self):  # Req: F243
        self.stub.pages["orch/p.md"] = page(ROWS_OK[:1], (), GOALS_OK[:1])
        for args in (["new", "x", "--date", "20261204"], ["relate", "p", "alpha", "独立", "alpha", "自环"], ["bind", "p", "alpha=ag-111111"],
                     ["note", "p", "--type", "偏离", "x"], ["note", "../x", "--type", "偏离", "x"]):
            run_cli(["orch", *args], self.home)
        self.assertFalse([q for q in self.stub.reqs if q["path"].startswith("v3/task")])
        empty = Path(tempfile.mkdtemp())                                   # 没有 wiki/ 与 view/
        r = run_cli(["orch", "note", "p", "--type", "偏离", "x"], empty)
        self.assertEqual((r.returncode, "Traceback" in r.stderr), (2, False))
