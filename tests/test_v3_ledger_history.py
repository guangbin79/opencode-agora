"""Req: F227 — agora ledger 时序面（log 时间线/diff 版本字段级 diff）。

journal.git 历史的 agent 化薄包装：id→桶寻径（sha256 前 2+2，F147 口径）
→git log 语义等价回走（只读 plumbing 谓词，gitstore 白名单内）→时间线
/版本 diff 输出。四象限：
正常——stub journal 夹具（建任务→两次改）→log 三行时间线（tx/时间/字段
摘要逐字段精确断言）、diff 缺省（最新 vs 前一版）与显式版本对字段级准确、
--raw 全量 unified diff；
负路径——不存在 tid rc1＋结构化 stderr、坏 tid 字符集 rc1、journal 缺席
rc1 且零建库（只读面不 init）、空 journal（零 tx）零崩 rc1、单版本任务
缺省 diff rc1、单边版本参数 rc2 用法错；
崩溃恢复——不适用（只读面：零 UoW 写/零 git 写动词/零服务依赖），无
用例，如实标注；
幂等/只读——同输入两次 stdout 字节一致；运行前后 journal ref head 与
对象件数不变。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agorad.domain import Task
from agorad.gitstore import GitStore, JOURNAL_REF

ROOT = Path(__file__).resolve().parent.parent
TID = "ag-f22701"
_LINE = re.compile(
    r"^tx=(\d+) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) v(\d+) fields=(\S.*)$")


def agora(*args, home=None):
    """脚本级 CLI 调用（git_cutover 测试同缝）：rc/stdout/stderr 三件回。"""
    argv = [sys.executable, str(ROOT / "agora"), "ledger", *args]
    env = {k: v for k, v in os.environ.items() if k != "AGORA_HOME"}
    if home is not None:
        argv += ["--home", str(home)]
    return subprocess.run(argv, capture_output=True, text=True, env=env,
                          cwd=str(ROOT))


def _seed(parent, name="f227"):
    """stub journal 夹具：一任务三版本（建→改 state/title/req_id→改 model）。"""
    home = Path(parent) / name
    (home / "state").mkdir(parents=True)
    st = GitStore(home / "state")
    with st.uow():
        st.upsert_task(Task(id=TID, state="todo", title="t1", goal="g"))
    with st.uow():
        st.upsert_task(Task(id=TID, state="running", title="t2", goal="g",
                            req_id="F227"))
    with st.uow():
        st.upsert_task(Task(id=TID, state="running", title="t2", goal="g",
                            req_id="F227", model="m1"))
    return home


def _git(home, *args):
    return subprocess.run(["git", "--git-dir", str(Path(home) / "state" / "journal.git"),
                           *args], capture_output=True, text=True, check=True).stdout.strip()


class _Scratch(unittest.TestCase):
    """tmp 工作区（/tmp/opencode 下，git_cutover 同款）。"""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="f227-", dir="/tmp/opencode"))
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.work, ignore_errors=True))


class TestLedgerLog(_Scratch):

    def test_log_timeline_three_entries(self):  # Req: F227
        home = _seed(self.work)
        r = agora("log", TID, home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 3)  # 建单＋两笔改动＝三行
        for ln in lines:
            self.assertRegex(ln, _LINE)
        # 时间线＝时间正序（旧→新）：v1（建单）→v2→v3；tx 单调
        txs = [int(_LINE.match(ln).group(1)) for ln in lines]
        vs = [int(_LINE.match(ln).group(3)) for ln in lines]
        self.assertEqual(vs, [1, 2, 3])
        self.assertEqual(txs, sorted(txs))
        # 建单行：全部字段＝新增（+前缀），含身份字段
        f1 = _LINE.match(lines[0]).group(4).split(",")
        self.assertTrue(f1 and all(p.startswith("+") for p in f1))
        self.assertIn("+id", f1)
        self.assertIn("+state", f1)

    def test_log_field_summary_precision(self):  # Req: F227
        home = _seed(self.work)
        r = agora("log", TID, home=home)
        lines = r.stdout.splitlines()
        # v1→v2：req_id/state/title 变值（asdict 全字段在版，None→值即 ~）
        self.assertEqual(_LINE.match(lines[1]).group(4),
                         "~req_id,~state,~title")
        # v2→v3：仅 model 变值
        self.assertEqual(_LINE.match(lines[2]).group(4), "~model")

    def test_log_raw_full_diff(self):  # Req: F227
        home = _seed(self.work)
        r = agora("log", TID, "--raw", home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len([l for l in r.stdout.splitlines()
                              if _LINE.match(l)]), 3)
        self.assertIn("--- v1", r.stdout)
        self.assertIn("+++ v2", r.stdout)
        self.assertIn('- "state": "todo"', r.stdout)
        self.assertIn('+ "state": "running"', r.stdout)

    def test_idempotent_bytes(self):  # Req: F227
        home = _seed(self.work)
        a1 = agora("log", TID, home=home)
        a2 = agora("log", TID, home=home)
        self.assertEqual(a1.stdout, a2.stdout)
        d1 = agora("diff", TID, home=home)
        d2 = agora("diff", TID, home=home)
        self.assertEqual(d1.stdout, d2.stdout)

    def test_readonly_journal_untouched(self):  # Req: F227
        home = _seed(self.work)
        before = (_git(home, "rev-parse", JOURNAL_REF), _git(home, "count-objects", "-v"))
        r = agora("log", TID, "--raw", home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = (_git(home, "rev-parse", JOURNAL_REF), _git(home, "count-objects", "-v"))
        self.assertEqual(before, after)  # 零新对象零 ref 前移（只读谓词）


class TestLedgerDiff(_Scratch):

    def test_diff_default_latest_vs_prev(self):  # Req: F227
        home = _seed(self.work)
        r = agora("diff", TID, home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith(f"# {TID} v2→v3\n"), r.stdout)
        self.assertIn('+ "model": "m1"', r.stdout)

    def test_diff_explicit_versions(self):  # Req: F227
        home = _seed(self.work)
        r = agora("diff", TID, "1", "3", home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith(f"# {TID} v1→v3\n"), r.stdout)
        for frag in ('- "state": "todo"', '+ "state": "running"',
                     '- "title": "t1"', '+ "title": "t2"',
                     '+ "model": "m1"', '+ "req_id": "F227"'):
            self.assertIn(frag, r.stdout)


class TestLedgerNegative(_Scratch):

    def _assert_structured(self, r, code):
        self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
        err = json.loads(r.stderr)["error"]
        self.assertEqual(err["code"], code)
        self.assertTrue(err["message"])

    def test_unknown_tid_rc1_structured(self):  # Req: F227
        home = _seed(self.work)
        self._assert_structured(agora("log", "ag-nosuch", home=home),
                                "task_not_found")
        self._assert_structured(agora("diff", "ag-nosuch", home=home),
                                "task_not_found")

    def test_bad_tid_charset_rc1(self):  # Req: F227
        home = _seed(self.work)
        self._assert_structured(agora("log", "../evil", home=home), "bad_tid")
        self._assert_structured(agora("diff", "a b", home=home), "bad_tid")
        # 尾随换行也拒（$ 在换行前匹配——须 fullmatch 口径，与写面同判）
        self._assert_structured(agora("log", "ag-x\n", home=home), "bad_tid")

    def _add_stray_commit(home, tid):
        """向任务版本目录植入游离非版本件（zz.txt）＋一笔合法 tx 戳 commit
        ——gitstore 重放对非 canonical 路径前瞻兼容忽略，ledger 面须同样忽略。"""
        j = str(Path(home) / "state" / "journal.git")
        env = {**os.environ, "GIT_DIR": j,
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.invalid"}
        def g(*args, **kw):
            return subprocess.run(["git", *args], env=env,
                                  capture_output=True, text=True,
                                  check=True, **kw).stdout.strip()
        head = g("rev-parse", "refs/agora/journal")
        h = __import__("hashlib").sha256(tid.encode()).hexdigest()
        blob = g("hash-object", "-w", "--stdin", input="stray\n")
        g("read-tree", head)
        g("update-index", "--add", "--cacheinfo",
          f"100644,{blob},objects/tasks/{h[:2]}/{h[2:4]}/{tid}/zz.txt")
        g("update-ref", "refs/agora/journal",
          g("commit-tree", g("write-tree"), "-p", head, "-m", "agora tx 99 ops=1"))

    def test_stray_file_in_version_dir_ignored(self):  # Req: F227
        home = _seed(self.work)
        TestLedgerNegative._add_stray_commit(home, TID)
        r = agora("log", TID, "--raw", home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len([l for l in r.stdout.splitlines()
                              if _LINE.match(l)]), 3)  # 游离件零事件零崩
        d1 = agora("diff", TID, home=home)
        self.assertEqual(d1.returncode, 0, d1.stderr)  # 与 diff 面行为一致

    def test_missing_journal_rc1_zero_create(self):  # Req: F227
        home = self.work / "nojournal"
        (home / "state").mkdir(parents=True)
        self._assert_structured(agora("log", TID, home=home), "no_journal")
        # 只读面零建库（不 init journal——缺dirname 目录仍在）
        self.assertFalse((home / "state" / "journal.git").exists())

    def test_empty_journal_zero_crash(self):  # Req: F227
        home = self.work / "empty"
        (home / "state").mkdir(parents=True)
        GitStore(home / "state")  # 零 tx 空账本（骨架自建，head=None）
        r = agora("log", TID, home=home)
        self._assert_structured(r, "task_not_found")

    def test_single_version_default_diff_rc1(self):  # Req: F227
        home = self.work / "one"
        (home / "state").mkdir(parents=True)
        st = GitStore(home / "state")
        with st.uow():
            st.upsert_task(Task(id=TID, state="todo", title="only"))
        self._assert_structured(agora("diff", TID, home=home),
                                "single_version")

    def test_one_sided_version_args_rc2(self):  # Req: F227
        home = _seed(self.work)
        r = agora("diff", TID, "2", home=home)
        self.assertEqual(r.returncode, 2, r.stderr)
        r = agora("diff", TID, "1", "9", home=home)
        self._assert_structured(r, "version_not_found")

    def test_help_runs(self):  # Req: F227
        for verb in ("log", "diff"):
            r = agora(verb, "--help")
            self.assertEqual(r.returncode, 0, r.stderr)


class TestLedgerHistoryModule(_Scratch):
    """模块面直调（CLI 壳之外的取数缝）——同文本出口。"""

    def test_direct_functions_return_text(self):  # Req: F227
        from agorad.ledger_history import ledger_diff, ledger_log
        home = _seed(self.work)
        self.assertEqual(ledger_log(home, TID),
                         agora("log", TID, home=home).stdout)
        self.assertEqual(ledger_diff(home, TID),
                         agora("diff", TID, home=home).stdout)

    def test_tree_dir_trailing_slash_normalized(self):  # Req: F227
        # read face 契约自持：无尾斜杠（返回 tree 自身条目）须归一为目录内容
        home = _seed(self.work)
        st = GitStore(home / "state")
        h = __import__("hashlib").sha256(TID.encode()).hexdigest()
        d = f"objects/tasks/{h[:2]}/{h[2:4]}/{TID}"
        self.assertEqual(st.tree_dir(st.head, d), st.tree_dir(st.head, d + "/"))


if __name__ == "__main__":
    unittest.main()
