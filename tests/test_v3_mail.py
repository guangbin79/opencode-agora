"""Req: F207 — v3 邮件面（email.json opt-in＋F63 终态必达＋F171 人话化）
＋F125 诊断通知引用优先。

A 类锚移植（v2 行为真源→v3 等价锚，Task 0 矩阵 test-coverage-v3.md
§3.1 F198 行）：test_core_health.py F63 段（opt-in/静默跳过/失败吞）→
TestSendEmail；test_core_msg.py 人话化段（TestLifecycleNotify F63 必达/
60s 窗/重放去重＋TestHumanMail 渲染矩阵）→ TestTerminalMail＋
TestTerminalMailFlow（经真 TaskService 终态路径——生产接线）＋
TestHumanMail；test_notification_refs.py 全部（A/A2/A3/C/D/E/F＋触发
矩阵）→ TestReferenceLines（MessagingService 注入面）＋compose 生产装配
→ TestComposeOptIn（真 V3Stack＋真 subprocess cat 外呼）。

测试四象限：正常（email.json 在→终态邮件出＋人话字段；digest 头带引用）；
负路径（email.json 缺/坏 JSON→静默跳过；发送失败/外缝异常→吞异常不断链
）；崩溃恢复（邮件失败不阻断消息落库——消息行先落库不变式）；幂等
（60s 窗 merged→closed 邻对恰一封＋(tid,to,updated) 重放去重——F144 口径
保持）。v3 有意差异：origin_ahead 投影缺席→merged 恒「本地已同步」
（push 提醒归 F110 unpublished 升级承担，见 docs/reqs/entries/F207.md）。
"""
import json
import os
import subprocess
import unittest
from unittest import mock

from agorad import compose, domain
from agorad.mail import human_mail, send_email
from agorad.messaging import MessagingService
from agorad.gitstore import GitStore
from agorad.tasksvc import TaskService
from tests import v3_harness as harness

SHA = "678f6912345678901234567890123456789abcdef"
SUMMARY = "修复登录超时"
LONG = "诊断正文起点 " + "x" * 300  # > REF_LEN(240)：长诊断触发引用


class OcStub:
    """OC 桩（stub_opencode 桩约定的单测内联形态）：记录注入通道/sid/
    文本；mode＝raise 抛异常／false 返回 False。"""

    def __init__(self, mode=None):
        self.calls = []  # (channel, sid, text)
        self.mode = mode

    def _record(self, channel, sid, text):
        self.calls.append((channel, sid, text))
        if self.mode == "raise":
            raise RuntimeError("oc down")
        return self.mode != "false"

    def inject(self, sid, text):
        return self._record("inject", sid, text)

    def inject_silent(self, sid, text):
        return self._record("silent", sid, text)

    def inject_notify(self, sid, text):
        return self._record("notify", sid, text)


class FakeClock:
    def __init__(self, ms=1_000_000):
        self.ms = ms

    def __call__(self):
        return self.ms

    def advance(self, delta_ms):
        self.ms += delta_ms


class _FileExporter:
    """导出成功面：真写 state/messages/<id>.md（v2 store 布局），返回相对
    路径——msg= 引用行不悬空锚。"""

    def __init__(self, home):
        self.home = home

    def export(self, msg):
        rel = f"state/messages/{msg.id:08d}.md"
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        body = msg.body.decode("utf-8", "replace") if isinstance(
            msg.body, (bytes, bytearray)) else str(msg.body)
        path.write_text(f"id: {msg.id}\ntask: {msg.task_id}\n\n{body}",
                        encoding="utf-8")
        return rel


class _GitxStub:
    """gitx 空脸桩：transition/cancel 终态路径不触 git 面（env_dir 缺席＝
    回收免判定）。"""

    def remove_env(self, env_dir):
        raise AssertionError("终态路径不应触 env 回收")

    def rescue_ref(self, project_dir, sha, tid):  # Req: F235 空脸：不产事件
        return None


class _Base(unittest.TestCase):
    TID = "ag-t13"

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.storage = GitStore(self.home.state)
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.mailed = []  # F63 邮件外呼记录：[(tid, body)]
        with self.storage.uow():
            self.storage.upsert_task(self._task())

    def _task(self, **over):
        fields = dict(id=self.TID, state="done", title=SUMMARY,
                      project_dir="/home/u/opencode-agora",
                      target_branch="main", commit=SHA,
                      delivery=domain.DeliveryState(
                          target_branch="main", commit=SHA),
                      dispatcher_sid="ses-d1",
                      root_sid="ses-d1")  # Req: F241 主会话缺省（判据锚）
        fields.update(over)
        return domain.Task(**fields)

    def _mailer(self):
        def _m(tid, body):
            self.mailed.append((tid, body))
            return True
        return _m

    def _svc(self, mailer="default"):
        return MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, exporter=_FileExporter(self.home.path),
            mailer=self._mailer() if mailer == "default" else mailer)

    def _email_events(self):
        return [e for e in self.storage.events_for_task(self.TID)
                if e.event.startswith("email")]

    def _wire_email(self):
        (self.home.path / ".agora" / "email.json").write_text(
            json.dumps({"to": "ops@example.com", "command": "mail-send ops"}),
            encoding="utf-8")


class TestSendEmail(_Base):
    """F63 opt-in 单元锚（test_core_health.py F63 段移植）：配置在→
    shlex 拆参＋stdin 正文＋审计；缺/坏 JSON/缺字段→静默零外呼；失败→
    email_failed 返 False（不占窗可重试）。"""

    def test_configured_sends_and_audits(self):
        self._wire_email()
        calls = []
        ok = send_email(str(self.home.path), self.storage, self.TID,
                        "任务 body",
                        runner=lambda cmd, inp: calls.append((cmd, inp)))
        self.assertTrue(ok)
        self.assertEqual(calls, [(["mail-send", "ops"], "任务 body")])
        self.assertEqual([(e.event, e.actor, e.detail.get("to"))
                          for e in self._email_events()],
                         [("email_sent", "health", "ops@example.com")])

    def test_missing_file_silent_zero_events(self):
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x"))
        self.assertEqual(self._email_events(), [])  # 零审计＝零外呼

    def test_bad_json_or_missing_field_silent(self):
        p = self.home.path / ".agora" / "email.json"
        p.write_text("{not json", encoding="utf-8")  # 坏 JSON：不崩不外呼
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x"))
        p.write_text('{"to": "ops@example.com"}', encoding="utf-8")  # 缺 command
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x"))
        self.assertEqual(self._email_events(), [])

    def test_failure_returns_false_and_audits(self):
        self._wire_email()

        def boom(cmd, inp):
            raise RuntimeError("mail down")
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x", runner=boom))
        self.assertEqual([e.event for e in self._email_events()],
                         ["email_failed"])  # 败不抛：调用方按 False 处置

    def test_failure_stderr_traced(self):  # Req: F238 失败诊断留痕
        self._wire_email()

        def boom(cmd, inp):
            e = subprocess.CalledProcessError(1, ["mail-send", "ops"])
            e.stderr = "sendmail: recipient rejected"
            raise e
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x", runner=boom))
        (ev,) = self._email_events()
        self.assertIn("recipient rejected", ev.detail.get("error", ""))

    def test_failure_message_fallback_and_cap(self):  # Req: F238
        self._wire_email()

        def boom(cmd, inp):
            raise RuntimeError("mail down: SMTP 550 " + "y" * 300)
        self.assertFalse(send_email(str(self.home.path), self.storage,
                                    self.TID, "x", runner=boom))
        (ev,) = self._email_events()
        err = ev.detail.get("error", "")
        self.assertIn("SMTP 550", err)
        self.assertLessEqual(len(err), 200)  # 截前 200 字防审计行膨胀


class TestTerminalMailGrading(_Base):
    """Req: F237 终态邮件分级旋钮＋Req: F241 收件判据：abnormal_only=True
    时 merged/closed 不发不占窗；cancelled 一律零邮件（不发不占窗，F241
    已从 TERMINAL_MAIL 除名）；blocked/merged/closed 仅主会话任务
    （root_sid=ses*）发。缺省 all 的 60s 窗语义不动（锚在 TestTerminalMail）。
    未知值＝all 属 compose 装配映射，锚在 TestComposeOptIn。"""

    def _svc_grade(self):
        return MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, exporter=_FileExporter(self.home.path),
            mailer=self._mailer(), abnormal_only=True)

    def test_abnormal_only_skips_merged_and_closed(self):
        svc = self._svc_grade()
        svc.mail_transition(self.TID, "merged", "x", self._task())
        svc.mail_transition(self.TID, "closed", "y", self._task())
        self.assertEqual(self.mailed, [])  # 正常终态静默：不发不占窗

    def test_abnormal_only_sends_blocked_not_cancelled(self):  # Req: F241
        svc = self._svc_grade()
        svc.mail_transition(self.TID, "blocked", "x", self._task())
        svc.mail_transition(self.TID, "cancelled", "y", self._task())
        self.assertEqual([t for t, _ in self.mailed],
                         [self.TID])  # blocked 照发；cancelled 零邮件

    def test_cancelled_zero_mail_even_main_session(self):  # Req: F241 断言e
        self._svc().mail_transition(self.TID, "cancelled", "任务已取消",
                                    self._task(root_sid="ses-u1"))
        self.assertEqual(self.mailed, [])  # 一律零邮件（all 模式亦不发）

    def test_blocked_subagent_task_zero_mail(self):  # Req: F241 断言f
        self._svc().mail_transition(self.TID, "blocked", "受阻",
                                    self._task(root_sid="issue-agent:x"))
        self.assertEqual(self.mailed, [])  # 非主会话（子代理）静默

    def test_blocked_main_session_task_mails(self):  # Req: F241 断言g
        self._svc().mail_transition(self.TID, "blocked", "受阻",
                                    self._task(root_sid="ses-u1"))
        self.assertEqual(len(self.mailed), 1)

    def test_default_all_keeps_merged_mail(self):
        self._svc().mail_transition(
            self.TID, "merged", "x", self._task())  # 缺省零变化
        self.assertEqual(len(self.mailed), 1)


class TestTerminalMail(_Base):
    """F63 终态邮件必达（test_core_msg.py TestLifecycleNotify F63 段移植
    ——经 messaging.mail_transition）：人话渲染、60s 窗只吞 merged→closed
    门尾邻对、(tid,to,updated) 重放去重、外缝异常吞。"""

    def test_terminal_mail_humanized(self):
        self._svc().mail_transition(
            self.TID, "closed", "任务 t1 已 closed；commit=abc", self._task())
        self.assertEqual(len(self.mailed), 1)
        mail = self.mailed[0][1]
        self.assertTrue(mail.startswith(
            f"[agora] 已收口：{SUMMARY}（{self.TID}）\n\n"))  # Req: F171 主题行
        lines = mail.splitlines()
        self.assertIn("任务收口（环境已回收）。", lines)
        self.assertIn("· 仓库/分支：opencode-agora · main（提交 678f691）",
                      lines)  # 事实行（sha 在案）
        self.assertIn("· 原始通知：任务 t1 已 closed；commit=abc", lines)

    def test_non_terminal_no_email(self):
        self._svc().mail_transition(self.TID, "reopened", "同步冲突",
                                    self._task())
        self.assertEqual(self.mailed, [])

    def test_replay_same_transition_deduped(self):
        task = self._task()
        svc = self._svc()
        svc.mail_transition(self.TID, "blocked", "任务受阻", task)  # F241：cancelled 已除名
        svc.mail_transition(self.TID, "blocked", "任务受阻", task)
        self.assertEqual(len(self.mailed), 1)  # 同 (tid,to,updated) 恰一封

    def test_merged_then_closed_window_single_email(self):
        task = self._task()
        svc = self._svc()
        svc.mail_transition(self.TID, "merged", "@abc1234", task)
        svc.mail_transition(self.TID, "closed", "commit=abc1234", task)
        self.assertEqual([b.splitlines()[0] for _, b in self.mailed],
                         [f"[agora] 已合并：{SUMMARY}（{self.TID}）"
                          ])  # 恰一封（窗吞 closed）

    def test_blocked_then_merged_same_window_both_sent(self):
        task = self._task()
        svc = self._svc()
        svc.mail_transition(self.TID, "blocked", "已 blocked", task)
        reworked = self._task(updated_ms=(task.updated_ms or 0) + 1_000)
        svc.mail_transition(self.TID, "merged", "@abc1234", reworked)
        self.assertEqual([b.splitlines()[0] for _, b in self.mailed],
                         [f"[agora] 受阻：{SUMMARY}（{self.TID}）",
                          f"[agora] 已合并：{SUMMARY}（{self.TID}）"
                          ])  # 窗不跨终态对吞：两封各达

    def test_window_expiry_refires_after_60s(self):
        task = self._task()
        svc = self._svc()
        svc.mail_transition(self.TID, "merged", "@abc1234", task)
        self.clock.advance(30_000)
        svc.mail_transition(self.TID, "closed", "commit=abc1234", task)  # 窗内吞
        self.clock.advance(31_000)
        later = self._task(updated_ms=(task.updated_ms or 0) + 61_000)
        svc.mail_transition(self.TID, "blocked", "请重派或取消", later)
        self.assertEqual([b.splitlines()[-1] for _, b in self.mailed],
                         ["· 原始通知：@abc1234", "· 原始通知：请重派或取消"])

    def test_failed_send_window_not_consumed_retry_on_next(self):
        attempts, results = [], iter([False, True])
        svc = self._svc(
            mailer=lambda tid, b: attempts.append(b) or next(results))
        task = self._task()
        svc.mail_transition(self.TID, "merged", "@abc1234", task)  # 败：窗不占
        svc.mail_transition(self.TID, "closed", "commit=abc1234",
                            task)  # 窗未占：重试再发
        self.assertEqual(len(attempts), 2)  # 第二封未被窗吞

    def test_mailer_exception_swallowed(self):
        def boom(tid, body):
            raise RuntimeError("mail down")
        self._svc(mailer=boom).mail_transition(
            self.TID, "cancelled", "任务已取消", self._task())  # 不抛
        self.assertEqual(self.mailed, [])

    def test_mailer_none_noop(self):
        self._svc(mailer=None).mail_transition(
            self.TID, "merged", "x", self._task())  # 不抛不外呼
        self.assertEqual(self.mailed, [])


class TestTerminalMailFlow(_Base):
    """F63 经真 TaskService 终态路径（生产接线——tasksvc.transition/
    _settle_cancel 结算后外呼）：消息落库先行不变式＋必达独立于
    dispatcher 登记。"""

    def _tasksvc(self, mailer):
        messaging = MessagingService(
            self.storage, self.oc, home=str(self.home.path),
            clock=self.clock, mailer=mailer)
        return TaskService(self.storage, _GitxStub(), self.oc,
                           messaging=messaging, home=str(self.home.path),
                           clock=self.clock)

    def test_merged_transition_sends_mail_and_result(self):
        sent = []
        ts = self._tasksvc(
            mailer=lambda tid, b: sent.append((tid, b)) or True)
        res = ts.transition(self.TID, "merged")
        self.assertEqual(res, {"ok": True, "state": "merged"})
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0][1].startswith(
            f"[agora] 已合并：{SUMMARY}（{self.TID}）"))  # Req: F171 渲染体
        (m,) = self.storage.messages_for_sid("ses-d1")
        self.assertEqual((m.kind, m.body.decode("utf-8")),
                         ("result", f"任务 {self.TID} merged"))  # 会话行不变

    def test_mailer_failure_does_not_block_message_persist(self):
        # 崩溃恢复象限：外缝炸→终态消息照常落库直投（落库先行不变式）
        def boom(tid, body):
            raise RuntimeError("mail down")
        ts = self._tasksvc(mailer=boom)
        res = ts.transition(self.TID, "merged")  # 不抛
        self.assertEqual(res, {"ok": True, "state": "merged"})
        (m,) = self.storage.messages_for_sid("ses-d1")
        self.assertEqual(m.body.decode("utf-8"), f"任务 {self.TID} merged")

    def test_unregistered_dispatcher_mail_still_sent(self):
        # 必达恰在故障场景兑现：dispatcher 未登记＝会话行零，邮件照发
        with self.storage.uow():
            self.storage.upsert_task(self._task(dispatcher_sid=None))
        sent = []
        ts = self._tasksvc(
            mailer=lambda tid, b: sent.append((tid, b)) or True)
        ts.transition(self.TID, "merged")
        self.assertEqual(self.storage.messages_for_sid("ses-d1"), [])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], self.TID)

    def test_cancel_zero_mail_but_result_still_persists(self):  # Req: F241 断言e
        with self.storage.uow():
            self.storage.upsert_task(
                self._task(state="running", worker_sid="ses-w1"))
        sent = []
        ts = self._tasksvc(
            mailer=lambda tid, b: sent.append((tid, b)) or True)
        ts.cancel(self.TID, "ses-d1", "dispatcher")
        self.assertEqual(sent, [])  # cancelled 一律零邮件（不发不占窗）
        (m,) = self.storage.messages_for_sid("ses-d1")
        self.assertEqual(m.kind, "result")  # 会话行不受影响


class TestHumanMail(unittest.TestCase):
    """Req: F171 渲染矩阵（test_core_msg.py TestHumanMail 移植——task 行换
    domain.Task；会话行逐字节不变锚在 TestTerminalMailFlow）。v3 有意差异
    ：DeliveryState 无 origin_ahead 投影→恒「本地已同步」无 push 行。"""

    SHA = globals()["SHA"]
    SUMMARY = globals()["SUMMARY"]

    def _task(self, **over):
        fields = dict(id="t1", state="merged", title=self.SUMMARY,
                      project_dir="/home/u/opencode-agora",
                      target_branch="main", commit=self.SHA,
                      delivery=domain.DeliveryState(
                          target_branch="main", commit=self.SHA),
                      dispatcher_sid="d1", worker_sid="w1")
        fields.update(over)
        return domain.Task(**fields)

    def test_merged_full_form(self):
        detail = ("@678f691 local=synced——沉淀: 聚本任务 note/task page "
                  "走 knowledge ingest")
        mail = human_mail("t1", "merged", f"任务 t1 merged {detail}",
                          self._task())
        lines = mail.splitlines()
        self.assertEqual(lines[0],
                         f"[agora] 已合并：{self.SUMMARY}（t1）")
        self.assertEqual(lines[1], "")  # 主题与正文空一行
        self.assertIn(f"「{self.SUMMARY}」已通过验证并自动合并。", lines)
        self.assertIn("· 仓库/分支：opencode-agora · main（提交 678f691）",
                      lines)
        self.assertIn("· 本地已同步", lines)  # v3 无 origin_ahead 投影
        self.assertNotIn("git push", mail)
        self.assertIn("· 收尾提醒：本任务笔记/任务页做一次知识沉淀"
                      "（knowledge ingest）", lines)
        self.assertIn(f"· 原始通知：任务 t1 merged {detail}", lines)

    def test_sha_missing_omits_fact_line(self):
        task = self._task(commit=None, delivery=None)
        mail = human_mail("t1", "closed", "commit=…", task)
        self.assertNotIn("仓库/分支", mail)
        self.assertIn("· 原始通知：commit=…", mail.splitlines())

    def test_blocked_form(self):
        mail = human_mail("t1", "blocked", "任务 t1 blocked 3 次验证连败，"
                          "请重派或取消", self._task())
        self.assertEqual(mail.splitlines()[0],
                         f"[agora] 受阻：{self.SUMMARY}（t1）")
        self.assertIn("任务受阻——需重派（dispatch）或取消（cancel）。",
                      mail.splitlines())
        self.assertIn("· 原始通知：任务 t1 blocked 3 次验证连败，请重派或取消",
                      mail.splitlines())
        self.assertNotIn("收尾提醒", mail)

    def test_cancelled_form(self):
        mail = human_mail("t1", "cancelled", "任务 t1 已取消", self._task())
        self.assertEqual(mail.splitlines()[0],
                         f"[agora] 已取消：{self.SUMMARY}（t1）")
        self.assertIn("任务已取消。", mail.splitlines())
        self.assertIn("· 原始通知：任务 t1 已取消", mail.splitlines())

    def test_closed_form(self):
        mail = human_mail("t1", "closed", "任务 t1 closed commit=678f691",
                          self._task())
        self.assertEqual(mail.splitlines()[0],
                         f"[agora] 已收口：{self.SUMMARY}（t1）")
        self.assertIn("任务收口（环境已回收）。", mail.splitlines())
        self.assertIn("· 原始通知：任务 t1 closed commit=678f691",
                      mail.splitlines())

    def test_title_missing_falls_back_to_tid(self):
        mail = human_mail("t1", "merged", "@678f691", self._task(title=None))
        self.assertEqual(mail.splitlines()[0], "[agora] 已合并：t1")
        self.assertIn("「t1」已通过验证并自动合并。", mail.splitlines())

    def test_title_control_chars_stripped_and_capped(self):
        dirty = "红\x1b已合并：假主题\x07\n" + "长" * 200
        mail = human_mail("t1", "cancelled", "任务 t1 已取消",
                          self._task(title=dirty))
        self.assertEqual(mail.splitlines()[0],
                         f"[agora] 已取消：红已合并：假主题{'长' * 112}（t1）")
        self.assertNotIn("\x1b", mail)
        empty = human_mail("t1", "blocked", "请重派",
                           self._task(title="\x00\x1f\x7f"))
        self.assertEqual(empty.splitlines()[0],
                         "[agora] 受阻：t1")  # 净化后空值回退 tid


class TestReferenceLines(_Base):
    """Req: F207 (F125) 引用优先锚（test_notification_refs.py A/A2/A3/C/
    E/F＋触发矩阵移植——经 MessagingService 注入面；短消息零引用噪音、
    消息库 body 原文、digest 头引用优先）。"""

    def _set_artifact(self, path):
        with self.storage.uow():
            self.storage.upsert_task(self._task(
                state="running",
                gate=domain.GateState(gate_artifact=domain.Artifact(
                    task_id=self.TID, phase="verify", path=path))))

    def test_A_long_diagnostic_refs_before_body(self):
        msg = self._svc().post("ses-w1", "ses-d1", self.TID, "result", LONG)
        (channel, sid, text), = self.oc.calls
        self.assertEqual((channel, sid), ("inject", "ses-d1"))
        header = f"[agora] task {self.TID} result from ses-w1\n"
        self.assertTrue(text.startswith(header))
        for key in ("home=", "msg=", "page="):
            self.assertLess(len(header) - 1, text.index(key))  # 头后即引用
        self.assertIn(f"home={self.home.path}", text)
        self.assertIn(f"msg=state/messages/{msg.id:08d}.md", text)
        self.assertIn(f"page=wiki/tasks/{self.TID}.md", text)
        self.assertLess(text.index("page="), text.index(LONG[:16]))  # 引用先于正文
        (m,) = self.storage.messages_for_sid("ses-d1")  # A3：消息库 body 原文
        self.assertEqual(m.body, LONG.encode("utf-8"))

    def test_A3_pull_returns_raw_body(self):
        self.oc.mode = "false"  # 注入失败留库：补拉面返回原文
        msg = self._svc().post("ses-w1", "ses-d1", self.TID, "result", LONG)
        (got,) = self._svc().pull("ses-d1")
        self.assertEqual(got.id, msg.id)
        self.assertEqual(got.body, LONG.encode("utf-8"))
        self.assertNotIn(b"msg=state/messages", got.body)

    def test_A2_artifact_line_relative_when_in_home(self):
        self._set_artifact(str(self.home.path / "state/gate-artifacts/t1/d"))
        self._svc().post("ses-w1", "ses-d1", self.TID, "result", LONG)
        text = self.oc.calls[0][2]
        self.assertIn("artifact=state/gate-artifacts/t1/d", text)
        self.assertLess(text.index("artifact="), text.index(LONG[:16]))
        head = text[:240]
        for key in ("msg=", "artifact="):  # B 口径：前 240 字符内引用可达
            self.assertIn(key, head)

    def test_C_short_milestone_no_refs(self):
        self._svc().post("ses-w1", "ses-d1", self.TID, "milestone",
                         "verify 超软顶——无需操作")
        (channel, sid, text), = self.oc.calls
        self.assertEqual(text, f"[agora] task {self.TID} milestone "
                          "from ses-w1\nverify 超软顶——无需操作")
        self.assertNotIn("home=", text)  # 短 ack 零引用噪音

    def test_E_no_artifact_line_without_projection(self):
        self._svc().post("ses-w1", "ses-d1", self.TID, "result", LONG)
        text = self.oc.calls[0][2]
        self.assertIn(f"page=wiki/tasks/{self.TID}.md", text)
        self.assertNotIn("artifact=", text)

    def test_F_artifact_outside_home_absolute(self):
        self._set_artifact("/opt/elsewhere/artifact-1")
        self._svc().post("ses-w1", "ses-d1", self.TID, "result", LONG)
        self.assertIn("artifact=/opt/elsewhere/artifact-1",
                      self.oc.calls[0][2])

    def test_trigger_matrix(self):
        svc = self._svc()
        svc.post("ses-w1", "ses-d1", self.TID, "question", "verify 失败")
        self.assertIn("msg=state/messages/", self.oc.calls[0][2])  # 关键 kind＋标记
        self._set_artifact(str(self.home.path / "state/gate-artifacts/t1/d"))
        svc.post("ses-w1", "ses-d1", self.TID, "process", "输出尾部:\nboom")
        self.assertIn("msg=state/messages/",
                      self.oc.calls[1][2])  # 产物在案＋输出尾（非关键 kind）
        svc.post("ses-w1", "ses-d1", self.TID, "process", "普通短进度")
        self.assertNotIn("home=", self.oc.calls[2][2])  # 短消息零噪音

    def test_D_digest_header_refs_before_summaries(self):
        svc = self._svc()
        for i in range(5):
            svc.post("ses-w1", "ses-d1", self.TID, "note", f"n{i}")
        (channel, sid, text), = self.oc.calls
        self.assertEqual((channel, sid), ("silent", "ses-d1"))
        self.assertEqual(text,
                         f"[agora] 5 条过程消息（{self.TID}）\n"
                         f"home={self.home.path}\n"
                         "msgs_dir=state/messages\n"
                         "ids=1,2,3,4,5\n"
                         "#1 n0\n#2 n1\n#3 n2\n#4 n3\n#5 n4")
        self.assertLess(text.index("msgs_dir="), text.index("ids="))
        self.assertLess(text.index("ids="), text.index("#1 n0"))


class TestComposeOptIn(unittest.TestCase):
    """Req: F207 生产装配锚：真 V3Stack＋email.json 在案→emailer 接线
    （真 subprocess cat 外呼：rc=0→email_sent 审计）；缺文件→缺省 None
    零行为（opt-in）。邮件正文/渲染细节锚在 TestSendEmail/
    TestTerminalMail（此处只证装配面）。"""

    TID = "ag-t13"

    class _Oc:
        def inject(self, sid, text):
            return True

        inject_silent = inject_notify = inject

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        # 门端 daemon env 可带 AGORA_MAIL_TERMINAL=abnormal（F237 旋钮）——钉缺省口径不入测
        pin = mock.patch.dict(os.environ, {"AGORA_MAIL_TERMINAL": ""})
        pin.start()
        self.addCleanup(pin.stop)

    def _stack(self):
        stack = compose.V3Stack(self.home.path, oc=self._Oc(), gitx=_GitxStub(),
                                clock=FakeClock())
        self.addCleanup(stack.close)
        with stack.storage.uow():
            stack.storage.upsert_task(domain.Task(
                id=self.TID, state="done", title=SUMMARY,
                dispatcher_sid="ses-d1",
                root_sid="ses-d1"))  # Req: F241 主会话任务（终态邮件判据）
        return stack

    def test_email_json_wires_emailer_and_terminal_mail(self):
        (self.home.path / ".agora" / "email.json").write_text(
            json.dumps({"to": "ops@example.com", "command": "cat"}),
            encoding="utf-8")
        stack = self._stack()
        stack.tasks.transition(self.TID, "merged")
        evs = [e for e in stack.storage.events_for_task(self.TID)
               if e.event.startswith("email")]
        self.assertEqual([(e.event, e.detail.get("to")) for e in evs],
                         [("email_sent", "ops@example.com")])
        # 会话行照常落库（邮件与投递并线不断链）
        (m,) = stack.storage.messages_for_sid("ses-d1")
        self.assertEqual(m.kind, "result")

    def test_missing_email_json_keeps_default_none(self):
        stack = self._stack()
        stack.tasks.transition(self.TID, "merged")
        self.assertEqual([e for e in stack.storage.events_for_task(self.TID)
                          if e.event.startswith("email")], [])
        (m,) = stack.storage.messages_for_sid("ses-d1")
        self.assertEqual(m.kind, "result")  # 会话行不受影响

    def _wire_email(self):
        (self.home.path / ".agora" / "email.json").write_text(
            json.dumps({"to": "ops@example.com", "command": "cat"}),
            encoding="utf-8")

    def test_env_abnormal_suppresses_terminal_mail(self):  # Req: F237
        self._wire_email()
        with mock.patch.dict(os.environ,
                             {"AGORA_MAIL_TERMINAL": "abnormal"}):
            stack = self._stack()  # 装配点读 env；close 归 addCleanup
        stack.tasks.transition(self.TID, "merged")
        self.assertEqual([e for e in stack.storage.events_for_task(self.TID)
                          if e.event.startswith("email")], [])  # 正常终态静默
        (m,) = stack.storage.messages_for_sid("ses-d1")
        self.assertEqual(m.kind, "result")  # 会话行不受分级影响

    def test_env_unknown_value_falls_open_to_all(self):  # Req: F237
        self._wire_email()
        with mock.patch.dict(os.environ, {"AGORA_MAIL_TERMINAL": "loud"}):
            stack = self._stack()
        stack.tasks.transition(self.TID, "merged")
        evs = [e for e in stack.storage.events_for_task(self.TID)
               if e.event.startswith("email")]
        self.assertEqual([(e.event, e.detail.get("to")) for e in evs],
                         [("email_sent", "ops@example.com")])  # 未知值＝all 照发


if __name__ == "__main__":
    unittest.main()
