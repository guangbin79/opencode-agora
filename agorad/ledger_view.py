"""Req: F215 — 派生平铺视图（canonical journal 裸仓权威之上的 agent 可读
cat/grep 面）。

三条硬口径（用户裁定，违反任一即不合格）：
①只导最新版——稳定路径树 view/：view/tasks/<tid>.json（内容＝该对象
  最新版本，无版本号路径）＋view/messages/<mid:08d>.md（frontmatter＋
  body 拼合，v2 惯例口径——cutover.message_document 单源复用）＋
  view/HEAD（checkpoint＝本视图反映的 commit sha）。
②必须增量更新——常态路径禁全量重建：运行期＝gitstore UoW 提交成功点
  引出的回调钩位（on_commit：本笔 changed objects 清单）→内存队列→
  后台单写线程逐笔应用；启动对账＝树差（checkpoint→当前 head）差量
  重放；checkpoint 缺失/损坏才全量重建兜底恰一次。
③毫秒级——稳态单笔亚毫秒~低毫秒（事件驱动唤醒，无轮询间隔）；写风暴
  排队为已知诚实边界；不走 post-commit 钩子（保 UoW 单一原子落点＋
  git 执行面封死——F147 不变量：本模块零 git 子进程，对账/取对象经
  注入 GitStore 只读派生面 tree_paths/blob_bytes/commit_tx_stamp）；
  记账路径永不等待视图（权威与视图解耦：notify 只入队，写失败退避
  重试且零影响主事务，落后经 doctor view_lag 可见）。

原子性：每文件 tmp＋os.replace（cutover._atomic_write_bytes 同源纪律
——读者永不见半文件）；先写对象文件后推 HEAD（checkpoint 永不超前于
已落盘内容）；同 delta 重放幂等（同一提交的对象字节确定——重放内容
不变）。

失败模型（评审环 B1/B2/A-wg 裁定后三层，统一不变量＝checkpoint 永不
超前于已落盘内容）：①写盘 OSError（瞬时盘面）→退避 1s 重试（新
delta 到达早醒），恢复后自愈追平；②内容毒（canonical 对象不可渲染
——确定性，含对账批）→该对象跳过＋gaps 记账（每目标留痕一次），
HEAD 冻结——内容文件照常跟随、陈旧度 lag 恒可见、无队头阻塞；③
启动对账失败→同样 gaps 标记（writer 文件面照常、HEAD 不推越过失败
批）。gaps 进程内 sticky，修复（该对象产生可渲染新版本）后重启对账
收敛；启动对账失败不拦服务（视图非权威，stderr 留痕）。
"""
import contextlib
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

from agorad.cutover import _atomic_write_bytes, message_document
from agorad.domain import Message, epoch_ms

VIEW_DIRNAME = "view"    # 派生平铺树根（<home>/view；非 canonical——删件重启即修复）
_RETRY_S = 1.0           # 写失败退避窗（新 delta 到达早醒）
_STOP = object()         # 写线程停车哨兵（区别于合法 delta 项）

# canonical 路径匹配（bucket＝sha256 前两字节拆两 hex 目录；任务 id 段字符
# 集同 gitstore 白名单——路径段不可含斜杠/引号）
_H = r"[0-9a-f]{2}/[0-9a-f]{2}"
_RE_TASK = re.compile(
    rf"^objects/tasks/{_H}/(?P<id>[0-9A-Za-z._:@+-]+)/"
    rf"(?P<v>[0-9]{{20}})\.json$")
_RE_MSG_META = re.compile(
    rf"^objects/messages/{_H}/(?P<id>[0-9]{{20}})/meta\.json$")
_RE_MSG_BODY = re.compile(
    rf"^objects/messages/{_H}/(?P<id>[0-9]{{20}})/body\.txt$")
_RE_COMMIT = re.compile(r"^[0-9a-f]{40}$")


def _payload(blob: bytes, path: str) -> dict:
    """canonical 对象字节 → data 面（envelope 校验最小面：可解析且 data
    为 dict——journal 本身经 GitStore 重放校验，此处防御性解析）。"""
    obj = json.loads(blob.decode("utf-8"))
    if not isinstance(obj, dict) or not isinstance(obj.get("data"), dict):
        raise ValueError(f"{path}: canonical 对象不可解析")
    return obj["data"]


def _render_task(data: dict) -> bytes:
    """任务最新版字节（明文可 cat/grep：全字段 JSON，键字典序）。"""
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1)
            .encode("utf-8") + b"\n")


def _render_message(mid: int, data: dict, body: bytes) -> bytes:
    """消息最新版字节（v2 惯例单源：id 首行＋余键字典序 frontmatter＋
    空行＋body 逐字节）。"""
    return message_document(Message(
        id=mid, ts_ms=data["ts_ms"], task_id=data["task_id"],
        kind=data["kind"], from_sid=data["from_sid"], to_sid=data["to_sid"],
        body=bytes(body), replay_of=data.get("replay_of")))


class LedgerViewService:
    """journal 权威之上的派生视图（git 后端恒挂；sqlite 后端无 journal 面
    天然缺席——后端选择即装配，非开关旋钮）。

    生命周期：start() 幂等——先挂提交钩（对账窗提交零漏）→对账（追平快
    路径/树差差量重放/全量重建兜底恰一次）→写线程就位；close() 摘钩＋
    哨兵停车＋join（退避中早醒）。诊断面 lag()＝checkpoint 距当前 ref 的
    commit 数与秒数（doctor view_lag 注入源）。
    """

    def __init__(self, store, home, *, clock=None):
        self._store = store
        self._root = Path(home) / VIEW_DIRNAME
        self._clock = clock or (lambda: epoch_ms(time.time()))
        self._q = queue.Queue()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._started = False
        self._closed = False
        self._pending = None      # 写失败退避中的 delta（重试优先于新项）
        self._failed = False      # 失败留痕一次（成功复位）
        self.gaps = {}            # 内容毒/对账失败记账 {目标: 错误}——非空即冻结 checkpoint
        self.applied = 0          # 已应用 delta 数（测试/诊断面）
        self.rebuilds = 0         # 全量重建次数（「兜底恰一次」判据面）
        self.apply_lag_ms = None  # 最近一笔排队延迟（时钟注入可判读毫秒口径）

    # ---- 生命周期 ----

    def start(self):
        """幂等启动。对账失败不抛（视图非权威）——gaps 标记冻结 checkpoint：
        后续 delta 文件面照常跟随但 HEAD 不推越过失败批（陈旧度 lag 恒
        可见），重启再对账收敛。"""
        if self._started:
            return self
        self._started = True
        self._store.on_commit = self.notify  # 先挂钩：对账窗内提交零漏
        try:
            self._reconcile()
        except Exception as exc:
            self._log(f"reconcile failed: {exc}")
            self.gaps.setdefault("<reconcile>", f"{type(exc).__name__}: {exc}")
        self._thread = threading.Thread(target=self._writer, daemon=True,
                                        name="v3-ledger-view")
        self._thread.start()
        return self

    def close(self):
        """收口：摘钩＋停车哨兵＋join（退避等待早醒）。幂等。"""
        if self._closed:
            return
        self._closed = True
        hook = getattr(self._store, "on_commit", None)
        if getattr(hook, "__self__", None) is self:  # 绑定方法＝本服务才摘
            self._store.on_commit = None
        self._stop.set()
        self._wake.set()
        self._q.put(_STOP)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def notify(self, commit, entries):
        """gitstore 提交钩（UoW 写事务线程内调用——禁任何重活/IO/git）：
        入队＋唤醒，永不抛（回调失败零影响主事务——记账不回头）。"""
        try:
            self._q.put((commit, tuple(entries), self._clock()))
            self._wake.set()
        except Exception:
            pass

    # ---- 启动对账（差量重放/全量重建兜底）----

    def _reconcile(self):
        head = self._store.head
        if head is None:
            return  # 空账本：无可投影对象（view 维持空，HEAD 缺席合法）
        cp = self._read_checkpoint()
        if cp == head:
            self._sweep_tmp()
            return  # 追平快路径：零 git 调用零动土
        entries = None
        if cp is not None:
            try:
                old = self._store.tree_paths(cp)
                new = self._store.tree_paths(head)
                changed = [p for p, sha in new.items() if old.get(p) != sha]
                entries = self._fetch(new, changed)
            except Exception as exc:
                # checkpoint 不可解析（不在历史/树读失败）＝按损坏处置
                self._log(f"checkpoint {cp} 差量对账不可用: {exc}")
                entries = None
        if entries is None:
            self.rebuilds += 1  # 全量重建兜底恰一次（本 start 内单趟）
            tree = self._store.tree_paths(head)
            entries = self._fetch(tree, list(tree))
            # 清扫先于落位（评审环 B3）：HEAD 落盘前任何崩溃→重启仍判
            # 损坏→重建收敛——孤儿件不再依赖「HEAD 已推后的清扫」
            self._sweep_stale(tree)
            self._apply(entries, head)
        else:
            self._apply(entries, head)
        self._sweep_tmp()

    def _fetch(self, tree, paths):
        """树差对象清单 → 视图相关 (path, blob)（blob 经 store 只读面）。"""
        out = []
        for p in paths:
            if (_RE_TASK.match(p) or _RE_MSG_META.match(p)
                    or _RE_MSG_BODY.match(p)):
                out.append((p, self._store.blob_bytes(tree[p])))
        return out

    def _apply(self, entries, commit):
        """落盘一批对象并推 checkpoint。两阶段（评审环 B1）：先按版本号
        折叠出每对象的最大版本（非最大版本零解析——旧版毒对象不再炸），
        再逐对象渲染落盘；渲染/解析失败（非 OSError＝内容毒，确定性）
        →该对象跳过＋gaps 记账，HEAD 冻结（内容照常跟随、陈旧度可见，
        无队头阻塞）；写盘 OSError 不在此捕获（上层退避重试自愈）。
        gaps 非空（含对账失败标记）→HEAD 永不推——checkpoint 永不超前
        于已落盘内容在全失败形态下成立。"""
        best, metas, bodies = {}, {}, {}
        for path, blob in entries:
            m = _RE_TASK.match(path)
            if m:
                tid, v = m["id"], int(m["v"])
                cur = best.get(tid)
                if cur is None or v > cur[0]:
                    best[tid] = (v, path, blob)
                continue
            m = _RE_MSG_META.match(path)
            if m:
                metas[int(m["id"])] = (path, blob)
                continue
            m = _RE_MSG_BODY.match(path)
            if m:
                bodies[int(m["id"])] = blob
        for tid, (_v, path, blob) in best.items():
            try:
                content = _render_task(_payload(blob, path))
            except OSError:
                raise  # 瞬时盘面故障归上层退避重试（可自愈）
            except Exception as exc:
                self._gap(f"tasks/{tid}.json", path, exc)
                continue
            _atomic_write_bytes(self._root / "tasks" / f"{tid}.json",
                                content)
        for mid in sorted(metas):
            body = bodies.get(mid)
            if body is None:
                continue  # 半消息（meta 无 body）——重放校验面兜底，视图跳过
            mpath, mblob = metas[mid]
            try:
                content = _render_message(mid, _payload(mblob, mpath), body)
            except OSError:
                raise
            except Exception as exc:
                self._gap(f"messages/{mid:08d}.md", mpath, exc)
                continue
            _atomic_write_bytes(self._root / "messages" / f"{mid:08d}.md",
                                content)
        if not self.gaps:
            _atomic_write_bytes(self._root / "HEAD", f"{commit}\n".encode())
            self.applied += 1

    def _gap(self, target, path, exc):
        """内容毒记账（每目标留痕一次）：目标文件冻结 checkpoint——
        陈旧度经 lag() 可见；该对象产生可渲染新版本后重启对账收敛。"""
        note = f"{type(exc).__name__}: {exc}"
        if target not in self.gaps:
            self.gaps[target] = note
            self._log(f"unrenderable object skipped (view/HEAD frozen): "
                      f"{target} <- {path}: {note}")

    def _sweep_stale(self, tree):
        """全量重建后孤儿清扫（仅兜底路径）：journal 已无对应对象的 view
        件（恢复/回退现场）——先写全后清扫，读者中途读旧件无害。"""
        keep = {"tasks": set(), "messages": set()}
        for p in tree:
            m = _RE_TASK.match(p)
            if m:
                keep["tasks"].add(f"{m['id']}.json")
                continue
            m = _RE_MSG_META.match(p)
            if m:
                keep["messages"].add(f"{int(m['id']):08d}.md")
        for sub, live in keep.items():
            d = self._root / sub
            if not d.is_dir():
                continue
            for f in d.iterdir():
                if (f.is_file() and f.suffix in (".json", ".md", ".tmp")
                        and f.name not in live):
                    with contextlib.suppress(OSError):
                        f.unlink()

    def _sweep_tmp(self):
        """崩溃残件清扫（*.tmp——原子写半途弃件；下笔写本就覆写同名 tmp）。"""
        if not self._root.is_dir():
            return
        for p in self._root.rglob("*.tmp"):
            with contextlib.suppress(OSError):
                p.unlink()

    def _read_checkpoint(self):
        try:
            text = (self._root / "HEAD").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return text if _RE_COMMIT.fullmatch(text) else None

    # ---- 后台写线程（单写者；事件驱动，无轮询间隔）----

    def _writer(self):
        while True:
            if self._pending is not None:
                item = self._pending
            else:
                item = self._q.get()
                if item is _STOP:
                    return
            commit, entries, enq_ms = item
            try:
                self._apply(entries, commit)
                self._pending = None
                self.apply_lag_ms = self._clock() - enq_ms
                if self._failed:
                    self._failed = False
                    self._log(f"recovered at commit {commit}")
            except Exception as exc:
                if self._stop.is_set():
                    return
                self._pending = item
                if not self._failed:
                    self._failed = True
                    self._log(f"apply failed (commit {commit}): {exc}"
                              "——记账不受影响，退避重试中")
                self._wake.wait(_RETRY_S)
                self._wake.clear()

    # ---- 诊断面（doctor view_lag 注入源）----

    def lag(self):
        """checkpoint 距当前 ref 的 commit 数与秒数（确定性：两侧 commit
        的 tx 序号差＋committer 秒差；追平＝0/0.0；checkpoint 缺席/不可
        解析/非同代＝None 字段）。永不抛（诊断面）。"""
        try:
            cp = self._read_checkpoint()
            head = self._store.head
            if cp is None or head is None:
                return {"commits": None, "seconds": None}
            if cp == head:
                return {"commits": 0, "seconds": 0.0}
            hs = self._store.commit_tx_stamp(head)
            cs = self._store.commit_tx_stamp(cp)
            if not hs or not cs or cs[0] > hs[0]:
                return {"commits": None, "seconds": None}
            return {"commits": hs[0] - cs[0],
                    "seconds": float(hs[1] - cs[1])}
        except Exception:
            return {"commits": None, "seconds": None}

    def _log(self, msg):
        print(f"agorad-v3 ledger view: {msg}", file=sys.stderr, flush=True)
