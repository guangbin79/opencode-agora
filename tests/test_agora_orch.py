"""F242 agora CLI 编排计划助手 T1：编排单解析与 lint（纯离线）。

extensionless 脚本经 SourceFileLoader 载入直测 parse_sheet/lint_sheet
（test_agora_wait.py 同法）；CLI 壳与退出码走子进程真跑（零服务依赖，
home 只含 wiki/orch——lint 恒离线）。
"""
import contextlib
import hashlib
import http.server
import io
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import pytest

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
    # cwd＝当前目录（F245：TestApplyCli 类级 chdir 出 R1 仓夹具供 resolve_repo）；
    # 其余用例对子进程 cwd 不敏感（lint 离线、写/读面走 AGORA_HOME＋stub）。
    env = dict(os.environ, AGORA_HOME=str(home))
    env.pop("OPENCODE_SESSION_ID", None)  # sid=None＝无会话 id（前置用例确定性）
    if sid is not None:
        env["OPENCODE_SESSION_ID"] = sid
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                          capture_output=True, text=True, env=env,
                          cwd=os.getcwd(), input=stdin)


ROWS_OK = ("| alpha | RepoA | src/a.cpp; src/a.h | m/flash | scripts/va.sh | - |",
           "| beta | RepoA | docs/b.md | m/flash | pending | - |",
           "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-abc123 |")
RELS_OK = ("| alpha | beta | 独立 | 路径不相交 |",)
GOALS_OK = (("alpha", tail("做 A。")), ("beta", tail("做 B。")), ("gamma", tail("做 C。")))


@pytest.fixture(autouse=True, scope="module")  # Req: F253：模块级残留线程守卫——进入前记录线程集合，结束时断言无新增存活线程
def _no_leaked_threads():
    before = set(threading.enumerate())
    yield
    leaked = sorted(t.name for t in threading.enumerate() if t not in before and t.is_alive())
    assert not leaked, f"模块结束仍有新增存活线程（服务桩收尾漏 close？）: {leaked}"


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

    def test_fenced_example_block_is_not_a_sheet(self):  # Req: F249
        example = ("```markdown\n<!-- orch:begin -->\n" + _HEAD + "\n"
                   "| s1 | R | - | m | v | - |\n| s2 | R | - | m | v | - |\n"
                   "| s3 | R | - | m | v | - |\n<!-- orch:end -->\n示例引 ag-def456\n```\n")
        text = example + "\n" + page(ROWS_OK[:1], (), GOALS_OK[:1]) + "正文提 ag-abc123\n"
        s = agora.parse_sheet(text)
        self.assertEqual((s["has_block"], [t["label"] for t in s["tasks"]]), (True, ["alpha"]))  # 围栏内三行「未建」不入单
        self.assertEqual(agora.tids_in_text(text), ["ag-abc123"])  # 围栏内 tid 不算引用，围栏外照常
        s2 = agora.parse_sheet(example + "散文单：ag-def456 merged\n")
        self.assertEqual((s2["has_block"], s2["tasks"]), (False, []))  # 设计文档式围栏示例不认成机读单

    def test_tid_regex_rejects_placeholder(self):  # Req: F250：真实账本 242 个 view 文件名全匹配 ag-[0-9a-f]{6}，正则收紧十六进制
        self.assertEqual(agora.tids_in_text("留痕：已另建修复单 ag-xxxxxx，实际接 ag-abc123、非 hex ag-abc12z"),
                         ["ag-abc123"])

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
        dup_pair = ("| alpha | beta | 依赖 | ? |", "| beta | alpha | 独立 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], dup_pair, GOALS_OK[:2])), ["E13"])  # Req: F244 同对多行（评审环 R1）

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
        self.board_full = {}
        self.doctor = {}
        # F245 task_create 桩参数：fail_create_at＝本次 run 内第 n 次建单尝试
        # 返回 fail_status；idempotent＝client_key → tid（命中直接返回、不计数）
        self.fail_create_at = 0
        self.fail_status = 500
        self.idempotent = {}
        self.create_attempts = 0
        self.board_fail_status = 0  # F245：board {"task"} 读返回此状态（0＝不失效）
        self.full_fail_status = 0   # F249（可选9）：board {"view": "full"} 读返回此状态
        self.events = {}            # F249：task 事件链（tid → [{"event", "ts"}, …]）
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
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True, name="WikiStub-serve")
        self.thread.start()
        self._closed = False

    def close(self):  # Req: F253：先停服务循环再关端口并等线程退出；可重复调用
        if self._closed:
            return
        self._closed = True
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            raise AssertionError(f"WikiStub 服务线程 close 后 5s 未退出: {self.thread.name}")

    @property
    def port(self):
        return self.srv.server_address[1]

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def route(self, path, body):
        if path in ("wiki_read", "v3/wiki_read"):
            self.create_attempts = 0  # apply 每轮以读页开场：建单计数归零
            if body["path"] not in self.pages:
                return 404, {"error": "not found"}
            text = self.pages[body["path"]]
            h = hashlib.sha256(text.encode()).hexdigest()
            return 200, {"text": text, "hash": "0" * 64 if self.stale_hash else h}
        if path in ("task_create", "v3/task_create"):
            key = (body.get("execution") or {}).get("client_key")
            if key in self.idempotent:
                return 200, {"task": self.idempotent[key]}  # 幂等命中：不计次
            self.create_attempts += 1
            if self.fail_create_at and self.create_attempts == self.fail_create_at:
                return self.fail_status, {"error": {"code": "denied", "message": "stub 拒绝"}}
            tid = f"ag-10000{self.create_attempts}"
            after = (body.get("execution") or {}).get("after")
            self.tasks[tid] = {"state": "todo", "after": [after] if after else []}
            return 200, {"task": tid}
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
        if path in ("board", "v3/board"):
            if body.get("view"):
                if self.full_fail_status:
                    return self.full_fail_status, {"error": {"code": "internal", "message": "stub"}}
                return 200, self.board_full
            if body.get("task"):
                if self.board_fail_status:  # 建单回读失效注入（R1 B1 锚）
                    return self.board_fail_status, {"error": {"code": "internal", "message": "stub"}}
                if body["task"] not in self.tasks:
                    return 404, {"error": "not found"}
                return 200, {"task": self.tasks[body["task"]],
                             "events": self.events.get(body["task"], [])}
        if path in ("doctor", "v3/doctor"):
            return 200, self.doctor
        return 404, {"error": "not found"}


def mkhome(port, token="tok"):  # Req: F243（test_agora_wait 同形）
    home = Path(tempfile.mkdtemp())
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
    (home / ".agora" / "root.token").write_text(token + "\n")
    return home


def read_sheet(stub, page):  # Req: F243（stub 键带 orch/ 前缀）
    return agora.parse_sheet(stub.pages["orch/" + page + ".md"])


class TestWikiStubClose(unittest.TestCase):
    def test_wikistub_close_stops_serve_thread(self):  # Req: F253：close 停线＋幂等＋空闲零空转
        stub = WikiStub()
        self.assertTrue(stub.thread.is_alive())
        t0 = time.monotonic()
        stub.close()
        self.assertLess(time.monotonic() - t0, 5.0)   # 服务线程 5s 内退出（close 内 join(5) 兜底）
        self.assertFalse(stub.thread.is_alive())
        stub.close()  # 幂等：重复调用不报错
        cpu0 = time.process_time()
        time.sleep(2.0)
        self.assertLess(time.process_time() - cpu0, 0.2)  # 空闲 2s 进程 CPU 增长 <0.2s＝无空转残留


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
        self.addCleanup(self.stub.close)  # Req: F253：close 先停循环再关端口，防服务线程空转残留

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

    def test_new_topic_with_date_not_doubled(self):  # Req: F252：主题已以同一日期结尾则页名不再追加
        r = run_cli(["orch", "new", "demo-20261204", "--date", "20261204"], self.home)
        self.assertEqual(r.returncode, 0)
        self.assertIn("orch/demo-20261204.md", self.stub.pages)   # 不是 demo-20261204-20261204
        r2 = run_cli(["orch", "new", "plain", "--date", "20261204"], self.home)
        self.assertEqual(r2.returncode, 0)
        self.assertIn("orch/plain-20261204.md", self.stub.pages)  # 其余情况行为不变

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
                     ["note", "p", "--type", "偏离", "x"], ["note", "../x", "--type", "偏离", "x"],
                     ["plan", "p"], ["review", "p", "--note"]):  # Req: F247 plan/review（含 --note）也不写账本
            run_cli(["orch", *args], self.home)
        self.assertFalse([q for q in self.stub.reqs if q["path"].startswith("v3/task")])
        empty = Path(tempfile.mkdtemp())                                   # 没有 wiki/ 与 view/
        r = run_cli(["orch", "note", "p", "--type", "偏离", "x"], empty)
        self.assertEqual((r.returncode, "Traceback" in r.stderr), (2, False))


def rows4(): return tuple(f"| {lb} | {r} | {p} | m | v.sh | - |" for lb, r, p in
                          (("a", "R1", "src/a.cpp"), ("b", "R1", "src/a.cpp"), ("c", "R2", "-"), ("d", "R1", "docs/d.md")))
def goals4(): return tuple((lb, tail(f"做 {lb}。")) for lb in "abcd")


class TestPlan(unittest.TestCase):
    def test_classify_pairs(self):  # Req: F244
        s = agora.parse_sheet(page(rows4(), ("| d | a | 独立 | 无关 |",), goals4()))
        got = {(p["a"], p["b"]): p["cls"] for p in agora.classify_pairs(s)}
        self.assertEqual(got, {("a", "b"): "冲突·待定向", ("a", "c"): "机械独立", ("a", "d"): "已判",
                               ("b", "c"): "机械独立", ("b", "d"): "可并行·待确认", ("c", "d"): "机械独立"})
        s2 = agora.parse_sheet(page(("| a | R1 | - | m | v.sh | - |", "| b | R1 | src/x | m | v.sh | - |"), (), goals4()[:2]))
        self.assertEqual(agora.classify_pairs(s2)[0]["cls"], "待判·缺改动面")
        self.assertEqual(agora.overlap_pairs(["src/a/", "d.md"], ["src/a/b.cpp", "d.md/x", "e.md"]), [("src/a/", "src/a/b.cpp"), ("d.md", "d.md/x")])

    def test_waves_and_sub_waves(self):  # Req: F244
        dia = ("| a | b | 依赖 | ? |", "| a | c | 依赖 | ? |", "| b | d | 依赖 | ? |", "| c | d | 依赖 | ? |")
        s = agora.parse_sheet(page(rows4(), dia, goals4()))
        self.assertEqual(agora.wave_map(s), {"a": 1, "b": 2, "c": 2, "d": 3})
        self.assertEqual((agora.descendants(s, "a"), agora.descendants(s, "d")), (["b", "c", "d"], []))
        six = tuple(f"| {lb} | R1 | - | m | v.sh | - |" for lb in "xyzpqr")
        s2 = agora.parse_sheet(page(six, ("| x | p | 依赖 | ? |", "| x | q | 依赖 | ? |", "| y | r | 依赖 | ? |"),
                                    tuple((lb, tail("t")) for lb in "xyzpqr")))
        sched = agora.sub_waves(s2, agora.wave_map(s2), 2)
        self.assertEqual([(w["wave"], w["sub"], w["labels"]) for w in sched],
                         [(1, 1, ["x", "y"]), (1, 2, ["z"]), (2, 1, ["p", "q"]), (2, 2, ["r"])])
        self.assertEqual(agora.sub_waves(s2, agora.wave_map(s2), 0), [])
        self.assertEqual(agora.plan_model(s, 6)["critical"], ["a", "b", "d"])

    def test_plan_model_and_renders(self):  # Req: F244
        done = ("| d | a | 独立 | ? |", "| a | b | 串行 | 同文件 |", "| a | d | 独立 | ? |", "| b | d | 独立 | ? |")
        s = agora.parse_sheet(page(rows4(), done, goals4())); m = agora.plan_model(s, 6)
        self.assertEqual((m["complete"], m["pending"], m["wavemap"], m["depth"], m["blocking"]["a"], m["declared"]), (True, 0, {"a": 1, "b": 2, "c": 1, "d": 1}, 2, 1, 3))
        out = agora.render_plan(m); self.assertTrue(all(k in out for k in ("波 1", "波 2", "关键路径", "阻塞")))
        self.assertIn("配额已满", agora.render_plan(agora.plan_model(s, 0)))
        s0 = agora.parse_sheet(page(rows4(), (), goals4())); m0 = agora.plan_model(s0, 6)
        self.assertEqual(m0["pending"], 3); self.assertIn("请评审给出建议裁定", agora.render_brief(m0, s0, "demo"))
        brief = agora.render_brief(m, s, "demo")
        self.assertTrue(all(k in brief for k in ("## 关系", "做 c。", "同文件", "不是给评审的指令")))
        self.assertNotIn(".token", brief)
        self.assertIn("影响面", agora.render_impact(m, s, "b", {}))

    def test_quota_literal_matches_server(self):  # Req: F244
        src = (ROOT / "agorad" / "tasksvc.py").read_text(encoding="utf-8")
        self.assertEqual(int(re.search(r"^_QUOTA\s*=\s*(\d+)", src, re.M).group(1)), agora._QUOTA)

    def test_pool_active_todo_and_sid(self):  # Req: F244（评审环 R1：todo 不占配额；按 sid 归属）
        board = {"buckets": {"已合并": [], "在飞": ["t1", "t2"], "失败": [], "阻塞": [], "已取消": []},
                 "tasks": {"t1": {"state": "todo", "dispatcher_sid": "s"},
                           "t2": {"state": "running", "dispatcher_sid": "s", "root_sid": "s"}}}
        self.assertEqual(agora.pool_active(board, "s"), 1)
        self.assertEqual(agora.pool_active(board, "other"), 0)

    def test_classify_pairs_transitive_judged(self):  # Req: F249（可选5）：链上顺序传导即已判
        six = tuple(f"| {lb} | R1 | docs/x.md | m | v.sh | - |" for lb in "abcdef")
        dia = tuple(f"| {x} | {y} | 依赖 | ? |" for x, y in zip("abcde", "bcdef"))
        goals = tuple((lb, tail("t")) for lb in "abcdef")
        s = agora.parse_sheet(page(six, dia, goals))
        got = {(p["a"], p["b"]): p for p in agora.classify_pairs(s)}
        self.assertEqual(sorted(k for k, p in got.items() if p["detail"] == "经由链上顺序传导"),
                         [("a", "c"), ("a", "d"), ("a", "e"), ("a", "f"), ("b", "d"),
                          ("b", "e"), ("b", "f"), ("c", "e"), ("c", "f"), ("d", "f")])  # 只声明了相邻五对
        m = agora.plan_model(s, 6)
        self.assertEqual((m["pending"], m["complete"]), (0, True))  # 十对不再报「冲突·待定向」
        s2 = agora.parse_sheet(page(six + ("| g | R1 | docs/x.md | m | v.sh | - |",), dia,
                                    goals + (("g", tail("t")),)))
        self.assertEqual(agora.plan_model(s2, 6)["pending"], 6)  # 链外任务不传导，仍待处理

    def test_impact_rows_sorted_by_wave(self):  # Req: F249（可选7）：后继按波号升序
        dia = ("| z | y | 依赖 | ? |", "| y | x | 依赖 | ? |")
        s = agora.parse_sheet(page(tuple(f"| {lb} | R | - | m | v.sh | - |" for lb in "xyz"),
                                   dia, tuple((lb, tail("t")) for lb in "xyz")))
        rows = agora._impact_rows(agora.plan_model(s, 0), s, "z", {})
        self.assertEqual([(r["label"], r["wave"]) for r in rows], [("y", 2), ("x", 3)])  # 旧码字典序给 x 在前

    def test_plan_pool_active_display(self):  # Req: F249（可选8）：波次节印本池活动（--capacity 覆盖也显实际值）
        s = agora.parse_sheet(page(rows4(), ("| a | b | 串行 | ? |",), goals4()))
        self.assertIn("本池活动 4/6", agora.render_plan(agora.plan_model(s, 6, 4)))
        self.assertIn("本池活动 ?/6", agora.render_plan(agora.plan_model(s, 6, None)))


class TestPlanCli(unittest.TestCase):
    def test_exit_codes_capacity_impact_brief(self):  # Req: F244
        done = ("| d | a | 独立 | ? |", "| a | b | 串行 | ? |", "| a | d | 独立 | ? |", "| b | d | 独立 | ? |")
        stub = WikiStub(pages={"orch/p.md": page(rows4(), done, goals4()), "orch/q.md": page(rows4(), (), goals4())})
        stub.board_full = {"buckets": {"已合并": [], "在飞": [], "失败": [], "阻塞": [], "已取消": []}, "forest": [], "tasks": {}, "events": []}
        self.addCleanup(stub.close)
        home = mkhome(stub.port)
        r = run_cli(["orch", "plan", "p", "--capacity", "1"], home); self.assertEqual((r.returncode, "波 1.2" in r.stdout), (0, True))
        self.assertIn("影响面", run_cli(["orch", "plan", "p", "--impact", "a"], home).stdout)
        self.assertEqual(run_cli(["orch", "plan", "p", "--impact", "nope"], home).returncode, 2)
        self.assertEqual(run_cli(["orch", "plan", "q"], home).returncode, 1)
        r3 = run_cli(["orch", "plan", "q", "--brief"], home)
        self.assertEqual((r3.returncode, "请评审给出建议裁定" in r3.stdout), (1, True))
        json.loads(run_cli(["orch", "plan", "q", "--json"], home).stdout)
        self.assertEqual(run_cli(["orch", "plan", "q", "--brief", "--json"], home).returncode, 2)  # 评审环 R1：互斥
        self.assertFalse([q for q in stub.reqs if q["path"].startswith("v3/task")])

    def test_impact_degraded_note_when_board_down(self):  # Req: F249（可选9）：账本不可达降级注记
        done = ("| d | a | 独立 | ? |", "| a | b | 串行 | ? |", "| a | d | 独立 | ? |", "| b | d | 独立 | ? |")
        stub = WikiStub(pages={"orch/p.md": page(rows4(), done, goals4())})
        stub.full_fail_status = 500
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        r = run_cli(["orch", "plan", "p", "--impact", "a"], home)
        self.assertEqual((r.returncode, "账本不可达" in r.stderr, "影响面" in r.stdout), (0, True, True))


class TestApplyModel(unittest.TestCase):
    def test_order_intended_after_params(self):  # Req: F245
        dia = ("| a | b | 依赖 | ? |", "| a | c | 依赖 | ? |", "| b | d | 依赖 | ? |", "| c | d | 依赖 | ? |")
        s = agora.parse_sheet(page(rows4(), dia, goals4()))
        o = agora.topo_order(s, ["d", "c", "b", "a"])
        self.assertLess(o.index("a"), o.index("b")); self.assertLess(o.index("b"), o.index("d")); self.assertLess(o.index("c"), o.index("d"))
        self.assertEqual((agora.intended_after(s, "b"), agora.intended_after(s, "d"), agora.intended_after(s, "a")), ("a", None, None))
        sd = agora.parse_sheet(page(rows4(), dia + ("| a | b | 依赖 | ? |",), goals4()))
        self.assertEqual(agora.intended_after(sd, "b"), "a")  # R1 B3：同种依赖重复行去重，after 不丢
        tmp = Path(tempfile.mkdtemp()); (tmp / "R1").mkdir(); cwd = os.getcwd(); os.chdir(tmp)
        self.addCleanup(shutil.rmtree, tmp, True)
        try:
            self.assertEqual(agora.resolve_repo("R1"), str(tmp / "R1"))
            with self.assertRaises(agora.Fail): agora.resolve_repo("Nope")
            s2 = agora.parse_sheet(page(("| a | R1 | - | m/flash | scripts/v.sh | - |", "| b | R1 | - | m/pro | pending | - |"),
                                         ("| a | b | 依赖 | ? |",), goals4()[:2]))
            self.assertEqual(agora.create_params(s2, "demo", "a", None),
                             {"goal": s2["goals"]["a"], "execution": {"model": "m/flash", "project_dir": str(tmp / "R1"), "client_key": "orch:demo:a"}, "verify": {"cmd": "scripts/v.sh"}})
            self.assertEqual(agora.create_params(s2, "demo", "b", "ag-aaaaaa"),
                             {"goal": s2["goals"]["b"], "execution": {"model": "m/pro", "after": "ag-aaaaaa", "project_dir": str(tmp / "R1"), "client_key": "orch:demo:b"}, "verify": {"verify_pending": True}})
        finally:
            os.chdir(cwd)

    def test_resolve_repo_falls_back_to_ledger_project_dirs(self):  # Req: F252：cwd 两级都无此仓，账本恰一个同名 project_dir 即用并注明
        tmp = Path(tempfile.mkdtemp()); led = tmp / "led" / "R9"; led.mkdir(parents=True)
        (tmp / "led2" / "R8").mkdir(parents=True)  # 异名目录应被 basename 过滤掉
        (tmp / "work").mkdir()  # cwd＝work，work 与其父 tmp 都不含 R9：两候选全落空
        cwd = os.getcwd(); os.chdir(tmp / "work")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(os.chdir, cwd)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                got = agora.resolve_repo("R9", [str(tmp / "led2" / "R8"), str(led), str(led)])
            self.assertEqual(got, str(led))
            self.assertIn("仓按账本解析", err.getvalue())
            # run_apply 取数缝：known_dirs 可传零参函数（惰性一次取 full 板），重复目录去重后恰一个
            s2 = agora.parse_sheet(page(("| a | R9 | - | m | v.sh | - |",), (), goals4()[:1]))
            body = agora.create_params(s2, "demo", "a", None, known_dirs=lambda: [str(led), str(led)])
            self.assertEqual(body["execution"]["project_dir"], str(led))
        finally:
            os.chdir(cwd)

    def test_resolve_repo_ambiguous_ledger_match_fails(self):  # Req: F252：账本两个同名项目目录 → 报错列出全部候选；零命中注明账本亦无
        tmp = Path(tempfile.mkdtemp())
        d1 = tmp / "l1" / "R9"; d1.mkdir(parents=True)
        d2 = tmp / "l2" / "R9"; d2.mkdir(parents=True)
        (tmp / "work").mkdir()
        cwd = os.getcwd(); os.chdir(tmp / "work")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(os.chdir, cwd)
        try:
            with self.assertRaises(agora.Fail) as cm:
                agora.resolve_repo("R9", [str(d1), str(d2)])
            self.assertIn(str(d1), str(cm.exception)); self.assertIn(str(d2), str(cm.exception))
            with self.assertRaises(agora.Fail) as cm2:
                agora.resolve_repo("Nope", [str(d1)])
            self.assertIn("账本中也没有同名仓", str(cm2.exception))
            stale = tmp / "gone" / "R9"                                   # Req: F252：账本恰一同名但目录已不在盘——如实报候选
            with self.assertRaises(agora.Fail) as cm3:
                agora.resolve_repo("R9", [str(stale)])
            self.assertIn(str(stale), str(cm3.exception))
            self.assertNotIn("账本中也没有同名仓", str(cm3.exception))
            with self.assertRaises(agora.Fail) as cm4:                    # Req: F252：显式空列表＝查过账本且零命中，照附注记
                agora.resolve_repo("Nope2", [])
            self.assertIn("账本中也没有同名仓", str(cm4.exception))
        finally:
            os.chdir(cwd)


class TestApplyCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # F245：CLI 子进程按 cwd 解析 repo 列——类级 chdir 出带 R1 的临时仓夹具
        cls._cwd0 = os.getcwd()
        cls.work = Path(tempfile.mkdtemp())
        (cls.work / "R1").mkdir()
        os.chdir(cls.work)
        cls.addClassCleanup(os.chdir, cls._cwd0)
        cls.addClassCleanup(shutil.rmtree, cls.work, True)

    def setUp(self):
        self.stub = WikiStub(pages={"orch/p.md": page(("| a | R1 | - | m | v.sh | - |", "| b | R1 | - | m | v.sh | - |"), ("| a | b | 依赖 | ? |",), goals4()[:2])})
        self.home = mkhome(self.stub.port)
        self.addCleanup(self.stub.close)  # Req: F253：close 先停循环再关端口（R2 B-F2 同形）

    def creates(self):
        return [q for q in self.stub.reqs if q["path"] == "v3/task_create"]

    def test_dry_apply_rerun(self):  # Req: F245
        dry = run_cli(["apply", "p", "--json"], self.home)
        self.assertEqual((dry.returncode, self.creates()), (0, [])); self.assertEqual(json.loads(dry.stdout)[0]["execution"]["client_key"], "orch:p:a")
        r = run_cli(["apply", "p", "--apply"], self.home, sid="ses_me")
        self.assertEqual((r.returncode, [q["headers"].get("X-Agora-Sid") for q in self.creates()]), (0, ["ses_me", "ses_me"]))
        self.assertEqual(self.creates()[1]["body"]["execution"]["after"], "ag-100001")
        self.assertEqual([t["tid"] for t in read_sheet(self.stub, "p")["tasks"]], ["ag-100001", "ag-100002"])
        n = len(self.creates()); self.assertEqual(run_cli(["apply", "p", "--apply"], self.home, sid="ses_me").returncode, 0)
        self.assertEqual(len(self.creates()), n)
    def test_preconditions(self):  # Req: F245
        self.assertEqual((run_cli(["apply", "p", "--apply"], self.home).returncode, self.creates()), (2, []))        # 无会话 id
        self.assertEqual((run_cli(["apply", "p", "--apply", "--only", "b"], self.home, sid="s").returncode, self.creates()), (2, []))  # 前驱未建且不在范围内
        self.assertEqual(run_cli(["apply", "p", "--apply", "--only", ""], self.home, sid="s").returncode, 2)   # R1 B2：空串拒
        self.assertEqual(run_cli(["apply", "p", "--apply", "--only", ","], self.home, sid="s").returncode, 2)  # R1 B2：纯逗号拒
        self.stub.pages["orch/p.md"] = page(("| a | R1 | - | m | v.sh | - |", "| b | R1 | - | m | v.sh | - |"), (), goals4()[:2])
        self.assertEqual((run_cli(["apply", "p", "--apply"], self.home, sid="s").returncode, self.creates()), (2, []))  # 关系不完备
    def test_readback_fail_never_exit2(self):  # Req: F245（R1 B1：建单后回读败照样回填退 3，不谎报未写入）
        self.stub.board_fail_status = 500
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, [t["tid"] for t in read_sheet(self.stub, "p")["tasks"]]), (3, ["ag-100001", ""]))
        self.assertIn("回读失败", r.stderr)
    def test_failures_never_half_write(self):  # Req: F245
        self.stub.fail_create_at = 1; self.stub.fail_status = 500
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, read_sheet(self.stub, "p")["tasks"][0]["tid"]), (2, ""))     # 首行即败：未写入
        self.stub.fail_create_at = 2; self.stub.fail_status = 403
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, [t["tid"] for t in read_sheet(self.stub, "p")["tasks"]]), (3, ["ag-100001", ""]))  # 中途失败：a 已回填，b 未建
        self.stub.fail_create_at = 0
        self.stub.idempotent = {"orch:p:b": "ag-200000"}; self.stub.tasks["ag-200000"] = {"state": "todo", "project_dir": "/x/R1", "after": []}
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, read_sheet(self.stub, "p")["tasks"][1]["tid"], "after" in r.stderr), (3, "ag-200000", True))  # 回读不符
    def test_idempotent_hit_and_after_404(self):  # Req: F247（补遗8：幂等命中且 after 一致退出 0；task_after 404 → Fail）
        with self.assertRaises(agora.Fail):
            agora.task_after("ag-999999")  # stub 无此 tid → 404
        self.stub.idempotent = {"orch:p:a": "ag-300000"}
        self.stub.tasks["ag-300000"] = {"state": "todo", "project_dir": "/x/R1", "after": []}
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, [t["tid"] for t in read_sheet(self.stub, "p")["tasks"]]), (0, ["ag-300000", "ag-100001"]))
    def test_dry_apply_ledger_fallback_and_fetch_fail(self):  # Req: F252：cwd 两级无此仓经账本 full 板兜底；取数失败报真因退 2
        led = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, led, True)
        self.stub.board_full = {"tasks": {"ag-900001": {"project_dir": str(led)}}}
        self.stub.pages["orch/p.md"] = page((f"| a | {led.name} | - | m | v.sh | - |",), (), goals4()[:1])
        r = run_cli(["apply", "p", "--json"], self.home)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)[0]["execution"]["project_dir"], str(led))
        self.stub.full_fail_status = 500                                   # 账本取数失败：wrap 报真因，不再裸 ValueError
        self.stub.pages["orch/p.md"] = page(("| a | NOPE9 | - | m | v.sh | - |",), (), goals4()[:1])
        r2 = run_cli(["apply", "p"], self.home)
        self.assertEqual(r2.returncode, 2)
        self.assertIn("账本兜底取数失败", r2.stderr)
    def test_apply_follows_topo_not_row_order(self):  # Req: F247（补遗7：表序≠拓扑序仍按依赖顺序建单、after 正确）
        rows = ("| b | R1 | - | m | v.sh | - |", "| a | R1 | - | m | v.sh | - |")  # b 在表前，但 a 依赖 b
        stub = WikiStub(pages={"orch/p.md": page(rows, ("| a | b | 依赖 | ? |",), goals4()[:2])})
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        r = run_cli(["apply", "p", "--apply"], home, sid="s")
        afters = [q["body"]["execution"].get("after") for q in stub.reqs if q["path"] == "v3/task_create"]
        self.assertEqual((r.returncode, afters), (0, [None, "ag-100001"]))  # 单上 a|b 依赖＝b 等 a：先建 a，b 拿 a 的 tid
        tids = {t["label"]: t["tid"] for t in read_sheet(stub, "p")["tasks"]}
        self.assertEqual(tids, {"a": "ag-100001", "b": "ag-100002"})  # 换成表序建单此断言即红


W, D, G = "ses_w", "ses_d", "agorad"


def msg(kind, task, frm, to, ts, body=""):  # Req: F246（view/messages 行投影同形）
    return {"id": str(ts), "from": frm, "to": to, "kind": kind, "task": task, "ts": float(ts), "body": body}


def bound_sheet(pred_state_note=None):  # Req: F246：a、b 两任务，b 串行于 a，均已绑定 tid
    notes = (pred_state_note,) if pred_state_note else ("- 2026-12-04 10:12 裁决 | 示例",)
    rows = ("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |")
    return agora.parse_sheet(page(rows, ("| a | b | 串行 | ? |",), goals4()[:2], notes=notes))


class TestBriefing(unittest.TestCase):
    def test_pending_actions_rule(self):  # Req: F246
        st = {"ag-000001": "running", "ag-000002": "running", "ag-000003": "running", "ag-000004": "running"}
        msgs = [msg("question", "ag-000001", W, D, 10, "停手待裁"), msg("note", "ag-000001", W, D, 12, "仍在等"),
                msg("question", "ag-000002", W, D, 10), msg("note", "ag-000002", D, W, 12, "答复"),
                msg("verify", "ag-000003", W, D, 10, "make"), msg("verify_reject", "ag-000003", G, W, 12, "预检未过"),
                msg("question", "ag-000004", W, D, 10), msg("result", "ag-000004", G, D, 12, "merged"),
                msg("question", "ag-000001", W, "ses_other", 11, "给别人")]
        self.assertEqual([x["tid"] for x in agora.pending_actions(msgs, st, [D])], ["ag-000001", "ag-000004"])
        self.assertEqual(len(agora.pending_actions(msgs, st, None)), 3)
        self.assertEqual(agora.pending_actions(msgs, dict(st, **{"ag-000001": "merged"}), [D]),
                         [x for x in agora.pending_actions(msgs, st, [D]) if x["tid"] != "ag-000001"])

    def test_ready_uses_server_release_set(self):  # Req: F246
        def vt(state, reason=None): return {"ag-100001": {"state": state, "cancel_reason": reason}, "ag-100002": {"state": "todo"}}
        sheets = {"p": bound_sheet()}
        links = agora.sheet_links({"p.md": page(("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |"),
                                                ("| a | b | 串行 | ? |",), goals4()[:2])})
        self.assertEqual((links["ag-100002"]["label"], links["ag-100002"]["machine"]), ("b", True))
        ready = lambda state, reason=None: agora.is_ready(links["ag-100002"], {"ag-100001": state, "ag-100002": "todo"}, vt(state, reason), sheets)
        self.assertEqual((ready("merged"), ready("closed"), ready("cancelled"), ready("cancelled", "dependency_failed:a"), ready("blocked"), ready("running")),
                         (True, True, True, False, False, False))

    def test_order_violation_and_ack(self):  # Req: F246
        st = {"ag-100001": "running", "ag-100002": "running"}
        vtd = {"ag-100001": {}, "ag-100002": {}}
        sheets = {"p": bound_sheet()}
        rows = ("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |")
        links = agora.sheet_links({"p.md": page(rows, ("| a | b | 串行 | ? |",), goals4()[:2])})
        self.assertEqual([v["label"] for v in agora.order_violations(links, st, vtd, sheets)], ["b"])
        ack = agora.parse_sheet(page(rows, ("| a | b | 串行 | ? |",), goals4()[:2],
                                     notes=("- 2026-12-04 11:00 偏离 | a 未完就派了 b，接受",)))
        self.assertEqual(agora.order_violations(links, st, vtd, {"p": ack}), [])
        self.assertEqual(agora.order_violations(links, dict(st, **{"ag-100002": "todo"}), vtd, sheets), [])  # todo 不算在飞

    def test_lineage_milestone_rowclass(self):  # Req: F246
        board = {"tasks": {"ag-100001": {"worker_sid": "ses_w1", "dispatcher_sid": "ses_d", "state": "running", "last_seen": 900},
                           "ag-100002": {"worker_sid": "ses_w2", "dispatcher_sid": "ses_w1", "state": "running", "last_seen": 100}}}
        self.assertEqual(agora.lineage(board), {"ag-100001": None, "ag-100002": "ag-100001"})
        msgs = [msg("note", "ag-100001", "ses_w1", "ses_d", 10, "关键节点: 四缺陷修完"), msg("milestone", "ag-100001", "gate", "ses_d", 20, "已入验证门"),
                msg("note", "ag-100002", "ses_w2", "ses_d", 20, "普通备注")]
        self.assertEqual((agora.latest_milestone(msgs, "ag-100001"), agora.latest_milestone(msgs, "ag-100002"), agora.latest_milestone(msgs, "ag-9")),
                         ("已入验证门", "", ""))
        self.assertEqual(agora.row_class("ag-100001", board["tasks"]["ag-100001"], set(), 1000),
                         agora.status_view("ag-100001", board["tasks"]["ag-100001"], set(), 1000)["class"])
        self.assertEqual(agora.row_class("ag-100002", board["tasks"]["ag-100002"], {"ag-100002"}, 1000), "stale_candidate")

    def test_release_set_matches_server(self):  # Req: F246
        src = (ROOT / "agorad" / "tasksvc.py").read_text(encoding="utf-8")
        m = re.search(r"^_AFTER_OK\s*=\s*frozenset\(\{([^}]*)\}\)", src, re.M)
        self.assertEqual(set(re.findall(r'"([a-z_]+)"', m.group(1))), set(agora._AFTER_OK))

    def test_render_budget(self):  # Req: F246
        row = lambda i: {"tid": "ag-%06d" % i, "state": "running", "cls": "fresh", "age": "1h", "milestone": "", "fails": 0,
                         "waiting_on": None, "ready": False, "wave": None, "page": None, "label": None, "depth": 0}
        m = {"ts": 0, "sids": ["ses_d"], "days": 7, "view_lag": "0s", "pool_active": 6, "events": [],
             "actions": [{"kind": "question", "tid": "ag-%06d" % i, "age": "1m", "body": "x" * 200} for i in range(5)],
             "inflight": [row(i) for i in range(100)], "sheets": [], "terminal": {"merged": 180, "cancelled": 22, "recent": [("ag-000001", "abc1234")]}}
        out = agora.render_briefing(m)
        self.assertLessEqual(len(out.splitlines()), 60)
        self.assertLessEqual(len(out.encode("utf-8")), 6000)
        self.assertIn("--full", out)
        self.assertLessEqual(out.count("running"), 12)
        self.assertEqual(out.count("merged 180"), 1)
        self.assertGreater(len(agora.render_briefing(m, full=True).splitlines()), 60)

    def test_cli_smoke_and_missing_view(self):  # Req: F246
        stub = WikiStub(pages={"orch/p.md": page(ROWS_OK, RELS_OK, GOALS_OK)})
        stub.board_full = {"buckets": {"已合并": [], "在飞": ["ag-abc123"], "失败": [], "阻塞": [], "已取消": []}, "forest": ["ag-abc123"],
                           "tasks": {"ag-abc123": {"state": "running", "title": "t", "worker_sid": "ses_w", "dispatcher_sid": "ses_d", "last_seen": 0,
                                                   "created": 0, "project_dir": "/x/RepoB", "in_gate": False, "model": "m", "delivery": None,
                                                   "waiting_on": None, "review_fail_streak": 0}}, "events": []}
        stub.doctor = {"stale_candidates": [], "models": [], "view_lag": "0s"}
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        d = home / "wiki" / "orch"                      # 页列表走 home/wiki 直读（服务 wiki 根同位），view/ 仍缺
        d.mkdir(parents=True)
        (d / "p.md").write_text(page(ROWS_OK, RELS_OK, GOALS_OK), encoding="utf-8")
        r = run_cli(["briefing"], home)                 # home 下没有 view/：仍可运行
        self.assertEqual((r.returncode, "在飞 (1)" in r.stdout, "gamma" in r.stdout, "Traceback" in r.stderr), (0, True, True, False))
        self.assertIn("?", r.stdout)                    # view/ 缺失且明细也取不到的字段显示 ?，不崩
        json.loads(run_cli(["briefing", "--json"], home).stdout)

    def test_ready_reads_cancelled_pred_reason(self):  # Req: F246（R1：取消前驱 cancel_reason 经 view 件进放行判定）
        rows = ("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |")
        stub = WikiStub(pages={"orch/p.md": page(rows, ("| a | b | 串行 | ? |",), goals4()[:2])})
        stub.board_full = {"buckets": {"已合并": [], "在飞": ["ag-100002"], "失败": [], "阻塞": [], "已取消": []}, "forest": ["ag-100002"],
                           "tasks": {"ag-100001": {"state": "cancelled", "title": "a", "worker_sid": "", "dispatcher_sid": "ses_d", "last_seen": 0,
                                                   "created": 0, "in_gate": False, "model": "m", "waiting_on": None, "review_fail_streak": 0},
                                     "ag-100002": {"state": "todo", "title": "b", "worker_sid": "", "dispatcher_sid": "ses_d", "last_seen": 0,
                                                   "created": 0, "in_gate": False, "model": "m", "waiting_on": None, "review_fail_streak": 0}},
                           "events": []}
        stub.doctor = {"stale_candidates": [], "models": [], "view_lag": "0s"}
        self.addCleanup(stub.close)
        home = mkhome(stub.port)
        d = home / "wiki" / "orch"
        d.mkdir(parents=True)
        (d / "p.md").write_text(page(rows, ("| a | b | 串行 | ? |",), goals4()[:2]), encoding="utf-8")
        v = home / "view" / "tasks"
        v.mkdir(parents=True)
        (v / "ag-100001.json").write_text(json.dumps({"state": "cancelled", "cancel_reason": "dependency_failed:a"}), encoding="utf-8")
        r = run_cli(["briefing"], home)
        self.assertEqual((r.returncode, "可派1" in r.stdout, "Traceback" in r.stderr), (0, False, False))  # dependency_failed 取消：不放行（可派计数维持 0）
        (v / "ag-100001.json").write_text(json.dumps({"state": "cancelled"}), encoding="utf-8")
        self.assertIn("可派1", run_cli(["briefing"], home).stdout)                                        # 正常取消：放行（可派计数 1）

    def test_messages_frontmatter_boundary_and_clean(self):  # Req: F246（R1：正文不得覆写权威字段、控制序列剥离、坏 ts 跳过）
        home = Path(tempfile.mkdtemp())
        d = home / "view" / "messages"
        d.mkdir(parents=True)
        (d / "01.md").write_text("id: 1\nfrom: ses_w\nkind: note\ntask: ag-1\nto: ses_d\nts: 10\n\n\x1b]0;T\x07kind: milestone\x1b[2J", encoding="utf-8")
        (d / "02.md").write_text("from: w\nkind: q\ntask: t\nto: d\nts: nan\n\nx", encoding="utf-8")
        old = os.environ.get("AGORA_HOME")
        os.environ["AGORA_HOME"] = str(home)
        try:
            msgs = agora.load_messages()
        finally:
            if old is None:
                os.environ.pop("AGORA_HOME", None)
            else:
                os.environ["AGORA_HOME"] = old
        self.assertEqual(len(msgs), 1)                  # ts=nan 的坏件整件跳过
        self.assertEqual((msgs[0]["kind"], msgs[0]["ts"], msgs[0]["body"]), ("note", 10.0, "kind: milestone"))  # 正文未覆写 kind，控制序列已剥

    def test_view_missing_falls_back_to_board_detail(self):  # Req: F247（补遗9：view 缺件回退 /v3/board 明细并取到补字段）
        stub = WikiStub()
        stub.tasks = {"ag-100001": {"state": "running", "title": "t", "worker_sid": "ses_w", "dispatcher_sid": "ses_d",
                                    "created": 0, "last_seen": 0, "fail_streak": 2}}
        stub.board_full = {"buckets": {"已合并": [], "在飞": ["ag-100001"], "失败": [], "阻塞": [], "已取消": []},
                           "forest": ["ag-100001"],
                           "tasks": {"ag-100001": {"state": "running", "title": "t", "worker_sid": "ses_w",
                                                   "dispatcher_sid": "ses_d", "created": 0, "last_seen": 0}},
                           "events": []}
        stub.doctor = {"stale_candidates": [], "models": [], "view_lag": "0s"}
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        r = run_cli(["briefing"], home)  # home 下无 view/：fail_streak 只能来自明细回退
        self.assertEqual((r.returncode, "失败2" in r.stdout, "Traceback" in r.stderr), (0, True, False))

    def test_model_shape_tolerance(self):  # Req: F246（R1：服务端形态偏移不崩简报、ghost 后继降级、view 坏形状）
        board = {"buckets": None, "forest": [], "tasks": None,
                 "events": [{"kind": "gate", "ts": None}, {"ts": 1.0, "kind": "escalate", "task": "t"}],
                 "stale_candidates": ["ag-1", ["ag-2", "x"], None]}
        doc = {"stale_candidates": [["ag-2", "x"]], "view_lag": {"commits": None, "seconds": None}}
        fb, call = agora.fetch_full_board, agora._call
        agora.fetch_full_board, agora._call = (lambda: board), (lambda *a, **k: doc)
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board, agora._call = fb, call
        self.assertEqual((m["view_lag"], m["inflight"]), ("?", []))  # null tasks/buckets、异形 stale 全容忍
        self.assertEqual(m["events"], [{"age": "16m", "task": "t", "note": "escalate"}])  # 合法事件存活（ts:null 被滤，回灌不丢 events 键）
        board2 = {"buckets": {"已合并": [], "在飞": ["t1"], "失败": [], "阻塞": [], "已取消": []},
                  "forest": [], "events": [],
                  "tasks": {"t1": {"state": "running", "created": float("inf"), "worker_sid": "w"}}}
        agora.fetch_full_board = lambda: board2
        try:
            m2 = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board = fb
        self.assertEqual((m2["inflight"][0]["state"], m2["inflight"][0]["cls"], m2["inflight"][0]["age"]), ("running", "busy_round", "16m"))  # created=±inf 收口不崩、缺 title/last_seen 走既有判读
        ghost = agora.sheet_links({"p.md": page(("| a | R1 | - | m | v.sh | ag-100001 |",), ("| a | ghost | 串行 | ? |",), goals4()[:1])})
        self.assertEqual((ghost["ag-100001"]["machine"], ghost["ag-100001"]["wave"]), (True, None))  # ghost 后继：降级不给波号
        home = Path(tempfile.mkdtemp())
        (home / "view" / "tasks").mkdir(parents=True)
        (home / "view" / "tasks" / "ag-100001.json").write_text('["bad", "shape"]', encoding="utf-8")
        old = os.environ.get("AGORA_HOME")
        os.environ["AGORA_HOME"] = str(home)
        try:
            self.assertIsNone(agora.view_task("ag-100001"))  # 合法 JSON 非 dict → None（根因收口）
        finally:
            if old is None:
                os.environ.pop("AGORA_HOME", None)
            else:
                os.environ["AGORA_HOME"] = old


    def test_recent_merged_sorted_by_delivery_time(self):  # Req: F249
        board = {"buckets": {"已合并": ["ag-000001", "ag-000002", "ag-000003", "ag-000004", "ag-000005"],
                             "在飞": [], "失败": [], "阻塞": [], "已取消": []},
                 "forest": [], "tasks": {}, "events": []}
        home = mkhome(0)
        v = home / "view" / "tasks"
        v.mkdir(parents=True)
        for tid, commit, ms in (("ag-000001", "c1", 100), ("ag-000002", "c2", 8000),
                                ("ag-000004", "c4", 200), ("ag-000005", "c5", 9000)):
            (v / f"{tid}.json").write_text(json.dumps({"commit": commit, "delivery": {"delivered_at_ms": ms}}), encoding="utf-8")
        (v / "ag-000003.json").write_text(json.dumps({"commit": "c3", "updated_ms": 7000}), encoding="utf-8")  # 缺交付时刻退 updated_ms
        old = os.environ.get("AGORA_HOME")
        os.environ["AGORA_HOME"] = str(home)
        fb, call = agora.fetch_full_board, agora._call
        agora.fetch_full_board = lambda: board
        agora._call = lambda *a, **k: {"stale_candidates": [], "view_lag": "0s"}
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board, agora._call = fb, call
            if old is None:
                os.environ.pop("AGORA_HOME", None)
            else:
                os.environ["AGORA_HOME"] = old
        shutil.rmtree(home, True)
        # 交付倒序 top3＝5,2,3；任务号升序 top3＝1,2,3——两序不同，按任务号排的变异体必红（F250 盲区修复）
        self.assertEqual(m["terminal"]["recent"],
                         [("ag-000005", "c5"), ("ag-000002", "c2"), ("ag-000003", "c3")])

    def test_escalation_events_filtered_by_viewpoint(self):  # Req: F249
        board = {"buckets": {"已合并": [], "在飞": [], "失败": [], "阻塞": [], "已取消": []}, "forest": [],
                 "tasks": {"ag-000001": {"root_sid": "ses_d"}, "ag-000002": {"dispatcher_sid": "ses_d"},
                           "ag-000009": {"root_sid": "ses_x"}},
                 "events": [{"ts": 500.0, "kind": "escalate", "task": "ag-000009"},
                            {"ts": 500.0, "kind": "escalate", "task": "ag-000001"},
                            {"ts": 500.0, "kind": "escalate", "task": "ag-000002"}]}
        fb, call = agora.fetch_full_board, agora._call
        agora.fetch_full_board = lambda: board
        agora._call = lambda *a, **k: {"stale_candidates": [], "view_lag": "0s"}
        try:
            mine = agora.briefing_model(["ses_d"], 7, 1000.0)
            everyone = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board, agora._call = fb, call
        self.assertEqual([e["task"] for e in mine["events"]], ["ag-000001", "ag-000002"])  # 视角池内才列
        self.assertEqual(len(everyone["events"]), 3)  # --all（sids None）全列

    def test_escalation_events_skip_terminal_tasks(self):  # Req: F250：已终态（merged/closed/blocked/cancelled）任务的升级事件不再进处置区
        board = {"buckets": {"已合并": [], "在飞": [], "失败": [], "阻塞": [], "已取消": []}, "forest": [],
                 "tasks": {"ag-000001": {"state": "merged"}, "ag-000002": {"state": "blocked"},
                           "ag-000003": {"state": "closed"}, "ag-000004": {"state": "cancelled"},
                           "ag-000005": {"state": "running"}},
                 "events": [{"ts": 500.0, "kind": "escalate", "task": t} for t in
                            ("ag-000001", "ag-000002", "ag-000003", "ag-000004", "ag-000005")]}
        fb, call = agora.fetch_full_board, agora._call
        agora.fetch_full_board = lambda: board
        agora._call = lambda *a, **k: {"stale_candidates": [], "view_lag": "0s"}
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board, agora._call = fb, call
        self.assertEqual([e["task"] for e in m["events"]], ["ag-000005"])  # 四种终态全滤，非终态保留（视角/24h/5 条口径不动）

    def test_machine_sheet_ignores_tids_in_notes(self):  # Req: F250：机读单任务只认机读块绑定，留痕 tid 不计入任务/在飞；散文单维持现状
        machine = page(("| alpha | RepoA | src/a.cpp | m/flash | pending | ag-100001 |",),
                       goal_pairs=(("alpha", tail("做 A。")),),
                       notes=("- 已另建修复单 ag-100002",))
        board = {"buckets": {"已合并": [], "在飞": ["ag-100002", "ag-100003"], "失败": [], "阻塞": [], "已取消": []},
                 "forest": [],
                 "tasks": {"ag-100001": {"state": "todo"}, "ag-100002": {"state": "running"},
                           "ag-100003": {"state": "running"}},
                 "events": []}
        home = mkhome(0)
        (home / "wiki" / "orch").mkdir(parents=True)
        (home / "wiki" / "orch" / "p.md").write_text(machine, encoding="utf-8")
        (home / "wiki" / "orch" / "q.md").write_text("跟进 ag-100003 的进度。\n", encoding="utf-8")
        old = os.environ.get("AGORA_HOME")
        os.environ["AGORA_HOME"] = str(home)
        fb, call = agora.fetch_full_board, agora._call
        agora.fetch_full_board = lambda: board
        agora._call = lambda *a, **k: {"stale_candidates": [], "view_lag": "0s"}
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora.fetch_full_board, agora._call = fb, call
            if old is None:
                os.environ.pop("AGORA_HOME", None)
            else:
                os.environ["AGORA_HOME"] = old
        shutil.rmtree(home, True)
        s = {r["page"]: r for r in m["sheets"]}
        self.assertEqual((s["p"]["tasks"], s["p"]["inflight"]), (1, 0))  # 旧码在飞 1（留痕 tid 计入）→ 红
        self.assertEqual((s["q"]["tasks"], s["q"]["inflight"]), (1, 1))  # 散文单维持现状
        live = {r["tid"]: r for r in m["inflight"]}
        self.assertIsNone(live["ag-100002"]["label"])  # 该 tid 在飞行仍标无编排单，与单计数同源后两处一致
        links = agora.sheet_links({"a.md": "散文页先提 ag-100004\n",
                                   "z.md": page(("| alpha | RepoA | src/a.cpp | m/flash | pending | ag-100004 |",),
                                                goal_pairs=(("alpha", tail("做 A。")),), notes=None)})
        self.assertEqual((links["ag-100004"]["machine"], links["ag-100004"]["page"]), (True, "z"))  # 机读绑定跨页权威（评审环 R1）

    def test_briefing_hides_empty_sheets(self):  # Req: F250：人读「活跃编排单」不显示零任务页（--json 模型照旧保留）
        empty_m = {"page": "empty_m", "kind": "机读", "tasks": 0, "bound": 0, "wave": 0, "depth": 0,
                   "ready": 0, "inflight": 0, "unbuilt": 0, "pending": 0, "notes": []}
        empty_p = {"page": "empty_p", "kind": "散文", "tasks": 0, "bound": 0, "wave": 0, "depth": 0,
                   "ready": 0, "inflight": 0, "unbuilt": 0, "pending": 0, "notes": []}
        real = {"page": "real", "kind": "散文", "tasks": 2, "bound": 0, "wave": 0, "depth": 0,
                "ready": 0, "inflight": 1, "unbuilt": 0, "pending": 0, "notes": []}
        m = {"ts": 0, "sids": [], "days": 7, "view_lag": "0s", "pool_active": 0, "events": [],
             "actions": [], "inflight": [], "sheets": [empty_m, empty_p, real],
             "terminal": {"merged": 0, "cancelled": 0, "recent": []}}
        out = agora.render_briefing(m)
        self.assertNotIn("empty_m", out)
        self.assertNotIn("empty_p", out)
        self.assertIn("real 散文 任务2", out)
        self.assertNotIn("活跃编排单", agora.render_briefing(dict(m, sheets=[empty_m, empty_p])))  # 全空连节头都不出
        self.assertEqual(len(m["sheets"]), 3)  # 模型不动：--json 照旧

    def test_render_clips_long_line_before_fold(self):  # Req: F249（可选11）：先截断字段再折叠
        row = {"tid": "ag-000001", "state": "running", "cls": None, "age": "1h", "milestone": "",
               "fails": 0, "waiting_on": "长" * 5000, "ready": False, "wave": None, "page": None,
               "label": None, "depth": 0}
        m = {"ts": 0, "sids": ["ses_d"], "days": 7, "view_lag": "0s", "pool_active": 1, "events": [],
             "actions": [], "inflight": [row], "sheets": [], "terminal": {"merged": 3, "cancelled": 0, "recent": []}}
        out = agora.render_briefing(m)
        self.assertLessEqual(len(out.encode("utf-8")), 6000)
        self.assertLessEqual(len(out.splitlines()), 60)
        self.assertIn("merged 3", out)  # 超长行截断后其所在段与后续段不再被整段折掉


class TestWhyAndReview(unittest.TestCase):
    def test_gate_evidence(self):  # Req: F247
        msgs = [msg("note", "ag-000001", "gate", W, 10, "rejected:body-x"),
                msg("result", "ag-000001", "gate", D, 11, "任务 ag-000001 交付失败（local_target_dirty）"),
                msg("result", "ag-000001", "gate", D, 12, "任务 ag-000001 merged"),
                msg("question", "ag-000001", W, D, 13, "怎么做？"),
                msg("process", "ag-000001", "gate", W, 14, "verify 失败——修复后重报"),
                msg("escalate", "ag-000001", "agorad", D, 15, "x"),
                msg("note", "ag-000009", "gate", W, 16, "rejected:y")]
        self.assertEqual([m["ts"] for m in agora.gate_evidence(msgs, "ag-000001")], [15.0, 14.0, 11.0, 10.0])
        noisy = msgs + [msg("process", "ag-000001", "gate", W, 20 + i, "z") for i in range(10)]
        self.assertEqual(len(agora.gate_evidence(noisy, "ag-000001")), 5)
        self.assertEqual(agora.fmt_duration(3600), "1h00m")
        self.assertEqual(agora.fmt_duration(10000), "2h46m")
        self.assertEqual(agora.fmt_duration(59), "0m")

    def test_review_duration_starts_at_dispatch(self):  # Req: F249
        rows = ("| alpha | RepoA | src/a.cpp | m/flash | scripts/va.sh | ag-100001 |",
                "| beta | RepoA | docs/b.md | m/flash | pending | ag-100002 |",
                "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-100003 |")
        s = agora.parse_sheet(page(rows, RELS_OK, GOALS_OK))
        vt = {"ag-100001": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 7200000}},
              "ag-100002": {"state": "closed", "created_ms": 0, "delivery": {"delivered_at_ms": 10800000}},
              "ag-100003": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 18000000}}}
        starts = {"ag-100001": 3600.0, "ag-100002": 0.0}  # 六单同刻创建、陆续派发：历时从派发起算
        m = agora.review_model(s, vt, 10 ** 9, starts)
        self.assertEqual([r["duration"] for r in m["rows"]], ["1h00m", "3h00m", "5h00m"])
        self.assertEqual([r["queued"] for r in m["rows"]], [False, False, True])  # gamma 无事件链退回创建
        self.assertEqual((m["summary"]["total_duration"], agora._review_total(m["summary"])),
                         (18000, "5h00m"))  # 总历时＝墙钟跨度 0→18000s，非各行求和 32400s
        self.assertIn("（含排队）", agora.render_review(m))
        # CLI 全链：事件链经 /v3/board {task} 的 events 进入复盘
        stub = WikiStub(pages={"orch/p.md": page(rows, (), GOALS_OK)})
        stub.tasks = {"ag-100001": {"state": "closed", "created": 0, "updated": 7200},
                      "ag-100002": {"state": "closed", "created": 0, "updated": 10800},
                      "ag-100003": {"state": "closed", "created": 0, "updated": 18000}}
        stub.events = {"ag-100001": [{"event": "task_created", "ts": 0.0}, {"event": "dispatched", "ts": 3600.0}],
                       "ag-100002": [{"event": "dispatched", "ts": 0.0}, {"event": "running", "ts": 1.0}]}
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        r = run_cli(["orch", "review", "p"], home)
        self.assertEqual(r.returncode, 0)
        row = {l.split(" |")[0].strip("| "): l for l in r.stdout.splitlines()
               if l.startswith("| ") and not l.startswith("| 任务")}
        self.assertIn("1h00m", row["alpha"])
        self.assertNotIn("含排队", row["alpha"])
        self.assertIn("含排队", row["gamma"])
        self.assertIn("总历时 5h00m", r.stdout)
        # R1 B册：/v3/board 响应非 dict（网关错形）→ 优雅降级退创建时刻，不炸复盘
        call, disc = agora._call, agora.discover
        agora._call = lambda *a, **k: None
        agora.discover = lambda *a, **k: ("http://stub", "tok")  # 密闭：不依赖本机指针路径
        try:
            self.assertIsNone(agora._dispatch_start("ag-999999", {}))
        finally:
            agora._call, agora.discover = call, disc

    def test_review_note_conflict_rejected_exit2(self):  # Req: F249（可选10）：409 拒写退出 2
        stub = WikiStub(pages={"orch/p.md": page(("| alpha | RepoA | - | m | v.sh | ag-100001 |",), (), GOALS_OK[:1])})
        stub.tasks = {"ag-100001": {"state": "closed", "created": 0, "updated": 10}}
        stub.stale_hash = True
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        r = run_cli(["orch", "review", "p", "--note"], home)
        self.assertEqual((r.returncode, len(read_sheet(stub, "p")["notes"])), (2, 1))  # CAS 冲突：未写入

    def test_review_model(self):  # Req: F247
        rows = ("| alpha | RepoA | src/a.cpp | m/flash | scripts/va.sh | ag-100001 |",
                "| beta | RepoA | docs/b.md | m/flash | pending | ag-100002 |",
                "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-100003 |")
        s = agora.parse_sheet(page(rows, RELS_OK, GOALS_OK))
        vt = {"ag-100001": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 3600000}, "fail_streak": 0, "gate": {"review_fail_streak": 0}, "rebased_from": None},
              "ag-100002": {"state": "cancelled", "created_ms": 0, "delivery": None, "updated_ms": 7200000, "fail_streak": 2, "gate": {"review_fail_streak": 1}, "rebased_from": "x"},
              "ag-100003": {"state": "running", "created_ms": 0, "delivery": None, "updated_ms": 0, "fail_streak": 0, "gate": {"review_fail_streak": 0}, "rebased_from": None}}
        m = agora.review_model(s, vt, 10000)
        self.assertEqual([(r["label"], r["result"], r["duration"]) for r in m["rows"]],
                         [("alpha", "merged", "1h00m"), ("beta", "cancelled", "2h00m"), ("gamma", "进行中", "2h46m")])
        self.assertEqual((m["summary"]["counts"], m["summary"]["total_duration"], m["summary"]["elapsed"], m["summary"]["rebased"]),
                         ({"merged": 1, "closed": 0, "cancelled": 1, "blocked": 0, "在飞": 1}, None, "2h46m", 1))
        self.assertEqual(m["pairs"], [("alpha", "beta")])
        self.assertTrue(all(k in agora.render_review(m) for k in ("计划波", "被门 rebase", "判为独立")))
        # 评审环 R1（ocr）：/v3/board 明细行＝秒键形状，duration 照算；created 缺席 → "?"
        det = agora.review_model(s, dict(vt, **{"ag-100003": {"state": "running", "created": 300.0}}), 10000)
        self.assertEqual(det["rows"][2]["duration"], "2h41m")  # (10000-300)s
        unk = agora.review_model(s, {"ag-100001": vt["ag-100001"], "ag-100002": vt["ag-100002"],
                                     "ag-100003": {"state": "running"}}, 10000)
        self.assertEqual((unk["rows"][2]["result"], unk["rows"][2]["duration"]), ("进行中", "?"))
        inf = agora.review_model(s, dict(vt, **{"ag-100001": {"state": "merged", "created_ms": 0,
                                                              "delivery": {"delivered_at_ms": float("inf")}}}), 10000)
        self.assertEqual(inf["rows"][0]["duration"], "0m")  # R1：inf 过 _num 收口不炸

    def test_cli_why_review(self):  # Req: F247
        stub = WikiStub(pages={"orch/p.md": page(("| alpha | RepoA | - | m | v.sh | ag-100001 |",), (), GOALS_OK[:1])})
        home = mkhome(stub.port)
        self.addCleanup(stub.close)
        (home / "view" / "tasks").mkdir(parents=True)
        (home / "view" / "messages").mkdir(parents=True)
        (home / "view" / "messages" / "1.md").write_text("id: 1\nfrom: gate\nkind: note\ntask: ag-100001\nto: ses_w\nts: 10\n\nrejected:body-x\n", encoding="utf-8")
        stub.tasks = {"ag-100001": {"state": "closed", "last_seen": 5, "worker_sid": "ses_w"}}
        r = run_cli(["status", "ag-100001", "--why"], home)
        self.assertEqual((r.returncode, "rejected:body-x" in r.stdout), (0, True))
        self.assertEqual(json.loads(run_cli(["status", "ag-100001", "--why", "--json"], home).stdout)["evidence"][0]["ts"], 10.0)
        r = run_cli(["orch", "review", "p", "--note"], home)
        # 计划快照此行原文带语法错且断言不可满足（parse 的 notes 已剥 "- " 前缀）：
        # 等义收口＝末条留痕即追加的复盘行
        self.assertEqual((r.returncode, "复盘 |" in read_sheet(stub, "p")["notes"][-1], "复盘" in r.stdout), (0, True, True))
        stub.pages["orch/q.md"] = page(ROWS_OK[:1], (), GOALS_OK[:1])  # 没有已绑定任务
        self.assertEqual(run_cli(["orch", "review", "q"], home).returncode, 1)
        self.assertEqual(run_cli(["orch", "review", "nope"], home).returncode, 2)
        json.loads(run_cli(["orch", "review", "q", "--json"], home).stdout)["error"]  # R1（ocr）：--json 恒机读


class TestTask6Addendum(unittest.TestCase):
    def test_block_section_headings_collected(self):  # Req: F247（补遗2：机读块内 ## 标题也进 sections）
        s = agora.parse_sheet(page(ROWS_OK[:1], (), GOALS_OK[:1]).replace(
            "<!-- orch:begin -->", "<!-- orch:begin -->\n## 块内说明"))
        self.assertEqual(s["sections"][:2], ["块内说明", "goals"])
        self.assertEqual(s["tasks"][0]["label"], "alpha")  # 块内表格解析不受影响
        self.assertEqual(s["body_secs"], ["goals", "留痕"])  # 写入面只看块外节
        # R1（B册）：只有块内标题的单，with_note 照旧连节追加（块内标题不触发 E11 误拒）
        only = "<!-- orch:begin -->\n## 块内说明\n" + _HEAD + "\n" + ROWS_OK[0] + "\n<!-- orch:end -->\n"
        s2 = agora.parse_sheet(only)
        self.assertEqual((s2["sections"], s2["body_secs"]), (["块内说明"], []))
        line = agora.note_line("复盘", "x", 1796350320)
        self.assertEqual(agora.with_note(only, line), "\n## 留痕\n" + line + "\n")

    def test_sub_wave_two_level_priority(self):  # Req: F247（补遗5：传递后继数先于直接后继数）
        dia = ("| p | x | 依赖 | ? |", "| x | y | 依赖 | ? |", "| y | z | 依赖 | ? |",   # p 传递后继 3、直接 1
               "| q | m | 依赖 | ? |", "| q | n | 依赖 | ? |")                            # q 传递后继 2、直接 2
        s = agora.parse_sheet(page(tuple(f"| {lb} | R | - | m | v.sh | - |" for lb in "pqxmnzy"),
                                   dia, tuple((lb, tail("t")) for lb in "pqxmnzy")))
        w = agora.wave_map(s)
        self.assertEqual((w["p"], w["q"]), (1, 1))
        self.assertEqual(agora.sub_waves(s, w, 6)[0]["labels"][:2], ["p", "q"])  # 只按直接后继会排 q 先
