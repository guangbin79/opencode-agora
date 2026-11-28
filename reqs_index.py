#!/usr/bin/env python3
"""Req: F193 — docs/reqs 台账结构工具：每条目一文件＋机器生成索引。

形态：docs/reqs/entries/F<n>.md（无 F 号史条目按任务号 ag-*.md；重复号史
条目按出现序 F<n>.md / F<n>-2.md …）＝内容真源；docs/reqs/opencode-agora.md
＝序篇散文（迁移时逐字保留、此后手管）＋文末生成段（本工具维护，勿手改）。
agorad 种子（F34 口径）扫 entries/ 文件名并与单文件文本扫取并集——种子
正确性不依赖生成段；生成段撞合并时以重跑 regen 机械解决（entries/ 的确定
函数），条目真源零丢失。

用法（repo 根目录）：
  python3 reqs_index.py migrate   # 一次性：拆单文件台账→entries/＋生成索引＋manifest
  python3 reqs_index.py regen     # 由 entries/ 重生成索引段（新增条目后跑）
  python3 reqs_index.py check     # 逐字保全校验（manifest sha256 对账），坏=退出 1
"""
import hashlib
import json
import pathlib
import re
import sys

BEGIN = ("<!-- reqs-entries-index begin（生成段：python3 reqs_index.py regen "
         "维护，勿手改；条目真源＝docs/reqs/entries/） -->")
END = "<!-- reqs-entries-index end -->"
_NOTE = "（本段条目已迁 entries/——指针见文末生成段）"
# git 冲突标记行（生成段撞合并的解法＝重跑 regen，先剥标记再整段重生成）
_CONFLICT_RE = re.compile(r"^(<{7} |={7}$|>{7} )")
_F_TOKEN_RE = re.compile(r"F[0-9]+")           # 命名面：严格 F 号（后缀仅出自重复号）
_F_STEM_RE = re.compile(r"F([0-9]+)(?:-([0-9]+))?")  # 排序面：含重复号后缀
_AG_TOKEN_RE = re.compile(r"ag-[0-9a-z]+")


def _sort_key(name):
    stem = name[:-3] if name.endswith(".md") else name
    m = _F_STEM_RE.fullmatch(stem)
    if m:
        return (0, int(m.group(1)), int(m.group(2) or 0), name)
    return (1, 0, 0, name)


def _entry_name(title, used):
    token = title.split()[0] if title.split() else ""
    if _F_TOKEN_RE.fullmatch(token) or _AG_TOKEN_RE.fullmatch(token):
        base = token
    else:
        raise ValueError(f"条目标题无法定名（须 F<n> 或 ag-<id> 起头）：{title!r}")
    name, n = base, 2
    while name in used:  # 重复号史条目（F24×2/F27×3/F32×3…）按出现序后缀
        name = f"{base}-{n}"
        n += 1
    used.add(name)
    return name + ".md"


def split_doc(text):
    """拆单文件台账：有序段列表——("text", 原文) 与 ("entry", 文件名, 标题,
    原文切片)。条目＝`### ` 标题行起至下一 `## `/`### ` 标题前；切片保留
    条目间空行（重拼可还原原文），落盘时由 migrate 归一化（剥分隔空行）。"""
    lines = text.splitlines(keepends=True)
    segments, buf, used = [], [], set()
    i = 0
    while i < len(lines):
        if lines[i].startswith("### "):
            if buf:
                segments.append(("text", "".join(buf)))
                buf = []
            title = lines[i][4:].strip()
            j = i + 1
            while j < len(lines) and not lines[j].startswith(("## ", "### ")):
                j += 1
            segments.append(("entry", _entry_name(title, used), title,
                             "".join(lines[i:j])))
            i = j
        else:
            buf.append(lines[i])
            i += 1
    if buf:
        segments.append(("text", "".join(buf)))
    return segments


def _region(reqs_dir):
    entries = pathlib.Path(reqs_dir) / "entries"
    lines = [BEGIN + "\n"]
    for p in sorted(entries.glob("*.md"), key=lambda p: _sort_key(p.name)):
        try:
            first = p.read_bytes().decode("utf-8").split("\n", 1)[0]
        except UnicodeDecodeError:
            raise SystemExit(
                f"{p.name} 非 UTF-8——条目文件须 UTF-8；先修复该文件再 regen") from None
        title = first[4:].strip() if first.startswith("### ") else p.stem
        lines.append(f"- {title} → entries/{p.name}\n")
    lines.append(END + "\n")
    return "".join(lines)


def migrate(reqs_dir):
    """一次性迁移：拆单文件→entries/ 逐字节切片＋生成索引＋manifest 归档。"""
    reqs = pathlib.Path(reqs_dir)
    src = reqs / "opencode-agora.md"
    entries = reqs / "entries"
    if entries.exists():
        raise SystemExit("entries/ 已在——migrate 仅一次性；新增条目直接写"
                         " entries/F<n>.md 后跑 regen")
    raw = src.read_bytes()
    segments = split_doc(raw.decode("utf-8"))
    entries.mkdir()
    parts, records = [], []
    for idx, seg in enumerate(segments):
        if seg[0] == "text":
            parts.append(seg[1])
            continue
        _, name, title, slice_text = seg
        # 归一化＝剥条目间分隔空行、恰一个尾换行（合并门 git diff --check
        # 空白干净）；正文逐字保全由 manifest 指纹＋git 原文交叉核验背书
        data = (slice_text.rstrip("\n") + "\n").encode("utf-8")
        (entries / name).write_bytes(data)
        records.append({"file": name, "title": title,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "bytes": len(data)})
        if idx == 0 or segments[idx - 1][0] == "text":  # 条目块起点：留引导注
            parts.append(_NOTE + "\n\n")
    parts.append(_region(reqs))
    src.write_bytes("".join(parts).encode("utf-8"))
    manifest = {
        "req": "F193",
        "form": "docs/reqs/entries/F*.md（文件名承载号）＋"
                "opencode-agora.md 生成索引",
        "source": "迁移前单文件台账 docs/reqs/opencode-agora.md",
        "original_sha256": hashlib.sha256(raw).hexdigest(),
        "original_bytes": len(raw),
        "entry_count": len(records),
        "entries": records,
    }
    (entries / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"migrated: {len(records)} 条目 → {entries}；"
          f"索引生成段写入 {src.name}；manifest 归档")


def regen(reqs_dir):
    """由 entries/ 重生成索引段（首 BEGIN 至末 END 整段替换，span 内冲突
    标记随整段丢弃；跨出 span 的尾随冲突标记一并吞掉——双侧各含 END 的
    合法撞法）。生成段外（手管散文）含冲突标记＝拒：须手工解决，不得
    静默剥行（R1 评审：全文预剥会误伤手管区）。"""
    reqs = pathlib.Path(reqs_dir)
    src = reqs / "opencode-agora.md"
    entries = reqs / "entries"
    if not entries.is_dir():  # B 册 warning：缺真源时静默清空生成段＝拒
        raise SystemExit(f"{entries} 缺失——regen 须在含 entries/ 的目录跑")
    raw = src.read_bytes().decode("utf-8").splitlines(keepends=True)
    begin = next((i for i, l in enumerate(raw)
                  if l.rstrip("\r\n") == BEGIN), None)
    end = next((i for i in range(len(raw) - 1, -1, -1)
                if raw[i].rstrip("\r\n") == END), None)
    if begin is None or end is None or end < begin:
        raise SystemExit(f"{src} 缺生成段标记——先跑 migrate 再 regen")
    tail = end + 1
    while tail < len(raw) and _CONFLICT_RE.match(raw[tail]):
        tail += 1  # 跨出 span 的尾随冲突标记（双侧各含 END 的撞法）
    if any(_CONFLICT_RE.match(l) for l in raw[:begin] + raw[tail:]):
        raise SystemExit("生成段外（手管散文）含冲突标记——先手工解决再 regen")
    src.write_bytes("".join(raw[:begin] + [_region(reqs)]
                            + raw[tail:]).encode("utf-8"))


def check(reqs_dir):
    """逐字保全校验：manifest 逐条 sha256/bytes 对账（迁移时归档）。坏=1。"""
    entries = pathlib.Path(reqs_dir) / "entries"
    manifest = entries / "manifest.json"
    if not manifest.exists():
        print("FAIL manifest.json 缺失")
        return 1
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # JSONDecodeError/UnicodeDecodeError 均属 ValueError
        print("FAIL manifest.json 损坏（非法 JSON/坏字节）")
        return 1
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        print("FAIL manifest.json 缺 entries 列表")
        return 1
    bad, recorded = 0, set()
    for e in data["entries"]:
        if not (isinstance(e, dict) and isinstance(e.get("file"), str)
                and isinstance(e.get("sha256"), str)
                and isinstance(e.get("bytes"), int)):
            print("FAIL manifest.json 条目记录形态坏（缺 file/sha256/bytes）")
            bad += 1
            continue
        if not e["file"] or e["file"] != pathlib.Path(e["file"]).name:
            # C 册：穿越型 file 字段（绝对路径/../）＝记录级 FAIL，不读仓外
            print(f"FAIL manifest 记录 file 非纯文件名（穿越拒）：{e['file']!r}")
            bad += 1
            continue
        recorded.add(e["file"])
        try:
            raw = (entries / e["file"]).read_bytes()
        except OSError:
            print(f"FAIL {e['file']} 缺失")
            bad += 1
            continue
        if (hashlib.sha256(raw).hexdigest() != e["sha256"]
                or len(raw) != e["bytes"]):
            print(f"FAIL {e['file']} 逐字保全破坏")
            bad += 1
    extra = sorted(p.name for p in entries.glob("*.md") if p.name not in recorded)
    print(f"{'FAIL' if bad else 'PASS'} 迁移条目 "
          f"{len(data['entries']) - bad}/{len(data['entries'])} 逐字对账；"
          f"迁移后新增 {len(extra)} 件"
          + (f"（{' '.join(extra[:8])}…）" if extra else ""))
    return 1 if bad else 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("migrate", "regen", "check"):
        print(__doc__)
        return 2
    reqs = pathlib.Path(argv[1] if len(argv) > 1 else "docs/reqs")
    fn = {"migrate": migrate, "regen": regen, "check": check}[argv[0]]
    return fn(reqs) or 0


if __name__ == "__main__":
    sys.exit(main())
