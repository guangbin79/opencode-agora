"""agorad 常驻入口（R2/R10）：唯一贯穿三层的装配文件。

Req: F218——v3+git 唯一栈（v2/SQLite 已删，缺省写死不可配）：flock 单实例
（$home/agorad.lock，与 v2 时代同锁位）→V3Stack 生产装配（GitStore 权威；
真 Oc/Gitx；runner/anchor/exporter 用 compose 生产缺省）→root bootstrap
（root.token 由 authsvc 落 JSON 0600）→牌行先于 ready 行→serve_forever_v3
（service.json/health 后台线程由其内建）。env 旋钮（agorad.env 缺省层）/
占位 OC 语义与 v2 时代同款。
"""
import fcntl
import hashlib
import math
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):  # 脚本直启（lift/T4 拉起形态）：补包检索路径
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agorad.access.gitx import Gitx
from agorad.access.oc import Oc, discover
from agorad.compose import V3Stack, load_verify_profiles as load_profiles_v3  # Req: F158 v3 部署装配（main＝唯一装配文件）
from agorad.gitstore import StorageError  # Req: F218——GitStore 拒开族（外来账本/日志损毁）收口入口（旧家 agorad/storage.py 类平移）
from agorad.serverv3 import serve_forever_v3  # Req: F158

_VERSION = "1.0.0"  # Req: F192——1.0 里程碑（pyproject 动态 version 唯一源）
_LOCK_PATH = "agorad.lock"  # 与 v2 时代同锁位（跨版本互斥语义沿名保留）


def _flock_singleton(home) -> bool:
    """flock 单实例（Req: F218——v2 access.store.flock_singleton 平移）：
    非阻塞独占 $home/agorad.lock，fd 持有至进程退出（关闭即释放，进程死
    内核回收——不留死锁）；占用中 False。"""
    lock = Path(home) / _LOCK_PATH
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    return True  # fd 故意不关：持锁＝进程生命周期（v2 同语义）


def pointer_home():
    """~/.agora-home 指针回退（gt-32c051：MCP 壳/install 写入的统一发现桥）；缺失/空白＝无。"""
    try:
        return ((Path.home() / ".agora-home").read_text(encoding="utf-8")
                .split("\n", 1)[0].strip() or None)  # 首行：多行指针不内嵌换行进 home
    except (OSError, ValueError):  # ValueError＝坏字节（UnicodeDecodeError 非 OSError 族）
        return None


def resolve_home():
    """AGORA_HOME 优先级 env > ~/.agora-home 指针 > 缺省 ~/.opencode-agora-plaza（设计 §3）。"""
    return os.environ.get("AGORA_HOME") or pointer_home() or str(Path.home() / ".opencode-agora-plaza")


def load_env_file(home=None):
    """$AGORA_HOME/.agora/agorad.env 旋钮缺省层：KEY=VALUE 逐行、# 注释、缺文件静默；
    已有 os.environ 值优先（env > env 文件 > 代码默认）。事故根因（ag-fc67bc）：
    daemon 由 supervisor 代管重生，环境干净，手工 export 随重启丢失——此层让旋钮
    （AGORA_VERIFY_TIMEOUT/AGORA_VERIFY_CEILING 等读取点）免疫任意重启。"""
    if home is None:
        home = resolve_home()
    try:
        lines = (Path(home) / ".agora" / "agorad.env").read_text(
            encoding="utf-8").splitlines()
    except (OSError, ValueError):  # 缺文件静默；ValueError＝坏字节（非 OSError 族）
        return {}
    loaded = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue  # 空行/注释/坏行容错跳过
        key, _, value = line.partition("=")
        key = key.strip()
        if not (key.isidentifier() and key.isascii()) or key == "AGORA_HOME":
            # 坏键容错跳过（含 export KEY=… 前缀误写：键含空格不成名）；AGORA_HOME
            # 保留键：env 文件不可重定向自身所在 home（防指针被经其发现的值反超）
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]  # 一对成对引号脱壳（手写防呆：值不需引号）
        if key in loaded:
            continue  # 重复键：首见生效，与 os.environ.setdefault 口径一致
        os.environ.setdefault(key, value)
        loaded[key] = value
    return loaded


def env_config():
    """env 解析：home 经 resolve_home（env > 指针 > 缺省）；
    OC 服务＝AGORA_OC_URL 显式优先，
    缺省读 $XDG_STATE_HOME/opencode/service.json（T5 实证发现源，password 随取）。"""
    home = resolve_home()
    url = os.environ.get("AGORA_OC_URL")
    password = os.environ.get("AGORA_OC_PASSWORD")
    if not url:
        url, found = discover()
        if password is None:
            password = found
    return home, url, password


def verify_timeout_from_env():
    """单次 env/集成 verify 上限（秒）；坏值/非有限值/非正数 fail-fast。"""
    raw = os.environ.get("AGORA_VERIFY_TIMEOUT", "300")
    try:
        timeout = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_TIMEOUT 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(f"AGORA_VERIFY_TIMEOUT 须为正数秒（收到 {raw!r}）")
    return timeout


def verify_ceiling_from_env():
    """F36 verify 硬顶（秒）；未设＝None（Gate 内缺省 4×软顶）；坏值 fail-fast 同款。"""
    raw = os.environ.get("AGORA_VERIFY_CEILING")
    if raw is None:
        return None
    try:
        ceiling = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_CEILING 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(ceiling) or ceiling <= 0:
        raise ValueError(f"AGORA_VERIFY_CEILING 须为正数秒（收到 {raw!r}）")
    return ceiling


def verify_infra_grace_from_env():
    """Req: F130 verify_infra 驻留宽限（秒）；坏值/非有限值/非正数 fail-fast。"""
    raw = os.environ.get("AGORA_VERIFY_INFRA_GRACE", "1800")
    try:
        grace = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_INFRA_GRACE 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(grace) or grace <= 0:
        raise ValueError(f"AGORA_VERIFY_INFRA_GRACE 须为正数秒（收到 {raw!r}）")
    return grace


def quick_limits_from_env():
    """F65 quick 包络旋钮（文件数/行数，正整数）；坏值 fail-fast 同款文案风格。"""
    limits = []
    for name, default in (("AGORA_QUICK_MAX_FILES", 3),
                           ("AGORA_QUICK_MAX_LINES", 30)):
        raw = os.environ.get(name, str(default))
        try:
            v = int(raw)
        except ValueError:
            raise ValueError(f"{name} 须为正整数（收到 {raw!r}）") from None
        if v <= 0:
            raise ValueError(f"{name} 须为正整数（收到 {raw!r}）")
        limits.append(v)
    return tuple(limits)


def instance_identity(home):
    """F96 稳定实例身份：hostname + AGORA_HOME realpath 的 sha256 前 8 位——
    同机同 home 跨重启恒等、异机/异 home 互异；入 Gitx 属主化 env 命名。"""
    digest = hashlib.sha256(os.path.realpath(str(home)).encode("utf-8")
                            ).hexdigest()[:8]
    return f"{socket.gethostname()}-{digest}"


def payload_drift_note(payload_dir=None):
    """P2-13 版本漂移自检：载荷指纹（install.sh 写入 PAYLOAD_VERSION）对
    源仓当前 HEAD——不一致＝源码已前进但未重装（重跑 install.sh＋重启
    生效）。指纹缺失（源码树直跑/pkg 模式）静默跳过；一切读取/git 失败
    静默（观测面不得拦启动）。返回提示文本或 None。"""
    try:
        vf = (Path(payload_dir) if payload_dir
              else Path(__file__).resolve().parent) / "PAYLOAD_VERSION"
        if not vf.is_file():
            return None
        repo, pinned = (ln.strip() for ln in
                        vf.read_text(encoding="utf-8").splitlines()[:2])
        if not repo or not pinned:
            return None
        r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=2)
        if r.returncode != 0:
            return None
        head = r.stdout.strip()
        if head and head != pinned:
            return (f"版本漂移：运行载荷 {pinned[:8]} ≠ 源仓 HEAD "
                    f"{head[:8]}（{repo} 已前进——重跑 install.sh＋重启生效）")
    except Exception:
        return None
    return None


def _log_signal_exit(signum, _frame):
    """信号死因留痕（gt-e38e41）：默认处置无声死，先在 stderr 记因再退。"""
    print(f"agorad exit signal={signal.Signals(signum).name}", file=sys.stderr,
          flush=True)
    raise SystemExit(128 + signum)


def main():
    """Req: F218 v3+git 唯一入口（v2 面与版本/后端双旗已删）：旋钮解析先于
    一切动土（flock/存储/绑端口）→V3Stack 装配→start→牌行先于 ready 行。"""
    for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(_sig, _log_signal_exit)
    load_env_file()  # agorad.env 旋钮缺省层先行（env > 文件 > 代码默认，ag-fc67bc）
    home, oc_url, oc_password = env_config()
    if not oc_url:
        print("需要 AGORA_OC_URL（或 $XDG_STATE_HOME/opencode/service.json 服务发现）",
              file=sys.stderr)
        return 2
    try:
        verify_timeout = verify_timeout_from_env()
        verify_ceiling = verify_ceiling_from_env()
        verify_infra_grace = verify_infra_grace_from_env()  # Req: F130
        quick_files, quick_lines = quick_limits_from_env()
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not _flock_singleton(home):
        print("agorad 已在运行", file=sys.stderr)
        return 1
    note = payload_drift_note()  # P2-13：版本漂移自检
    if note:
        print(f"WARNING: {note}", flush=True)
    try:  # 旋钮画像先于存储动土（v2 纪律：坏配置不留半建后端账本）
        load_profiles_v3(home)
        stack = V3Stack(home, oc=Oc(oc_url, oc_password),
                        gitx=Gitx(instance_id=instance_identity(home)),
                        verify_timeout=verify_timeout,
                        verify_ceiling=verify_ceiling,
                        verify_infra_grace=verify_infra_grace,  # Req: F130
                        quick_max_files=quick_files,
                        quick_max_lines=quick_lines)
    except (ValueError, StorageError, OSError) as e:
        # 画像坏/外来账本拒开（StorageError 族）/git 缺席·坏权限·盘满等环境面
        # （OSError 族）——一律干净 rc=2 报因，不泼 traceback（评审环 B-F1）
        print(str(e), file=sys.stderr)
        return 2
    try:  # start 内 root 落盘/账本提交同受环境保护（评审环 B-F2）
        stack.start()  # 幂等；root bootstrap＋root.token 落盘先于牌行
    except (StorageError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if stack.root_token:
        print(f"AGORA_ROOT_TOKEN: {stack.root_token}", flush=True)  # T4 捕获位
    return serve_forever_v3(
        stack, port=int(os.environ.get("AGORA_PORT", "0")),
        health_interval=float(os.environ.get("AGORA_HEALTH_INTERVAL", "300")))


if __name__ == "__main__":
    sys.exit(main())
