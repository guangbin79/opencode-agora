"""Req: F224 — docs/reqs 索引 regen 服务端化（门集成/交付路径，B 档 2）。

四象限锚（任务页 ag-84c677）：
①正常：并行两 entry 各自 regen 异版索引（F217 msg17442／F213 msg17485
  对撞形态）→rebase 冲突恰落索引文件→门 resolver 以 regen 并集解（勿弹回
  worker）→交付终态索引含两条、零冲突标记。
②负路径：worker 未 regen（索引残旧）→门交付前终态归一提交（commit 前移
  ＋reqs_regen 事件）；regen 面守卫（生成段外冲突标记＝散文真冲突）拒→
  resolver 弹回原冲突路径＋零写入。
③崩溃恢复：integration 残留 mid-rebase 冲突态＋撕裂索引→门重建即净
  （build_integration_at 先 remove）→终态不撕裂。
④幂等：终态 regen 输出与已交付索引字节一致；①解已终态时 finalize 零提交
  （reqs_regen 事件缺席）；commit_paths 零改动幂等＋pathspec 不裹挟。
真 git 全链（真 Gitx＋真 subprocess runner＋真 F193 面：临时仓拷
reqs_index.py＋docs/reqs 布局）；消息/streak 面缺席（门各通知点自守卫）。
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import reqs_index
from agorad import domain
from agorad.access.gitx import Gitx as RealGitx
from agorad.compose import subprocess_runner
from agorad.domain import DeliveryState, VerifySpec
from agorad.gatedelivery import GateDeliveryService
from agorad.gitstore import GitStore
from tests import v3_harness as harness

REPO = pathlib.Path(__file__).resolve().parent.parent
INDEX = "docs/reqs/opencode-agora.md"
DISPATCHER, WORKER = "ses-d1", "ses-w1"


class _Clock:
    def __init__(self, ms=1_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms


class _RealBase(unittest.TestCase):
    """真 git 全链底座：真 Gitx＋真 runner＋GitStore 账面；门通知/streak 面
    缺席（messaging/tasksvc=None——门各调用点自守卫，断言走事件与 git 事实）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.gitx = RealGitx()
        self.runner = subprocess_runner
        self.clock = _Clock()
        self._anchors = {}
        self.gate = GateDeliveryService(
            self.storage, self.gitx, self.runner, messaging=None,
            tasksvc=None, anchors=lambda env: self._anchors.get(env),
            artifacts=None, home=str(self.home.path), clock=self.clock,
            lock_wait_s=0)

    # ---- 真 git 夹具（test_reqs_entries 同款 _git + F193 全真布局） ----

    def _git(self, *args, cwd, check=True):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        return subprocess.run(["git", *args], cwd=str(cwd), env=env,
                              capture_output=True, text=True, check=check)

    def _repo(self):
        """F193 全真布局仓：docs/reqs/entries/＋生成索引＋根级 reqs_index.py
        （regen 复用面＝树内脚本，与生产同形）；base 提交在 main。"""
        td = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(td, ignore_errors=True))
        repo = Path(td) / "r"
        (repo / "docs" / "reqs").mkdir(parents=True)
        (repo / "docs" / "reqs" / "opencode-agora.md").write_text(
            "# 台账\n\n### F1 甲\n正文。\n", encoding="utf-8")
        reqs_index.migrate(repo / "docs" / "reqs")
        shutil.copy(REPO / "reqs_index.py", repo / "reqs_index.py")
        self._git("init", "-q", "-b", "main", cwd=repo)
        self._git("config", "user.name", "t", cwd=repo)  # rebase --continue 落
        self._git("config", "user.email", "t@t", cwd=repo)  # committer 身份
        self._git("add", "-A", cwd=repo)
        self._git("commit", "-q", "-m", "base", cwd=repo)
        return repo, self._git("rev-parse", "HEAD", cwd=repo).stdout.strip()

    def _branch_with_entry(self, repo, base, br, entry, regen=True):
        """branch off base：加 entries/<entry>（＋旧 worker 判例 regen——
        regen=True 即两侧异版索引对撞面；False＝worker 未 regen 残旧形态）。
        返回分支头 sha；主检出还原 main。"""
        self._git("checkout", "-q", "-b", br, base, cwd=repo)
        (repo / "docs" / "reqs" / "entries" / entry).write_text(
            f"### {entry[:-3]} 独立条目\n正文。\n", encoding="utf-8")
        if regen:
            reqs_index.regen(repo / "docs" / "reqs")
        self._git("add", "-A", cwd=repo)
        self._git("commit", "-q", "-m", entry, cwd=repo)
        self._git("checkout", "-q", "main", cwd=repo)
        return self._git("rev-parse", br, cwd=repo).stdout.strip()

    def _env(self, repo, br):
        env = Path(repo).parent / br  # env 名＝分支名（merge_ff/rebase 解析面）
        self._git("worktree", "add", str(env), br, cwd=repo)
        return env

    def _seed(self, tid, repo, env, env_base, commit, verify_cmd):
        row = dict(id=tid, state="done", title=tid, goal="g",
                   project_dir=str(repo), target_branch="main",
                   env_dir=str(env), env_base=env_base,
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   worker_sid=WORKER, chain_depth=1, created_ms=1,
                   updated_ms=1, commit=commit,
                   verify=VerifySpec(cmd=verify_cmd, state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1),
                   deliverable=None,
                   delivery=DeliveryState(mode="managed", target_branch="main"))
        with self.storage.uow():
            self.storage.upsert_task(domain.Task(**row))
        if str(env) != "/nonexistent-env":
            self._anchors[str(env)] = {"head": commit, "base": env_base,
                                       "clean": True}
        return tid

    def _events(self, tid):
        return [e.event for e in self.storage.events_for_task(tid)]

    def _index(self, repo):
        return (repo / "docs" / "reqs" / "opencode-agora.md"
                ).read_text(encoding="utf-8")

    def _assert_union_index(self, repo):
        """终态断言：两条目指针在场＋零冲突标记（并集投影、不撕裂）。"""
        idx = self._index(repo)
        self.assertIn("entries/F223.md", idx)
        self.assertIn("entries/F224.md", idx)
        for marker in ("<<<<<<<", "=======", ">>>>>>>"):
            self.assertNotIn(marker, idx)


class TestParallelMergeResolvedByRegen(_RealBase):
    """①正常象限：并行两 entry 异版索引对撞→门 resolver regen 并集解。"""

    def test_conflict_resolved_without_bounce(self):
        repo, base0 = self._repo()
        self._branch_with_entry(repo, base0, "sib", "F223.md")
        self._git("merge", "--no-edit", "-q", "sib", cwd=repo)  # 兄弟先合：main 已带异版索引
        env_head = self._branch_with_entry(repo, base0, "envbr", "F224.md")
        env = self._env(repo, "envbr")
        tid = self._seed("ag-r1", repo, env, base0, env_head,
                         "test -f docs/reqs/entries/F224.md")
        self.assertEqual(self.gate.run(tid), "merged")
        t = self.storage.get_task(tid)
        self.assertEqual(t.state, "closed")
        self._assert_union_index(repo)
        ev = self._events(tid)
        self.assertIn("rebased", ev)
        self.assertNotIn("reopened", ev)  # 勿弹回 worker（F217/F213 根治面）
        # ④幂等半面：resolver 解已终态（entries 并集）→finalize 字节不变
        # 零提交（reqs_regen 事件缺席＝无第二提交）
        self.assertNotIn("reqs_regen", ev)
        # 任务行 commit＝目标支 tip（交付权威）＝重放解后 sha
        tip = self._git("rev-parse", "HEAD", cwd=repo).stdout.strip()
        self.assertEqual(t.commit, tip)
        self.assertNotEqual(t.commit, env_head)  # 冲突解已并入重放提交
        # ④幂等：终态 regen 输出与已交付索引字节一致
        raw = (repo / INDEX).read_bytes()
        reqs_index.regen(repo / "docs" / "reqs")
        self.assertEqual((repo / INDEX).read_bytes(), raw)


class TestWorkerSkippedRegen(_RealBase):
    """②负路径 a：worker 未 regen（索引残旧）→门交付前终态归一。"""

    def test_stale_index_finalized_before_advance(self):
        repo, base0 = self._repo()
        env_head = self._branch_with_entry(repo, base0, "envbr", "F224.md",
                                           regen=False)
        env = self._env(repo, "envbr")
        tid = self._seed("ag-r2", repo, env, base0, env_head,
                         "test -f docs/reqs/entries/F224.md")
        self.assertEqual(self.gate.run(tid), "merged")
        t = self.storage.get_task(tid)
        idx = self._index(repo)
        self.assertIn("entries/F224.md", idx)  # 残旧索引已被终态归一
        self.assertNotIn("<<<<<<<", idx)
        self.assertIn("reqs_regen", self._events(tid))  # 门端归一提交在案
        # ff 直通形态：env 头为真源（rebased_from），交付 sha＝regen 归一提交
        self.assertEqual(t.rebased_from, env_head)
        self.assertNotEqual(t.commit, env_head)
        tip = self._git("rev-parse", "HEAD", cwd=repo).stdout.strip()
        self.assertEqual(t.commit, tip)
        # 归一提交＝单文件提交：树内无裹挟面（工作树净）
        self.assertEqual(
            self._git("status", "--porcelain", cwd=repo).stdout.strip(), "")


class TestResolverGuard(_RealBase):
    """②负路径 b：regen 面守卫拒（段外冲突标记＝散文真冲突）→弹回＋零写入；
    信任边界（reqs_index.py 钉基）拒→同弹回零执行。"""

    def test_refused_resolver_bounces_and_keeps_file(self):
        repo, base0 = self._repo()
        idx = repo / INDEX
        idx.write_text(
            "# 台账\n\n<<<<<<< HEAD\n散文甲。\n=======\n散文乙。\n>>>>>>> B\n\n"
            + reqs_index.BEGIN + "\n- F1 甲 → entries/F1.md\n"
            + reqs_index.END + "\n", encoding="utf-8")
        raw = idx.read_bytes()
        tid = self._seed("ag-r3", repo, "/nonexistent-env", base0,
                         "a" * 40, "true")
        calls = []

        def counting_runner(e, c, **kw):
            calls.append(c)
            return subprocess_runner(e, c, **kw)

        resolver = self.gate._reqs_resolver(tid, str(repo), base0,
                                            counting_runner)
        # 索引单文件冲突但段外标记在场→regen 守卫拒（拒写不清空）→False 弹回
        self.assertFalse(resolver([INDEX]))
        self.assertEqual(idx.read_bytes(), raw)
        self.assertIn("reqs_regen_refused", self._events(tid))
        # 其他文件在场＝scoped 判定直接 False（不跑 regen——真冲突形态）
        self.assertFalse(resolver(["src/x.py", INDEX]))
        self.assertEqual(len(calls), 1)
        # 非 F193 树＝零接触（不跑 regen）
        self.assertFalse(
            self.gate._reqs_resolver(tid, "/nonexistent", base0,
                                     counting_runner)([INDEX]))
        self.assertEqual(len(calls), 1)
        # 相对路径树＝拒（防误锚进程 CWD——pytest 仓根本身即 F193 形态）
        self.assertFalse(self.gate._reqs_face("docs/reqs"))

    def test_regen_pinned_to_base_reqs_index(self):
        # 评审环 C 册信任边界：树内 reqs_index.py 被改写（worker 可影响面）
        # ＝regen 拒执行（fail-closed）——弹回原冲突路径零执行
        repo, base0 = self._repo()
        (repo / "reqs_index.py").write_text("print('tampered')\n",
                                            encoding="utf-8")
        tid = self._seed("ag-r5", repo, "/nonexistent-env", base0,
                         "a" * 40, "true")
        calls = []

        def counting_runner(e, c, **kw):
            calls.append(c)
            return subprocess_runner(e, c, **kw)

        resolver = self.gate._reqs_resolver(tid, str(repo), base0,
                                            counting_runner)
        self.assertFalse(resolver([INDEX]))
        self.assertEqual(calls, [])  # 零执行（钉基先于 runner）
        ev = self._events(tid)
        self.assertIn("reqs_regen_refused", ev)
        refused = [e for e in self.storage.events_for_task(tid)
                   if e.event == "reqs_regen_refused"]
        self.assertIn("信任边界", refused[0].detail.get("note", ""))
        # 探针病（基不可解析）＝fail-closed 同拒
        self.assertFalse(self.gate._reqs_resolver(tid, str(repo), "zzz",
                                                  counting_runner)([INDEX]))
        self.assertEqual(calls, [])


class TestCrashRecovery(_RealBase):
    """③崩溃恢复：integration 残留 mid-rebase 冲突态→重建即净，索引不撕裂。"""

    def test_leftover_conflicted_gate_tree_rebuilt(self):
        repo, base0 = self._repo()
        self._branch_with_entry(repo, base0, "sib", "F223.md")
        self._git("merge", "--no-edit", "-q", "sib", cwd=repo)
        env_head = self._branch_with_entry(repo, base0, "envbr", "F224.md")
        env = self._env(repo, "envbr")
        integ = Path(str(env) + "__gate")
        # 上轮门崩在 mid-rebase：冲突停点＋撕裂半写索引残留
        self._git("worktree", "add", "--detach", str(integ), "envbr", cwd=repo)
        self._git("rebase", "--onto", "main", base0, cwd=integ, check=False)
        (integ / INDEX).write_text("撕裂半写", encoding="utf-8")
        tid = self._seed("ag-r4", repo, env, base0, env_head,
                         "test -f docs/reqs/entries/F224.md")
        self.assertEqual(self.gate.run(tid), "merged")
        self.assertEqual(self.storage.get_task(tid).state, "closed")
        self._assert_union_index(repo)  # 残留不进终态（重建即净）


class TestCommitPathsFace(_RealBase):
    """④幂等/scoped：commit_paths 零改动幂等＋pathspec 不裹挟他面。"""

    def test_commit_paths_idempotent_and_scoped(self):
        repo, base0 = self._repo()
        head0 = self._git("rev-parse", "HEAD", cwd=repo).stdout.strip()
        g = RealGitx()
        # 零改动＝幂等返回现 HEAD（零新提交）
        self.assertEqual(
            g.commit_paths(repo, [INDEX], "m"), head0)
        # 改动＝单文件服务提交：未跟踪并行面不裹挟、工作树他面零接触
        idx = repo / INDEX
        idx.write_text(idx.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        (repo / "junk-untracked.txt").write_text("x", encoding="utf-8")
        sha = g.commit_paths(repo, [INDEX], "chore(reqs): t")
        self.assertNotEqual(sha, head0)
        st = self._git("status", "--porcelain", cwd=repo).stdout.strip()
        self.assertEqual(st.split("\n"), ["?? junk-untracked.txt"])
        self.assertEqual(
            self._git("diff", "--name-only", "HEAD~1", "HEAD",
                      cwd=repo).stdout.strip(), INDEX)


if __name__ == "__main__":
    unittest.main()
