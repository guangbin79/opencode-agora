"""Req: F193 — docs/reqs 合并友好形态：迁移逐字保全＋并行追加零冲突＋v3 种子回归。

H1/H2：entries/ 条目数与逐字保全（manifest.json＝迁移时归档的 sha256 对账）。
H3：v3 tasksvc 种子回归（entries 形态同号拒/新号发/并集口径——v2 面在
tests/test_core_task.py TestReqId 扩展）。
H4：真 git 并行追加模拟——两分支各加一独立条目文件，同批合并零冲突（对照：
旧单文件尾追加形态必冲突）；生成段（索引）撞合并以重跑 regen 机械解决、
条目真源零丢失。
"""
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import reqs_index
from agorad.contracts import ContractError
from tests.test_v3_task_service import _Base as V3Base

REPO = pathlib.Path(__file__).resolve().parent.parent
ENTRIES = REPO / "docs" / "reqs" / "entries"
MANIFEST = ENTRIES / "manifest.json"


class TestMigrationManifest(unittest.TestCase):
    """H1/H2：manifest＝迁移时归档的逐字保全校验（条目数＋逐条指纹对账）。"""

    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_h1_entry_count_matches_manifest(self):  # Req: F193
        files = sorted(p.name for p in ENTRIES.glob("*.md"))
        self.assertEqual(self.manifest["entry_count"], 174)  # 迁移前条目数（F192 止全量）
        recorded = [e["file"] for e in self.manifest["entries"]]
        self.assertEqual(len(recorded), 174)
        self.assertEqual(len(set(recorded)), 174)  # 文件名承载号：迁移件互不撞名
        self.assertTrue(set(files) >= set(recorded))  # 迁移后新增条目（如本条）允许

    def test_h2_entry_files_verbatim_per_manifest(self):  # Req: F193
        for e in self.manifest["entries"]:
            data = (ENTRIES / e["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), e["sha256"],
                             f"{e['file']} 与迁移归档指纹不符（逐字保全破坏）")
            self.assertEqual(len(data), e["bytes"])

    _SRC_COMMIT = "ae5d77fc9de083e7683ca9b1fe10e04cc78affed"  # 迁移源（任务起点）

    def test_h2_entries_match_git_original_normalized(self):  # Req: F193
        # 独立真源交叉核验（不轻信 manifest 自证）：git 起点原文经拆分器切片，
        # 剥条目间分隔空行（归一化＝恰一尾换行）后与落盘文件逐字一致
        try:
            raw = subprocess.run(
                ["git", "show", f"{self._SRC_COMMIT}:docs/reqs/opencode-agora.md"],
                cwd=REPO, capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git 原文不可达（浅克隆/离线）")
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         self.manifest["original_sha256"])  # 锚定同一原文
        for seg in reqs_index.split_doc(raw.decode("utf-8")):
            if seg[0] == "entry":
                self.assertEqual(
                    seg[3].rstrip("\n") + "\n",
                    (ENTRIES / seg[1]).read_text(encoding="utf-8"),
                    f"{seg[1]} 与原文归一化切片不符")


class TestSplitRoundtrip(unittest.TestCase):
    """拆分器无损性（合成台账）：条目切片逐字落文件＋骨架散文保留＋regen 幂等。"""

    DOC = (
        "# 台账\n\n## 1. 总\n\n散文甲。\n\n## 2. 需求\n\n"
        "### F1 甲（S1）\n正文甲。\n\n### F27 a\n文。\n\n### F27 b\n又文。\n\n"
        "### ag-xyz 无号条目\n文。\n\n## 3. 非目标\n\n散文乙。\n"
    )

    def test_split_lossless_skeleton_kept_regen_idempotent(self):  # Req: F193
        with tempfile.TemporaryDirectory() as td:
            reqs = Path(td)
            (reqs / "opencode-agora.md").write_text(self.DOC, encoding="utf-8")
            reqs_index.migrate(reqs)
            # 每条目文件＝原文切片逐字（标题行起至下一标题前）；条目间分隔空行
            # 不入文件（归一化＝恰一个尾换行——git diff --check 空白干净）
            self.assertEqual((reqs / "entries" / "F1.md").read_text(
                encoding="utf-8"), "### F1 甲（S1）\n正文甲。\n")
            self.assertEqual((reqs / "entries" / "F27.md").read_text(
                encoding="utf-8"), "### F27 a\n文。\n")
            self.assertEqual((reqs / "entries" / "F27-2.md").read_text(
                encoding="utf-8"), "### F27 b\n又文。\n")  # 重复号按出现序后缀
            self.assertEqual((reqs / "entries" / "ag-xyz.md").read_text(
                encoding="utf-8"), "### ag-xyz 无号条目\n文。\n")
            # 骨架散文逐字保留；生成段指针各一条目一行
            idx = (reqs / "opencode-agora.md").read_text(encoding="utf-8")
            for kept in ("# 台账", "散文甲。", "## 3. 非目标", "散文乙。"):
                self.assertIn(kept, idx)
            for ptr in ("F1", "F27", "F27-2", "ag-xyz"):
                self.assertIn(f"entries/{ptr}.md", idx)
            # regen 幂等（无变更时零 diff）＋check 全绿
            reqs_index.regen(reqs)
            self.assertEqual((reqs / "opencode-agora.md").read_text(
                encoding="utf-8"), idx)
            self.assertEqual(reqs_index.check(reqs), 0)


class TestParallelAppend(unittest.TestCase):
    """H4 并行追加模拟：真 git 两分支各加一独立条目文件，同批落盘零冲突。"""

    def _git(self, *args, cwd, check=True):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        return subprocess.run(["git", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, check=check)

    def _base_repo(self, form):
        td = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(td, ignore_errors=True))
        repo = Path(td) / "r"
        repo.mkdir()
        (repo / "opencode-agora.md").write_text(
            "# 台账\n\n### F1 甲\n正文。\n", encoding="utf-8")
        if form == "entries":
            reqs_index.migrate(repo)  # 新形态：entries/＋生成索引
        self._git("init", "-q", "-b", "main", cwd=repo)
        self._git("add", "-A", cwd=repo)
        self._git("commit", "-q", "-m", "base", cwd=repo)
        return repo

    def _add_entry_branch(self, repo, br, entry):
        self._git("checkout", "-q", "-b", br, cwd=repo)
        (repo / "entries" / entry).write_text(
            f"### {entry[:-3]} 独立条目\n正文。\n", encoding="utf-8")

    def test_two_entry_files_merge_clean(self):  # Req: F193
        repo = self._base_repo("entries")
        for br, entry in (("A", "F10.md"), ("B", "F11.md")):
            self._add_entry_branch(repo, br, entry)
            self._git("add", "-A", cwd=repo)
            self._git("commit", "-q", "-m", entry, cwd=repo)
            self._git("checkout", "-q", "main", cwd=repo)
        # 同批落盘：先并 A 再并 B——两个独立条目文件零冲突
        self._git("merge", "--no-edit", "-q", "A", cwd=repo)
        self._git("merge", "--no-edit", "-q", "B", cwd=repo)
        self.assertTrue((repo / "entries" / "F10.md").exists())
        self.assertTrue((repo / "entries" / "F11.md").exists())

    def test_single_file_tail_appends_conflict_control(self):  # Req: F193
        # 对照组：旧形态同文件尾追加＝F176/F187 两撞根因，合并必冲突
        repo = self._base_repo("single")
        for br, text in (("A", "### F10 a\n"), ("B", "### F11 b\n")):
            self._git("checkout", "-q", "-b", br, cwd=repo)
            with (repo / "opencode-agora.md").open("a", encoding="utf-8") as f:
                f.write(text)
            self._git("add", "-A", cwd=repo)
            self._git("commit", "-q", "-m", br, cwd=repo)
            self._git("checkout", "-q", "main", cwd=repo)
        self._git("merge", "--no-edit", "-q", "A", cwd=repo)
        m = self._git("merge", "--no-edit", "B", cwd=repo, check=False)
        self.assertNotEqual(m.returncode, 0)
        self._git("merge", "--abort", cwd=repo, check=False)

    def test_index_region_conflict_resolves_by_regen(self):  # Req: F193
        # 最坏合法撞法：两方各自刷生成段→合并只撞生成文件（条目真源零冲突），
        # 重跑 regen 机械解决＝entries/ 的确定函数
        repo = self._base_repo("entries")
        for br, entry in (("A", "F10.md"), ("B", "F11.md")):
            self._add_entry_branch(repo, br, entry)
            reqs_index.regen(repo)
            self._git("add", "-A", cwd=repo)
            self._git("commit", "-q", "-m", entry, cwd=repo)
            self._git("checkout", "-q", "main", cwd=repo)
        self._git("merge", "--no-edit", "-q", "A", cwd=repo)
        m = self._git("merge", "--no-edit", "B", cwd=repo, check=False)
        self.assertNotEqual(m.returncode, 0)
        conflicted = self._git("diff", "--name-only", "--diff-filter=U",
                               cwd=repo, check=False).stdout.split()
        self.assertEqual(conflicted, ["opencode-agora.md"])  # 只撞生成面
        reqs_index.regen(repo)
        self._git("add", "opencode-agora.md", cwd=repo)
        self._git("commit", "-q", "--no-edit", cwd=repo)
        idx = (repo / "opencode-agora.md").read_text(encoding="utf-8")
        self.assertIn("F10", idx)
        self.assertIn("F11", idx)  # 两侧条目都活着


class TestRegenGuards(unittest.TestCase):
    """regen/check 守卫（OCR 评审 R1 两条修复的先红后绿锚）。"""

    def _tmp_reqs(self, idx_text, entries=None):
        reqs = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(reqs, ignore_errors=True))
        (reqs / "entries").mkdir()
        for name, text in (entries or {"F1.md": "### F1 甲\n文。\n"}).items():
            (reqs / "entries" / name).write_text(text, encoding="utf-8")
        (reqs / "opencode-agora.md").write_text(idx_text, encoding="utf-8")
        return reqs

    def test_regen_refuses_conflict_markers_outside_region(self):  # Req: F193
        # 生成段外（手管散文）含冲突标记＝拒并提示手工解决——不得静默剥行
        reqs = self._tmp_reqs(
            "# 台账\n\n<<<<<<< HEAD\n散文甲。\n=======\n散文乙。\n>>>>>>> B\n\n"
            + reqs_index.BEGIN + "\n- F1 甲 → entries/F1.md\n"
            + reqs_index.END + "\n")
        with self.assertRaises(SystemExit) as cm:
            reqs_index.regen(reqs)
        self.assertIn("手工解决", str(cm.exception))
        # 拒绝时零写入：散文区逐字未动
        idx = (reqs / "opencode-agora.md").read_text(encoding="utf-8")
        self.assertIn("<<<<<<< HEAD\n散文甲。", idx)

    def test_regen_consumes_trailing_marker_after_end(self):  # Req: F193
        # 双侧各含 END 的合法撞法：跨出 span 的尾随 >>>>>>> 由 regen 吞掉
        reqs = self._tmp_reqs(
            "# 台账\n\n" + reqs_index.BEGIN + "\n- F1 甲 → entries/F1.md\n"
            "- F1 甲 → entries/F1.md\n" + reqs_index.END + "\n>>>>>>> B\n")
        reqs_index.regen(reqs)
        idx = (reqs / "opencode-agora.md").read_text(encoding="utf-8")
        self.assertNotIn(">>>>>>>", idx)
        self.assertIn("# 台账", idx)

    def test_check_fails_clean_on_corrupt_manifest(self):  # Req: F193
        # 坏 manifest＝干净 FAIL（退出 1），不裸崩 traceback
        cases = ["{oops", '{"entries": "x"}', '{"entries": [1]}',
                 '{"entries": [{"file": "F1.md"}]}']  # JSON 层/形态层/记录层
        for text in cases:
            reqs = Path(tempfile.mkdtemp())
            self.addCleanup(lambda r=reqs: shutil.rmtree(r, ignore_errors=True))
            (reqs / "entries").mkdir()
            (reqs / "entries" / "manifest.json").write_text(text, encoding="utf-8")
            self.assertEqual(reqs_index.check(reqs), 1)

    def test_regen_names_file_on_bad_utf8_entry(self):  # Req: F193
        # 非 UTF-8 条目＝点名报错（SystemExit），不裸崩 UnicodeDecodeError
        reqs = self._tmp_reqs(
            "# 台账\n\n" + reqs_index.BEGIN + "\n- F1 甲 → entries/F1.md\n"
            + reqs_index.END + "\n")
        (reqs / "entries" / "F1.md").write_bytes(b"### F1 \xff\xfe\n")
        with self.assertRaises(SystemExit) as cm:
            reqs_index.regen(reqs)
        self.assertIn("F1.md", str(cm.exception))


    def test_regen_refuses_missing_entries_dir(self):  # Req: F193
        # entries/ 缺失＝拒（B 册 warning：静默清空生成段）——拒绝时零写入
        reqs = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(reqs, ignore_errors=True))
        (reqs / "opencode-agora.md").write_text(
            "# 台账\n\n" + reqs_index.BEGIN + "\n- F1 甲 → entries/F1.md\n"
            + reqs_index.END + "\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as cm:
            reqs_index.regen(reqs)
        self.assertIn("entries", str(cm.exception))
        idx = (reqs / "opencode-agora.md").read_text(encoding="utf-8")
        self.assertIn("entries/F1.md", idx)  # 生成段指针原样保留

    def test_check_rejects_traversal_manifest_file_field(self):  # Req: F193
        # 穿越型 file 字段＝记录级 FAIL——即便哈希对上也不读仓外路径（C 册）
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(outside, ignore_errors=True))
        secret = outside / "secret.md"
        secret.write_bytes(b"x")
        digest = hashlib.sha256(b"x").hexdigest()
        for evil in (str(secret), "../x", "a/b.md"):
            reqs = Path(tempfile.mkdtemp())
            self.addCleanup(lambda r=reqs: shutil.rmtree(r, ignore_errors=True))
            (reqs / "entries").mkdir()
            (reqs / "entries" / "manifest.json").write_text(
                json.dumps({"entries": [{"file": evil, "sha256": digest,
                                         "bytes": 1}]}), encoding="utf-8")
            self.assertEqual(reqs_index.check(reqs), 1)


class TestV3SeedEntriesForm(V3Base):
    """H3 v3 面：种子扫 entries/F*.md 并与单文件文本取并集（F34 语义不变）。"""

    def entries_repo(self, files, single=None):
        repo = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(repo, ignore_errors=True))
        (repo / "docs" / "reqs" / "entries").mkdir(parents=True)
        for name, text in files.items():
            (repo / "docs" / "reqs" / "entries" / name).write_text(text)
        if single is not None:
            (repo / "docs" / "reqs" / "opencode-agora.md").write_text(single)
        return str(repo)

    def test_entries_form_same_number_rejected_new_granted(self):  # Req: F193
        repo = self.entries_repo({"F33.md": "### F33 x\n"})
        with self.assertRaises(ContractError) as cm:
            self.mk(execution={"project_dir": repo, "req_id": "F33"})
        self.assertIn("已在案", str(cm.exception))
        tid = self.mk(execution={"project_dir": repo, "req_id": "F34"})
        self.assertEqual(self.storage.get_task(tid).req_id, "F34")

    def test_entries_union_with_legacy_single_file(self):  # Req: F193
        repo = self.entries_repo({"F40.md": "### F40 x\n"},
                                 single="### F33 y\n")
        with self.assertRaises(ContractError) as cm:
            self.mk(execution={"project_dir": repo, "req_id": "F34"})
        self.assertIn("F40", str(cm.exception))  # 并集取大：报因含现存最大 F40
        tid = self.mk(execution={"project_dir": repo, "req_id": "F41"})
        self.assertEqual(self.storage.get_task(tid).req_id, "F41")

    def test_entries_noise_names_ignored(self):  # Req: F193
        # 重复号后缀（F35-2）/非 md/非 F 形态不入种子——种子仍 F33
        repo = self.entries_repo({"F33.md": "### F33 x\n", "F35-2.md": "x\n",
                                  "F9.txt": "x", "ag-zz.md": "x\n"})
        tid = self.mk(execution={"project_dir": repo, "req_id": "F34"})
        self.assertEqual(self.storage.get_task(tid).req_id, "F34")


if __name__ == "__main__":
    unittest.main()
