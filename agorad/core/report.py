"""状态视图（F10，设计 §4.1）：五桶/链视图/明细/doctor/HTML——纯函数集。

snap/store 进来、dict/list/str 出去，零状态零副作用（store 仅读原语）。
五桶机械口径：已合并=merged+closed（closed 是合并后唯一后继）；在飞=其余
非终态全部（含 todo 未派、done 待并；verify_failed/reopened 是续修态归在飞）；
失败=blocked 且 delivery.status=="failed"（Req: F98 交付终局——rebase 冲突/
重试耗尽/推送败，处置权在派发方）；阻塞=其余 blocked（质量类 3 连败）；
已取消=cancelled。
"""
import html
import os
import time
from pathlib import Path

_MERGED = {"merged", "closed"}
_TERMINAL = _MERGED | {"blocked", "cancelled"}  # F64 判读口径（CLI TERMINAL 同集）
_STALE_AFTER = 1200
# 僵态候选口径（F5 决策记录 2026-10-28）：blocked 已属失控拍过人、终态与 todo
# 无 worker 活动面——均排除。
_STALE_STATES = {"dispatched", "running", "done", "verify_failed", "reopened"}
# Req: F190 marks 面排除集＝真终态（判读口径 _TERMINAL 含 blocked 不适用——
# blocked 是在飞失控态，A 标消费方须见）
_MARKS_SKIP = frozenset({"merged", "closed", "cancelled"})
# F56 语义注记：doctor models 键随行说明（清单＝绑定面非供应商目录全集）
_MODELS_NOTE = ("清单＝配置绑定面（服务实际可路由），非供应商目录全集——"
                "plan 代理类 provider 模型名不可枚举，以运维配置为准")


def _env_activity(env_dir):
    """env 工作区文件活性（F15）：目录树最新 mtime（含目录）——worker 原生干活期
    不碰工具面，文件在写即活着；缺失/不可读返 0.0。纯 stdlib（core 勿 import access）。
    """
    if not env_dir:
        return 0.0
    latest = 0.0
    for root, _dirs, files in os.walk(env_dir):
        for p in [root, *(os.path.join(root, f) for f in files)]:
            try:
                latest = max(latest, os.stat(p).st_mtime)
            except OSError:
                pass
    return latest


def _stale_baseline(t):
    """僵态活性基线（F15）：max(last_seen or created, env 活性）——文件持续在写＝活着。"""
    return max(t.get("last_seen") or t.get("created", 0.0),
               _env_activity(t.get("env_dir")))


def buckets(snap):
    """五桶汇总：桶名→任务 id 列表（失败＝交付终局败，口径见模块 docstring）。"""
    out = {"已合并": [], "在飞": [], "失败": [], "阻塞": [], "已取消": []}
    for tid, t in sorted(snap["tasks"].items()):
        s = t["state"]
        if s in _MERGED:
            out["已合并"].append(tid)
        elif s == "blocked":
            # Req: F98 交付败（delivery.status=failed）归失败桶；其余 blocked
            # （质量类 3 连败）留阻塞桶
            d = t.get("delivery") or {}
            (out["失败"] if d.get("status") == "failed"
             else out["阻塞"]).append(tid)
        elif s == "cancelled":
            out["已取消"].append(tid)
        else:
            out["在飞"].append(tid)
    return out


def chain_view(snap, dispatcher_sid):
    """链级视图：该会话直接派的任务＋其 worker 再派的下级（逐跳传递展开）。

    seen 集合防环（账本行语义上无环，但环行入账时 /view 不得挂死）兼去重。
    """
    out, frontier, seen = [], [dispatcher_sid], {dispatcher_sid}
    while frontier:
        sid = frontier.pop(0)
        for tid, t in sorted(snap["tasks"].items()):
            if t.get("dispatcher_sid") == sid:
                out.append(tid)
                w = t.get("worker_sid")
                if w and w not in seen:
                    seen.add(w)
                    frontier.append(w)
    return out


def _layer_key(tasks):
    """同层排序键（gt-c05d6e）：created 降序（近者在前）；缺失/0 兜底 tid 字典序垫底（稳定）。"""
    def key(tid):
        c = tasks[tid].get("created")
        return (1, tid) if not c else (-c, tid)
    return key


def forest_view(snap):
    """全局链森林（gt-6def73）：父子边仍按 worker_sid↔dispatcher_sid 上溯，
    但在全任务集找父；根＝全任务集内无父的任务。输出 DFS 子树聚簇序 tid 列表
    （同层按 created 降序近者在前，缺失兜底 tid 序，稳定可测）；显式栈防递归，
    seen 集环防护有界（环岛 DFS 不可达，按同键序尾附兜底，全员在列）。
    """
    tasks = snap["tasks"]
    parent = {tid: next((p for p in sorted(tasks)
                         if tasks[p].get("worker_sid")
                         == t.get("dispatcher_sid")), None)
              for tid, t in tasks.items()}
    rank = _layer_key(tasks)
    kids, roots = {tid: [] for tid in tasks}, []
    for tid in sorted(tasks, key=rank):
        p = parent[tid]
        (roots if p is None else kids[p]).append(tid)
    out, seen, stack = [], set(), roots[::-1]
    while stack:
        tid = stack.pop()
        if tid in seen:
            continue
        seen.add(tid)
        out.append(tid)
        stack.extend(reversed(kids[tid]))
    return out + [tid for tid in sorted(tasks, key=rank) if tid not in seen]


# F57 rework 计数事件（board stats 分桶口径，事件名同 state 迁移面）
_REWORK_EVENTS = ("verify_failed", "reopened")
# F58 漂移校验阈值（模块级写死不做配置面，要调再立需求）——刻意保守：
# 10 样本的 rework 率方差大，宁可漏报不误报
_STATS_WIN = 30
_STATS_DRIFT_PP = 0.15
_STATS_WIN_MIN = 10


def _bucket_counts(tasks, rework, tids):
    """一组任务的 F57 三数（全期与窗口同口径复用）：行数、merged 一次过、rework 事件数。"""
    out = {"tasks": len(tids), "merged": 0, "rework": 0}
    for tid in tids:
        out["rework"] += rework[tid]
        if tasks[tid]["state"] in _MERGED and rework[tid] == 0:
            out["merged"] += 1
    return out


def _model_stats(tasks, events):
    """board 按 model 分桶（F57）：{model|"default": {tasks, merged, rework, ...F58}}。

    桶键＝行 model 字段、无 model 归 "default"（服务默认档）；tasks＝桶内行数
    （任意状态）；merged＝终态（merged/closed）且本任务 rework==0 的一次过口径；
    rework＝该桶任务 verify_failed＋reopened 事件计数（事件按 tid 归桶）。
    F58 窗口对照：win_*＝按 created 倒序取最近 _STATS_WIN 单的同口径三数
    （窗口按任务入选切，事件仍按 tid 全量归桶，可晚于窗口边界）；first/last_created
    ＝桶内样本 created min/max（缺 0.0 兜底）；drift 三值——空桶或
    win_tasks<_STATS_WIN_MIN → null 不下判；|全期率−窗口率| > _STATS_DRIFT_PP
    → true 否则 false。
    """
    rework = {tid: 0 for tid in tasks}
    for e in events:
        if e.get("event") in _REWORK_EVENTS and e.get("task") in rework:
            rework[e["task"]] += 1
    by_model = {}
    for tid, t in tasks.items():
        by_model.setdefault(t.get("model") or "default", []).append(tid)
    out = {}
    for model, tids in by_model.items():
        win = sorted(tids, key=lambda i: (-(tasks[i].get("created") or 0.0),
                                          i))[:_STATS_WIN]
        b = _bucket_counts(tasks, rework, tids)
        w = _bucket_counts(tasks, rework, win)
        b.update(win_tasks=w["tasks"], win_merged=w["merged"],
                 win_rework=w["rework"])
        created = [tasks[i].get("created") or 0.0 for i in tids]
        b["first_created"] = min(created)
        b["last_created"] = max(created)
        b["drift"] = (None if b["tasks"] == 0 or w["tasks"] < _STATS_WIN_MIN
                      else abs(b["rework"] / b["tasks"]
                               - w["rework"] / w["tasks"]) > _STATS_DRIFT_PP)
        out[model] = b
    return out


def full_view(snap, store):
    """board full 视图（F48）：单调用取齐渲染面，根治逐任务明细 N+1 全库扫。

    四键＝buckets＋forest＋tasks＋events；tasks＝白名单投影（build_rows 渲染
    所需全集，其余字段不带防上下文膨胀）；events 只含 escalate（五类 kind
    过滤仍归客户端 _KINDS——board_tui 不 import agorad 的既有边界不破）；
    stats＝F57 按 model 分桶＋F58 窗口对照与 drift 旗（events 同源
    read_events 读一次计数）。
    """
    fields = ("state", "title", "worker_sid", "dispatcher_sid", "last_seen",
              "created", "project_dir", "in_gate",
              "model", "usage", "delivery", "waiting_on",
              "review_fail_streak", "gate_resource", "gate_artifact")  # in_gate＝F54 验证中间态投影；model＝F55 派发决策投影；waiting_on＝Req: F124 受控等待投影；review_fail_streak＝F114 门审分歧计数；gate_resource＝F116 资源闸 waiting/limit 投影（内存态）；gate_artifact＝F122 最新执行产物投影（path/phase/rc/failure_kind/duration_s/bytes）；
    # usage＝F57 经济性投影（行内 dict 原样带，缺席行不投影）；
    # delivery＝Req: F101 外部交付观测投影（awaiting_external/commit/base/attempt）
    raw_events = store.read_events()
    tasks = {tid: {k: t[k] for k in fields if k in t}
             for tid, t in snap["tasks"].items()}
    for tid, t in snap["tasks"].items():  # Req: F126 预算三元组投影
        v = t.get("verify") or {}
        if v:
            # source 回落与任务页同口径（R1）：legacy 行无 timeout_source 时按
            # 既有 timeout 推断——两观测面不分裂
            budget = {"timeout": v.get("timeout"),
                      "source": v.get("timeout_source") or (
                          "task" if v.get("timeout") is not None
                          else "default")}
            if v.get("note"):
                budget["note"] = v["note"]
            tasks[tid]["verify_budget"] = budget
    return {"buckets": buckets(snap), "forest": forest_view(snap),
            "tasks": tasks,
            "events": [e for e in raw_events
                       if e.get("event") == "escalate"],
            "stats": _model_stats(snap["tasks"], raw_events)}


def marks_view(snap):
    """Req: F190 轻量 marks 面：非终态行两字段投影（tmux 插件 A 标轮询面）。

    与 full_view 分立：零 events/messages 读、零渲染白名单投影——响应规模
    只随非终态行数走（与账本规模脱钩；对照病灶 full 1389 任务 1.61s/1.1MB，
    本面仅内存态过滤＋小投影）。行形＝{"state", "dispatcher_sid"} 与
    view:full tasks 行同形契约（消费方零改动直吃）；todo 行无派发方＝
    dispatcher_sid None（与 full_view 条件键口径差一格——两字段恒在键）。
    """
    return {"tasks": {tid: {"state": t["state"],
                            "dispatcher_sid": t.get("dispatcher_sid")}
                      for tid, t in snap["tasks"].items()
                      if t["state"] not in _MARKS_SKIP}}


def classify(tid, t, stale_ids, now):
    """单任务三态判读（F64 board detail classification 字段；口径镜像 CLI
    status_view——fresh/busy_round/stale_candidate，终态或无 worker＝None）。
    stale_ids＝stale_candidates() 的 tid 集（env 活性融合基线）。
    """
    if t["state"] in _TERMINAL or not t.get("worker_sid"):
        return None
    if tid in stale_ids:
        return "stale_candidate"
    seen = t.get("last_seen")
    ago = None if not seen else max(0, int(now - seen))
    return "busy_round" if ago is None or ago > _STALE_AFTER else "fresh"


def detail(snap, store, tid, publication=None):
    """单任务明细三件套：全字段行＋事件链＋done 正文（最新一条＝当前结论）。

    F15 增 env_active_seconds_ago：env 在盘时 now-最新 mtime（int 秒）；回收/缺失省略。
    F64 增 classification：三态判读结论（report.classify），agent 查单任务即得。
    P1b 增 publication：merged/closed 行带 origin 出版投影（publication 注入，
    refs-only 零网络——本地权威交付后 merged≠已出版 origin 的观测面）。
    """
    now = time.time()
    t = snap["tasks"][tid]
    act = _env_activity(t.get("env_dir"))  # 一次 walk 双用：判读活性基线＋env_active
    base = {tid: max(t.get("last_seen") or t.get("created", 0.0), act)}
    done = [m for m in store.read_messages()
            if m.get("task") == tid and m.get("kind") == "done"]
    # P1b R1（ocr#3）：排队分型按全量 snap 判（gate 占用零 env walk）——与
    # health/doctor 同口径，单行快照不丢 gate_busy 语境，免 detail 报 stale
    # 而 health 不拍的自相矛盾；classification 直接标 'queued'（需求原文）
    queued = (t["state"] == "done" and not t.get("in_gate")
              and any(x.get("in_gate") for x in snap["tasks"].values()))
    out = {"task": dict(t), "events": store.read_events(tid),
           "done_body": done[-1]["body"] if done else None,
           "classification": "queued" if queued else classify(
               tid, t,
               {c for c, _ in stale_candidates({"tasks": {tid: t}}, now,
                                               base=base)},
               now)}  # 单任务快照入判读：候选集只涉本行，不为他任务白走 env
    if act > 0.0:  # env 回收/缺失 walk 空→省略而非输出 1.7e9 假值
        out["env_active_seconds_ago"] = int(now - act)
    if publication is not None and t["state"] in _MERGED:
        try:  # 观测面尽力而为：refs 病/缺支省略字段，read path 不因投影 500
            out["publication"] = publication(t.get("project_dir"),
                                             t.get("target_branch"))
        except Exception:
            pass
    return out


def stale_candidates(snap, now, base=None):
    """僵态候选公开口径（F5；F15 融 env 活性）：[[tid, 基线ts],...] 基线升序（最僵在前）。

    在飞口径状态（_STALE_STATES）且 now-_stale_baseline(t)>_STALE_AFTER，
    基线＝max(last_seen or created, env 文件活性)；health tick 构造注入复用同一口径。
    base＝doctor_view 预计算基线 map（评审环 round1：免同请求二遍全树 walk），缺省现算。
    Req: F124 受控等待免判单一过滤点：waiting_on 非空即剔出候选（health
    stalled 免拍、doctor/草稿候选、stalled 重派同口径共用本函数，不另建
    第二套免判——test_task_waiting 的 stale 免判锚注明）；依赖终态由
    Health.tick 解析清除，解除后自动恢复常规候选口径。
    """
    # P1b（ag-b49329）：done＋非门内＋他任务占门＝串行门排队（queued），不作
    # 候选——排队等待是正常态，旧口径 20min 必假拍；门闲时 done 滞留仍候选
    # （无人消费＝真异常）。门内 done 改经 health 阶段审计基线判僵（P1b
    # ag-9e055d 首例门楔死）——in_gate 不再永久免检。F116：锁前等待相
    # （gate_resource.waiting）视同排队——跨进程闸等待受持锁者各自看门狗
    # 硬顶约束，是正常态，同口径免判僵。
    gate_busy = any(x.get("in_gate")
                    or (x.get("gate_resource") or {}).get("waiting")
                    for x in snap["tasks"].values())
    cand = []
    for tid, t in snap["tasks"].items():
        if (t["state"] in _STALE_STATES and not t.get("in_gate")
                and not (t.get("waiting_on")
                         and t["state"] == "running")):
            # Req: F124 单一免判过滤点：仅运行中受控等待免判——等待任务自身
            # 已离开 running（done/verify_failed/reopened/终态）时 waiting_on
            # 只是残留历史，不扩大免判（评审环 round1 HIGH-2）
            if gate_busy and t["state"] == "done":
                continue
            b = base.get(tid) if base is not None else None
            if b is None:
                b = _stale_baseline(t)
            if now - b > _STALE_AFTER:
                cand.append([tid, b])
    cand.sort(key=lambda kv: kv[1])
    return cand


# F99 卫生审计扫描态：非终态全集（blocked 已拍人但 verify 仍可能再跑，照扫；
# 终态 merged/closed/cancelled 不扫）
_VERIFY_HYGIENE_STATES = frozenset(
    {"todo", "dispatched", "running", "done", "verify_failed", "reopened",
     "blocked"})


def _verify_hygiene_findings(tasks, verify_hygiene):
    """F99 非终态 verify 命令卫生审计：复用注入的 verify_hygiene 单一规则
    （core 禁兄弟 import，同 TaskService 构造注入），只读命令文本不改账面；
    finding 前挂 tid/state，按 tid 稳定排序；未注入检查器返空不误报。"""
    if verify_hygiene is None:
        return []
    out = []
    for tid in sorted(tasks):
        t = tasks[tid]
        cmd = (t.get("verify") or {}).get("cmd") or ""
        project = t.get("project_dir")
        if t["state"] not in _VERIFY_HYGIENE_STATES or not cmd or not project:
            continue
        out.extend({"tid": tid, "state": t["state"], **f}
                   for f in verify_hygiene(cmd, project))
    return out


def doctor_view(snap, store_home, now=None, models=None, verify_hygiene=None,
                verify_profiles=None):
    """账本侧事实：任务年龄/最后活动排行＋僵态候选＋env_dir 在盘性（盘上孤儿扫描属②期）。

    排行活性基线（F15）：age_rank/last_seen_rank 同取 _stale_baseline（与
    stale_candidates 同口径），字段名不变、值改为融合基线的 now- 差与原值。
    僵态候选（F5）：同 stale_candidates 口径，纯显示，处置归上级判断。
    候选模型清单（F56）：models 非 None 时回体加 models＋models_note；
    oc 不可达由调用方降级传 None＝键缺席（core 勿 import access，oc 调用归 transport）。
    F99 verify_hygiene_findings：非终态任务 verify 命令静态卫生审计（只读），
    检查器由调用方注入（core 禁兄弟 import），未注入＝空发现。
    Req: F126 verify_profiles 非 None 时回体加画像摘要（count/配置路径/清单）。
    """
    now = time.time() if now is None else now
    home, tasks = Path(store_home), snap["tasks"]
    base = {tid: _stale_baseline(t) for tid, t in tasks.items()}
    ranked = sorted(tasks, key=lambda tid: base[tid])
    cand = stale_candidates(snap, now, base=base)
    env = []
    for tid, t in sorted(tasks.items()):
        e = t.get("env_dir")
        if not e:
            continue
        p = Path(e)
        env.append({"tid": tid, "env_dir": e,
                    "on_disk": (p if p.is_absolute() else home / p).exists()})
    out = {"age_rank": [[tid, now - base[tid]] for tid in ranked],
            "last_seen_rank": [[tid, base[tid]] for tid in ranked],
            "stale_candidates": cand,
            "env": env,
            "verify_hygiene_findings": _verify_hygiene_findings(
                tasks, verify_hygiene)}
    if models is not None:
        out["models"] = models
        out["models_note"] = _MODELS_NOTE
    if verify_profiles is not None:  # Req: F126 画像摘要（只读）
        out["verify_profiles"] = {
            "count": len(verify_profiles),
            "path": str(home / ".agora" / "verify-profiles.json"),
            "profiles": [{"path": k, **verify_profiles[k]}
                         for k in sorted(verify_profiles)]}
    return out


def view_html(snap):
    """/view 最小页：五桶计数明细＋链表（dispatcher→worker 链边）。"""
    esc = lambda v: html.escape(str(v))
    parts = ["<html><body><h1>agora board</h1>"]
    for name, tids in buckets(snap).items():
        parts.append(f"<h2>{name} {len(tids)}</h2><ul>")
        parts.extend(f"<li>{esc(i)}</li>" for i in tids)
        parts.append("</ul>")
    parts.append("<h2>链</h2><ul>")
    for tid, t in sorted(snap["tasks"].items()):
        parts.append(f"<li>{esc(tid)}: {esc(t['state'])} "
                     f"{esc(t.get('dispatcher_sid'))}→{esc(t.get('worker_sid'))} "
                     f"{esc(t.get('title', ''))}</li>")
    parts.append("</ul></body></html>")
    return "".join(parts)
