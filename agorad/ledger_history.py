"""Req: F227 — agora ledger 时序面（canonical journal 历史的 agent 化薄包装）。

平铺 view/（F215）只服务「现状」（cat/grep 最新版）；本模块补「过程」面：
任务对象版本时间线（log：每行 tx 序号＋时间＋变更字段摘要）与版本间
字段级 diff——裸 git 咒语（桶寻径＋版本过滤）的摩擦主源在此消解。

形态＝F140 离线动词同款：零服务依赖、零 UoW 写；git 谓词全走注入
GitStore 只读派生面（commit_tx_stamp/commit_parent/tree_dir/blob_bytes
——白名单内 ls-tree/cat-file，F147 圈禁不变，本模块零 git 子进程、
journal 目录字面量零出现）；journal 只读打开（缺席＝结构化拒，零建库）。

已知成本：历史链线性回走（首父链，无 rev-list 白名单位）＝O(任务创建
以来 commit 数)；版本目录空即停（append-only 断言：对象族只增）早于
建单的段零开销。输出字节稳定（ISO-UTC 时间＋键字典序＋固定 diff 上下文
——同输入恒同输出，agent 可 grep 可重放）。
"""
import difflib
import hashlib
import json
import pathlib
import re
import time

from agorad.cutover import CutoverError
from agorad.gitstore import GitStore, JOURNAL_DIRNAME, StorageError

# tid 路径段白名单（gitstore _ID_CHARSET 同口径——斜杠/空白/通配符不入
# 路径，ls-tree 转义面与寻径安全的前提）
_RE_TID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._:@+-]*$")
_RE_VFILE = re.compile(r"^([0-9]{20})\.json$")


def _task_dir(tid) -> str:
    """id→桶寻径（sha256 前 2+2 hex，F147/gitstore _bucket 同口径）。"""
    h = hashlib.sha256(tid.encode("utf-8")).hexdigest()
    return f"objects/tasks/{h[:2]}/{h[2:4]}/{tid}/"


def _check_tid(tid):
    if not _RE_TID.fullmatch(tid or ""):
        raise CutoverError("bad_tid", f"任务 id 字符集不符（路径段白名单）: {tid!r}")


def _open_store(home):
    """只读开库（gitcutover 同款门）：journal 缺席＝结构化拒＋零建库；
    重放校验异常归一 CutoverError（可恢复——修复后重试）。"""
    state = pathlib.Path(home) / "state"
    if not (state / JOURNAL_DIRNAME).is_dir():
        raise CutoverError(
            "no_journal", f"{state / JOURNAL_DIRNAME}: canonical journal 缺席"
            f"（git 栈 home 须有 state/{JOURNAL_DIRNAME}——只读面零建库）")
    try:
        return GitStore(state)
    except StorageError as exc:
        raise CutoverError("storage_open_failed",
                           f"{home}: Git 账本不可开: {exc}") from exc


def _data(st: GitStore, sha) -> dict:
    """canonical 对象字节 → data 面（ledger_view._payload 同最小校验）。"""
    obj = json.loads(st.blob_bytes(sha).decode("utf-8"))
    if not isinstance(obj, dict) or not isinstance(obj.get("data"), dict):
        raise CutoverError("storage_open_failed",
                           f"canonical 对象 {sha} 不可解析（非对象/缺 data 面）")
    return obj["data"]


def _versions(st: GitStore, tid):
    """head 处任务版本族 {v: blob sha}＋head sha；不存在/空历史→结构化拒。"""
    _check_tid(tid)
    head = st.head
    if head is None:
        raise CutoverError("task_not_found", "账本空历史（零 tx）——无任务可查")
    listing = st.tree_dir(head, _task_dir(tid))
    versions = {}
    for path, sha in listing.items():
        m = _RE_VFILE.match(path.rsplit("/", 1)[-1])
        if m:
            versions[int(m.group(1))] = sha
    if not versions:
        raise CutoverError("task_not_found",
                           f"{tid}: 任务无对象版本（不存在或零历史）")
    return head, versions


def _vfiles(entries):
    """目录清点→版本件子集（非 <20位数字>.json 命名的游离条目忽略——
    gitstore 重放对非 canonical 路径同款前瞻兼容忽略，读面口径一致）。"""
    return {p: s for p, s in entries.items()
            if _RE_VFILE.match(p.rsplit("/", 1)[-1])}


def _walk(st: GitStore, tid):
    """版本时间线（新→旧）：自 head 沿首父链回走，逐 commit 清点版本目录；
    每笔「目录有新增版本」的 commit＝一事件 (tx, ts, v_new, new_sha,
    v_base|None, base_sha|None)。目录空即停——append-only 断言下早于建单
    的段零事件。"""
    head, _ = _versions(st, tid)
    task_dir = _task_dir(tid)
    cur = _vfiles(st.tree_dir(head, task_dir))
    events = []
    while cur:
        parent = st.commit_parent(head)
        prev = _vfiles(st.tree_dir(parent, task_dir)) if parent else {}
        added = {p: s for p, s in cur.items() if p not in prev}
        if added:
            stamp = st.commit_tx_stamp(head)
            if stamp is None:
                raise CutoverError("bad_commit",
                                   f"commit {head} 缺 tx 戳（非 canonical 账本）",
                                   recoverable=False)
            new_path = max(added)                     # 零填 20 位＝字典序即数值序
            base_path = max(prev) if prev else None
            new_name = new_path.rsplit("/", 1)[-1]
            base_name = base_path.rsplit("/", 1)[-1] if base_path else None
            events.append((stamp,
                           int(_RE_VFILE.match(new_name).group(1)), added[new_path],
                           int(_RE_VFILE.match(base_name).group(1)) if base_name else None,
                           prev.get(base_path)))
        head, cur = parent, prev
    return events


def _field_summary(old, new) -> str:
    """相邻版本字段名级摘要：+新增/-删除/~变值（顶层键名字典序；嵌套
    变化归并于顶层键名）。"""
    parts = []
    for k in sorted(set(old) | set(new)):
        if k not in old:
            parts.append(f"+{k}")
        elif k not in new:
            parts.append(f"-{k}")
        elif old[k] != new[k]:
            parts.append(f"~{k}")
    return ",".join(parts) or "none"


def _json_lines(data) -> list:
    """稳定可 diff 形（ledger_view._render_task 同形：键字典序 indent=1）。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True,
                      indent=1).splitlines(keepends=True)


def _unified(old, new, old_label, new_label) -> list:
    """unified diff 行（上下文 1 行——字段级紧凑，字节稳定）。"""
    a = _json_lines(old) if old is not None else []
    return list(difflib.unified_diff(a, _json_lines(new), n=1,
                                     fromfile=old_label, tofile=new_label))


def _iso(secs) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(secs))


def ledger_log(home, tid, raw=False) -> str:
    """任务版本时间线（旧→新，每行：tx=序号 ISO时间 v版本 fields=摘要）；
    raw＝每行附相邻版本全量 unified diff（首版基线记 v0——建单无前版）。"""
    st = _open_store(home)
    lines = []
    for (tx, ts), v_new, new_sha, v_base, base_sha in reversed(_walk(st, tid)):
        new_data = _data(st, new_sha)
        old_data = _data(st, base_sha) if base_sha else None
        lines.append(f"tx={tx} {_iso(ts)} v{v_new} "
                     f"fields={_field_summary(old_data or {}, new_data)}")
        if raw:
            lines += _unified(old_data, new_data, f"v{v_base or 0}", f"v{v_new}")
    return "\n".join(lines) + "\n"


def ledger_diff(home, tid, v_old=None, v_new=None) -> str:
    """版本间字段级 diff：缺省＝最新版 vs 前一版；显式则按指定（v_old→v_new）。
    输出＝头行（tid＋版本对）＋unified diff。"""
    if (v_old is None) != (v_new is None):
        raise CutoverError("usage",
                           "版本参数须成对给出（v-old v-new）或全缺省"
                           "（最新版 vs 前一版）", recoverable=False)
    st = _open_store(home)
    _, versions = _versions(st, tid)
    if v_old is None:
        if len(versions) < 2:
            raise CutoverError(
                "single_version",
                f"{tid}: 仅 {len(versions)} 个版本（v{max(versions)}），"
                "无前版可缺省 diff——显式指定版本对或用 ledger log 看时间线")
        v_new = max(versions)
        v_old = max(v for v in versions if v < v_new)
    for v in (v_old, v_new):
        if v not in versions:
            raise CutoverError(
                "version_not_found",
                f"{tid}: 版本 v{v} 不在版本族（现存 v{min(versions)}"
                f"–v{max(versions)}，共 {len(versions)} 版）")
    return (f"# {tid} v{v_old}→v{v_new}\n"
            + "".join(_unified(_data(st, versions[v_old]),
                               _data(st, versions[v_new]),
                               f"v{v_old}", f"v{v_new}")))
