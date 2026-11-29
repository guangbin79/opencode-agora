"""Req: F162, F165, F218 — v3 故障注入与 GitStore 测试设施（零生产码）。

四件设施——
① FaultInjector：命名 failpoint，before/after 两相位，触发抛可控异常并携上下文；
② TempAgoraHome：tmp AGORA_HOME 骨架（state/wiki/.agora/credentials），权限可
   断言，用例退出自动清理；
③ 崩溃模拟 guarded_home_copy＋目录指纹 digest_tree（源不变断言面）；
④ GitStore 后端工厂 make_store＋Git journal 只读观察器 GitJournalObserver。
Req: F218——v2 legacy fixture 五件/差分骨架（DiffSide/StubSide/run_diff）随
v2/SQLite 栈删除（消费者＝迁移/差分测试均随删）；BACKENDS 收敛 (git,)。
OC 面复用 tests/stub_opencode.py，本库不新建第二套 OC HTTP 桩。
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

PHASES = ("before", "after")
SKELETON_DIRS = ("state", "state/messages", "wiki", ".agora", "credentials")
HOME_COMPLETE = ".home-complete"  # 完成标记：阶段化复制最后落盘（崩溃模拟判据）
DIR_MODE = 0o700  # 骨架目录权限面（harness 自定口径：可断言即可）
TOKEN_MODE = 0o600  # 同凭据文件口径


# ---- ① 命名 failpoint ----

class FaultInjected(Exception):
    """failpoint 缺省异常：failpoint/phase/context 供断言。"""

    def __init__(self, failpoint, phase, context):
        self.failpoint, self.phase, self.context = failpoint, phase, dict(context)
        super().__init__(f"failpoint={failpoint!r} phase={phase} context={context!r}")


class FaultInjector:
    """register 声明（含相位）→ arm 装填（可控异常）→ fire 触发。
    未装填 fire＝no-op（hits 只记武装触发）；未注册名/相位＝ValueError
    （拼写错防哑火——failpoint 名打错必须炸出来，不许静默不触发）。"""

    def __init__(self):
        self._failpoints = {}
        self._armed = {}
        self.hits = []  # [(name, phase, context)] 已触发记录

    def register(self, name, phases=PHASES):
        bad = set(phases) - set(PHASES)
        if bad:
            raise ValueError(f"failpoint {name!r} 相位须为 {PHASES}（收到 {sorted(bad)}）")
        self._failpoints[name] = set(phases)
        return self

    def arm(self, name, phase, exc=None):
        """exc：BaseException 实例＝原样抛；类/可调用＝无参调用构造；
        None＝FaultInjected(name, phase, context)。"""
        self._require(name, phase)
        self._armed[(name, phase)] = exc
        return self

    def disarm(self, name=None):
        if name is None:
            self._armed.clear()
        else:
            self._armed = {k: v for k, v in self._armed.items() if k[0] != name}
        return self

    def fire(self, name, phase, **context):
        self._require(name, phase)
        if (name, phase) not in self._armed:
            return
        self.hits.append((name, phase, dict(context)))
        exc = self._armed[(name, phase)]
        if isinstance(exc, BaseException):
            raise exc
        raise exc() if exc is not None else FaultInjected(name, phase, context)

    def _require(self, name, phase):
        if name not in self._failpoints:
            raise ValueError(f"未注册 failpoint: {name!r}（先 register 防拼写哑火）")
        if phase not in self._failpoints[name]:
            raise ValueError(f"failpoint {name!r} 未注册相位: {phase!r}")


# ---- ② 临时 AGORA_HOME ----

class TempAgoraHome:
    """tmp AGORA_HOME 骨架；ctx 管理器或 addCleanup(cleanup) 用毕即焚。
    权限断言面＝permissions_ok（目录 0700、token 文件 0600）。"""

    def __init__(self, root=None):
        self.path = Path(tempfile.mkdtemp(prefix="agora-v3-", dir=root))
        try:
            for d in SKELETON_DIRS:
                (self.path / d).mkdir(parents=True, exist_ok=True)
                os.chmod(self.path / d, DIR_MODE)  # 显式收紧：mkdir mode 受 umask 影响
        except BaseException:  # 半建骨架即焚：实例未成无人能 cleanup，防 tmp 泄漏
            shutil.rmtree(self.path, ignore_errors=True)
            raise

    @property
    def state(self):
        return self.path / "state"

    @property
    def messages(self):
        return self.path / "state" / "messages"

    @property
    def wiki(self):
        return self.path / "wiki"

    @property
    def agora(self):
        return self.path / ".agora"

    @property
    def credentials(self):
        return self.path / "credentials"

    def write_credential(self, tid, token):
        p = self.credentials / f"{tid}.token"
        p.write_text(json.dumps({"token": token}) + "\n", encoding="utf-8")
        os.chmod(p, TOKEN_MODE)  # 凭据文件口径 0600
        return p

    def permissions_ok(self):
        return (all(_mode(self.path / d) == DIR_MODE for d in SKELETON_DIRS)
                and all(_mode(p) == TOKEN_MODE
                        for p in self.credentials.glob("*.token")))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()

    def cleanup(self):
        shutil.rmtree(self.path, ignore_errors=True)


def _mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


# ---- ③ 崩溃模拟＋目录指纹 ----

def digest_tree(path):
    """目录指纹：相对路径＋文件字节 sha256（排序稳定）——「源目录不变」断言用。"""
    h = hashlib.sha256()
    root = Path(path)
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode() + b"\0")
        h.update(p.read_bytes() if p.is_file() else b"<dir>")
    return h.hexdigest()


def guarded_home_copy(inj, failpoint, src, dst):
    """阶段化 home 复制＋failpoint（切换/互换的崩溃窗语料）：
    before＝动土前（dst 未生）；after＝复制完成、完成标记落盘前（dst 在盘
    但不完整）。两相位炸开均不损 src——回滚安全＝目录互换的前提。"""
    inj.fire(failpoint, "before", src=str(src), dst=str(dst))
    shutil.copytree(src, dst)
    inj.fire(failpoint, "after", src=str(src), dst=str(dst))
    (Path(dst) / HOME_COMPLETE).write_text("complete\n", encoding="utf-8")
    return Path(dst)


def home_is_complete(path):
    """完整 home 判据：完成标记＋骨架目录齐备（「目标不可用」断言面）。"""
    p = Path(path)
    return ((p / HOME_COMPLETE).is_file()
            and all((p / d).is_dir() for d in SKELETON_DIRS))


# ---- ④ GitStore 工厂＋Git journal 只读观察器 ----

BACKENDS = ("git",)


def make_store(home, backend="git", injector=None):
    """GitStore 仓库工厂（Req: F218——v3+git 唯一栈）：GitStore(state)；
    未知 backend 拒（拼写错防哑跑单侧冒充差分）。"""
    if backend != "git":
        raise ValueError(f"未知 backend {backend!r}（可用: {BACKENDS}）")
    from agorad.gitstore import GitStore
    return GitStore(home.state, injector=injector)


class GitJournalObserver:
    """state/journal.git 只读观察器（差分断言面）：resolve refs/agora/journal
    ＋首父 commit 链＋HEAD 对象路径＋tx JSON 解析＋相邻提交只增判定。
    只起只读 plumbing（rev-parse/ls-tree/cat-file/diff-tree）；写入/损毁
    语料归 test_v3_gitstore 侧 helpers。"""

    def __init__(self, state_path):
        self._git_dir = os.path.join(os.fspath(state_path), "journal.git")

    def _git(self, *args, check=True):
        env = {"PATH": os.environ.get("PATH", ""), "GIT_DIR": self._git_dir,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "LC_ALL": "C"}
        # timeout：挂死 git 有界炸出（评审环 B/C 册——测试面不输生产面）
        r = subprocess.run(["git", *args], env=env, capture_output=True,
                           timeout=60)
        if check and r.returncode != 0:
            raise RuntimeError(
                f"observer git {args[0]} rc={r.returncode}: "
                f"{r.stderr.decode('utf-8', 'replace').strip()}")
        return r.returncode, r.stdout

    def head(self):
        """refs/agora/journal → sha（空历史 None）。"""
        rc, out = self._git("rev-parse", "--verify", "refs/agora/journal",
                            check=False)
        return out.decode().strip() if rc == 0 else None

    def commits(self):
        """首父链 [head..root]（cat-file 逐级解 parent）。"""
        head = self.head()
        chain = []
        while head is not None:
            chain.append(head)
            _, out = self._git("cat-file", "commit", head)
            head = next(
                (l.split()[1].decode() for l in out.splitlines()
                 if l.startswith(b"parent ")), None)
        return chain

    def paths(self):
        """HEAD 树全路径→blob sha（-z：路径不转义）。"""
        head = self.head()
        if head is None:
            return {}
        _, out = self._git("ls-tree", "-r", "-z", head)
        entries = {}
        for chunk in out.split(b"\x00"):
            if not chunk:
                continue
            meta, _, path = chunk.partition(b"\t")
            entries[path.decode("utf-8", "surrogateescape")] = (
                meta.split()[2].decode())
        return entries

    def blob(self, sha) -> bytes:
        return self._git("cat-file", "blob", sha)[1]

    def txs(self):
        """{seq: tx dict}——tx/*.json 解析面。"""
        out = {}
        for path, sha in self.paths().items():
            if path.startswith("tx/"):
                tx = json.loads(self.blob(sha).decode("utf-8"))
                out[tx["seq"]] = tx
        return out

    def additions_only(self):
        """相邻提交 diff-tree --name-status 全 A（canonical 只增不改不删）。
        空链（ref 未解析/空历史）fail-closed——观察面失明≠不变量成立
        （评审环 OCR R1：防恒 True 空转断言）。"""
        chain = self.commits()
        if not chain:
            raise RuntimeError(
                f"{self._git_dir}: refs/agora/journal 未解析——"
                "观察面失明≠只增成立（fail-closed）")
        for old, new in zip(chain[1:], chain[:-1]):  # (旧, 新)
            _, out = self._git("diff-tree", "-r", "--name-status", old, new)
            lines = [l for l in out.decode().splitlines() if l.strip()]
            if not lines or any(not l.startswith("A\t") for l in lines):
                return False
        return True
