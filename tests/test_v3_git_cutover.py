"""Req: F157/F218 — GitStore Phase 3 cutover（spec wiki/spec/gitstore-phase3-cutover.md）。

断言清单（spec「Tests」逐条机械判定）：
TestGitCutoverExport——messages/events/ledger 自 GitStore 权威重建、孤儿
清扫（有界单调 id 规则）、secret 排除（明文牌不出任何导出面）、重启等价
（重开重放再导出字节一致）、零 SQLite 件、journal 零触碰（head/tx 前后
不变）。
TestGitCutoverBackup——bundle 创建＋git bundle verify 校验＋head 对账、
失败 tmp 全清零残件、明文 token 不入包、拒覆写已存在目的地。
TestGitCutoverSwitchRollback——完整性门（对象损毁/缺活 secret＝零动作拒）、
门序（标记/同级/外来账本）、冒烟（任务面整读＋head/tx 计数）、切换清单
（head/tx/迁移报告指纹/时间戳）、同级两步互换与失败恢复、回滚（未前移
放行/业务 tx 前移拒＋双侧目录不动/清单缺席拒）、CLI 后端旗已删（未知参
exit 2）。Req: F218——migrate 段（v2 源读取半面）随 v2/SQLite 栈删除：
无数据迁移路径，AGORA_HOME 从头开始。
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agorad.cutover import CutoverError, LEDGER_PATH
from agorad.domain import (Approval, ApprovalState, Credential,
                           DeliveryReceipt, Event, Task, Timer)
from agorad.gitcutover import (MARKER, REPORT_PATH, SWITCH_MANIFEST,
                               backup_home, export_home, rollback, switch)
from agorad.gitstore import GitStore, StorageError

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "sekrit-token-f140"


def agora(*args, home=None):
    """脚本级 CLI 调用（断言9 同缝）：rc/stdout/stderr 三件回。"""
    argv = [sys.executable, str(ROOT / "agora"), *args]
    env = {k: v for k, v in os.environ.items() if k != "AGORA_HOME"}
    if home is not None:
        argv += ["--home", str(home)]
    return subprocess.run(argv, capture_output=True, text=True, env=env,
                          cwd=str(ROOT))


class _Scratch(unittest.TestCase):
    """tmp 工作区（/tmp/opencode 下，e2e 与单元共用）。"""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="f157-", dir="/tmp/opencode"))
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.work, ignore_errors=True))

JOURNAL_REF = "refs/agora/journal"


def _write_secret(path, token):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"token": token}, f)


def git_seed(parent, name="v3git", *, with_credential=True):
    """直建 git home：与 SQLite seed 同构语料（2 任务/3 消息含非 UTF-8
    body＋replay_of/2 事件/timer/cursor/receipt/credential）——export/
    backup/switch 断言语料；credential 需外部 secret 先落盘（F151 铁则）。"""
    home = Path(parent) / name
    (home / "state").mkdir(parents=True, exist_ok=True)
    (home / ".agora").mkdir(parents=True, exist_ok=True)
    if with_credential:
        _write_secret(home / ".agora" / "root.token", TOKEN)
    st = GitStore(home / "state")
    try:
        with st.uow():
            st.upsert_task(Task(id="gt-a", state="running", title="a"))
            st.upsert_task(Task(id="gt-b", state="merged", title="b"))
            m1 = st.insert_message(
                ts_ms=1_000, task_id="gt-a", kind="note", from_sid="w",
                to_sid="d", body=b"hello\n")
            st.insert_message(
                ts_ms=2_000, task_id="gt-a", kind="note", from_sid="w",
                to_sid="d", body=b"\xff\xfe raw \x00 bytes")
            st.insert_message(
                ts_ms=3_000, task_id="gt-b", kind="question", from_sid="d",
                to_sid="w", body=b"re", replay_of=m1.id)
            st.append_event(Event(seq=0, ts_ms=1_000, actor="root",
                                  event="created", task="gt-a"))
            st.append_event(Event(seq=0, ts_ms=2_000, actor="root",
                                  event="merged", task="gt-b",
                                  detail={"k": [1, 2], "rc": 0}))
            st.upsert_timer(Timer(id="tm-1", task_id="gt-a", due_ms=9))
            st.upsert_approval(Approval(  # Req: F210 ledger 投影语料
                id="ap-1", task_id="gt-a", requester_sid="w",
                state=ApprovalState.PENDING, question="deploy",
                metadata={"task": "gt-a", "business_action": "deploy",
                          "reason": None, "timeout_seconds": None,
                          "approval_key": None},
                deadline_ms=1_800_000, created_ms=1_000))
            st.upsert_cursor("d", m1.id)
            st.upsert_receipt(DeliveryReceipt(message_id=m1.id,
                                              status="delivered"))
            if with_credential:
                st.put_credential(Credential(sid="root", token=TOKEN))
    finally:
        st.close()
    return home


def _marker(home):
    """F156 形完成标记（JSON：head/txs 快照）。"""
    st = GitStore(Path(home) / "state")
    try:
        head, txs = st.head, st.tx_count
    finally:
        st.close()
    (Path(home) / MARKER).write_text(
        json.dumps({"complete": True, "backend": "git", "head": head,
                    "txs": txs}, sort_keys=True), encoding="utf-8")


def git_pair(work, tag=""):
    """切换对：v2 桩 old（keep.txt）＋git seed new（含完成标记）。"""
    old = work / f"plaza{tag}"
    old.mkdir()
    (old / "state").mkdir()
    (old / "keep.txt").write_text("v2")
    new = git_seed(work, f"v3git{tag}")
    _marker(new)
    return old, new


def _journal_facts(home):
    st = GitStore(Path(home) / "state")
    try:
        return st.head, st.tx_count
    finally:
        st.close()


def _bundle_heads(bundle, state):
    """独立于被测面校验 bundle：git bundle verify＋list-heads 解析。"""
    env = {"PATH": os.environ.get("PATH", ""),
           "GIT_DIR": str(Path(state) / "journal.git"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    ok = subprocess.run(["git", "bundle", "verify", str(bundle)],
                        env=env, capture_output=True)
    assert ok.returncode == 0, ok.stderr
    out = subprocess.run(["git", "bundle", "list-heads", str(bundle)],
                         env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return {ref: sha for sha, ref in
            (line.split(" ", 1) for line in out.stdout.splitlines())}


class TestGitCutoverExport(_Scratch):
    def setUp(self):
        super().setUp()
        self.home = git_seed(self.work)

    def _derived(self):
        home = self.home
        return {str(p.relative_to(home)): p.read_bytes() for p in
                [*sorted((home / "state" / "messages").glob("*.md")),
                 home / "events.jsonl", home / LEDGER_PATH]}

    def test_rebuild_messages_events_ledger(self):
        report = export_home(self.home)
        self.assertEqual(report["backend"], "git")
        self.assertEqual((report["messages"], report["events"]), (3, 2))
        names = sorted(p.name for p in
                       (self.home / "state" / "messages").glob("*.md"))
        self.assertEqual(names, ["00000001.md", "00000002.md",
                                 "00000003.md"])
        raw = (self.home / "state" / "messages" / "00000002.md").read_bytes()
        head, sep, body = raw.partition(b"\n\n")
        self.assertEqual(sep, b"\n\n")
        self.assertEqual(head.decode(),
                         "id: 2\nfrom: w\nkind: note\ntask: gt-a\nto: d\n"
                         "ts: 2.0")  # v2 兼容 frontmatter 同构
        self.assertEqual(body, b"\xff\xfe raw \x00 bytes")  # body 逐字节
        lines = (self.home / "events.jsonl").read_text(
            encoding="utf-8").splitlines()
        first, second = json.loads(lines[0]), json.loads(lines[1])
        self.assertEqual((first["ts"], first["actor"], first["event"],
                          first["task"]), (1.0, "root", "created", "gt-a"))
        self.assertEqual(second["k"], [1, 2])  # detail 平展保真
        ledger = json.loads((self.home / LEDGER_PATH).read_text("utf-8"))
        self.assertEqual(ledger["counts"],
                         {"tasks": 2, "messages": 3, "events": 2})
        self.assertEqual([t["id"] for t in ledger["tasks"]], ["gt-a", "gt-b"])
        self.assertEqual(ledger["timers"][0]["state"], "pending")  # 枚举落值
        self.assertEqual(ledger["cursors"], {"d": 1})
        self.assertEqual(ledger["receipts"][0]["status"], "delivered")
        self.assertIn("approvals", ledger)  # Req: F210 投影补齐（翻转旧缺席锚）
        self.assertEqual(ledger["approvals"][0]["state"], "pending")
        self.assertEqual(ledger["credentials"], "excluded (Req: F140 断言8)")
        text = (self.home / LEDGER_PATH).read_text("utf-8")
        self.assertEqual(json.dumps(ledger, ensure_ascii=False,
                                    sort_keys=True, indent=1), text)

    def test_journal_untouched_stale_sweep_and_restart_equivalence(self):
        before = _journal_facts(self.home)
        first = export_home(self.home)
        self.assertEqual(_journal_facts(self.home),
                         (first["journal"]["head"], first["journal"]["txs"]))
        self.assertEqual(_journal_facts(self.home), before)  # 派生零触碰
        snapshot = self._derived()
        (self.home / "state" / "messages" / "00000002.md").unlink()
        (self.home / "events.jsonl").write_text('{"ts": 4.0, "actor": "t')
        (self.home / "state" / "messages" / "00000000.md").write_bytes(
            b"id: 0\nstale\n\nx")  # id≤快照 max 的库外件——清扫
        (self.home / "state" / "messages" / "00000009.md").write_bytes(
            b"id: 9\nnewer\n\nx")  # 快照外新件——保留
        export_home(self.home)  # 重启等价：重开重放（新实例）再导出
        again = self._derived()
        self.assertEqual(sorted(again), [
            "events.jsonl", "state/ledger.json",
            "state/messages/00000001.md", "state/messages/00000002.md",
            "state/messages/00000003.md", "state/messages/00000009.md"])
        self.assertEqual(again["state/messages/00000009.md"],
                         b"id: 9\nnewer\n\nx")
        for rel in ("state/messages/00000001.md",
                    "state/messages/00000002.md",
                    "state/messages/00000003.md",
                    "events.jsonl", "state/ledger.json"):
            self.assertEqual(again[rel], snapshot[rel], rel)
        self.assertEqual(_journal_facts(self.home), before)

    def test_secret_exclusion_and_no_sqlite_file(self):
        export_home(self.home)
        faces = [(self.home / "events.jsonl").read_bytes(),
                 (self.home / LEDGER_PATH).read_bytes()]
        faces += [p.read_bytes() for p in
                  (self.home / "state" / "messages").glob("*.md")]
        for face in faces:
            self.assertNotIn(TOKEN.encode(), face)  # 明文牌不出导出面
        self.assertFalse((self.home / "state" / "agora.db").exists())

    def test_missing_journal_rejected(self):
        empty = self.work / "nohome"
        empty.mkdir()
        with self.assertRaises(CutoverError) as cm:
            export_home(empty)
        self.assertEqual(cm.exception.code, "no_journal")
        r = agora("export", "--home", str(empty))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stderr)["error"]["code"], "no_journal")


class TestGitCutoverBackup(_Scratch):
    def setUp(self):
        super().setUp()
        self.home = git_seed(self.work)
        self.dest = self.work / "journal.bundle"

    def test_bundle_verified_counts_and_no_plaintext(self):
        report = backup_home(self.home, self.dest)
        self.assertEqual(report["backend"], "git")
        self.assertTrue(report["verified"])
        self.assertEqual(report["ref"], JOURNAL_REF)
        self.assertEqual(report["counts"],
                         {"tasks": 2, "messages": 3, "events": 2, "txs": 1})
        self.assertTrue(self.dest.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(self.dest).st_mode), 0o600)
        st = GitStore(self.home / "state")  # head 对账（盘面真值）
        try:
            self.assertEqual(report["head"], st.head)
        finally:
            st.close()
        heads = _bundle_heads(self.dest, self.home / "state")  # 独立校验
        self.assertEqual(heads.get(JOURNAL_REF), report["head"])
        self.assertNotIn(TOKEN.encode(), self.dest.read_bytes())

    def test_tmp_cleanup_on_failure(self):
        import unittest.mock
        from agorad.gitcutover import _precreate_private
        tmp = self.dest.with_name(self.dest.name + ".tmp")
        victim = self.work / "victim.txt"
        victim.write_text("do-not-truncate")
        tmp.symlink_to(victim)  # 预置符号链接（C 册 R1）
        with self.assertRaises(OSError):  # O_EXCL＋O_NOFOLLOW 独占闸
            _precreate_private(tmp)
        self.assertEqual(victim.read_text(), "do-not-truncate")  # 未写穿
        r = backup_home(self.home, self.dest)  # 全流程：预清自愈残件后成功
        self.assertTrue(r["verified"])
        self.assertFalse(tmp.is_symlink())
        with unittest.mock.patch.object(
                GitStore, "bundle_journal",
                side_effect=StorageError("boom")):
            with self.assertRaises(CutoverError) as cm:
                backup_home(self.home, self.work / "b2.bundle")
        self.assertEqual(cm.exception.code, "backup_failed")
        self.assertFalse((self.work / "b2.bundle.tmp").exists())  # 零残件
        self.assertFalse((self.work / "b2.bundle").exists())
        with unittest.mock.patch.object(
                GitStore, "verify_bundle",
                side_effect=StorageError("bad")):
            with self.assertRaises(CutoverError) as cm:
                backup_home(self.home, self.work / "b3.bundle")
        self.assertEqual(cm.exception.code, "backup_verify_failed")
        self.assertFalse((self.work / "b3.bundle.tmp").exists())
        self.assertFalse((self.work / "b3.bundle").exists())
        r = agora("backup", "--home", str(self.home),
                  "--out", str(self.work / "b4.bundle"))
        self.assertEqual(r.returncode, 0, r.stderr)  # 失败后重试可成功

    def test_existing_destination_refused(self):
        backup_home(self.home, self.dest)
        with self.assertRaises(CutoverError) as cm:
            backup_home(self.home, self.dest)
        self.assertEqual(cm.exception.code, "backup_exists")


class TestGitCutoverSwitchRollback(_Scratch):
    def test_integrity_gate_zero_action(self):
        old, new = git_pair(self.work)
        objs = sorted(p for p in
                      (new / "state" / "journal.git" / "objects").rglob("*")
                      if p.is_file())
        os.chmod(objs[0], 0o644)  # git 松散对象只读（0444）——先放开再腐蚀
        objs[0].write_bytes(b"garbage-not-an-object")  # 对象字节腐蚀
        with self.assertRaises(CutoverError) as cm:
            switch(old, new)
        self.assertEqual(cm.exception.code, "integrity_gate_failed")
        self.assertTrue((old / "keep.txt").is_file())  # 零动作
        self.assertTrue((new / MARKER).is_file())
        self.assertFalse(old.with_name(old.name + ".swapped").exists())
        old2, new2 = git_pair(self.work, "2")
        (new2 / ".agora" / "root.token").unlink()  # 活牌 secret 缺席
        with self.assertRaises(CutoverError) as cm:
            switch(old2, new2)
        self.assertEqual(cm.exception.code, "integrity_gate_failed")
        self.assertTrue((old2 / "keep.txt").is_file())

    def test_gate_order_marker_siblings_foreign_ledger(self):
        old, new = git_pair(self.work)
        (new / MARKER).unlink()
        with self.assertRaises(CutoverError) as cm:
            switch(old, new)
        self.assertEqual(cm.exception.code, "new_home_incomplete")
        _marker(new)
        elsewhere = git_seed(self.work / "elsewhere", "v3")
        _marker(elsewhere)
        with self.assertRaises(CutoverError) as cm:
            switch(old, elsewhere)
        self.assertEqual(cm.exception.code, "not_siblings")
        (new / "state" / "agora.db").write_bytes(b"sqlite here")
        with self.assertRaises(CutoverError) as cm:
            switch(old, new)
        self.assertEqual(cm.exception.code, "foreign_ledger")
        self.assertTrue((old / "keep.txt").is_file())  # 均零动作
        (new / "state" / "agora.db").unlink()

    def test_switch_smoke_manifest_swap_and_rollback(self):
        # Req: F218——迁移面已删：切换对改 git_pair（v2 桩 old＋git seed
        # new）；报告件手工落盘供清单指纹对账（真迁移产物随 v2 删）
        old, new = git_pair(self.work)
        (new / REPORT_PATH).write_text(
            json.dumps({"switch_prepared": True}, indent=1), encoding="utf-8")
        report = switch(old, new)
        self.assertEqual(report["backend"], "git")
        self.assertEqual(report["smoke_tasks"], 2)  # 冒烟：任务面整读（git seed 2 任务）
        manifest = json.loads((old / SWITCH_MANIFEST).read_text("utf-8"))
        self.assertEqual((manifest["head"], manifest["txs"]),
                         (report["journal"]["head"],
                          report["journal"]["txs"]))
        self.assertEqual(
            manifest["migration_report"]["sha256"],
            hashlib.sha256((old / REPORT_PATH).read_bytes()).hexdigest())
        self.assertIsInstance(manifest["switched_at_ms"], int)
        self.assertEqual(_journal_facts(old),
                         (manifest["head"], manifest["txs"]))
        self.assertTrue((old / "state" / "journal.git").is_dir())
        self.assertFalse((old / "state" / "agora.db").exists())
        swapped = old.with_name(old.name + ".swapped")
        self.assertTrue((swapped / "keep.txt").is_file())  # v2 桩 home 原样驻 swapped
        out = rollback(old, new)  # 切换后零业务写——放行回滚
        self.assertEqual(out["rolled_back_to"], str(old))
        self.assertTrue((old / "keep.txt").is_file())  # v2 桩回位
        self.assertFalse(swapped.exists())
        self.assertEqual(_journal_facts(new),
                         (manifest["head"], manifest["txs"]))  # git home 无损

    def test_rollback_blocked_after_business_tx(self):
        old, new = git_pair(self.work)
        switch(old, new)
        st = GitStore(old / "state")  # 业务 tx：新消息前移 journal
        try:
            with st.uow():
                st.insert_message(ts_ms=99_000, task_id="gt-a",
                                  kind="note", from_sid="w", to_sid="d",
                                  body=b"post-switch")
        finally:
            st.close()
        with self.assertRaises(CutoverError) as cm:
            rollback(old, new)
        self.assertEqual(cm.exception.code, "rollback_blocked")
        self.assertFalse(cm.exception.recoverable)
        self.assertIn("手工", cm.exception.message)  # 显式人工路径
        self.assertTrue((old / "state" / "journal.git").is_dir())  # 双侧不动
        self.assertTrue(old.with_name(old.name + ".swapped").is_dir())
        self.assertFalse(new.exists())
        r = agora("rollback", "--old", str(old),
                  "--new", str(new))
        self.assertEqual(r.returncode, 2)  # 终局（人工决策面）
        manifest = json.loads((old / SWITCH_MANIFEST).read_text("utf-8"))
        manifest["head"], manifest["txs"] = _journal_facts(old)  # 清障重锚
        (old / SWITCH_MANIFEST).write_text(
            json.dumps(manifest, sort_keys=True), encoding="utf-8")
        out = rollback(old, new)
        self.assertEqual(out["v3_home_at"], str(new))

    def test_rollback_manifest_missing_and_target_exists(self):
        old, new = git_pair(self.work)
        switch(old, new)
        (old / SWITCH_MANIFEST).unlink()
        with self.assertRaises(CutoverError) as cm:
            rollback(old, new)
        self.assertEqual(cm.exception.code, "switch_manifest_missing")
        self.assertTrue((old / "state" / "journal.git").is_dir())
        old2, new2 = git_pair(self.work, "2")
        switch(old2, new2)
        (old2 / SWITCH_MANIFEST).write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(CutoverError) as cm:  # 合法 JSON 非对象
            rollback(old2, new2)
        self.assertEqual(cm.exception.code, "switch_manifest_missing")
        self.assertTrue((old2 / "state" / "journal.git").is_dir())
        old3, new3 = git_pair(self.work, "3")
        switch(old3, new3)
        bad = json.loads((old3 / SWITCH_MANIFEST).read_text("utf-8"))
        bad["txs"] = True  # bool 不冒充 int 锚（真值相等也不放行）
        (old3 / SWITCH_MANIFEST).write_text(
            json.dumps(bad, sort_keys=True), encoding="utf-8")
        with self.assertRaises(CutoverError) as cm:
            rollback(old3, new3)
        self.assertEqual(cm.exception.code, "switch_manifest_missing")
        self.assertTrue((old3 / "state" / "journal.git").is_dir())
        self.assertFalse(new3.exists())
        old2, new2 = git_pair(self.work, "2b")
        switch(old2, new2)
        new2.mkdir()
        with self.assertRaises(CutoverError) as cm:
            rollback(old2, new2)
        self.assertEqual(cm.exception.code, "rollback_target_exists")
        self.assertTrue((old2 / "state" / "journal.git").is_dir())

    def test_swap_failure_recovery(self):
        import unittest.mock
        old, new = git_pair(self.work)
        real_rename = os.rename

        def make_flaky(bad):
            calls = {"n": 0}

            def flaky(a, b):
                calls["n"] += 1
                if calls["n"] in bad:
                    raise OSError(5, "popularity")
                return real_rename(a, b)
            return flaky

        with unittest.mock.patch("agorad.cutover.os.rename",
                                 make_flaky({2})):
            with self.assertRaises(CutoverError) as cm:  # 第二步败＝回退
                switch(old, new)
        self.assertEqual(cm.exception.code, "swap_failed")
        self.assertTrue((old / "keep.txt").is_file())  # 第一步已回退
        self.assertTrue((new / MARKER).is_file())
        swapped = old.with_name(old.name + ".swapped")
        with unittest.mock.patch("agorad.cutover.os.rename",
                                 make_flaky({2, 3})):
            with self.assertRaises(CutoverError) as cm:  # 回退也败＝手工
                switch(old, new)
        self.assertEqual(cm.exception.code, "swap_broken")
        self.assertIn("mv", cm.exception.message)
        self.assertTrue(swapped.is_dir())  # 现场保持
        self.assertFalse(old.exists())
        real_rename(swapped, old)  # 手工归位（错误文案给的路）

    def test_cli_backend_flag_removed_fail_closed(self):  # Req: F218
        # --backend 旗随 v2/SQLite 半面删除：argparse 拒未知参（exit 2 零动作）
        git_home = git_seed(self.work / "v3git2")
        r = agora("export", "--home", str(git_home))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["backend"], "git")
        bad = agora("export", "--backend", "oracle", "--home",
                    str(git_home))
        self.assertEqual(bad.returncode, 2)  # 旗已删：未知参 fail-closed


if __name__ == "__main__":
    unittest.main()
