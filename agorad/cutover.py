"""Req: F140/F157 — v3 切换/导出共用服务面（opencode-agora v3，设计 §8/§9）。

Req: F218——v2/SQLite 栈删除后本模块收口为纯共用面：git 后端
（agorad.gitcutover）与派生视图（agorad.ledger_view）复用的件——
派生落盘（messages/events/ledger 格式＋孤儿清扫）、原子写、同级两步
互换/回滚原语（失败恢复语义）、结构化错误。SQLite 特有动词
（export/backup/migrate/switch/rollback 的 SQLite 消费半面——旧 agorad/storage.py）
与 v2 迁移壳（_migrate_cmd/migrator 集成）随 v2/SQLite 栈删除；
git 侧等价动词归 agorad.gitcutover（export/backup/switch/rollback）。

分层（断言10）：仅 stdlib——不 import domain/storage/access/gitstore；
无网络；派生格式面与孤儿清扫规则单源（两消费方字节同构）。

安全（断言8）：导出派生物不含 token 明文——ledger.json 不含
credentials 面（「credentials: excluded」占位由消费方投影）。
"""
import contextlib
import json
import os
import pathlib

SWAPPED_SUFFIX = ".swapped"   # 切换后旧 home 驻名（回滚对端，确定性派生）
LEDGER_PATH = "state/ledger.json"
EVENTS_NAME = "events.jsonl"


class CutoverError(Exception):
    """结构化失败：code/message/recoverable——CLI 契约 1 面（可恢复）来源。"""

    def __init__(self, code, message, *, recoverable=True):
        self.code, self.message, self.recoverable = code, message, recoverable
        super().__init__(message)


def _require_dir(path, what):
    if not pathlib.Path(path).is_dir():
        raise CutoverError(f"{what}_missing", f"{path}: 目录缺席")


def _atomic_write_bytes(path: pathlib.Path, data: bytes, *, private=False):
    """tmp＋fsync＋os.replace 原子落盘（撕裂不可见半态；v2 store 同款纪律）。
    短写循环收口（ENOSPC 边界 os.write 允许部分写）＋O_NOFOLLOW（tmp 位
    预置符号链接即拒）＋失败清 tmp（不留残垃圾）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | getattr(os, "O_NOFOLLOW", 0),
                 0o600 if private else 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    os.close(fd)
    os.replace(tmp, path)


# ---- §8 派生导出（断言1/2：库权威，删件重跑＝修复）----

def message_document(msg) -> bytes:
    """v2 兼容消息件字节：id 首行＋余键字典序 frontmatter＋空行＋body 逐字节
    （store.write_message 同构；ts 出秒浮点＝v2 语义）。"""
    fm = {"ts": msg.ts_ms / 1000.0, "task": msg.task_id, "kind": msg.kind,
          "from": msg.from_sid, "to": msg.to_sid}
    if msg.replay_of is not None:
        fm["replay_of"] = msg.replay_of
    head = f"id: {msg.id}\n" + "".join(
        f"{k}: {fm[k]}\n" for k in sorted(fm))
    return head.encode("utf-8") + b"\n" + bytes(msg.body)


def event_line(ev) -> str:
    """v2 兼容事件行：ts/actor/event(/task)＋detail 平展，ensure_ascii=False。
    核心键后置——detail 同名键不得覆写 ts/actor/event/task（防伪造行首语义）。"""
    row = {"ts": ev.ts_ms / 1000.0, "actor": ev.actor, "event": ev.event}
    if ev.task:
        row["task"] = ev.task
    if ev.detail:
        row = {**ev.detail, **row}
    return json.dumps(row, ensure_ascii=False)


class MessageFileExporter:
    """§8 单件导出器（messaging.MessageExporter Protocol 同形——注入
    MessagingService 即复用「导出失败→引用省略」规则）；原子写，失败抛异常。"""

    def __init__(self, home):
        self._home = pathlib.Path(home)

    def export(self, message):
        rel = f"state/messages/{message.id:08d}.md"  # 补零＝文件名字典序＝id 序
        _atomic_write_bytes(self._home / rel, message_document(message))
        return rel


def _write_derived(dest, msgs, events, ledger):
    """派生件落盘＋孤儿清扫（Req: F157 抽取面——git 后端导出/派生视图
    复用，格式面与 SQLite 时代完全同构）。"""
    exporter = MessageFileExporter(dest)
    for m in msgs:
        exporter.export(m)
    keep = {f"{m.id:08d}.md" for m in msgs}
    mdir = dest / "state" / "messages"
    # 孤儿清扫界：仅清 id≤快照 max 的库外件（id 单调——并发新提交 id
    # 必大于快照 max，不误删）；messages 目录为符号链接时跳过（不
    # 追随出界删件）。
    top = max((m.id for m in msgs), default=0)
    if not mdir.is_symlink():
        for stale in sorted(mdir.glob("*.md")):
            if stale.name not in keep:
                with contextlib.suppress(ValueError):
                    if int(stale.stem) <= top:
                        stale.unlink()
    lines = "".join(event_line(e) + "\n" for e in events)
    _atomic_write_bytes(dest / EVENTS_NAME, lines.encode("utf-8"))
    _atomic_write_bytes(dest / LEDGER_PATH,
                        json.dumps(ledger, ensure_ascii=False, sort_keys=True,
                                   indent=1).encode("utf-8"), private=True)


# ---- switch/rollback 同级两步互换原语（断言5/6）----

def _switch_swap(old, new):
    """同级两步互换（Req: F157 抽取面——git 后端复用同款失败恢复语义：
    第二步败＝第一步回退；回退也败＝裸现场给手工恢复指令）。"""
    swapped = old.with_name(old.name + SWAPPED_SUFFIX)
    if swapped.exists():
        raise CutoverError(
            "swapped_exists",
            f"{swapped}: 已在（上次切换未回滚？先 rollback；若上次互换中途"
            "崩溃致 old 缺席，手工归位：mv 该目录回原 old 路径）")
    os.rename(old, swapped)
    try:
        os.rename(new, old)
    except OSError as exc:  # 第二步败＝第一步回退，old 归位零动作
        try:
            os.rename(swapped, old)
        except OSError as back:  # 回退也败＝裸现场：给手工恢复指令
            raise CutoverError(
                "swap_broken", f"互换第二步失败且回退失败（现场保持）: {exc}；"
                f"手工归位：mv {swapped} {old}",
                recoverable=False) from back
        raise CutoverError("swap_failed", f"互换第二步失败（已回退）: {exc}",
                           recoverable=False) from exc
    return {"switched_to": str(old), "old_home_at": str(swapped)}


def _rollback_swap(old, new):
    """回滚互换原语（Req: F157 抽取面——git 后端复用同款失败恢复语义）。"""
    swapped = old.with_name(old.name + SWAPPED_SUFFIX)
    os.rename(old, new)
    try:
        os.rename(swapped, old)
    except OSError as exc:
        try:
            os.rename(new, old)
        except OSError as back:
            raise CutoverError(
                "rollback_broken",
                f"回滚第二步失败且回退失败（现场保持）: {exc}；"
                f"手工归位：mv {new} {old}",
                recoverable=False) from back
        raise CutoverError("rollback_failed", f"回滚第二步失败（已回退）: {exc}",
                           recoverable=False) from exc
    return {"rolled_back_to": str(old), "v3_home_at": str(new)}
