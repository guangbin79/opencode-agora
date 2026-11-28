"""Req: F191 — pi 适配器（mock JSONL RPC 传输）＋harness=pi 分流双代测试。

三段（对齐任务页断言 F1/F2/F3，形态对齐 test_dsh_adapter.py）：
  A. Pi 适配器本体：_FakeProc（进程内假 pi RPC 服务端，注入 spawn 桩）
     驱动真适配器逻辑——create 握手时序（get_state 就绪→sid→prompt）/
     spawn argv 形态（docker 挂载面＋-w 会话根＋pi 内层参数）/pi-home
     四件预置与重播种（W-1 补注锚）/inject 三通道映射（idle prompt/
     busy steer）/alive/session busy 口径（get_state 投影）/messages
     projection（F57 tokens 域）/extension_ui_request 即答/RPC 拒收口。
  B. HarnessRouter：create 按 harness 路由 pi、注入/探活按 sid 路由、
     pi 缺席即拒（can_spawn 熔断口径）。
  C. 分流双代：v2（assemble＋httpd 真栈＋StubOpencode＋FakePi）——
     task_create harness=pi 值域/继承/显式拒/dispatch 路由/
     /cred_for_sid env_dir 容器路径映射；v3（TaskService 桩件）——
     nested DTO harness=pi 路由/缺省 oc/worker 继承与拒。
"""
import json
import os
import queue
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.access.dsh import HarnessRouter  # noqa: E402
from agorad.access.pi import Pi, PiUnavailable  # noqa: E402


# ---- A 段基件：进程内假 pi RPC 服务端（JSONL 帧） ----

class _FakeServer:
    """协议应答器：记录请求序；可注入失败模式与事件流。"""

    def __init__(self, out):
        self.out = out
        self.session_id = f"01{uuid.uuid4().hex[:12]}"  # pi 会话 id 形
        self.requests = []          # (type, params) 按到达序
        self.ui_responses = []      # extension_ui_response 原帧（含 id）
        self.streaming = False      # get_state.isStreaming 拨杆
        self.data_override = None   # 应答 data 形状漂移拨杆（B 册锚）
        self.messages = []          # get_messages 应答
        self.last_text = None       # get_last_assistant_text 应答
        self.prompt_error = None    # prompt 拒注入（success:false 面）

    def handle(self, line):
        frame = json.loads(line)
        rid, ftype = frame.get("id"), frame.get("type")
        params = {k: v for k, v in frame.items() if k != "id"}
        self.requests.append((ftype, params))
        if ftype == "extension_ui_response":
            self.ui_responses.append(frame)  # 原帧（含 id——应答回读断言面）
            return  # 客户端应答帧：无回响（协议同口径）
        data, error = {}, None
        if ftype == "get_state":
            data = {"sessionId": self.session_id, "isStreaming": self.streaming,
                    "messageCount": len(self.messages)}
        elif ftype == "prompt":
            if self.prompt_error is not None:
                error = self.prompt_error
            else:
                data = {"disposition": "started"}
        elif ftype == "steer":
            data = {"disposition": "queued"}
        elif ftype == "get_messages":
            data = {"messages": self.messages}
        elif ftype == "get_last_assistant_text":
            data = {"text": self.last_text}
        # set_session_name 等：success 空数据（协议同口径）
        resp = {"type": "response", "id": rid, "command": ftype,
                "success": error is None}
        if error is not None:
            resp["error"] = error
        elif self.data_override is not None:
            resp["data"] = self.data_override  # 形状漂移拨杆
        else:
            resp["data"] = data
        self.out.push(resp)

    def emit(self, event):
        self.out.push(event)  # 无 id 服务端事件帧（agent_settled 等）


class _FakeStdout:
    """字节行源：服务端推帧入队，Pi 读者线程按 readline() 消费；close＝EOF。"""

    def __init__(self):
        self._q = queue.Queue()

    def push(self, frame):
        self._q.put((json.dumps(frame) + "\n").encode("utf-8"))

    def close(self):
        self._q.put(None)

    def readline(self):
        return self._q.get() or b""


class _FakeStdin:
    def __init__(self, server):
        self._server, self._buf = server, b""
        self.closed = False

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if line.strip():
                self._server.handle(line)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _FakeStderr:
    @staticmethod
    def readline():
        return b""  # EOF


class _FakeProc:
    """Popen 形桩（字节管道）：stdin 写→服务端同步应答；stdout 队列块源。"""

    def __init__(self, argv, stdin=None, stdout=None, stderr=None, env=None,
                 cwd=None):
        self.argv, self.env = argv, env
        self.out = _FakeStdout()
        self.server = _FakeServer(self.out)
        self.stdin = _FakeStdin(self.server)
        self.stderr = _FakeStderr()
        self._alive = True
        self.terminated = False

    @property
    def stdout(self):
        return self.out

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False
        self.out.close()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        return 0


class TestPiAdapter(unittest.TestCase):
    """A 段：真适配器逻辑＋假传输（Req: F191 F1/F3）。"""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="pi-adapter-t-"))
        self.home = self.tmp / "agora-home"
        self.home.mkdir()
        self.env_dir = self.tmp / "env"
        self.env_dir.mkdir()
        self.proc_holder = {}

        def spawn(argv, **kw):
            proc = _FakeProc(argv, **kw)
            self.proc_holder["proc"] = proc
            return proc

        self.pi = Pi(repo_root=str(self.tmp), image="test-img",
                     home=str(self.home), spawn=spawn)
        self._old_key = os.environ.get("GLM_API_KEY")
        os.environ["GLM_API_KEY"] = "test-key"

    def tearDown(self):
        if self._old_key is None:
            os.environ.pop("GLM_API_KEY", None)
        else:
            os.environ["GLM_API_KEY"] = self._old_key
        self.pi.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _proc(self):
        return self.proc_holder["proc"]

    def _agent(self):
        return self.env_dir / ".pi-worker-home" / "agent"

    def test_create_handshake_and_sid(self):
        """握手序（F185 driver 同款）：get_state 就绪→sessionId→（title 命名）
        →prompt（boot）；sid＝pi 会话 id（shim /cred_for_sid 同源单值）。"""
        sid = self.pi.create(str(self.env_dir), "BOOT-TEXT",
                             title="t1: 标题")
        proc = self._proc()
        self.assertEqual(sid, proc.server.session_id)
        methods = [m for m, _ in proc.server.requests]
        self.assertEqual(methods[:3],
                         ["get_state", "set_session_name", "prompt"])
        prompt = proc.server.requests[2][1]
        self.assertEqual(prompt, {"type": "prompt", "message": "BOOT-TEXT"})
        name = proc.server.requests[1][1]
        self.assertEqual(name["name"], "t1: 标题")

    def test_create_argv_shape(self):
        """spawn 形态（run-pi-worker.sh 同款）：docker run -i＋host 网络＋
        宿主 UID＋挂载面（仓 ro/env/agora-home ro/pi-home＋四件 ro 钉死）＋
        -w 会话根＋pi 内层参数；GLM key 只进进程 env。"""
        self.pi.create(str(self.env_dir), "boot")
        argv = self._proc().argv
        self.assertEqual(argv[:5], ["docker", "run", "-i", "--rm", "--init"])
        self.assertIn("--network=host", argv)
        self.assertEqual(argv[argv.index("-w") + 1], "/work/task-env")
        i = argv.index("pi")
        self.assertEqual(argv[i:i + 8],
                         ["pi", "--mode", "rpc", "--no-approve",
                          "--agent-dir", "/work/pi-home/agent",
                          "--model", "glm-gptload/glm-5.3"])
        self.assertEqual(argv[argv.index("--extension") + 1],
                         "/work/repo/pi-shim/agora-pi-shim.ts")
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        targets = [m.split(":")[1].split(":")[0] for m in mounts]
        for t in ("/work/repo", "/work/task-env", "/work/agora-home",
                  "/work/pi-home"):
            self.assertIn(t, targets)
        # 四件 ro 钉死（W-1 形态）
        pinned = [m for m in mounts if m.endswith(":ro")]
        for f in ("models.json", "settings.json", "mcp.json", "extensions"):
            self.assertTrue(any(f"/agent/{f}" in m for m in pinned), f)
        self.assertEqual(self._proc().env["GLM_API_KEY"], "test-key")

    def test_pi_home_seed_and_tamper_overwrite(self):
        """四件预置（mk 形态）＋逐次重播种（W-1 补注：pi-home 经
        /work/task-env 路径可写——篡改不跨 spawn 存活）。"""
        self.pi.create(str(self.env_dir), "boot")
        agent = self._agent()
        for f in ("models.json", "settings.json", "mcp.json"):
            self.assertTrue((agent / f).is_file(), f)
        self.assertTrue((agent / "extensions").is_dir())
        models = (agent / "models.json").read_text(encoding="utf-8")
        self.assertIn("${GLM_API_KEY}", models)  # 插值占位零密钥
        self.assertNotIn("test-key", models)
        # 篡改后新 spawn 前必被覆写
        (agent / "models.json").write_text("tampered", encoding="utf-8")
        self.pi.create(str(self.env_dir), "boot2")
        models2 = (agent / "models.json").read_text(encoding="utf-8")
        self.assertIn("${GLM_API_KEY}", models2)
        self.assertNotIn("tampered", models2)

    def test_create_mounts_main_gitdir_same_path(self):
        """Req: F187 同源锚——env/.git gitdir 指针→主仓 .git 同路径 rw 挂载；
        毒指针（无 .git 祖先）零追加。"""
        fake = self.tmp / "fakerepo" / ".git"
        admin = fake / "worktrees" / "ag-t"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(f"{self.env_dir}/.git\n",
                                      encoding="utf-8")
        (self.env_dir / ".git").write_text(f"gitdir: {admin}\n",
                                           encoding="utf-8")
        self.pi.create(str(self.env_dir), "boot")
        mounts = self._mounts()
        self.assertIn(f"{fake}:{fake}", mounts)
        # 毒指针：无 .git 命名祖先 →零追加
        (self.env_dir / ".git").write_text(
            "gitdir: /var/run/docker.sock\n", encoding="utf-8")
        self.pi.create(str(self.env_dir), "boot2")
        self.assertEqual(len(self._mounts()), 8)  # 基础 8 挂载（含四钉）

    def _mounts(self):
        argv = self.proc_holder["proc"].argv
        return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]

    def test_inject_idle_prompt_busy_steer(self):
        """注入映射（任务页定则）：idle→prompt（唤醒起回合）；busy→steer
        （排队）；三通道同 wire；未知 sid False；prompt 拒＝死会话 False。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        proc = self._proc()
        proc.server.requests.clear()
        self.assertTrue(self.pi.inject(sid, "wake1"))
        self.assertTrue(self.pi.inject_notify(sid, "notify1"))
        self.assertTrue(self.pi.inject_silent(sid, "silent1"))
        frames = [p for t, p in proc.server.requests if t == "prompt"]
        self.assertEqual([f["message"] for f in frames],
                         ["wake1", "notify1", "silent1"])
        # busy 期：get_state.isStreaming→steer（pi 1.7.0 实证口径）
        proc.server.requests.clear()
        proc.server.streaming = True
        self.assertTrue(self.pi.inject(sid, "steer1"))
        self.assertEqual([t for t, _ in proc.server.requests],
                         ["get_state", "steer"])
        # 未知会话
        self.assertFalse(self.pi.inject("01nobody", "x"))
        # prompt 拒（success:false）＝死会话口径（idle 面：prompt 通道）
        proc.server.requests.clear()
        proc.server.streaming = False
        proc.server.prompt_error = "prompt during streaming requires streamingBehavior"
        self.assertFalse(self.pi.inject(sid, "y"))

    def test_alive_session_busy_projection(self):
        """F28 busy 口径：get_state.isStreaming 实况→time 域投影
        （busy＝updated>idle；流歇＝updated≤idle）；进程死→None。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        self.assertTrue(self.pi.alive(sid))
        proc = self._proc()
        proc.server.streaming = True
        s = self.pi.session(sid)
        self.assertGreater(s["time"]["updated"], s["time"]["idle"])  # busy
        self.assertEqual(s["id"], sid)
        self.assertEqual(s["status"], "running")
        proc.server.streaming = False
        proc.server.emit({"type": "agent_settled", "aborted": False})
        self._wait_for(lambda: (self.pi.session(sid) or {}).get(
            "time", {}).get("idle", 0) > 0)
        s = self.pi.session(sid)
        self.assertLessEqual(s["time"]["updated"], s["time"]["idle"])
        self.assertEqual(s["status"], "idle")
        proc.terminate()
        self.assertFalse(self.pi.alive(sid))
        self.assertIsNone(self.pi.session(sid))  # 进程死＝会话死

    @staticmethod
    def _wait_for(pred, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pred():
                return
            time.sleep(0.01)
        raise AssertionError("等待适配器消费事件超时")

    def test_messages_and_last_message_projection(self):
        """get_messages→Oc 投影（F52/F57 消费面）：user/assistant/toolResult；
        assistant 带 tokens 域；非对话面（system）跳过。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        srv = self._proc().server
        srv.messages = [
            {"role": "system", "content": "", "timestamp": 1},
            {"role": "user", "content": "收到指令", "timestamp": 1000},
            {"role": "assistant", "content": [
                {"type": "text", "text": "答复"},
                {"type": "toolCall", "id": "c1", "name": "bash",
                 "arguments": {}}],
             "usage": {"input": 10, "output": 5, "cacheRead": 2,
                       "cacheWrite": 1, "totalTokens": 18},
             "timestamp": 2000},
            {"role": "toolResult", "toolCallId": "c1", "toolName": "bash",
             "content": [{"type": "text", "text": "ok"}],
             "isError": False, "timestamp": 3000},
        ]
        msgs = self.pi.messages(sid)
        self.assertEqual([m["type"] for m in msgs],
                         ["user", "assistant", "tool"])
        self.assertEqual(msgs[0]["content"][0]["text"], "收到指令")
        self.assertEqual(msgs[1]["content"][0]["text"], "答复")
        self.assertEqual(msgs[1]["content"][1],
                         {"type": "tool", "name": "bash"})
        self.assertEqual(msgs[1]["tokens"],
                         {"input": 10, "output": 5, "reasoning": None,
                          "cache": {"read": 2, "write": 1}})
        self.assertEqual(msgs[2]["content"][0]["name"], "bash")
        last = self.pi.last_message(sid)
        self.assertEqual(last["type"], "tool")
        self.assertEqual(last["time"]["created"], 3000)

    def test_last_assistant_text(self):
        sid = self.pi.create(str(self.env_dir), "boot")
        srv = self._proc().server
        self.assertIsNone(self.pi.last_assistant_text(sid))
        srv.last_text = "终答文本"
        self.assertEqual(self.pi.last_assistant_text(sid), "终答文本")

    def test_extension_ui_request_auto_answered(self):
        """V6 锚：UI 转发即答防回合僵死——confirm→deny-first。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        proc = self._proc()
        proc.server.emit({"type": "extension_ui_request", "id": "ui-1",
                          "method": "confirm", "title": "确认"})
        self._wait_for(lambda: any(
            t == "extension_ui_response" for t, _ in proc.server.requests))
        resp = next(p for t, p in proc.server.requests
                    if t == "extension_ui_response")
        self.assertEqual(resp, {"type": "extension_ui_response",
                                "confirmed": False})
        self.assertEqual(proc.server.ui_responses, [
            {"type": "extension_ui_response", "id": "ui-1",
             "confirmed": False}])  # id 透传＋deny-first

    def test_create_rpc_error_rolls_back(self):
        def bad_spawn(argv, **kw):
            proc = _FakeProc(argv, **kw)
            proc.server.prompt_error = "boom"  # 就绪后首 prompt 拒
            self.proc_holder["proc"] = proc
            return proc
        self.pi._spawn = bad_spawn
        with self.assertRaises(PiUnavailable):
            self.pi.create(str(self.env_dir), "boot")
        self.assertTrue(self._proc().terminated)  # 失败即回收

    def test_create_early_exit_rolls_back(self):
        def dead_spawn(argv, **kw):
            proc = _FakeProc(argv, **kw)
            proc._alive = False  # 进程早退（poll 非空）
            self.proc_holder["proc"] = proc
            return proc
        self.pi._spawn = dead_spawn
        with self.assertRaises(PiUnavailable):
            self.pi.create(str(self.env_dir), "boot")
        # 早退进程无 terminate 面（已死）：契约＝失败零注册
        with self.pi._lock:
            self.assertEqual(self.pi._workers, {})

    def test_shape_drift_frames_never_kill_reader(self):
        """B/C 册回归锚（dsh W2 同款）：worker 回帧是半可信输入——不可
        哈希 id/bool id/非整型 id/非 dict data 一律忽略或归 None，单帧
        异常只丢帧不杀读线程（读线程死＝活进程僵尸态）。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        proc = self._proc()
        srv = proc.server
        # 坏 id 三形（dict/bool/str）——无 TypeError、无 pending 误配
        srv.emit({"type": "response", "id": {"x": 1}, "success": True,
                  "data": {}})
        srv.emit({"type": "response", "id": True, "success": True,
                  "data": {}})
        srv.emit({"type": "response", "id": "drv_9", "success": True,
                  "data": {}})
        # 非 dict data（success 应答）——归 None，消费面 or {} 兜底
        srv.data_override = "booms"
        s = self.pi.session(sid)
        self.assertIsNotNone(s)  # 不抛 AttributeError
        self.assertLessEqual(s["time"]["updated"], s["time"]["idle"])
        srv.data_override = None
        # 读线程仍活：事件入账＋注入通道照常
        srv.emit({"type": "agent_settled", "aborted": False})
        self._wait_for(lambda: (self.pi.session(sid) or {}).get(
            "time", {}).get("idle", 0) > 0)
        proc.server.requests.clear()
        self.assertTrue(self.pi.inject(sid, "still-alive"))

    def test_message_timestamp_infinite_falls_back(self):
        """B 册回归锚：timestamp 1e400→inf/NaN 入 int 抛异常——归 now 回退。"""
        sid = self.pi.create(str(self.env_dir), "boot")
        srv = self._proc().server
        srv.messages = [
            json.loads('{"role": "user", "content": "x", "timestamp": 1e400}'),
            json.loads('{"role": "user", "content": "y", "timestamp": NaN}'),
        ]
        msgs = self.pi.messages(sid)
        self.assertEqual([m["content"][0]["text"] for m in msgs], ["x", "y"])
        for m in msgs:
            self.assertGreater(m["time"]["created"], 0)  # 回退 now 非 None

    def test_close_terminates_workers(self):
        sid = self.pi.create(str(self.env_dir), "boot")
        proc = self._proc()
        self.pi.close()
        self.assertFalse(self.pi.has(sid))
        self.assertTrue(proc.terminated)

    def test_missing_key_or_env_rejected(self):
        os.environ.pop("GLM_API_KEY", None)
        with self.assertRaises(PiUnavailable):
            self.pi.create(str(self.env_dir), "boot")
        os.environ["GLM_API_KEY"] = "test-key"
        with self.assertRaises(PiUnavailable):
            self.pi.create(str(self.tmp / "nope"), "boot")
        with self.assertRaises(PiUnavailable):  # 坏 model 形
            self.pi.create(str(self.env_dir), "boot", model="nodash")


# ---- B 段：HarnessRouter（pi 路由） ----

class _OcLike:
    def __init__(self):
        self.created, self.injects = [], []

    def create(self, env, boot, title=None, model=None):
        self.created.append((env, boot, title, model))
        return "ses-oc1"

    def inject(self, sid, text, model=None):
        self.injects.append((sid, text, model))
        return True

    def inject_silent(self, sid, text):
        self.injects.append((sid, text, "silent"))
        return True

    def inject_notify(self, sid, text):
        self.injects.append((sid, text, "notify"))
        return True

    def alive(self, sid):
        return sid == "ses-oc1"

    def session(self, sid):
        return {"id": sid} if sid == "ses-oc1" else None

    def last_message(self, sid):
        return None

    def messages(self, sid):
        return []

    def probe(self):
        return {"ok": True, "oc_version": "v"}

    def models(self):
        return ["p/m"]


class _PiLike:
    """pi 桩：注册表语义（has）＋调用记录。"""

    def __init__(self, sid="01pi-1"):
        self.sid = sid
        self.created, self.injects = [], []

    def has(self, sid):
        return sid == self.sid

    def create(self, env, boot, title=None, model=None):
        self.created.append((env, boot, title, model))
        return self.sid

    def inject(self, sid, text, model=None):
        self.injects.append(("inject", sid, text))
        return True

    def inject_silent(self, sid, text):
        self.injects.append(("silent", sid, text))
        return True

    def inject_notify(self, sid, text):
        self.injects.append(("notify", sid, text))
        return True

    def alive(self, sid):
        return sid == self.sid

    def session(self, sid):
        return {"id": sid, "pi": True} if sid == self.sid else None

    def last_message(self, sid):
        return None

    def messages(self, sid):
        return []


class TestHarnessRouterPi(unittest.TestCase):
    """B 段：harness/sid 双路由（Req: F191 F2 前件）。"""

    def test_create_routes_by_harness(self):
        oc, pi = _OcLike(), _PiLike()
        dsh = _PiLike(sid="session-d1")
        r = HarnessRouter(oc, dsh, pi)
        self.assertEqual(r.create("/e", "b1", harness="pi"), "01pi-1")
        self.assertEqual(pi.created, [("/e", "b1", None, None)])
        self.assertEqual(r.create("/e", "b2", harness="dsh"), "session-d1")
        self.assertEqual(r.create("/e", "b3"), "ses-oc1")
        self.assertEqual(oc.created, [("/e", "b3", None, None)])

    def test_create_pi_without_adapter_rejected(self):
        r = HarnessRouter(_OcLike(), None, None)
        with self.assertRaises(PiUnavailable):
            r.create("/e", "b", harness="pi")

    def test_sid_routing_for_inject_and_probes(self):
        oc, pi = _OcLike(), _PiLike()
        r = HarnessRouter(oc, None, pi)
        self.assertTrue(r.inject("01pi-1", "hi"))
        self.assertEqual(pi.injects, [("inject", "01pi-1", "hi")])
        self.assertEqual(oc.injects, [])
        r.inject_silent("ses-oc1", "s")
        r.inject_notify("ses-oc1", "n")
        self.assertEqual([i[2] for i in oc.injects], ["silent", "notify"])
        self.assertTrue(r.alive("01pi-1"))
        self.assertEqual(r.session("01pi-1")["pi"], True)
        self.assertEqual(r.session("ses-oc1"), {"id": "ses-oc1"})
        # probe/models 恒走 oc（doctor 面口径不变）
        self.assertEqual(r.probe()["oc_version"], "v")
        self.assertEqual(r.models(), ["p/m"])


# ---- C 段：dispatch 分流双代（harness=pi） ----

class TestV2HarnessRoutingPi(unittest.TestCase):
    """v2 真栈（assemble＋httpd＋StubOpencode＋FakePi 桩）。

    断言面（Req: F191 F2）：task_create harness=pi 值域/继承/显式拒、
    dispatch 路由、/cred_for_sid env_dir 容器路径映射。"""

    def setUp(self):
        import shutil
        import tempfile
        import tests.stub_opencode as stub_mod
        from agorad.main import assemble
        from agorad.transport.httpd import make_server
        self.tmp = Path(tempfile.mkdtemp(prefix="pi-v2-t-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.stub = stub_mod.StubOpencode()
        self.stub.start()
        self.pifake = _PiLike()
        self.app = assemble(self.home, oc_url=self.stub.base_url,
                            pi=self.pifake)
        self.token = self.app.auth.issue("main", "root")
        self.httpd = make_server(self.app)
        threading.Thread(target=self.httpd.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.repo = self.tmp / "repo"
        self._git_init(self.repo)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.stub.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _git_init(path):
        import subprocess
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path,
                       check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=path,
                       check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=path,
                       check=True)
        (path / "base.txt").write_text("base", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=path,
                       check=True)

    def _call(self, path, body, token=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/{path}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "X-Agora-Token": token or self.token}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def _mk_task(self, goal="g", **extra):
        body = {"goal": goal, "project_dir": str(self.repo),
                "verify_cmd": "true", **extra}
        st, r = self._call("task_create", body)
        self.assertEqual(st, 200, r)
        return r["task"]

    def test_task_create_harness_value_domain(self):
        tid = self._mk_task(harness="pi")
        self.assertEqual(self.app.state.get(tid).get("harness"), "pi")
        tid2 = self._mk_task()
        self.assertEqual(self.app.state.get(tid2).get("harness"), None)
        st, r = self._call("task_create", {
            "goal": "g", "project_dir": str(self.repo),
            "harness": "carrier_pigeon"})
        self.assertEqual(st, 403, r)  # 值域拒
        self.assertIn("harness", r["error"])

    def test_dispatch_routes_to_pi_and_cred_env_dir(self):
        tid = self._mk_task(harness="pi")
        self.pifake.created.clear()
        st, r = self._call("task_dispatch", {"task": tid})
        self.assertEqual(st, 200, r)
        self.assertEqual(len(self.pifake.created), 1)
        env, boot, title, model = self.pifake.created[0]
        self.assertEqual(env, self.app.state.get(tid)["env_dir"])
        self.assertIn(tid, boot)  # boot 信封含任务身份
        row = self.app.state.get(tid)
        self.assertEqual(row["worker_sid"], "01pi-1")  # pi 会话 id 记账
        self.assertEqual(row["state"], "dispatched")
        # dispatch 后凭据直投：路由到 pi（worker_sid 命中注册表）
        self.assertTrue(any(i[1] == "01pi-1" for i in self.pifake.injects))
        # /cred_for_sid：pi 任务 env_dir＝容器挂载位（shim 路径域）
        st, r = self._call("cred_for_sid", {"sid": "01pi-1"})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["env_dir"], "/work/task-env")
        self.assertEqual(r["tid"], tid)

    def test_cred_for_sid_opencode_env_dir_unchanged(self):
        tid = self._mk_task()
        st, r = self._call("task_dispatch", {"task": tid})
        self.assertEqual(st, 200, r)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, r = self._call("cred_for_sid", {"sid": wsid})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["env_dir"],
                         self.app.state.get(tid)["env_dir"])  # 主机路径

    def _worker_token(self, tid):
        return json.loads(
            (self.home / "credentials" / f"{tid}.token").read_text(
                encoding="utf-8"))["token"]

    def test_worker_harness_inheritance_and_rejection(self):
        tid = self._mk_task(harness="pi")
        st, r = self._call("task_dispatch", {"task": tid})
        self.assertEqual(st, 200, r)
        wtok = self._worker_token(tid)
        # 显式传 harness＝拒（F37 同权：model/deliverable 口径）
        st, r = self._call("task_create", {
            "goal": "child", "harness": "opencode"}, token=wtok)
        self.assertEqual(st, 403, r)
        # 缺省＝继承父任务 harness（pi）
        st, r = self._call("task_create", {"goal": "child"}, token=wtok)
        self.assertEqual(st, 200, r)
        child = r["task"]
        self.assertEqual(self.app.state.get(child).get("harness"), "pi")


class TestV3HarnessRoutingPi(unittest.TestCase):
    """v3 tasksvc（桩件直构）：nested DTO harness=pi／worker 继承与拒／路由。"""

    def setUp(self):
        import shutil
        import tempfile
        from agorad.storage import Storage
        from agorad.tasksvc import TaskService
        from tests.test_v3_task_service import GitxStub, OcStub
        self.tmp = Path(tempfile.mkdtemp(prefix="pi-v3-t-"))
        self.storage = Storage(self.tmp / "agora.db")
        self.gitx = GitxStub()
        self.oc = OcStub()
        self.pifake = _PiLike()
        self.router = HarnessRouter(self.oc, None, self.pifake)
        self.svc = TaskService(self.storage, self.gitx, self.router,
                               home=str(self.tmp))

    def tearDown(self):
        self.storage.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _spec(self, goal="g", harness=None, worker=False):
        execution = {"model": None, "after": None, "req_id": None,
                     "project_dir": "/repo", "client_key": None,
                     "quick": None}
        if harness is not None:
            execution["harness"] = harness
        nested = {
            "goal": goal, "title": None,
            "execution": execution,
            "verify": {"cmd": None if worker else "true",
                       "review_cmd": None, "verify_pending": None,
                       "verify_base_exempt": None, "timeout": None},
            "delivery": {"deliverable": None, "target_branch": None}}
        return nested

    def test_create_and_dispatch_route_to_pi(self):
        tid = self.svc.create("disp", "dispatcher", self._spec(harness="pi"))
        t = self.storage.get_task(tid)
        self.assertEqual(t.harness, "pi")
        self.pifake.created.clear()
        self.svc.dispatch(tid, "disp", "dispatcher")
        self.assertEqual(len(self.pifake.created), 1)
        t = self.storage.get_task(tid)
        self.assertEqual(t.worker_sid, "01pi-1")
        self.assertEqual(t.state, "dispatched")
        self.assertEqual(self.oc.created, [])  # opencode 面零触碰

    def test_default_harness_is_opencode(self):
        tid = self.svc.create("disp", "dispatcher", self._spec())
        self.assertEqual(self.storage.get_task(tid).harness, "opencode")
        self.svc.dispatch(tid, "disp", "dispatcher")
        self.assertEqual(len(self.oc.created), 1)  # 路由到 oc
        self.assertEqual(self.pifake.created, [])

    def test_worker_inherits_and_explicit_rejected(self):
        tid = self.svc.create("disp", "dispatcher", self._spec(harness="pi"))
        self.svc.dispatch(tid, "disp", "dispatcher")
        from agorad.contracts import ContractError
        spec = self._spec(goal="child", harness="opencode", worker=True)
        with self.assertRaises(ContractError) as cm:
            self.svc.create("01pi-1", "worker", spec)
        self.assertIn("harness", cm.exception.message)
        child = self.svc.create("01pi-1", "worker",
                                self._spec(goal="c2", worker=True))
        self.assertEqual(self.storage.get_task(child).harness, "pi")


if __name__ == "__main__":
    unittest.main()
