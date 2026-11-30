"""pi worker 北向适配器（Req: F191）——agorad 多 harness 指挥通道（pi）。

形态（F185 探针＋F189 容器链上的服务侧收口）：create 经 ``docker run -i``
（run-pi-worker.sh 同形态：host 网络＋宿主 UID＋GLM key 只进进程 env＋
AGORA_HOME 只读挂载＋四件 ro 钉死）拉起容器化 pi worker，容器内跑
``pi --mode rpc``——stdin/stdout 承载严格 LF JSONL RPC 帧（F185 设计输入④：
按字节 0x0A 切帧，禁通用行读器——U+2028/U+2029 误分帧坑；pi 官方 rpc.md
同款纪律）。本适配器在其 stdin/stdout 上指挥 worker 全生命周期：

- 帧配对：命令携自增 id，应答 ``{type:"response",id,command,success,data}``
  按 id 配对；事件（agent_settled/agent_start/…）无 id，逐帧记账。
- sid＝pi 会话 id（get_state.data.sessionId）：pi 启动即建会话，id 先于首
  prompt 可得——与 shim 的 ctx.sessionManager.getSessionId()（/cred_for_sid
  拉取面 X-Agora-Sid）同源单值，账本 worker_sid 即此（F189 闭环）。
- ``prompt``＝排 user 消息（idle 起新回合）；busy 期须 ``steer`` 排队
  （pi 1.7.0 实证：流式期无 streamingBehavior 的 prompt 直拒）——适配器
  按 get_state.isStreaming 分流（F185 P5 实证口径）。
- ``get_state``＝会话态投影（isStreaming＝busy 口径，F28 time 域表达）；
  ``get_messages``/``get_last_assistant_text``＝消息/末答拉取（拉面非累计
  ——pi 事件流无 dsh 的 session.event 通知账，门/健康消费点按需拉）。

注入语义映射（任务页设计定则）：inject/inject_notify→RPC prompt（唤醒
idle 起 turn）；busy 排队＝steer（定则「busy 期 steer 排队」）；inject_silent
→同通道落地——pi 1.7.0 RPC 无免唤醒输入面（prompt/steer/follow_up 皆
必达模型上下文），偏差＝silent 类低频 note digest 以一次 turn 代价落
上下文（F184 dsh 同款有据偏离，部署注记在 docs/reqs F191 条目）。

写闸/凭据/休眠全在 shim 侧（F189 交付，本模块只消费不改动）：pi-home
每任务独立（``<env>/.pi-worker-home``，随 env 回收）；四件（models.json
（${GLM_API_KEY} 插值零落盘）/settings.json/mcp.json/extensions/）在
create 时逐次重播种再 ro 钉死挂载——W-1 关键补丁：pi-home 落 env 内即
经 /work/task-env 路径可写（与 /work/pi-home ro 挂载同 inode），逐次
重播种使 worker 篡改不跨 spawn 存活（毒 models.json 只影响已死进程的
残骸文件，新 spawn 前必被覆写）。worker 视角的 env 固定挂载位
/work/task-env（/cred_for_sid 的 env_dir 按 harness 分流回容器路径，
见 httpd/serverv3 接线）。GLM key 只经进程 env 透传（部署/测试侧供给
——agorad 零凭据库接触，禁打印禁落盘）。

git 面（Req: F187 同源复用）：任务 env＝linked worktree——spawn 时解析
env/.git 的 gitdir 指针并把主仓 .git 以同绝对路径 rw 挂载进容器（
_gitdir_mount 自 access/dsh.py 原样 import，禁拷贝——防投毒校验全链
fail-closed 见其 docstring）。容器内 -w /work/task-env＝pi 会话 cwd＝
shim ctx.cwd（写闸判定的会话根）。

extension_ui_request 即答（F185 P6/V6）：confirm→confirmed:false（deny
-first：headless 无人面，宁可拒不误准）、select→首项、input/editor→空串
——不答即回合僵死（V6 实证）；notify/setStatus 等无应答面忽略。进程死/
传输断→PiUnavailable（OcUnavailable 同角色）；死会话 inject 返回 False
不抛（oc 契约同款）。
"""
import collections
import itertools
import json
import math
import os
import pathlib
import subprocess
import threading
import time

from agorad.access.dsh import _gitdir_mount, container_name  # Req: F187/F231 同源复用（禁拷贝）

_DEFAULT_IMAGE = "opencode-agora/f189-pi-worker:1"  # pi-shim/Dockerfile（F189）
_DEFAULT_MODEL = "glm-gptload/glm-5.3"
_READY_TIMEOUT = 90.0    # 起活：容器拉起＋pi RPC 服务就绪（get_state 轮询）
_REQ_TIMEOUT = 30.0      # 请求应答（prompt 回执即时返回）
_STDERR_TAIL = 60        # 容器诊断尾舱行数（失败报因用）
_PROBE_TIMEOUT = 15.0    # Req: F231 容器探针/收割（docker inspect/rm）

# pi-home agent-dir 四件预置（mk 形态——F189 verify.sh mk_pi_home 同款；
# models.json 仅 ${GLM_API_KEY} 插值占位，密钥零落盘）
_AGENT_FILES = {
    "models.json": (
        "{\n"
        '  "providers": {\n'
        '    "glm-gptload": {\n'
        '      "baseUrl": "http://127.0.0.1:13579/proxy/zai-glm/api/'
        'coding/paas/v4",\n'
        '      "apiKey": "${GLM_API_KEY}",\n'
        '      "api": "openai-completions",\n'
        '      "models": [\n'
        "        {\n"
        '          "id": "glm-5.3",\n'
        '          "name": "GLM 5.3 (gpt-load)",\n'
        '          "reasoning": false,\n'
        '          "input": ["text"],\n'
        '          "cost": { "input": 0, "output": 0, "cacheRead": 0,'
        ' "cacheWrite": 0 },\n'
        '          "contextWindow": 200000,\n'
        '          "maxTokens": 32768\n'
        "        }\n"
        "      ]\n"
        "    }\n"
        "  }\n"
        "}\n"
    ),
    "settings.json": '{ "defaultProjectTrust": "never" }\n',
    "mcp.json": '{ "mcpServers": {} }\n',
}


def payload_root():
    """pi 载荷根（仓/安装 payload 顶层：pi-shim/＋agora-plugin/ 所在）。"""
    return pathlib.Path(__file__).resolve().parents[2]


class PiUnavailable(Exception):
    """pi worker 不可达/应答错误（OcUnavailable 同角色）。"""

    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class _Pending:
    __slots__ = ("event", "result", "error")

    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error = None


class _Worker:
    """一个容器化 pi worker 会话：docker 进程＋JSONL RPC 传输＋idle 账。"""

    def __init__(self, env_dir, pi_home, created_ms):
        self.sid = ""                # get_state 回填（pi 会话 id）
        self.env_dir = str(env_dir)
        self.pi_home = str(pi_home)
        self.created_ms = created_ms
        self.proc = None             # spawn 后回填
        self.idle_ms = created_ms    # 末次 agent_settled（busy=实况 get_state）
        self.pending = {}            # rpc id -> _Pending
        self.ids = itertools.count(1)
        self.lock = threading.Lock()
        self.stderr_tail = collections.deque(maxlen=_STDERR_TAIL)


class Pi:
    """pi worker 容器会话适配器：Oc 同形消费面（create/inject×3/alive/
    session/last_message/messages/last_assistant_text/probe/models）；
    spawn 可注入桩（测试）。"""

    def __init__(self, repo_root=None, image=None, home=None, *,
                 model=None, glm_key_env="GLM_API_KEY", spawn=None):
        self.repo_root = str(pathlib.Path(repo_root or payload_root()))
        self.image = (image or os.environ.get("AGORA_PI_IMAGE")
                      or _DEFAULT_IMAGE)
        self.home = home  # None＝create 时取进程 env AGORA_HOME
        self.model = model or _DEFAULT_MODEL
        self._glm_key_env = glm_key_env
        self._spawn = spawn or subprocess.Popen
        self._workers = {}          # sid -> _Worker
        self._lock = threading.RLock()

    # ---- Oc 同形消费面 ----

    def create(self, env_dir, boot, title=None, model=None) -> str:
        """建容器化 pi worker 会话：boot 文本作首条 prompt（起首回合）。

        pi-home＝<env>/.pi-worker-home（每任务独立、随 env 回收；四件
        逐次重播种——见模块 docstring W-1 补注）；会话 cwd＝容器挂载位
        /work/task-env。返回 pi 会话 id（shim /cred_for_sid 同源）。title
        经 set_session_name 落地（best-effort：失败不废启动）。"""
        env_dir = str(pathlib.Path(env_dir))
        agora_home = str(self.home or os.environ.get("AGORA_HOME") or "")
        if not os.path.isdir(env_dir):
            raise PiUnavailable(f"env 不在盘: {env_dir}")
        if not agora_home or not os.path.isdir(agora_home):
            raise PiUnavailable(f"AGORA_HOME 不可用（{agora_home!r}）")
        key = self._glm_key()
        if not key:
            raise PiUnavailable(
                "GLM key 缺失（进程 env GLM_API_KEY 或部署侧供给）")
        route = model or self.model
        if "/" not in route:  # 坏形早拒（dsh 契约口径）
            raise PiUnavailable(
                f"model 须为 provider/model 形（收到 {route!r}）")
        pi_home = pathlib.Path(env_dir) / ".pi-worker-home"
        self._seed_agent_dir(pi_home / "agent")
        # Req: F231 spawn 前清前代残名（ocr 轮 2；dsh 同款）——非 running
        # 残名幂等收割（docker run --name 硬冲突面，覆盖全 create 车道）
        if self.container_dead(env_dir):
            self.terminate_env(env_dir)
        w = _Worker(env_dir, pi_home, _now_ms())
        try:  # spawn 纳入契约 try（docker 缺失→PiUnavailable 而非裸
            # FileNotFoundError 穿透 OcUnavailable 同角色契约）
            w.proc = self._spawn(
                self._argv(env_dir, pi_home, agora_home, route),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, self._glm_key_env: key},
                cwd=str(pathlib.Path.cwd()))
        except OSError as e:
            raise PiUnavailable(f"pi worker 拉起失败: {e}") from e
        threading.Thread(target=self._read, args=(w,), daemon=True,
                         name="pi-io").start()
        threading.Thread(target=self._drain_stderr, args=(w,), daemon=True,
                         name="pi-err").start()
        try:
            state = self._wait_ready(w)
            sid = state.get("sessionId")
            if not isinstance(sid, str) or not sid:
                raise PiUnavailable(
                    f"get_state 应答缺 sessionId: {state!r}")
            w.sid = sid
            if title:  # best-effort 命名（失败不废启动）
                try:
                    self._rpc(w, {"type": "set_session_name",
                                  "name": str(title)})
                except PiUnavailable:
                    pass
            self._rpc(w, {"type": "prompt", "message": boot})
        except Exception as e:
            self._kill(w)
            raise PiUnavailable(f"pi worker 启动失败: {e}") from e
        with self._lock:
            self._workers[sid] = w
        return sid

    def inject(self, sid, text, model=None) -> bool:
        """唤醒注入（定则 inject/inject_notify→RPC prompt）：idle 起新
        回合；busy 期 steer 排队（模型=None 忽略——pi 模型为 spawn 面恒量）。"""
        return self._prompt(sid, text)

    def inject_notify(self, sid, text) -> bool:
        return self._prompt(sid, text)

    def inject_silent(self, sid, text) -> bool:
        """免通知注入→同通道落地（pi RPC 无免唤醒面，模块 docstring 偏差注）。"""
        return self._prompt(sid, text)

    def _prompt(self, sid, text) -> bool:
        w = self._get(sid)
        if w is None:
            return False  # 未知会话：oc inject 契约同款（False 不抛）
        try:
            state = self._rpc(w, {"type": "get_state"}) or {}
            cmd = ({"type": "steer", "message": text}
                   if state.get("isStreaming")
                   else {"type": "prompt", "message": text})
            self._rpc(w, cmd)
            return True
        except PiUnavailable:
            return False  # 进程死/传输败＝死会话口径（上游同败兜底）

    def alive(self, sid) -> bool:
        w = self._get(sid)
        return w is not None and w.proc is not None and w.proc.poll() is None

    def session(self, sid):
        """会话态（F28 busy 口径）：进程存活＋get_state 实况投影——
        isStreaming→updated=now>idle＝busy；流歇→idle=now≥updated＝不 busy。
        进程死→None；RPC 失败照抛（健康层 oc_down 免误杀口径）。"""
        w = self._get(sid)
        if w is None or not self.alive(sid):
            return None
        data = self._rpc(w, {"type": "get_state"}) or {}
        now = _now_ms()
        with w.lock:
            created, idle = w.created_ms, w.idle_ms
        if data.get("isStreaming"):  # busy：idle 不动（末次 settled 时刻）
            updated = now
            if updated <= idle:
                updated = idle + 1  # 时钟同毫秒碰撞：保 F28 判据方向（busy）
            return {"id": sid, "status": "running",
                    "time": {"created": created, "updated": updated,
                             "idle": idle}}
        idle = max(idle, now)
        return {"id": sid, "status": "idle",
                "time": {"created": created, "updated": idle, "idle": idle}}

    def last_message(self, sid):
        """会话末条消息投影（F52 stalled 摘要原料：role/type＋tool 名＋created）。"""
        msgs = self.messages(sid)
        return msgs[-1] if msgs else None

    def messages(self, sid) -> list:
        """会话消息投影全量（F57 用量原料：assistant 带 tokens 域）。"""
        w = self._get(sid)
        if w is None:
            return []
        data = self._rpc(w, {"type": "get_messages"}) or {}
        raw = data.get("messages")
        if not isinstance(raw, list):
            return []
        return [m for m in (_message_view(x) for x in raw) if m is not None]

    def last_assistant_text(self, sid):
        """末条 assistant 文本（pi 原生拉面——get_last_assistant_text）；
        e2e 断言面/终答取证用。空会话/无文本→None。"""
        w = self._get(sid)
        if w is None:
            return None
        data = self._rpc(w, {"type": "get_last_assistant_text"}) or {}
        text = data.get("text")
        return text if isinstance(text, str) and text else None

    def probe(self) -> dict:
        return {"ok": True, "pi_image": self.image}

    def container_dead(self, env_dir) -> bool:
        """Req: F231 判死探针（容器状态，dsh 同款）：docker inspect 确定性
        名——在册且非 running＝确认死；无名容器/inspect 失败＝False 免判。"""
        name = container_name(env_dir, "agora-pi")
        try:
            out = subprocess.run(
                [self._docker_bin(), "inspect", "--format",
                 "{{.State.Status}}", name],
                capture_output=True, text=True, timeout=_PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return False
        return out.returncode == 0 and out.stdout.strip() != "running"

    def terminate_env(self, env_dir) -> bool:
        """Req: F231/F223 容器收割面：docker rm -f 确定性名（幂等 no-op）。"""
        name = container_name(env_dir, "agora-pi")
        try:
            out = subprocess.run(
                [self._docker_bin(), "rm", "-f", name],
                capture_output=True, text=True, timeout=_PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return False
        return out.returncode == 0

    def models(self) -> list:
        """候选模型最小面（agent-dir models.json 钉死的 gpt-load 路由单模）。"""
        return [self.model]

    # ---- 装配/测试面 ----

    def has(self, sid) -> bool:
        """sid 注册表命中（HarnessRouter 按 sid 分流的判据）。"""
        with self._lock:
            return sid in self._workers

    def close(self):
        """收口：shutdown 全部 worker（stdin EOF→pi 有界退出→--rm 回收；
        实证：stdin /dev/null 直跑 exit 0——干净起停）。"""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            self._kill(w)

    # ---- 内部 ----

    def _seed_agent_dir(self, agent):
        """四件预置（F189 mk 形态）＋逐次重播种（W-1 补注：pi-home 经
        /work/task-env 路径可写——篡改不跨 spawn 存活，每次 create 覆写）。"""
        agent.mkdir(parents=True, exist_ok=True)
        (agent / "extensions").mkdir(exist_ok=True)
        for name, body in _AGENT_FILES.items():
            (agent / name).write_text(body, encoding="utf-8")

    def _argv(self, env_dir, pi_home, agora_home, model):
        env_dir = os.path.realpath(env_dir)
        pi_home = os.path.realpath(pi_home)
        agora_home = os.path.realpath(agora_home)
        agent = "/work/pi-home/agent"
        argv = [self._docker_bin(), "run", "-i", "--rm",
                "--name", container_name(env_dir, "agora-pi"),  # Req: F231
                "--init",  # F189 B3 教训：tini 转发 SIGTERM（防孤儿容器）
                "--network=host",
                "-u", f"{os.getuid()}:{os.getgid()}",
                "-e", self._glm_key_env,
                "-e", "HOME=/work/pi-home", "-e", "AGORA_HOME=/work/agora-home",
                "-e", "AGORAD_SCRIPT=/dev/null",
                "-v", f"{self.repo_root}:/work/repo:ro",
                "-v", f"{env_dir}:/work/task-env",
                "-v", f"{agora_home}:/work/agora-home:ro",
                "-v", f"{pi_home}:/work/pi-home",
                "-v", f"{pi_home}/agent/models.json:{agent}/models.json:ro",
                "-v", f"{pi_home}/agent/settings.json:{agent}/settings.json:ro",
                "-v", f"{pi_home}/agent/mcp.json:{agent}/mcp.json:ro",
                "-v", f"{pi_home}/agent/extensions:{agent}/extensions:ro",
                "-w", "/work/task-env"]  # pi 会话 cwd＝shim 写闸判定根
        gitdir = _gitdir_mount(env_dir)
        if gitdir:  # Req: F187——主仓 .git 同绝对路径 rw 挂载（容器 git 面）
            argv += ["-v", f"{gitdir}:{gitdir}"]
        return argv + [self.image,
                       "pi", "--mode", "rpc", "--no-approve",
                       "--agent-dir", agent,
                       "--model", model,
                       "--extension", "/work/repo/pi-shim/agora-pi-shim.ts"]

    @staticmethod
    def _docker_bin():
        return os.environ.get("AGORA_PI_DOCKER", "docker")

    def _get(self, sid):
        with self._lock:
            return self._workers.get(sid)

    def _glm_key(self):
        """GLM key 只经进程 env（部署/测试侧供给——提取式纪律归调用方，
        agorad 自身零凭据库接触；禁打印禁落盘）。"""
        return os.environ.get(self._glm_key_env, "").strip()

    def _wait_ready(self, w):
        """起活探测：get_state 轮询（RPC 服务即起后应答；F185 driver 同款）。"""
        deadline = time.monotonic() + _READY_TIMEOUT
        while True:
            if w.proc is None or w.proc.poll() is not None:
                raise PiUnavailable("pi 进程早退")
            try:
                state = self._rpc(w, {"type": "get_state"}, timeout=10.0)
                if state is not None:
                    return state
            except PiUnavailable:
                pass  # 起活前命令超时/拒——继续轮询
            if time.monotonic() > deadline:
                raise PiUnavailable(f"pi {_READY_TIMEOUT}s 内未就绪")
            time.sleep(0.5)

    def _rpc(self, w, cmd, timeout=_REQ_TIMEOUT):
        if w.proc is None or w.proc.poll() is not None:
            raise PiUnavailable(f"{w.sid or 'pi'}: pi 进程已退出")
        with w.lock:  # rid 分配与帧写同锁：并发 _rpc 的 write 原子化
            # （JSON 帧常超 PIPE_BUF，无锁串行即交错帧——dsh 同款纪律）
            rid = next(w.ids)
            p = _Pending()
            w.pending[rid] = p
            frame = json.dumps({**cmd, "id": rid})
            try:
                w.proc.stdin.write((frame + "\n").encode("utf-8"))
                w.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                # ValueError＝对已 close 的 stdin 写（_kill 竞窗，B 册复现 D）
                w.pending.pop(rid, None)
                raise PiUnavailable(
                    f"{w.sid or 'pi'}: stdin 断（进程死亡）: {e}") from e
        if not p.event.wait(timeout):
            with w.lock:
                w.pending.pop(rid, None)
            raise PiUnavailable(
                f"{w.sid or 'pi'}: {cmd.get('type')} 应答超时 {timeout}s")
        if p.error is not None:
            raise PiUnavailable(
                f"{w.sid or 'pi'}: {cmd.get('type')} 拒: {p.error}")
        return p.result

    def _read(self, w):
        """stdout 读者：字节流 readline＝按字节 LF 切帧（设计输入④：
        bytes.readline 只在 0x0A 分帧——U+2028/U+2029 误分帧坑天然免疫；
        pi rpc.md 同款纪律）分派（id→pending 应答；其余→事件账）。

        单帧隔离（dsh W2 同款定式）：帧形状漂移只丢该帧不杀读线程——
        读线程死＝进程活而无人应答（inject 恒超时的僵尸态）。"""
        try:
            while True:
                line = w.proc.stdout.readline()
                if not line:
                    break  # EOF：进程收尾（alive 由 proc.poll 判）
                line = line.rstrip(b"\r\n")  # CRLF 宽容
                if not line.strip():
                    continue
                try:
                    self._handle_frame(w, line)
                except Exception:
                    continue  # 单帧异常：丢帧不杀线程
        except Exception:
            pass  # 进程退出/管道关闭：读者自然收尾
        finally:
            with w.lock:
                for p in w.pending.values():
                    p.error = "pi 进程退出"
                    p.event.set()
                w.pending.clear()

    def _handle_frame(self, w, line):
        try:
            frame = json.loads(line)
        except ValueError:
            return  # 坏帧忽略（协议口径：格式错误行被忽略）
        if not isinstance(frame, dict):
            return
        rid = frame.get("id")
        if frame.get("type") == "response" and isinstance(
                rid, int) and not isinstance(rid, bool):
            # id 须本方发出的整型 rid（bool==1 误配同拒）——worker 回帧是
            # 半可信输入，非整型/不可哈希 id 一律忽略（防 pop 抛 TypeError）
            with w.lock:
                p = w.pending.pop(rid, None)
            if p is not None:
                if frame.get("success") is False:
                    err = frame.get("error")
                    p.error = (str(err) if err is not None else "pi 命令拒")
                else:
                    data = frame.get("data")
                    # data 形状归一（B 册：应答体半可信）——非 dict 归
                    # None，四个消费点 or {} 兜底即无崩溃面
                    p.result = data if isinstance(data, dict) else None
                p.event.set()
            return
        self._event(w, frame)

    def _event(self, w, frame):
        etype = frame.get("type")
        if etype == "agent_settled":
            with w.lock:
                w.idle_ms = _now_ms()  # 末次回合闭合（session idle 时刻）
            return
        if etype == "extension_ui_request":
            self._answer_ui(w, frame)
            return
        # 其余事件（agent_start/turn_*/message_*/tool_execution_*）：
        # 消息/用量走拉面（get_messages），不累计——无内存账。

    def _answer_ui(self, w, frame):
        """V6：UI 转发即答防回合僵死——confirm→deny-first（headless 无人
        面，宁可拒不误准）、select→首项、input/editor→空串；notify/
        setStatus 等无应答面忽略。应答尽力而为（pi 已死时丢失无语义）。"""
        resp = {"type": "extension_ui_response", "id": frame.get("id")}
        method = frame.get("method")
        if method == "confirm":
            resp["confirmed"] = False
        elif method == "select":
            options = frame.get("options")
            resp["value"] = (options[0] if isinstance(options, list)
                             and options else None)
        elif method in ("input", "editor"):
            resp["value"] = ""
        else:
            return  # notify/setStatus/setWidget/setTitle：无应答
        try:
            with w.lock:
                w.proc.stdin.write((json.dumps(resp) + "\n").encode("utf-8"))
                w.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            # ValueError＝对已 close 的 stdin 写（_kill 竞窗）——丢应答无语义
            pass

    def _drain_stderr(self, w):
        try:
            while True:
                line = w.proc.stderr.readline()
                if not line:
                    break
                with w.lock:
                    w.stderr_tail.append(
                        line.decode("utf-8", errors="replace").rstrip("\n"))
        except Exception:
            pass

    def _kill(self, w):
        try:
            if w.proc is not None and w.proc.poll() is None:
                try:
                    with w.lock:  # 与 _rpc 写同锁：防 close 竞窗下在飞写
                        # 抛 ValueError 穿透窄捕获（B 册复现 D）
                        w.proc.stdin.close()  # EOF→pi 有界退出→--rm 回收
                except Exception:
                    pass
                try:
                    w.proc.terminate()
                    w.proc.wait(timeout=10)
                except Exception:
                    try:
                        w.proc.kill()
                    except Exception:
                        pass
        finally:
            with self._lock:
                if w.sid:
                    self._workers.pop(w.sid, None)


def _now_ms():
    return int(time.time() * 1000)


def _message_view(msg):
    """AgentMessage→Oc 消息投影（role/type＋content parts＋time.created）。

    F52 摘要消费面：role/type＋tool 名；F57 用量面：assistant 附 tokens
    （pi Usage→gate 采集域）；toolResult 附工具名（dsh tool/result 同形）。
    system/custom/bashExecution 等非对话面跳过（模型可见域之外）。"""
    if not isinstance(msg, dict):
        return None
    role = msg.get("role")
    if role not in ("user", "assistant", "toolResult"):
        return None
    ts = msg.get("timestamp")
    created = (int(ts) if isinstance(ts, (int, float))
               and not isinstance(ts, bool) and math.isfinite(ts)
               else _now_ms())  # B 册：1e400→inf/NaN 入 int 抛异常——归退避
    if role == "user":
        content = _text_parts(msg.get("content"))
        return {"type": "user", "role": "user", "content": content,
                "time": {"created": created}}
    if role == "assistant":
        content = []
        raw = msg.get("content")
        if isinstance(raw, list):
            for blk in raw:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "text" and blk.get("text"):
                    content.append({"type": "text", "text": str(
                        blk.get("text"))})
                elif blk.get("type") == "toolCall" and blk.get("name"):
                    content.append({"type": "tool", "name": str(
                        blk.get("name"))})
        out = {"type": "assistant", "role": "assistant", "content": content,
               "time": {"created": created}}
        usage = msg.get("usage")
        if isinstance(usage, dict):  # F57 用量原料（gate _collect_usage 域）
            out["tokens"] = {
                "input": usage.get("input"),
                "output": usage.get("output"),
                "reasoning": usage.get("reasoning"),
                "cache": {"read": usage.get("cacheRead"),
                          "write": usage.get("cacheWrite")}}
        return out
    # toolResult
    name = str(msg.get("toolName") or "tool")
    return {"type": "tool", "role": "toolResult",
            "content": [{"type": "tool", "name": name}],
            "time": {"created": created}}


def _text_parts(raw):
    """user content（字符串｜[TextContent|ImageContent]）→ text part 列表。"""
    if isinstance(raw, str):
        return [{"type": "text", "text": raw}] if raw else []
    parts = []
    if isinstance(raw, list):
        for blk in raw:
            if isinstance(blk, dict) and blk.get("type") == "text" \
                    and blk.get("text"):
                parts.append({"type": "text", "text": str(blk.get("text"))})
            elif isinstance(blk, str) and blk:
                parts.append({"type": "text", "text": blk})
    return parts
