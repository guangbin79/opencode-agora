"""Req: F210 — v3 approval 应用服务（opencode-agora v3 Phase 2-T16，设计 §7）。

契约：business_action 1-256 可打印必填；reason ≤2000 可打印；timeout_seconds
1-24h（缺省 30min 归 contracts.APPROVAL_TIMEOUT_*）；approval_key ≤200（(task,
key) 命名空间幂等——同键同载荷返原 approval、异载荷 409，timer F145 同款口
径，幂等判定先于上限判定）；每 session ≤8 pending（设计 §7 pending≥8 后续
ask deny）；终态任务拒收（409）。权限（timer 同口径）：request＝worker 限本
任务、dispatcher 归属终审、root 放行；reply＝任务归属 dispatcher 或 root
（worker 永拒）；越权拒＋auth_denied 审计。

状态机（domain.APPROVAL_LEGAL 单源）：request→pending＋approval_created
事件＋WAKE 通知 dispatcher（kind=approval，dedup=approval-ask:<id>）；reply
＝两事务（§7）：pending→resolving（记 attempted_decision）→[协议后端无原生
调用窗]→终态 approved/rejected＋message（dedup=approval:<id>，信封首行带
approval id）＋approval_decided 事件→提交后 Outbox 在线注入。reject 同
session 其余 pending 连带 rejected_sibling（设计 §7「reject 的 session 连带
显式记档」；expired_sibling 对称处理——过期连带）；reply×deadline 原生结果
优先（未扫窗 reply 落终态，已 expired 终态 409 不伪造）；同 decision 重放
幂等返原行、异 decision 409（at-least-once 调用方重试安全）。

sweep（扫描节奏归装配线程，本服务无线程）：①resolving 对账（崩窗）——
attempted_decision 在案→补走 _settle 同款结算路径（消息 dedup 恰一）＋
approval_reconciled；decision 缺席（理论不可达——resolving 与 decision 同
UoW 落账）→回 pending 可重试；②孤儿三自动——task_cancel（任务终态）＞
worker_rebind（requester 已不在任务现归属面——worker 换号重派为主形）＞
session_deleted（requester 牌面消失）；③过期——pending 过 deadline→
expired＋同 session pending 连带 expired_sibling。oc_restart/
backend_unavailable 归显式 orphan(sid, reason)（外部信号面——health/宿主
集成归后续单，本单只落服务面）。

protocol 后端专用（native 归 T15 spike，未派发）：backend 恒 "protocol"、
native_request_id 恒 None、question＝business_action（原生 question 禁，
设计 §7）、metadata 白名单 task/business_action/reason/timeout_seconds/
approval_key 不复制任意字段。

分层（§1）：ApprovalRepo/Notifier 构造注入——不 import access/storage
（架构守卫 test_architecture.py），零 SQL；在线注入（OC 调用）必在 UoW 外
（经 messaging dispatch，提交后 at-least-once）。
"""
import dataclasses
import secrets
import time
import typing

from agorad.contracts import (APPROVAL_TIMEOUT_DEFAULT_S,
                              APPROVAL_TIMEOUT_MAX_S, ContractError)
from agorad.domain import (Approval, ApprovalState, Event, Task,
                           approval_transition, epoch_ms)

SESSION_PENDING_MAX = 8    # 每 session pending 上限（设计 §7 pending≥8）
BA_MAX = 256               # business_action 上限
REASON_MAX = 2000          # reason 上限
KEY_MAX = 200              # approval_key 上限
ROOT_SID_DEFAULT = "root"  # 镜像 authsvc.ROOT_SID（分层禁 import——compose
                           # 构造注入对齐单源；daemon 身份不参与 rebind 判定）
TASK_TERMINAL = frozenset({"merged", "closed", "cancelled"})
ORPHAN_REASONS = frozenset({"worker_rebind", "oc_restart", "task_cancel",
                            "session_deleted", "backend_unavailable"})

EV_CREATED = "approval_created"
EV_DECIDED = "approval_decided"
EV_EXPIRED = "approval_expired"
EV_ORPHANED = "approval_orphaned"
EV_RECONCILED = "approval_reconciled"
EV_DENIED = "auth_denied"


class ApprovalRepo(typing.Protocol):
    """storage 公开仓库接口（结构化；Storage/GitStore 均天然满足）。"""

    def uow(self): ...
    def get_task(self, tid) -> Task | None: ...
    def get_approval(self, aid) -> Approval | None: ...
    def approvals_all(self) -> list[Approval]: ...
    def approvals_by_status(self, status) -> list[Approval]: ...
    def approvals_pending_for_session(self, sid) -> list[Approval]: ...
    def upsert_approval(self, ap: Approval) -> Approval: ...
    def append_event(self, ev: Event): ...
    def credentials_all(self): ...


class Notifier(typing.Protocol):
    """messaging.MESSAGINGSERVICE 结构化满足（record 身处调用方 UoW；
    dispatch 必在提交后——approval 消息走 WAKE 通道在线注入）。"""

    def record(self, *, ts_ms, from_sid, to_sid, task_id, kind, body,
               dedup_key=None, timer_id=None): ...
    def dispatch(self, mid, *, escalate_kind=None) -> bool: ...


class ApprovalService:
    """approval 域应用服务（protocol 后端）；无锁无线程（扫描归装配）。"""

    def __init__(self, store: ApprovalRepo, messaging: Notifier, *,
                 clock=None, injector=None,
                 max_pending=SESSION_PENDING_MAX,
                 root_sid=ROOT_SID_DEFAULT):
        self._store, self._msg = store, messaging
        self._clock = clock or (lambda: epoch_ms(time.time()))
        self._injector = injector
        self._max_pending = max_pending
        self._root_sid = root_sid

    # ---- approval_request ----

    def request(self, actor_sid, role, params) -> dict:
        ba = params.get("business_action")
        reason = params.get("reason")
        timeout = params.get("timeout_seconds")
        key = params.get("approval_key")
        now = self._clock()
        if (not isinstance(ba, str) or not ba or len(ba) > BA_MAX
                or not ba.isprintable()):
            raise ContractError(
                "invalid_argument",
                f"business_action 须为 1-{BA_MAX} 可打印字符"
                f"（收到 {len(ba or '')} 字符）")
        if reason is not None and (not isinstance(reason, str)
                                   or len(reason) > REASON_MAX
                                   or not reason.isprintable()):
            raise ContractError(
                "invalid_argument",
                f"reason 须为 ≤{REASON_MAX} 可打印字符"
                f"（收到 {len(reason or '')} 字符）")
        if timeout is not None and (isinstance(timeout, bool)
                                    or not isinstance(timeout, int)
                                    or timeout <= 0
                                    or timeout > APPROVAL_TIMEOUT_MAX_S):
            raise ContractError(
                "invalid_argument",
                f"timeout_seconds 须为 1-{APPROVAL_TIMEOUT_MAX_S} 秒"
                f"（收到 {timeout!r}）")
        if key is not None and (not key or len(key) > KEY_MAX
                                or not key.isprintable()):
            raise ContractError(
                "invalid_argument",
                f"approval_key 须为非空字符串（≤{KEY_MAX} 字符、无控制字符）")
        tid = params.get("task")
        if not tid:
            raise ContractError("invalid_argument", "缺字段: 'task'")
        task = self._store.get_task(tid)
        if task is None:
            raise ContractError("not_found", f"{tid}: 任务不存在")
        self._permit_request(actor_sid, role, task)
        deadline = now + (timeout if timeout is not None
                          else APPROVAL_TIMEOUT_DEFAULT_S) * 1000
        aid = self._new_aid()
        approval = Approval(id=aid, task_id=task.id, requester_sid=actor_sid,
                            backend="protocol", state=ApprovalState.PENDING,
                            question=ba, metadata=self._meta(
                                task.id, ba, reason, timeout, key),
                            deadline_ms=deadline, created_ms=now)
        self._fire_fp("approval_request", "before", approval=aid)
        with self._store.uow():
            # 评审环 R2 同款：终态闸＋uow 内复读任务行防「读后任务恰终态」
            # 竞窗；幂等命中先于上限判定（8 满时同键同载荷重试仍返原行）
            live = self._store.get_task(task.id)
            if live is None or live.state in TASK_TERMINAL:
                raise ContractError(
                    "conflict",
                    f"{task.id}: 任务已终态"
                    f"（{live.state if live else '?'}）——不再受理 approval")
            if not live.dispatcher_sid:  # OCR round2：未派发任务无收件人
                raise ContractError(
                    "conflict",
                    f"{task.id}: 任务未派发——无 dispatcher 可收审批请求")
            if key is not None:
                hit = self._for_key(task.id, key)
                if hit is not None:
                    if not self._same_payload(hit, ba, reason, timeout):
                        raise ContractError(
                            "conflict",
                            f"approval_key {key!r} 已用于本任务他 approval"
                            f"（{hit.id}）且载荷不同——同键载荷须一致")
                    return self._row(hit)  # 幂等命中：零新行/零事件
            pending = len(self._store.approvals_pending_for_session(
                actor_sid))
            if pending >= self._max_pending:
                raise ContractError(
                    "conflict",
                    f"{actor_sid}: pending approval {pending}>="
                    f"{self._max_pending}——先结案或等决议")
            self._store.append_event(self._ev(
                now, actor_sid, EV_CREATED, task.id,
                {"approval": aid, "business_action": ba,
                 "deadline_ms": deadline}))
            self._store.upsert_approval(approval)
            msg, _ = self._msg.record(
                ts_ms=now, from_sid="agorad", to_sid=live.dispatcher_sid,
                task_id=task.id, kind="approval",
                body=self._ask_body(approval, reason),
                dedup_key=f"approval-ask:{aid}")
        self._fire_fp("approval_request", "after", approval=aid)
        self._msg.dispatch(msg.id)  # 提交后 WAKE 在线注入（at-least-once）
        return self._row(approval)

    # ---- approval_reply ----

    def reply(self, actor_sid, role, approval_id, decision,
              reason=None) -> dict:
        if reason is not None and (not isinstance(reason, str)
                                   or len(reason) > REASON_MAX
                                   or not reason.isprintable()):
            raise ContractError(
                "invalid_argument",
                f"reason 须为 ≤{REASON_MAX} 可打印字符")
        approval = self._store.get_approval(approval_id)
        if approval is None:
            raise ContractError("not_found",
                                f"approval {approval_id} 不存在",
                                {"approval": approval_id})
        task = self._store.get_task(approval.task_id)
        if task is None:
            raise ContractError("not_found",
                                f"approval {approval_id} 任务行缺失")
        ok = (role == "root"
              or (role == "dispatcher" and task.dispatcher_sid == actor_sid))
        if not ok:
            self._deny(actor_sid, role, "approval_reply", task.id,
                       "dispatcher 归属终审／root 放行（worker 永拒）")
        terminal = {"approve": ApprovalState.APPROVED,
                    "reject": ApprovalState.REJECTED}[decision]
        if approval.state is terminal:  # 同 decision 重放幂等返原行
            return {"approval": approval.id,
                    "status": approval.state.value}
        self._fire_fp("approval_reply", "before", approval=approval_id)
        with self._store.uow():  # 事务1：pending→resolving（记欲写终态）
            fresh = self._store.get_approval(approval_id)
            if fresh is None:
                raise ContractError("not_found",
                                    f"approval {approval_id} 不存在")
            if fresh.state is terminal:
                return {"approval": fresh.id, "status": fresh.state.value}
            if fresh.state is not ApprovalState.PENDING:
                raise ContractError(
                    "conflict",
                    f"approval {approval_id} 已 {fresh.state.value}"
                    "——终态无出边，不伪造再决",
                    {"approval": approval_id, "status": fresh.state.value})
            moved = approval_transition(
                fresh, ApprovalState.RESOLVING, now_ms=self._clock())
            self._store.upsert_approval(dataclasses.replace(
                moved, attempted_decision=terminal.value))
        self._fire_fp("approval_reply", "after", approval=approval_id)
        self._settle(approval_id, terminal, reason, actor_sid)
        return {"approval": approval_id, "status": terminal.value}

    def _settle(self, approval_id, terminal, reason, actor_sid):
        """事务2：resolving→终态＋消息＋事件（reply 与 reconcile 共用——
        恰一路径落账，dedup 兜底不双投）。返回消息（让位/已决返回 None）。"""
        now = self._clock()
        with self._store.uow():
            fresh = self._store.get_approval(approval_id)
            if (fresh is None or fresh.state is not ApprovalState.RESOLVING):
                return None  # 竞态/重入：已结算或已回 pending——幂等让位
            settled = approval_transition(fresh, terminal, now_ms=now)
            self._store.upsert_approval(settled)
            msg, _ = self._msg.record(
                ts_ms=now, from_sid="agorad", to_sid=fresh.requester_sid,
                task_id=fresh.task_id, kind="approval",
                body=self._reply_body(settled, reason),
                dedup_key=f"approval:{settled.id}")
            siblings, sibling_msgs = (
                self._cascade(fresh.requester_sid, settled.id, now,
                              actor_sid)
                if terminal is ApprovalState.REJECTED else ([], []))
            self._store.append_event(self._ev(
                now, actor_sid, EV_DECIDED, fresh.task_id,
                {"approval": settled.id, "decision": terminal.value,
                 "siblings": [s.id for s in siblings]}))
        self._msg.dispatch(msg.id)  # 提交后 WAKE 回流 requester
        for m in sibling_msgs:  # 兄弟通知同走在线注入（OCR round2：勿只落账）
            self._msg.dispatch(m.id)
        return msg

    def _cascade(self, requester_sid, primary_id, now_ms, actor_sid):
        """reject 族同 session 其余 pending 连带显式记档（设计 §7；approve
        无连带——approved 决议不牵连同 session 其他请求）。身处调用方
        UoW；返回 (连带行, 消息)——消息由调用方提交后逐条 dispatch。"""
        rows = [x for x in self._store.approvals_pending_for_session(
            requester_sid) if x.id != primary_id]
        out, msgs = [], []
        for ap in rows:
            sib = approval_transition(
                ap, ApprovalState.REJECTED_SIBLING, now_ms=now_ms)
            self._store.upsert_approval(sib)
            m, _ = self._msg.record(
                ts_ms=now_ms, from_sid="agorad", to_sid=requester_sid,
                task_id=ap.task_id, kind="approval",
                body=self._state_body(sib), dedup_key=f"approval:{ap.id}")
            out.append(sib)
            msgs.append(m)
        return out, msgs

    # ---- 扫描（对账/孤儿/过期；节奏归装配线程）----

    def sweep(self, now_ms=None) -> int:
        """单轮：resolving 对账→孤儿三自动→过期。返回本轮终结笔数。"""
        now = self._clock() if now_ms is None else now_ms
        return (self._reconcile_resolving(now)
                + self._scan_orphans(now)
                + self._scan_expiry(now))

    def _reconcile_resolving(self, now) -> int:
        """崩窗对账（§7）：attempted_decision 在案→补走 _settle 同款结算
        （消息 dedup 恰一）；decision 缺席（理论不可达——resolving 与
        decision 同 UoW 落账）→回 pending 可重试。"""
        n = 0
        for ap in self._store.approvals_by_status(
                ApprovalState.RESOLVING.value):
            if ap.attempted_decision in ("approved", "rejected"):
                terminal = (ApprovalState.APPROVED
                            if ap.attempted_decision == "approved"
                            else ApprovalState.REJECTED)
                with self._store.uow():
                    fresh = self._store.get_approval(ap.id)
                    if (fresh is None
                            or fresh.state is not ApprovalState.RESOLVING):
                        continue
                    self._store.append_event(self._ev(
                        now, "agorad", EV_RECONCILED, fresh.task_id,
                        {"approval": fresh.id, "action": terminal.value}))
                self._settle(ap.id, terminal, None, "agorad")
            else:
                with self._store.uow():
                    fresh = self._store.get_approval(ap.id)
                    if (fresh is None
                            or fresh.state is not ApprovalState.RESOLVING):
                        continue
                    self._store.upsert_approval(approval_transition(
                        fresh, ApprovalState.PENDING, now_ms=now))
                    self._store.append_event(self._ev(
                        now, "agorad", EV_RECONCILED, fresh.task_id,
                        {"approval": fresh.id, "action": "pending"}))
            n += 1
        return n

    def _scan_orphans(self, now) -> int:
        """孤儿三自动（优先级：task_cancel＞worker_rebind＞session_deleted
        ——更具体的归属信号先行）。worker_rebind＝requester 已不在任务现
        归属面（worker 换号重派为主形；dispatcher 侧换号同入此类——五类
        枚举归设计固定）。"""
        sids = {c.sid for c in self._store.credentials_all()}
        n = 0
        for ap in self._store.approvals_by_status(
                ApprovalState.PENDING.value):
            task = self._store.get_task(ap.task_id)
            if task is None or task.state in TASK_TERMINAL:
                reason = "task_cancel"
            elif (ap.requester_sid not in (task.worker_sid,
                                           task.dispatcher_sid)
                  and ap.requester_sid != self._root_sid):
                # root 请求者恒在归属面外（daemon 身份不 rebind）——豁免
                reason = "worker_rebind"
            elif ap.requester_sid not in sids:
                reason = "session_deleted"
            else:
                continue
            n += 1 if self._orphan_one(ap, reason, now) else 0
        return n

    def orphan(self, sid, reason) -> int:
        """显式孤儿（外部信号面）：oc_restart/backend_unavailable 等无自动
        判据的 reason 归此入口（health/宿主集成归后续单）。值域＝五类。"""
        if reason not in ORPHAN_REASONS:
            raise ValueError(
                f"orphan_reason 须为 {'/'.join(sorted(ORPHAN_REASONS))}"
                f" 之一（收到 {reason!r}）")
        now = self._clock()
        n = 0
        for ap in self._store.approvals_pending_for_session(sid):
            n += 1 if self._orphan_one(ap, reason, now) else 0
        return n

    def _orphan_one(self, ap, reason, now) -> bool:
        with self._store.uow():
            fresh = self._store.get_approval(ap.id)
            if fresh is None or fresh.state is not ApprovalState.PENDING:
                return False  # 竞窗已终态：幂等让位
            done = approval_transition(fresh, ApprovalState.ORPHANED,
                                       now_ms=now, orphan_reason=reason)
            self._store.upsert_approval(done)
            msg, _ = self._msg.record(
                ts_ms=now, from_sid="agorad", to_sid=fresh.requester_sid,
                task_id=fresh.task_id, kind="approval",
                body=self._state_body(done, reason),
                dedup_key=f"approval:{fresh.id}")
            self._store.append_event(self._ev(
                now, "agorad", EV_ORPHANED, fresh.task_id,
                {"approval": fresh.id, "reason": reason}))
        self._msg.dispatch(msg.id)
        return True

    def _scan_expiry(self, now) -> int:
        """过期：pending 过 deadline→expired＋同 session 其余 pending 连带
        expired_sibling（对称 reject 连带）；每笔通知 requester。resolving
        无 decision 残态先经对账回 pending，随后自然走本路径。"""
        n = 0
        for ap in self._store.approvals_by_status(
                ApprovalState.PENDING.value):
            if ap.deadline_ms is None or ap.deadline_ms > now:
                continue
            with self._store.uow():
                fresh = self._store.get_approval(ap.id)
                if (fresh is None or fresh.state is not ApprovalState.PENDING
                        or fresh.deadline_ms is None
                        or fresh.deadline_ms > now):
                    continue  # 竞窗：已终态/连带已记——幂等让位
                done = approval_transition(fresh, ApprovalState.EXPIRED,
                                           now_ms=now)
                self._store.upsert_approval(done)
                primary, _ = self._msg.record(
                    ts_ms=now, from_sid="agorad",
                    to_sid=fresh.requester_sid, task_id=fresh.task_id,
                    kind="approval", body=self._state_body(done),
                    dedup_key=f"approval:{fresh.id}")
                self._store.append_event(self._ev(
                    now, "agorad", EV_EXPIRED, fresh.task_id,
                    {"approval": fresh.id}))
                siblings = []
                sib_msgs = []
                for sib in self._store.approvals_pending_for_session(
                        fresh.requester_sid):
                    if sib.id == fresh.id:
                        continue
                    done = approval_transition(
                        sib, ApprovalState.EXPIRED_SIBLING, now_ms=now)
                    self._store.upsert_approval(done)
                    m, _ = self._msg.record(
                        ts_ms=now, from_sid="agorad",
                        to_sid=fresh.requester_sid, task_id=sib.task_id,
                        kind="approval", body=self._state_body(done),
                        dedup_key=f"approval:{sib.id}")
                    sib_msgs.append(m)
                    self._store.append_event(self._ev(
                        now, "agorad", EV_EXPIRED, sib.task_id,
                        {"approval": sib.id, "sibling_of": fresh.id}))
                    siblings.append(sib.id)
                n += 1 + len(siblings)
            self._msg.dispatch(primary.id)
            for m in sib_msgs:  # 兄弟通知同走在线注入（OCR round2）
                self._msg.dispatch(m.id)
        return n

    # ---- 内部 ----

    @staticmethod
    def _meta(task_id, ba, reason, timeout, key):
        """metadata 白名单（设计 §7：不复制任意原生字段）——固定五键形；
        reason 空串归一 None（与 _same_payload 重试侧同口径——OCR round1：
        空串重试比 None 会误 409 破幂等）。"""
        return {"task": task_id, "business_action": ba,
                "reason": reason or None,
                "timeout_seconds": timeout, "approval_key": key}

    def _for_key(self, task_id, key):
        """(task_id, approval_key) 命名空间查（同 timer_for_key 语义；键
        藏 metadata 白名单——服务面判等，仓库零专用索引）。"""
        for ap in self._store.approvals_all():
            if (ap.task_id == task_id and ap.metadata is not None
                    and ap.metadata.get("approval_key") == key):
                return ap
        return None

    @staticmethod
    def _same_payload(existing, ba, reason, timeout):
        meta = existing.metadata or {}
        return (meta.get("business_action") == ba
                and meta.get("reason") == (reason or None)
                and meta.get("timeout_seconds") == timeout)

    def _permit_request(self, actor_sid, role, task):
        ok = (role == "root"
              or (role == "dispatcher" and task.dispatcher_sid == actor_sid)
              or (role == "worker" and task.worker_sid == actor_sid))
        if not ok:
            self._deny(actor_sid, role, "approval_request", task.id,
                       "worker 限本任务请／dispatcher 归属终审／root 放行")

    @staticmethod
    def _row(ap):
        return {"approval": ap.id, "status": ap.state.value,
                "deadline_ms": ap.deadline_ms}

    @staticmethod
    def _ask_body(ap, reason):
        text = (f"[agora] approval {ap.id}\n"
                f"business_action: {ap.question}")
        return text + (f"\nreason: {reason}" if reason else "")

    @staticmethod
    def _reply_body(ap, reason):
        text = f"[agora] approval {ap.id} {ap.attempted_decision}"
        return text + (f"\nreason: {reason}" if reason else "")

    @staticmethod
    def _state_body(ap, orphan_reason=None):
        tail = f" orphaned ({orphan_reason})" if orphan_reason else ""
        return f"[agora] approval {ap.id} {ap.state.value}{tail}"

    def _new_aid(self):
        ids = {x.id for x in self._store.approvals_all()}
        while (aid := "ap-" + secrets.token_hex(3)) in ids:
            pass
        return aid

    def _ev(self, ts_ms, actor, event, task=None, detail=None):
        return Event(seq=0, ts_ms=ts_ms, actor=actor, event=event, task=task,
                     detail=detail)

    def _deny(self, actor_sid, role, tool, task_id, why):
        with self._store.uow():  # 越权审计（timer 同形）
            self._store.append_event(self._ev(
                self._clock(), actor_sid, EV_DENIED, task_id,
                {"tool": tool, "note": f"role={role}"}))
        raise ContractError("forbidden", f"{tool} 拒绝：{why}")

    def _fire_fp(self, name, phase, **context):
        if self._injector is not None:
            self._injector.fire(name, phase, **context)
