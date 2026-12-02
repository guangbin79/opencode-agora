"""Req: F138 — v3 health 应用服务（opencode-agora v3 P3-T10，设计 §4/§5）。

健康探活与升级拍人，语义自 v2 core/health.py 平移（F5 边沿判僵/F70 自检
提示/F72 env-gone/F110 交付终局观测/F124 受控等待解析/F25 推改拉；Req:
F160 僵死梯子后半段——nudge 后退避窗零产出→自动重派/zombie 升级；Req:
F130 verify_infra 驻留宽限兜底——dispatcher 失效到点自动重排恰一次）。
分层（§1）：仓库/oc/gitx/Notifier/recover 钩全 Protocol 构造注入——不
import access/storage，零 SQL（架构守卫在 test_architecture.py）；oc 探测
与 gitx 出版对账（网络/子进程面）恒在 UoW 外（§4）。

tick 顺序：wait_scan（F124 解析先行）→ 快照 → 逐活动任务探 worker 会话
（死→recover 钩 reinject 决策〔可桩化，真实重建归 T13 e2e〕，失败升级
reinject-fail/dispatcher-dead；oc 不可达≠死——该轮整体免判不误杀。Req:
F231 确认死快道：宿主级证据（oc 世代失配/dsh·pi 容器 exited）判死先于
会话面——懒加载记录不算活，秒级唤醒免 20min 静默边与 nudge；探针 False
零变化——②深潜梯子③免判通道不动）→
边沿判僵（20min 阈；busy 回合/waiting_on/in_gate/gate_resource.waiting
免判；离开候选集复位、再僵再拍；重复升级 ×4 退避封顶 24h；env 在册不在
盘改拍一次性 env-gone〔每丢失周期恰一次〕；nudge 成功即布防 F160 僵死
梯子——退避窗内零产出→_zombie_scan 机械兜底）→ delivery_watch（external
handoff 超龄 external-stale；managed delivered 未出版 unpublished——出版
投影经 gitx Protocol，退避同口径）→ _infra_backstop_scan（F130 宽限
到点且派发方失效零动作→撤计时＋落标记＋投门队列恰一次）。

escalate：正文服务权威合成；任务/worker 供给文本拍平进「不可信原文」段
（≤500 字符，防伪造服务行）；沿 dispatcher_sid 上行至根任务，拍根任务
派发方（主会话）；七类 quiet（stalled/env-gone/verify-dead/verify-infra/
external-stale/unpublished/zombie）走 notify 通道（DeliveryPolicy
NOTIFY_EMAIL）＋邮件缝（emailer 注入，缺省无；Req: F241 邮件面收白名单
MAIL_ESCALATES 四类——stalled/env-gone/unpublished 仅 notify）；事件审计
行同 UoW 落账。
nudge：僵态拍人后 worker 自检提示注入恰一次（F70），失败不重试不阻断拍人。

驻留龄基线：v3 DeliveryState 无 v2 handoff_at/delivered_at 投影，以任务
行 updated_ms（awaiting_external/delivered 落账时点）为龄——语义等价
（v2 delivered_at 亦回退 t["updated"]）。
"""
import dataclasses
import math
import os
import pathlib
import time
import typing

from agorad.domain import (FAIL_STREAK_BLOCK, Event, Task, epoch_ms)

KIND_STALLED = "stalled"
KIND_ENV_GONE = "env-gone"
KIND_VERIFY_DEAD = "verify-dead"
KIND_VERIFY_INFRA = "verify-infra"
KIND_EXT_STALE = "external-stale"
KIND_UNPUBLISHED = "unpublished"
KIND_REINJECT = "reinject-fail"
KIND_DISPATCHER_DEAD = "dispatcher-dead"
KIND_ZOMBIE = "zombie"  # Req: F160 僵死梯子到顶（nudge 后零产出且不可再自动重开）

QUIET_ESCALATES = frozenset({KIND_STALLED, KIND_ENV_GONE, KIND_VERIFY_DEAD,
                             KIND_VERIFY_INFRA, KIND_EXT_STALE,
                             KIND_UNPUBLISHED, KIND_ZOMBIE})

# Req: F241 邮件白名单：quiet 七类中仅此四类走邮件缝（当日 13 封 escalate
# 邮件全噪音复盘——stalled/env-gone/unpublished 高频低值，审计＋派发方
# post 照旧、仅停邮件；F160 自动重派通知邮件不在本缝，独立不动）
MAIL_ESCALATES = frozenset({KIND_ZOMBIE, KIND_VERIFY_DEAD,
                            KIND_VERIFY_INFRA, KIND_EXT_STALE})

KIND_NOTE = {
    KIND_STALLED: "在飞超 20min 无活动（僵态候选），请人工关注",
    KIND_ENV_GONE: "任务环境已不在盘——项目仓仍在则重派可重建 env（F71），"
                   "项目仓已亡则 cancel 归档",
    KIND_VERIFY_DEAD: "verify 命令自身死（exit 126/127：命令不存在/不可执行）"
                      "——非活不达标，worker 无从自愈；请修正验收命令或取消",
    KIND_VERIFY_INFRA: "verify 机械失败（signal 类：SIGKILL/SIGSEGV 等，疑似"
                       " OOM/基础设施）——非质量败不计连败，完整产物在 "
                       "gate_artifact 投影指向目录；请核对基础设施后重派或取消",
    KIND_EXT_STALE: "external handoff 驻留 awaiting_external 超龄（缺省 30min）"
                    "——外部派发方未确认交付，可能派发链路断裂，请人工核对",
    KIND_UNPUBLISHED: "managed 交付已 merged 但 origin 未同步（本地支领先未推）"
                      "——请派发方尽快自推，防 origin 长期缺交付",
    KIND_REINJECT: "下级会话死亡且重注入失败",
    KIND_DISPATCHER_DEAD: "派发方会话死亡，其在飞子链失管",
    KIND_ZOMBIE: "nudge 自检后一个退避窗零产出——僵死梯子已到顶（连败达限或"
                 "该状态无自动重派边），不再自动重开；请人工处置（取消归档"
                 "或修复后重派）",
}

SELF_CHECK_PROMPT = ("核对任务目标、当前动作与程序状态。若正常，简述当前进展后"
                     "继续；若异常或偏离目标，先安全停止当前动作，说明原因，"
                     "再选择安全的恢复方式；不要机械重启。无论结论如何，必须先"
                     " post(kind=note) 回发一条自检结论（产出锚）——退避窗内"
                     "零产出将被自动重派接管。")  # Req: F160 产出锚（与 v2 同文；
                     # ②③机械兜底已随 F205 平移 v3 healthsvc/_zombie_scan）

_UNTRUSTED = "---- 不可信原文 ----"
_RAW_MAX = 500
STALE_AFTER_MS = 20 * 60 * 1000      # 判僵阈（doctor 同口径 20min）
GAP0_MS = 1_200_000                  # 重复升级退避首档（4×tick 节奏）
CAP_MS = 86_400_000                  # 退避封顶 24h
EXT_STALE_AFTER_MS = 30 * 60 * 1000  # awaiting_external 驻留超龄阈
UNPUBLISHED_AFTER_MS = 60 * 60 * 1000  # managed 未出版超龄阈
INFRA_GRACE_MS = 30 * 60 * 1000      # Req: F130 宽限窗缺省 1800s
# Req: F160 连败达限口径（对齐 domain.fail_streak_bump 硬编码；v2 core
# 禁兄弟 import 故本地字面量，v3 可直接引用域常量）
_FAIL_STREAK_LIMIT = FAIL_STREAK_BLOCK

_ACTIVE = frozenset({"dispatched", "running", "done", "verify_failed",
                     "reopened", "blocked"})
_IN_FLIGHT = frozenset({"dispatched", "running"})  # 自愈重注入仅限在跑两态
_STALE_STATES = frozenset({"dispatched", "running", "done", "verify_failed",
                           "reopened"})  # blocked 已拍人不重拍（doctor 口径）
_WAIT_DONE = frozenset({"merged", "closed", "cancelled", "blocked"})


def _env_activity(env_dir):
    """Req: F232 env 工作区文件活性（F15 自 v2 report 平移）：目录树最新
    mtime（含目录——空目录 mkdir 即写入痕迹）；缺失/不可读/采样异常一律
    0.0＝无信号（fail-open 不判活）。纯 stdlib。"""
    if not env_dir:
        return 0.0
    latest = 0.0
    try:
        for root, _dirs, files in os.walk(env_dir):
            for p in [root, *(os.path.join(root, f) for f in files)]:
                try:
                    latest = max(latest, os.stat(p).st_mtime)
                except OSError:
                    pass
    except Exception:
        return 0.0  # 采样失败＝无信号（任务边界：不判活）
    return latest


class TaskRepo(typing.Protocol):
    """storage 公开仓库接口（结构化；GitStore 天然满足）。"""

    def uow(self): ...
    def get_task(self, tid) -> Task | None: ...
    def tasks_all(self) -> list[Task]: ...
    def upsert_task(self, t: Task): ...
    def append_event(self, ev: Event): ...
    def events_for_task(self, tid) -> list[Event]: ...
    def messages_all(self) -> list: ...


class OcProbe(typing.Protocol):
    """oc 注入面：session→dict|None（None＝死）；inject＝prompt 注入。"""

    def session(self, sid): ...
    def inject(self, sid, text): ...


class PublicationGitx(typing.Protocol):
    """gitx 出版对账注入面（Req: F110；调用必在 UoW 外）。"""

    def publication(self, repo_dir, branch=None) -> dict: ...
    def published_on_origin(self, repo_dir, commit, branch) -> bool: ...
    def patch_equivalent_on_origin(self, repo_dir, commit, branch) -> bool: ...
    def blob_settled_on_origin(self, repo_dir, commit, branch,
                               since=None) -> bool: ...
    def lines_settled_on_origin(self, repo_dir, commit, branch,
                                since=None) -> bool: ...


class Notifier(typing.Protocol):
    """messaging.MessagingService 结构化满足（post＋record＋dispatch）。"""

    def post(self, from_sid, to_sid, task_id, kind, body, *,
             dedup_key=None, escalate_kind=None): ...
    def record(self, *, ts_ms, from_sid, to_sid, task_id, kind, body,
               dedup_key=None): ...
    def dispatch(self, mid, *, escalate_kind=None) -> bool: ...


class RecoverHook(typing.Protocol):
    """reinject 决策接口（可桩化）：True＝重建成功；None＝身份易主让位；
    False＝失败（升级 reinject-fail）。真实重建归 T13 e2e 装配。"""

    def reinject(self, tid, expect_wsid=None): ...


class TaskFace(typing.Protocol):
    """tasksvc.TaskService 结构化满足（last_seen 批量窗＋F160 重派面）。"""

    def touch_seen(self, tid, worker_sid=None, now_ms=None) -> bool: ...
    def redispatch_stalled(self, tid): ...


class HealthService:
    """tick 由装配定时驱动；无锁无线程（单写者假设，tasksvc 同款）。
    边沿记忆为内存态（崩溃回退＝重拍一次）；退避账经事件面重建（miss 时
    按 escalate 审计行续命，重启不提前重拍——v2 _esc_book 同口径）。"""

    def __init__(self, store: TaskRepo, oc: OcProbe, notifier: Notifier, *,
                 clock=None, recover=None, tasks: TaskFace | None = None,
                 emailer=None, gitx=None, stale_after_ms=STALE_AFTER_MS,
                 ext_stale_after_ms=EXT_STALE_AFTER_MS,
                 unpublished_after_ms=UNPUBLISHED_AFTER_MS,
                 infra_grace_ms=INFRA_GRACE_MS, requeue=None):
        self._store, self._oc, self._msg = store, oc, notifier
        self._clock = clock or (lambda: epoch_ms(time.time()))
        self._recover = recover
        self._tasks = tasks
        self._emailer = emailer  # 邮件缝：(tid, body) -> bool（缺省无）
        self._gitx = gitx
        self._stale_after_ms = stale_after_ms
        self._ext_stale_after_ms = ext_stale_after_ms
        self._unpublished_after_ms = unpublished_after_ms
        # Req: F130 宽限窗（ms）＋门队列投递缝（compose.enqueue 晚绑，
        # 缺省无＝未装配门队列时到点只免动作下轮再判）
        self._infra_grace_ms = infra_grace_ms
        self._requeue = requeue
        self._stale_seen = set()  # 僵态候选边沿记忆（离开候选集即复位）
        self._stale_esc = {}      # tid -> (连拍次数, 末拍时刻)
        self._env_gone_seen = set()  # env 丢失周期边沿记忆（F72）
        self._ext_esc = {}        # external-stale 退避
        self._unpub_esc = {}      # unpublished 退避
        # Req: F160 僵死梯子布防账（内存态，v2 同款）：tid -> (nudge 时刻,
        # updated_ms 基线, 任务链末条消息 ts 基线, 退避窗 ms, nudge 时
        # worker_sid, nudge 时 state)——nudge 成功才布防，窗尽零产出即
        # 机械兜底；产出判据＝新消息或业务行更新（last_seen 前移不算，
        # ag-d17587 修正）；状态迁移离集/产出/换 worker/动作即销账
        # （仅 touch/busy 新鲜化离集不销——窗尽照判；崩溃回退＝梯子从头爬）
        self._nudged = {}
        # tid->(layer, commit, branch)：content-settled 已审备忘（评审环册B——
        # 边沿触发审计，防 merged/closed 驻留任务每轮 tick 重落事件无界增长）
        self._settled_audit = {}

    # ---- tick 主循环 ----

    def _confirmed_dead(self, t):
        """Req: F231 判死探针（宿主级证据）：经注入 oc face 的
        confirmed_dead 面（HarnessRouter 按 harness 路由——oc 世代比对/
        dsh·pi 容器探针）；桩/缺席（F231 前桩形、显式 URL 部署）＝False
        免判；探测异常恒 False（fail-open ③ 通道，宁漏杀不误杀）。"""
        fn = getattr(self._oc, "confirmed_dead", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(t.harness or "opencode", t.worker_gen, t.env_dir))
        except Exception:
            return False

    def tick(self):
        """wait_scan 先行（解析后恢复活性口径）→ 探活（Req: F231 确认死
        快道：宿主级证据判死直落死会话处理，免静默边）→ 判僵 → 交付观测。"""
        self._wait_scan()
        tasks = {t.id: t for t in self._store.tasks_all()}
        oc_down = False
        busy = set()  # updated>idle＝回合进行中：本轮免判（doctor 口径减 busy）
        for tid, t in tasks.items():
            if t.state not in _ACTIVE or not t.worker_sid:
                continue
            try:
                data = self._oc.session(t.worker_sid)
            except Exception:  # oc 不可达≠会话死：本轮免判（含僵态），勿误杀
                oc_down = True
                continue
            if data is not None and self._confirmed_dead(t):
                # Req: F231 快道：宿主级证据判死（oc 世代失配/dsh·pi 容器
                # exited）——懒加载会话记录不算活（重启后记录在新进程被懒载
                # 是 40min 慢恢复的病灶）。直落死会话处理（reinject/升级），
                # 免 20min 静默边与 nudge；探针 False（免判/活）零变化——
                # ②深潜梯子与 ③免判通道不动。
                data = None
            if data is None:
                manages = any(x.dispatcher_sid == t.worker_sid
                              and x.state in _IN_FLIGHT for x in tasks.values())
                if t.state in _IN_FLIGHT:
                    try:
                        r = (self._recover.reinject(
                                tid, expect_wsid=t.worker_sid)
                             if self._recover is not None else False)
                    except Exception:
                        r = False  # 钩异常＝失败口径（不废整轮 tick）
                    if r is not False:
                        continue  # True＝重建成功；None＝身份易主让位（免误报）
                    self.escalate(
                        KIND_DISPATCHER_DEAD if manages else KIND_REINJECT, tid)
                elif manages:
                    self.escalate(KIND_DISPATCHER_DEAD, tid)
            else:
                tm = data.get("time") or {}  # 缺形状→不 busy→照判（安全回退）
                if (tm.get("updated") or 0) > (tm.get("idle") or 0):
                    busy.add(tid)
        if not oc_down:
            self._stale_scan(tasks, busy)
        self._delivery_watch(tasks)  # 与 oc 活性无关
        self._infra_backstop_scan(tasks)  # Req: F130 宽限兜底（同 v2 尾位）

    # ---- F124 受控等待解析 ----

    def _wait_scan(self):
        """依赖终态即清 waiting_on＋审计＋双通知；等待任务自身终态跳过
        （字段留作历史）。清除带 CAS：并发换登记不被旧清除抹掉。"""
        for t in self._store.tasks_all():
            dep = t.waiting_on
            if not dep or t.state in _WAIT_DONE:
                continue
            d = self._store.get_task(dep)
            if d is None or d.state not in _WAIT_DONE:
                continue  # 依赖不在册（账面不可能）／未终态：免判
            self._resolve_wait(t.id, dep, d.state)

    def _resolve_wait(self, tid, dep, dep_state) -> bool:
        """CAS 解析单点：read-decide-write 同事务（waiting_on==dep 才清）。
        与 tasksvc.clear_wait_if 双源有意分立：本面在清除同 UoW 内产审计＋
        双消息（clear_wait_if 无消息面）——CAS 谓词语义两处保持一致，漂移
        由 test_v3_health_auth CAS 锚互锁。"""
        now, msgs = self._now(), []
        with self._store.uow():
            fresh = self._store.get_task(tid)
            if fresh is None or fresh.waiting_on != dep:
                return False  # 并发换登记：新等待不抹（下轮按新依赖重判）
            task = dataclasses.replace(fresh, waiting_on=None, updated_ms=now)
            self._store.upsert_task(task)
            self._store.append_event(self._ev(
                now, "health", "wait_resolved", tid,
                {"dependency": dep, "note": f"dependency_state={dep_state}"}))
            if self._msg is not None:
                verdict = ("成功——可继续执行"
                           if dep_state in ("merged", "closed")
                           else "未成功——需处置（按裁定继续或取消）")
                text = (f"受控等待解除：任务 {tid} 等待的依赖 {dep}"
                        f" 已结束（{dep_state}，{verdict}）")
                if task.worker_sid:
                    msgs.append(self._msg.record(
                        ts_ms=now, from_sid="health", to_sid=task.worker_sid,
                        task_id=tid, kind="process", body=text)[0])
                if task.dispatcher_sid:
                    msgs.append(self._msg.record(
                        ts_ms=now, from_sid="health",
                        to_sid=task.dispatcher_sid, task_id=tid,
                        kind="result", body=text)[0])
        for m in msgs:
            self._msg.dispatch(m.id)
        return True

    # ---- 边沿判僵（F5/F72）＋退避（×4 封顶 24h） ----

    def _structurally_alive(self, t, now):
        """Req: F232 判僵「结构活」信号（治误报——worker 埋头原生干活不碰
        服务，last_seen 时钟停走，20min 边沿必误触）：env 工作区文件活性
        （F15 平移，文件在写＝活着）或 worker 会话尾条消息时间戳（F52 同源
        GET /session/{sid}/message，会话在换消息＝活；反射 last_message 面
        ——桩/缺席＝无信号）任一落在 stale 窗内＝活着。nudge 自注入的尾条
        新鲜窗 ≤ stale_after 恒被退避首档 GAP0（同 20min）覆盖——F160 梯子
        离集窗尽照判，时序零扰动。"""
        if now - _env_activity(t.env_dir) * 1000 <= self._stale_after_ms:
            return True
        fn = getattr(self._oc, "last_message", None)
        if not callable(fn) or not t.worker_sid:
            return False
        try:
            ts = ((fn(t.worker_sid) or {}).get("time") or {}).get("created")
            # Req: F232 评审环 B 册 F1：NaN/±Inf 绕得过数字守卫——Inf 使
            # 比较恒真＝永久免判（静默方向），NaN 恒假本安全；isfinite
            # 同防两向（同 _task_msg_ts 口径），数值串亦按无信号 fail-open
            return (isinstance(ts, (int, float)) and math.isfinite(ts)
                    and now - float(ts) <= self._stale_after_ms)
        except Exception:
            return False  # 尾条采故障/坏形状＝无信号（fail-open 不判活）

    def _stale_scan(self, tasks, busy):
        """免判口径：busy 回合/waiting_on（running）/in_gate/
        gate_resource.waiting（F116 排队视同正常态）/gate_busy 期 done
        （ag-b49329：他任务持门＝串行排队，20min 必假拍）。边沿＝在候选集
        而不在记忆集（拍到才记）；退避窗内不拍不记（下轮到期重试，不丢报）。
        env 在册不在盘改拍一次性 env-gone：持续丢失不拍 stalled 不注自检，
        恢复在盘回常规 stalled 边沿。nudge 成功即布防 F160 僵死梯子
        （_zombie_scan：退避窗内零产出→自动重派/到顶升级；布防中再入僵
        只补 nudge 不覆写布防——微光反复离集/入集若每次重开窗＝窗尽永不可达）。
        """
        now = self._now()
        gate_busy = any(x.gate.in_gate
                        or (x.gate.gate_resource or {}).get("waiting")
                        for x in tasks.values())
        cand = set()
        for tid, t in tasks.items():
            if tid in busy or t.state not in _STALE_STATES or t.gate.in_gate:
                continue
            if t.gate.gate_resource and t.gate.gate_resource.get("waiting"):
                continue
            if t.waiting_on and t.state == "running":
                continue  # 受控等待免判（F124 单一过滤点）
            if gate_busy and t.state == "done":
                continue  # 门忙排队＝正常态（v2 stale_candidates 同口径）
            base = t.last_seen_ms or t.created_ms or 0  # v2 口径：last_seen 缺席回退 created
            if now - base > self._stale_after_ms:
                # Req: F232 结构活（F15 平移＋oc 尾条 OR）：基线超阈才懒采样
                # ——阈值内零 walk 零 HTTP；信号在窗内＝活着不入候选。
                # 评审环 B 册 F2：env 已删盘（F72 env-gone 面）不受结构活
                # 豁免——告警维度独立（盘没了≠活着），照入候选拍 env-gone
                env_gone = (t.env_dir
                            and not pathlib.Path(t.env_dir).is_dir())
                if env_gone or not self._structurally_alive(t, now):
                    cand.add(tid)
        renudged = set()  # 本轮补 nudge（布防中再入僵）：同 tick 免窗尽判定
        for tid in cand:
            t = tasks[tid]
            env = t.env_dir
            if env and not pathlib.Path(env).is_dir():
                if tid not in self._env_gone_seen:  # 每丢失周期只拍一次
                    self.escalate(KIND_ENV_GONE, tid)
                    self._env_gone_seen.add(tid)
                continue
            if tid not in self._stale_seen:  # 边沿触发
                n, last = self._esc_book(self._stale_esc, tid, KIND_STALLED)
                if now - last < self._gap(n):
                    continue  # 退避窗内：抑制本轮拍人，不记边沿下轮重试
                self.escalate(KIND_STALLED, tid, streak=n + 1)
                self._stale_esc[tid] = (n + 1, now)
                self._stale_seen.add(tid)  # 拍到才记：失败下轮重试不丢报
                if t.worker_sid:
                    nudged_ok = self.nudge_worker(tid)
                    if nudged_ok and tid not in self._nudged:
                        # Req: F160 产出锚布防：nudge 已达 worker，退避窗内
                        # 零产出（无该任务新消息且无业务行更新——last_seen
                        # 前移不算，ag-d17587 修正）→机械兜底
                        self._nudged[tid] = (
                            now, t.updated_ms or 0,
                            self._task_msg_ts(tid) or 0,  # 读故障基线 0＝宽松
                            self._gap(self._stale_esc[tid][0]), t.worker_sid,
                            t.state)
                    elif nudged_ok and tid in self._nudged:
                        renudged.add(tid)  # nudge 达布防中任务：给生效窗
        self._zombie_scan(tasks, cand, busy, renudged)  # Req: F160 机械兜底
        self._stale_seen &= cand  # 离开候选集即移除（复位再拍）
        # 终态出账：防长驻无界增长（在飞退避记忆保留）
        self._stale_esc = {tid: v for tid, v in self._stale_esc.items()
                           if tasks.get(tid) is not None
                           and tasks[tid].state in _ACTIVE}
        self._env_gone_seen = {tid for tid in self._env_gone_seen
                               if tasks.get(tid) is not None
                               and tasks[tid].state in _ACTIVE
                               and tasks[tid].env_dir
                               and not pathlib.Path(tasks[tid].env_dir).is_dir()}

    # ---- Req: F160 僵死梯子机械兜底（v2 core/health.py 语义平移） ----

    def _zombie_scan(self, tasks, cand_ids, busy_ids=(), renudged=()):
        """nudge 后一个退避窗内零产出（无该任务新消息且无业务行更新——
        last_seen 前移不单独构成判据，ag-d17587 修正：插件后台轮询刷
        touch 噪音实证）＝worker 对自检产出锚无响应：自动重派（running 走
        ag-d1d8c1 stalled 重派边＝废旧牌＋新会话接管、env 不回收零数据损失；
        fail_streak 记梯子爬升）；连败达限/无重派边/重派被拒只
        escalate(kind=zombie) 不再自动重开。动作全程审计＋邮件告知；状态
        迁移离集或已产出＝销账（仅 touch/busy 新鲜化离集不销——last_seen
        非判据，窗尽照判，ag-d17587 修正；busy 回合进行中或同 tick 刚补
        nudge 时窗尽顺延不销不拍，终闸 B 册），再僵从边沿重爬梯；动作面
        半失败回填布防下轮重试（拍到才记口径，防候选期内永久静默）。"""
        now = self._now()
        for tid in list(self._nudged):
            ts, upd_base, msg_base, gap, wsid_base, state_base = \
                self._nudged[tid]
            t = tasks.get(tid)
            if tid not in cand_ids:
                # 离集两形（ag-d17587 修正）：状态迁移离队（done/blocked 门侧
                # 接管等）＝静默解除；仅新鲜化离队（touch 微光/busy）不销布防
                # ——last_seen 前移非有效判据，窗尽照常零产出判定
                if t is None or t.state != state_base:
                    del self._nudged[tid]  # 状态离队＝解除布防（判定失效）
                    continue
            if now - ts < gap:
                continue  # 退避窗内：等产出锚
            if tid in busy_ids or tid in renudged:
                # 窗尽顺延（终闸 B 册）：回合进行中（busy）硬判会撞
                # redispatch_stalled 的 busy fail-closed→zombie 误报＋梯级
                # 误消费；本轮刚补 nudge（布防中再入僵）同理给生效窗——
                # 均不销不拍，下轮再判
                continue
            entry = self._nudged.pop(tid)  # 本梯级消费：动作与否都销账（防逐 tick 重拍）
            if t is None or t.state not in _ACTIVE:
                continue  # 窗内已终态/除籍（人工 cancel 等）：免动作
            if t.worker_sid != wsid_base:
                continue  # worker 已易主（reinject 重建/改绑/人工重派）：他车道接管
            msg_ts = self._task_msg_ts(tid)
            if msg_ts is None:
                # 读故障回填（评审环 R3）：持续候选任务边沿不再触发，纯销账
                # ＝进程生命周期内梯子闩死——回填下轮重读；None 期零动作，
                # 宁漏杀不误杀方向不变
                self._nudged[tid] = entry
                continue
            # 产出判据（ag-d17587 修正）：新消息（任意 from，含 note；escalate
            # 行＝服务合成非产出）或同态业务行更新（updated 前移且状态未迁移
            # ——迁移走离集/易主/新鲜行预检各自收口，不在此静默销账）；
            # last_seen 不参与（仅 stalled 入口）
            if (msg_ts > msg_base
                    or ((t.updated_ms or 0) > upd_base
                        and t.state == state_base)):
                continue  # 已产出（① 的 note 锚或业务事件）：梯子收起
            age_s = max(0, int((now - (t.last_seen_ms or t.created_ms or 0))
                               / 1000))
            try:
                why = self._auto_redispatch(tid, t, window_ms=gap, age_s=age_s)
                if why is not None:
                    self.escalate(KIND_ZOMBIE, tid, raw=why,
                                  note=self._salvage_note(tid, t))
            except Exception as e:
                self._nudged[tid] = entry  # 半失败回填：动作下轮重试不丢报
                try:  # 失败留痕（评审环 R3）：静默重试环不可观测，同 rejected 口径
                    with self._store.uow():
                        self._store.append_event(self._ev(
                            now, "health", "auto_redispatch_error", tid,
                            {"note": f"zero_output retry: {e}"[:200]}))
                except Exception:
                    pass
                continue

    def _salvage_note(self, tid, t):  # Req: F239
        """zombie 残值保底（F54 fail-open）：探 env→锚定＋审计（F235 同机制）；
        缺席/病/count==0/锚定败一律返 None 不附行、不阻断升级。"""
        if self._gitx is None or not t.env_dir or not t.env_base:
            return None
        env = pathlib.Path(t.env_dir)
        if not env.is_dir():
            return None
        try:
            probed = self._gitx.salvage_probe(env, t.env_base)
        except Exception:
            return None
        if not probed or probed[0] <= 0 or not probed[1]:
            return None
        count, head_sha, subjects = probed
        ref = self._gitx.rescue_ref(t.project_dir, head_sha, tid,
                                    sub="zombie")  # Req: F240 独立命名空间
        if not ref:  # 锚定失败不虚报已锚定
            return None
        try:  # 审计尽力而为：败不拦通知行
            with self._store.uow():
                self._store.append_event(self._ev(
                    self._now(), "health", "salvage_anchor", tid,
                    {"ref": ref, "sha": head_sha, "count": count}))
        except Exception:
            pass
        return (f"env 残值 {count} commit 已锚定 {ref}（head "
                + "；".join(f"{head_sha[:7]}：{s.replace('；', '，')}"
                           for s in (subjects or ())[:3]) + "）——可捞回")[:_RAW_MAX]

    def _auto_redispatch(self, tid, t, window_ms, age_s):
        """机械重派单点：连败达限/状态无重派边先判（只升级），重派经
        tasksvc.redispatch_stalled daemon 权威面（角色闸旁路同 v2
        recover.reinject 口径）。成功即 fail_streak＋1（梯子爬升记账）＋
        auto_redispatch 审计＋dispatcher 通知＋邮件；失败拒因随 zombie
        升级 raw 上行（auto_redispatch_rejected 审计留痕）。返回 None＝
        已重派/无需升级，否则＝升级 raw。"""
        window_s = int(window_ms // 1000)
        note = f"zero_output window_s={window_s} last_seen_age_s={age_s}"
        # 预检用新鲜行（评审环 R2 B 册）：布防窗可达数小时，快照行可被门侧
        # 走完 running→done→verify×3→blocked——机械重开质量封锁任务＝击穿
        # 「达限只 escalate」语义；行读失败回落快照行（报因上行，不空转）
        try:
            t = self._store.get_task(tid) or t
        except Exception:
            pass
        n = t.fail_streak
        if n >= _FAIL_STREAK_LIMIT:
            return f"{note} fail_streak={n} 达限——停止自动重开"
        if t.state != "running":
            return f"{note} state={t.state} 无自动重派边（仅 running stalled）"
        ts = self._tasks
        if ts is None or not hasattr(ts, "redispatch_stalled"):
            return f"{note} no redispatch face wired"
        try:
            ts.redispatch_stalled(tid)
        except Exception as e:
            try:
                with self._store.uow():
                    self._store.append_event(self._ev(
                        self._now(), "health", "auto_redispatch_rejected", tid,
                        {"note": f"{note} {e}"[:200]}))
            except Exception:
                pass
            return f"{note} redispatch rejected: {e}"
        try:
            # transition(dispatched) 清零后回填：梯子爬升与质量连败共用计数
            # （达限即停自动重开；replace 直写不触发 bump 的自动 blocked——
            # 重派后立即 blocked 会废掉整条自愈车道）。写前重读新鲜行值
            # （C 册：快照 n 到写点隔整轮 tick，门侧并发 bump 可被旧值覆盖）
            with self._store.uow():
                fresh = self._store.get_task(tid) or t  # 行缺席回落预检行
                # transition(dispatched) 已把 fresh 清零（再 dispatch 清连败）：
                # 保留预检累计值爬梯（R4：纯回读恒 0＝梯子恒 1 震荡，达限
                # zombie 永不可达）；max 仅让位复位后到达的门侧并发 bump
                n = max(n, fresh.fail_streak)
                self._store.upsert_task(dataclasses.replace(
                    fresh, fail_streak=n + 1, updated_ms=self._now()))
        except Exception:
            pass  # 记账败不回滚重派（下轮爬升重新计，崩溃回退口径同内存态）
        # 重派不刷基线（F15）→任务留在候选集且 _stale_seen 未复位，边沿
        # 永不再触发＝梯子爬不上去（评审环 R1）：丢弃边沿记忆——_stale_esc
        # 退避在本梯级窗尽时恰好到期，下轮重新拍僵＋nudge 新 worker——梯子
        # 才能逐级爬到 _FAIL_STREAK_LIMIT（替换 worker 持续零产出场景）。
        self._stale_seen.discard(tid)
        try:
            with self._store.uow():
                self._store.append_event(self._ev(
                    self._now(), "health", "auto_redispatch", tid,
                    {"note": f"{note} fail_streak={n}->{n + 1}"}))
        except Exception:
            pass
        body = (f"僵死梯子（F160）：任务 {tid} nudge 后退避窗 {window_s}s 零产出，"
                f"已自动重派新 worker 接管（连败 {n + 1}/{_FAIL_STREAK_LIMIT}，"
                f"达限即停自动重开）")
        try:  # 通知面尽力而为（F54 口径）：审计已落不回滚
            if t.dispatcher_sid:
                self._msg.post("health", t.dispatcher_sid, tid, "process", body)
        except Exception:
            pass
        if self._emailer is not None:
            try:
                self._emailer(tid, body)
            except Exception:
                pass  # 邮件面尽力而为（R4）：失败不把已完成接管回填成半失败重试
        return None

    def _task_msg_ts(self, tid):
        """该任务任务链末条消息 ts_ms（Req: F160 产出基线；ag-d17587 修正
        放宽：任意 from——worker 上行 question/note/done/verify 与派发方
        回发皆任务面产出；kind!=escalate 仍排除——escalate 行系服务合成
        非产出）。坏 ts 行（非数值/异型/非有限值 nan·inf）沿缺 ts＝0 宽松
        口径收敛（NaN 基线会令产出判据恒假＝误杀活 worker，inf 反向漏杀，
        同归 0 两向都修）。返回 None＝消息面读故障（窗尽判定按已产出跳过
        ——宁漏杀不误杀，评审环 R2 B 册）；无匹配消息＝0（布防侧作基线
        ＝宽松正确）。"""
        try:
            rows = self._store.messages_all()
        except Exception:
            return None
        m = next((m for m in reversed(rows)
                  if m.task_id == tid and m.kind != "escalate"), None)
        if m is None:
            return 0
        try:
            v = float(m.ts_ms or 0)
        except (TypeError, ValueError):  # 坏 ts＝缺 ts：0 收敛不炸 tick
            return 0
        return v if math.isfinite(v) else 0  # nan/inf 绕得过 float()——同归 0

    # ---- Req: F130 verify_infra 驻留宽限兜底（v2 _infra_backstop_scan 平移） ----

    def _infra_backstop_scan(self, tasks):
        """verify_infra 驻留宽限兜底：到点仍 done∧非门内∧非 awaiting_external
        ＝派发方失效零动作（ag-aa8798 判例 13h 死锁）——服务自动重排恰一次
        （reverify 同款投门队列，审计 verify_infra_backstop/actor=health）；
        重排后再败由门体转 blocked（exhausted）。owner 活着且动作即撤销计时
        （用户裁定：服务端兜底仅在派发方失效时出手）五面：reverify（task
        面）、任何状态迁移（task_transition 统一清两字段）、转 in_gate（门
        入门清计时）、宽限窗内 worker 心跳（last_seen_ms>since 即清）。"""
        now = self._now()
        for tid, t in tasks.items():
            g = t.gate.verify_infra_grace
            if not g:
                continue
            if t.state != "done" or t.gate.in_gate:
                continue  # 非驻留态：计时由迁移/入门面撤销，此为竞态兜底
            d = t.delivery
            if d is not None and d.status == "awaiting_external":
                continue  # 外部交付驻留＝设计内稳态（F101），永不触发
            if (t.last_seen_ms or 0) > (g.get("since_ms") or 0):
                # 锁内复核再清（R3）：窗内可能已装新宽限/任务已除籍——陈旧
                # 清除不得误伤新周期
                self._clear_infra_grace_if(tid, g.get("since_ms"))
                continue  # 宽限窗内 worker 动作：撤销计时
            if now < (g.get("deadline_ms") or 0) or self._requeue is None:
                continue  # 未到点／队列缺席（无装配）：下轮再判
            # 落账走锁内复核（R2：陈旧快照 TOCTOU——窗内 reverify/入门/心跳
            # 已动作即 False 免投队）；True 才审计＋投队＝恰一次且不抹 owner
            # 动作。落账窗存储故障＝uow 原子回滚（计时仍在），下轮重试免双投
            try:
                if not self._mark_infra_backstop(tid, now, g.get("since_ms")):
                    continue
            except Exception:
                continue
            try:
                with self._store.uow():
                    self._store.append_event(self._ev(
                        now, "health", "verify_infra_backstop", tid))
            except Exception:  # R3 审计尽力而为（F54 口径）：败不吞唯一投队
                pass
            self._requeue(tid)

    def _mark_infra_backstop(self, tid, now, since_ms):
        """宽限兜底标记锁内复核落账（v2 State.mark_infra_backstop 同型
        CAS＋grace 身份复核——B 册终闸 R1）：tick 按起点快照判定，落账窗内
        reverify/dispatch/cancel/入门/worker 心跳/门体装新宽限可能已动作
        ——仅 grace 仍是判定那份（since_ms 对得上）∧state==done∧非 in_gate
        ∧窗内无新心跳才撤计时＋落标记并返回 True；否则 False＝判定窗已被
        动作（含换新宽限周期），health 免审计免投队（owner 活着且动作时
        服务不得干预；新周期由其自身到点再判）。"""
        with self._store.uow():
            fresh = self._store.get_task(tid)
            g = (fresh.gate.verify_infra_grace if fresh is not None else None)
            if (fresh is None or not g
                or g.get("since_ms") != since_ms
                or fresh.state != "done" or fresh.gate.in_gate
                    or (fresh.last_seen_ms or 0) > (g.get("since_ms") or 0)):
                return False  # 含心跳面（R3）：窗内 worker 已动作＝owner 活着
            self._store.upsert_task(dataclasses.replace(
                fresh,
                gate=dataclasses.replace(
                    fresh.gate, verify_infra_grace=None,
                    verify_infra_backstop=now),
                updated_ms=now))
            return True

    def _clear_infra_grace_if(self, tid, since_ms):
        """心跳撤销面锁内复核（R3，mark 同型）：grace.since_ms 仍是判定
        那份才清——窗内门体可能已装新宽限（reverify 重验再败）或任务已
        除籍，陈旧清除不得误伤新周期。"""
        with self._store.uow():
            fresh = self._store.get_task(tid)
            g = (fresh.gate.verify_infra_grace if fresh is not None else None)
            if fresh is None or not g or g.get("since_ms") != since_ms:
                return False
            self._store.upsert_task(dataclasses.replace(
                fresh,
                gate=dataclasses.replace(fresh.gate, verify_infra_grace=None),
                updated_ms=self._now()))
            return True

    # ---- F110 交付终局观测 ----

    def _delivery_watch(self, tasks):
        """external-stale＝done＋awaiting_external 驻留超龄；unpublished＝
        managed delivered 未出版（sha 与补丁均不在 origin 才拍——祖先对账
        ＋cherry 对账双口径防误报）。确认/出版/除籍即出账，再犯再拍；
        对账不可得（异常）保账不清（unknown≠不适用，R1 B8）——下轮重试。
        驻留龄基线＝delivery 投影时点（Req: F144 起有 handoff_at_ms/
        delivered_at_ms 硬字段——external 用 handoff_at、managed 用
        delivered_at；缺席回退任务行 updated_ms，v2 同口径）。"""
        now = self._now()
        for tid, t in tasks.items():
            d = t.delivery
            handoff_base = ((d.handoff_at_ms if d is not None else None)
                            or t.updated_ms or 0)
            if (t.state == "done" and d is not None
                    and d.status == "awaiting_external"
                    and now - handoff_base
                    > self._ext_stale_after_ms):
                n, last = self._esc_book(self._ext_esc, tid, KIND_EXT_STALE)
                if now - last >= self._gap(n):
                    self.escalate(KIND_EXT_STALE, tid, streak=n + 1,
                                  raw=f"commit={d.commit} "
                                      f"age_ms={now - handoff_base}")
                    self._ext_esc[tid] = (n + 1, now)
            else:
                self._ext_esc.pop(tid, None)
            delivered_base = ((d.delivered_at_ms if d is not None else None)
                              or t.updated_ms or 0)
            if (t.state in ("merged", "closed") and d is not None
                    and d.mode == "managed" and d.status == "delivered"
                    and now - delivered_base
                    > self._unpublished_after_ms):
                try:
                    if self._gitx is None:
                        pub, unpublished = None, False
                    else:
                        pub = self._gitx.publication(t.project_dir,
                                                     t.target_branch)
                        # 分支 ahead 可能来自无关提交；交付 commit 也可能被
                        # rebase 改 sha 后出版；rebase 孪生还可能上下文漂移/
                        # 纯二进制交付致 patch-id 两层失明——sha、补丁与内容
                        # 落定（ag-b0efd4）均不在 origin 才拍
                        unpublished = bool(
                            pub and pub.get("origin_ref") and d.commit
                            and not self._gitx.published_on_origin(
                                t.project_dir, d.commit, pub["branch"])
                            and not self._gitx.patch_equivalent_on_origin(
                                t.project_dir, d.commit, pub["branch"])
                            and not self._content_settled(
                                tid, t.project_dir, d.commit,
                                pub["branch"],
                                delivered_base / 1000.0))
                except Exception:
                    continue  # 对账不可得：保账不清，本轮免判（下轮重试）
                if unpublished:
                    n, last = self._esc_book(self._unpub_esc, tid,
                                             KIND_UNPUBLISHED)
                    if now - last >= self._gap(n):
                        self.escalate(
                            KIND_UNPUBLISHED, tid, streak=n + 1,
                            raw=f"branch={pub.get('branch')} "
                                f"ahead={pub.get('ahead')} commit={d.commit}")
                        self._unpub_esc[tid] = (n + 1, now)
                else:
                    self._unpub_esc.pop(tid, None)  # 已出版/无 origin：出账
            else:
                self._unpub_esc.pop(tid, None)
        for book in (self._ext_esc, self._unpub_esc):
            for tid in list(book):
                if tid not in tasks:  # 除籍出账
                    del book[tid]
        for tid in list(self._settled_audit):
            if tid not in tasks:
                del self._settled_audit[tid]

    def _content_settled(self, tid, project_dir, commit, branch,
                         since=None) -> bool:
        """第三层「内容落定」（ag-b0efd4，unpublished 孪生残留兜底，语义
        自 v2 core/health.py 平移；ag-0bdf33 时间窗锚）：祖先与 patch-id
        两层均未命中后，per-file blob 落定（二进制可判）或新增行包含性
        （上下文漂移孪生）任一命中即视同已出版——停升级并落 content-settled
        审计行（判定层＋commit/branch 证据指针）；判定窗口＝自交付时间
        （since 锚，秒）起的 reachable 窗口（delivered_base 毫秒经调用方
        换算）；判定异常上抛交调用方本轮免判（下轮重试）；审计败尽力而为
        不逆转判定。备忘持久化（delivery.settled）属 v2 tasks.jsonl 面
        （ag-0bdf33），v3 DeliveryState 暂无该投影——另案。"""
        layer = None
        if self._gitx.blob_settled_on_origin(project_dir, commit, branch,
                                             since=since):
            layer = "blob"
        elif self._gitx.lines_settled_on_origin(project_dir, commit, branch,
                                                since=since):
            layer = "lines"
        if not layer:
            self._settled_audit.pop(tid, None)  # 边沿回落：重臂（真边沿触发
            # 非一次性闩锁——窗口滑出后复发升级、再落定须重留审计行）
            return False
        key = (layer, commit, branch)
        if self._settled_audit.get(tid) == key:
            return True  # 已审边沿：驻留任务每轮 tick 不重落（防事件无界增长）
        try:
            with self._store.uow():
                self._store.append_event(self._ev(
                    self._now(), "health", "content-settled", tid,
                    {"layer": layer, "commit": commit, "branch": branch}))
            self._settled_audit[tid] = key  # 落账成功才记边沿：败则下轮重试
        except Exception:
            pass  # 审计尽力而为不逆转判定：备忘不置位＝下轮重落
        return True

    # ---- 升级拍人 / 自检注入 / 活动心跳 ----

    def _stalled_activity_note(self, t):
        """Req: F232（F52 平移）失控[stalled] 正文增富 worker 末次活动证据
        （升级消息自带 worker 在干嘛——派发方一眼判放任，免手动取证）：
        ①oc 会话尾条摘要（last_message——type/role＋assistant 首个 tool
        part 名＋距今秒）；②env 文件活性读数（_env_activity mtime 距今秒）。
        探面缺席/异常/坏形状逐面省略（F52 降级口径：照常拍人不抛）。"""
        now = self._now()
        parts = []
        fn = getattr(self._oc, "last_message", None)
        if callable(fn) and t.worker_sid:
            try:
                msg = fn(t.worker_sid)
            except Exception:
                msg = None
            if isinstance(msg, dict):
                tm = msg.get("time")
                created = tm.get("created") if isinstance(tm, dict) else None
                # Req: F232 评审环 B 册 F1：NaN/±Inf 绕得过 isinstance——
                # int(nan) ValueError/int(inf) OverflowError 会炸 escalate
                # 正文组装（审计/通知/记账全在后续＝毒 tick 循环断供）；
                # isfinite 同防（_task_msg_ts 同口径）
                if (isinstance(created, (int, float))
                        and math.isfinite(created)):
                    # Req: F232 评审环 R1：摘要要素系会话侧供给文本——拍平
                    # 防伪造服务行（raw 同口径）；工具名取 assistant.content
                    # （oc 形）回退顶层 content（dsh/pi _message_view 投影形）
                    typ = " ".join(str(msg.get("type") or msg.get("role")
                                       or "message").split())
                    tool = ""
                    asst = msg.get("assistant")
                    content = (asst.get("content")
                               if isinstance(asst, dict)
                               else msg.get("content"))
                    for part in content if isinstance(content, list) else []:
                        if isinstance(part, dict) and part.get("name"):
                            name = " ".join(str(part["name"]).split())
                            if name:
                                tool = f" tool={name}"
                                break
                    age = max(0, int((now - float(created)) / 1000))
                    parts.append(f"末次活动 {typ}{tool} 距今 {age} 秒")
        act = _env_activity(t.env_dir)
        if act > 0.0:
            parts.append(
                f"env 最近写入 {max(0, int(now / 1000 - act))} 秒前")
        return f"\n{'；'.join(parts)}" if parts else ""

    def escalate(self, kind, tid, raw=None, streak=None, note=None):
        """失控拍人：正文服务权威合成；raw 为任务/worker 供给文本（不可信，
        拍平防伪造服务行）；note 服务权威补充行（F239 残值保底，位于 raw
        前）。quiet 七类走 notify，仅 MAIL_ESCALATES 四类再走邮件缝
        （Req: F241）；沿 dispatcher_sid 上行拍根（R25-A）。"""
        t = self._store.get_task(tid)
        if t is None:
            return
        body = (f"失控[{kind}] 任务{tid}：{KIND_NOTE[kind]}；"
                f"状态 {t.state}，worker={t.worker_sid or '-'}，"
                f"dispatcher={t.dispatcher_sid or '-'}，"
                f"连败 {t.fail_streak}")
        if streak:
            body += f"，第 {streak} 次升级"
        if kind == KIND_STALLED:
            # Req: F232（F52 平移）拍人摘要：正文自带末次活动证据
            body += self._stalled_activity_note(t)
        if note:
            body += f"\n{note}"
        if raw:
            flat = " ".join(str(raw).split())
            body += f"\n{_UNTRUSTED}\n{flat[:_RAW_MAX]}"
        root = self._root(tid)
        to = self._store.get_task(root)
        to_sid = to.dispatcher_sid if to is not None else None
        with self._store.uow():
            self._store.append_event(self._ev(
                self._now(), "health", "escalate", tid, {"kind": kind}))
        # 通知面逐面尽力而为（F54 口径）：单任务通知败不废整轮 tick、
        # 已落审计不回滚（评审环 R1 B2）
        if to_sid:
            try:
                self._msg.post("health", to_sid, tid, "escalate", body,
                               escalate_kind=kind)
            except Exception:
                pass
        if kind in MAIL_ESCALATES and self._emailer is not None:  # Req: F241 白名单
            try:
                self._emailer(tid, body)
            except Exception:
                pass

    def nudge_worker(self, tid, text=None):
        """F70/F73 单一注入面：缺省＝自检提示；不强制打断；无 worker 或
        注入异常返回 False（同轮不重试、不阻断拍人——调用方各一次）。"""
        t = self._store.get_task(tid)
        wsid = t.worker_sid if t is not None else None
        if not wsid:
            return False
        body = (f"[agora] 僵态自检（任务 {tid}）：{SELF_CHECK_PROMPT}"
                if not text else
                f"[agora] dispatcher prompt（任务 {tid}）\n{text}")
        try:
            return bool(self._oc.inject(wsid, body))
        except Exception:
            return False

    def touch(self, sid):
        """last_seen 刷新入口：仅 worker 服务调用刷（dispatcher 查看不续命）；
        批量窗节流归 tasksvc.touch_seen 单源（§3 ≤5s，崩溃最多丢一窗）。"""
        if self._tasks is None:
            return
        for t in self._store.tasks_all():
            if sid == t.worker_sid:
                self._tasks.touch_seen(t.id, worker_sid=sid)

    def _root(self, tid):
        """沿 dispatcher_sid 上行至根任务（父＝worker_sid 命中本任务
        dispatcher_sid 的任务）；链头不在册就地升级到最上级。"""
        tasks = {t.id: t for t in self._store.tasks_all()}
        seen = set()
        while tid not in seen:
            seen.add(tid)
            d = tasks[tid].dispatcher_sid
            parent = next((x for x in tasks.values()
                           if x.worker_sid == d), None)
            if parent is None:
                break
            tid = parent.id
        return tid

    def _gap(self, count):
        """已连拍 count 次后的再拍退避窗（ms）：首档 1200s 逐档×4 封顶 24h。
        指数钳 15：count 数百时 4**count 先于 min 爆 float 上限（v2 B2）。"""
        return min(GAP0_MS * 4 ** min(max(count - 1, 0), 15), CAP_MS)

    def _esc_book(self, book, tid, kind):
        """退避账本查取（miss 时经事件面重建，v2 _esc_book 同口径——重启
        退避续命不提前重拍）：n=该 kind 历史升级次数、last=末次升级 ts_ms；
        无事件记 (0, 0)。仅在将要拍人的分支调用——出账路径不重建，防逐
        tick 扫事件面；事件面读故障按首拍处理，不阻塞拍人。"""
        ent = book.get(tid)
        if ent is None:
            try:
                evs = [e for e in self._store.events_for_task(tid)
                       if e.event == "escalate"
                       and (e.detail or {}).get("kind") == kind]
            except Exception:
                evs = []
            ent = (len(evs), evs[-1].ts_ms if evs else 0)
            book[tid] = ent
        return ent

    def _now(self):
        return self._clock()

    def _ev(self, ts_ms, actor, event, task=None, detail=None):
        return Event(seq=0, ts_ms=ts_ms, actor=actor, event=event,
                     task=task, detail=detail)
