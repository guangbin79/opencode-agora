"""崩溃恢复协调（F6，设计 §4.6）：启动复查重注入、死 worker 自愈原语。

startup：State 构造已恢复末行快照，此处对 in-flight 任务探活，仅
dispatched/running 重建 worker 会话（终态/blocked/verify_failed 等续修态
复查后一律不注入）。reinject：oc.create 同 BOOT 语义（任务页＋环境＋行为
合同），新 sid 覆写 worker_sid；旧 worker 牌经 auth.rebind 改绑新 sid
（token 本体不变、identify 归新会话）并随 dispatch 同形送达凭据（直投失败经
注入的 router 落库兜底）；审计一行 reinjected。任何失败返回 False 不抛：先
create 成功才覆写行，不半写。core 只 import stdlib，依赖全构造注入。
"""
import time

_REINJECTABLE = {"dispatched", "running"}
# 未结案嵌套子任务均随父 worker 改绑；todo 虽尚未派发，也不能在恢复后丢失所有权。
_NESTED_OPEN = {"todo", "dispatched", "running", "done", "verify_failed", "reopened", "blocked"}
_TERMINAL = {"merged", "closed", "cancelled"}  # F43：终态牌文件启动即清扫（回收前 kill -9 崩窗孤儿）

EV_REINJECTED = "reinjected"


class Recover:
    """startup 由 main 装配期调用一次；reinject 供 health.tick 与启动共用。"""

    def __init__(self, state, oc, gitx, store, auth, router=None):
        self._state, self._oc, self._gitx = state, oc, gitx
        self._store, self._auth, self._router = store, auth, router

    def startup(self):
        """启动复查重注入；先清残留门闩——门线程不跨进程存活，kill -9 残闩必清。"""
        self._state.clear_gate_latches()
        for tid, t in self._state.snapshot()["tasks"].items():
            if t["state"] in _TERMINAL:  # F43 崩窗孤儿：终态任务牌文件启动即清扫
                self._store.remove_credential(tid)
                continue
            if t["state"] not in _REINJECTABLE or not t.get("worker_sid"):
                continue
            try:
                alive = self._oc.alive(t["worker_sid"])
            except Exception:  # oc 不可达≠会话死：本轮免判，tick 再兜
                continue
            if not alive:
                self.reinject(tid)

    def reinject(self, tid, expect_wsid=None):
        """死 worker 重建：成功 True；复查不通过/创建失败 False。

        expect_wsid＝tick 判死时的会话身份（ag-d1d8c1 双跑封闭）：重读行
        worker_sid 不一致＝他车道（重派/reinject）已改绑——让位返回 None
        （tick 据此免误报 escalate，round-3；startup 路缺省不传，行为不变）。
        """
        try:
            t = self._state.get(tid)
        except KeyError:
            return False
        if t["state"] not in _REINJECTABLE or not t.get("env_dir"):
            return False  # 复查：终态/blocked/verify_failed(等续修) 不重注入
        if expect_wsid is not None and t.get("worker_sid") != expect_wsid:
            return None  # 身份已易主：让位他车道（CAS，与失败区分）
        try:
            self._gitx.head(t["env_dir"])  # 环境在册探针：worktree 已失不盲注
            # Req: F184/F191 harness 分流（非 opencode 重建走带 harness 面；
            # oc 形参零 churn）
            hs = t.get("harness") or "opencode"
            if hs != "opencode":
                wsid = self._oc.create(t["env_dir"], self._boot(tid, t),
                                       model=t.get("model"),
                                       harness=hs)  # F55：重建 boot 逐回合携
            else:
                wsid = self._oc.create(t["env_dir"], self._boot(tid, t),
                                       model=t.get("model"))  # F55：重建 boot 逐回合携
        except Exception:
            return False
        old_wsid = t.get("worker_sid")
        self._state.set_fields(tid, worker_sid=wsid)  # 新 sid 覆写
        for cid, child in self._state.snapshot()["tasks"].items():
            if (child.get("dispatcher_sid") == old_wsid
                    and child["state"] in _NESTED_OPEN):
                self._state.set_fields(cid, dispatcher_sid=wsid)
                self._store.append_event(
                    {"ts": time.time(), "actor": "agorad",
                     "event": "dispatcher_rebind", "task": cid,
                     "from": old_wsid, "to": wsid})
        tok = self._auth.rebind(old_wsid, wsid)  # 旧牌改绑新会话
        self._store.append_event({"ts": time.time(), "actor": "agorad",
                                  "event": EV_REINJECTED, "task": tid,
                                  "worker": wsid})
        if tok:  # 凭据随 dispatch 同形送达（F43：牌覆写落盘，注入携指针）
            try:
                cred_file = self._store.write_credential(tid, tok)
            except Exception:  # 落盘败不废重注入：指针缺文件→插件读败→pull 自愈兜底
                cred_file = str(self._store.home / "credentials" / f"{tid}.token")
            text = f"[agora] credential {tid}\nfile: {cred_file}"
            try:
                ok = self._oc.inject(wsid, text, model=t.get("model"))  # F55：凭据注入同携
            except Exception:  # oc 抖动同死会话口径：走落库兜底
                ok = False
            if not ok and self._router is not None:  # 直投失败落库：补拉可取回
                self._router.post(t["dispatcher_sid"], ("down", tid),
                                  "credential", text)
        return True

    def _boot(self, tid, t):
        # F49 B-1 残留：存量行（F46 前）多行 title 经重注入 boot 开场渗出解析面——同款压平断链
        title = " ".join(str(t.get("title", tid)).split())
        page = self._store.home / "wiki" / "tasks" / f"{tid}.md"
        return (f"[agora] {tid}: {title} (reinject)\npage: {page}\n"
                f"env: {t['env_dir']}\n"
                "contract: 会话曾死亡已重建——先 check_mail 补拉断点上下文，"
                "继续任务页目标；结论经 post(done) 回填")
