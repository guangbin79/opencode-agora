"""Req: F207 — 邮件面 v3 新家：email.json opt-in 外呼＋终态邮件人话渲染。

core/health.send_email 与 core/msg._human_mail 的平移落点（v3+git 切换
Task 1.3；v2 删除后邮件功能不得静默消失——切换计划 Review Focus #4）。
分层（§1）：服务层邮件件只 import stdlib＋agorad.domain，禁 import v2
core 面（test_architecture.py 分层锁）。

审计事件名 email_sent/email_failed、actor=health 与 v2 逐字同形（差分
器 F211 对账面；邮件基建历史归属 health）。F171 人话渲染纯函数：不查 git
不 IO 不抛；origin_ahead 投影 v3 DeliveryState 缺席→恒「本地已同步」
（push 提醒归 F110 unpublished 升级承担——有意差异，见 F207 条目）。
"""
import json
import shlex
import subprocess
import time
from pathlib import Path

from agorad.domain import Event, epoch_ms

MAIL_WORD = {"merged": "已合并", "closed": "已收口",   # Req: F171 终态状态词
             "blocked": "受阻", "cancelled": "已取消"}


def _mail_runner(cmd, input_text):
    """缺省邮件外呼：正文走 stdin，30s 超时；非零退出抛异常由调用方吞
    （v2 core/health._subprocess_runner 同款——与 gate runner 契约分立）。"""
    r = subprocess.run(cmd, input=input_text, text=True, timeout=30,
                       capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode:
        # Req: F238：附 stderr 使 email_failed error 真达诊断（缺席回退 str(e)）
        raise subprocess.CalledProcessError(r.returncode, cmd,
                                            stderr=r.stderr)
    return r


def send_email(home, repo, tid, body_text, runner=None):
    """可选邮件外呼（F63；core/health.send_email v3 新家）：opt-in。

    email.json 缺失/坏 JSON/缺字段→静默跳过返回 False（零行为）；失败/
    超时吞异常（邮件尽力而为）。成败各落一行审计事件（actor=health，
    事件名与 v2 逐字同形）；审计败尽力而为不回滚外呼结果。返回 bool：
    True＝发送成功；False＝未配置或发送失败（调用方据此不占去重窗）。
    shortcut: 同步外呼 ≤30s/封（v2 同款可接受上限：终态/僵态皆稀有事件，
    health tick 批量同僵最坏 N×30s），规模化再改异步聚合单邮件"""
    try:
        cfg = json.loads((Path(home) / ".agora" / "email.json")
                         .read_text(encoding="utf-8"))
        to, command = cfg["to"], cfg["command"]
    except Exception:
        return False  # 未配置＝零行为（F5 opt-in 口径），如实报未发
    try:
        (runner or _mail_runner)(shlex.split(command), body_text)
        event, detail = "email_sent", {"to": to}
    except Exception as e:  # Req: F238 诊断留痕：stderr 优先（缺席回退消息）
        event = "email_failed"
        detail = {"to": to,
                  "error": str(getattr(e, "stderr", None) or e)[:200]}
    try:
        with repo.uow():
            repo.append_event(Event(
                seq=0, ts_ms=epoch_ms(time.time()), actor="health",
                event=event, task=tid, detail=detail))
    except Exception:
        pass  # 审计尽力而为（F54 口径）：外呼结果已定，败不重试不抛
    return event == "email_sent"


def human_mail(tid, to, text, task):
    """Req: F171 终态邮件人话渲染（core/msg._human_mail v3 新家）：邮件面
    与会话行分家。首行＝邮件主题 [agora] 状态词：{title}（{tid}）（title
    缺失回退 tid 不重复）；正文＝概述行＋事实行（sha 在案才给）＋merged
    专属（本地同步提醒＋收尾沉淀提醒）＋原始通知行兜底。纯字符串拼接，
    不查 git 不 IO 不抛；to 已由调用方 TERMINAL_MAIL 闸住（函数内不防）。
    title 可源自 worker 建单——剥控制字符＋截 120 字符净化（v2 评审 C 册
    R1：ANSI 转义/信封单行健壮性）。"""
    title = ("".join(c for c in str(task.title or tid)
                     if not ("\x00" <= c <= "\x1f"
                             or "\x7f" <= c <= "\x9f"))[:120]) or tid
    subject = (f"[agora] {MAIL_WORD[to]}：{title}（{tid}）" if title != tid
               else f"[agora] {MAIL_WORD[to]}：{tid}")
    lines = []
    if to == "merged":
        lines.append(f"「{title}」已通过验证并自动合并。")
    elif to == "closed":
        lines.append("任务收口（环境已回收）。")
    elif to == "blocked":
        lines.append("任务受阻——需重派（dispatch）或取消（cancel）。")
    else:
        lines.append("任务已取消。")
    delivery = task.delivery
    sha = task.commit or (delivery.commit if delivery is not None else None)
    if sha:  # 事实行整行 sha 闸：缺则省略
        branch = ((delivery.target_branch if delivery is not None else None)
                  or task.target_branch)
        repo = str(task.project_dir or "").rstrip("/").rsplit("/", 1)[-1]
        lines.append(f"· 仓库/分支：{repo} · {branch}（提交 {str(sha)[:7]}）")
    if to == "merged":
        # Req: F110/F171（F213 差分收官补齐）：v2 gate 交付投影 origin_ahead
        # ——v3 _finish_delivered 同位采集、ahead>0 随行 push 提醒（与 v2 同文）
        ahead = getattr(delivery, "origin_ahead", None)
        lines.append(f"· 本地已同步；远端尚未推送（领先 {ahead} 个提交）"
                     "→ 需要你手动 git push"
                     if type(ahead) is int and ahead > 0  # bool 非 int 语义
                     else "· 本地已同步")
        lines.append("· 收尾提醒：本任务笔记/任务页做一次知识沉淀（knowledge ingest）")
    lines.append(f"· 原始通知：{text}")
    return subject + "\n\n" + "\n".join(lines)
