"""T1 MCP 壳契约：stdio newline-JSON-RPC ↔ 真 agorad（serverv3）全链。

壳＝薄代理零逻辑（sleep 例外，壳层本地休眠不走 HTTP）：v3/<name> 动态
路由、_token 剥除→X-Agora-Token、HTTP 错误档→JSON-RPC 负数区 code
（message 服务原文）；未知工具/缺牌壳内直错（不打服务）。
Req: F213/F218 A 类锚 v3 面：V3StackShellTest 经 V3Stack（git 唯一
后端）＋serverv3 legacy 根路由驱动壳契约——v2 段（McpShellTest 族，
make_server 静态 _TOOLS 面）已随 v2/SQLite 栈删除。
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

import agora_mcp
from agorad import compose, contracts, serverv3
from agorad.access.oc import Oc
from tests.stub_opencode import StubOpencode


def ok_runner(cwd, cmd, timeout=None, ceiling=None):
    return 0, "pass"


class FakeGitx:
    def __init__(self):
        self.ondisk = set()  # Req: F71 在盘模型——build_env 成功即记为存在

    def build_env(self, project_dir, tid, branch=None):
        env = f"/envs/{tid}"
        self.ondisk.add(env)
        return env

    def local_branch_sha(self, repo_dir, branch):  # Req: F100 本地权威定基
        return "c" * 40

    def is_ancestor(self, repo_dir, base, commit):  # Req: F110 non_ff 预判（缺省真分叉）
        return False

    def build_env_at(self, project_dir, tid, branch=None,
                     base_sha=None):  # Req: F100 委托同款 env 模型
        return self.build_env(project_dir, tid, branch)

    def env_on_disk(self, env_dir):  # Req: F71
        return env_dir in self.ondisk

    def head(self, repo_dir, branch=None):  # ag-1ae0f1：env 起点 base 捕获
        return "b" * 40

    def remove_env(self, env_dir):
        pass

    def materialize_checkout(self, tree_dir, source_dir):  # Req: ag-0d2daa
        return ""

    def symref(self, repo_dir):
        return "main"

    def check_branch(self, repo_dir, branch):  # Req: F101 外支建单信任边界
        pass

    def push(self, repo_dir, branch):
        return "none", ""

    def merge_ff(self, env_dir, target, branch=None):
        return "ok"

    def head(self, repo_dir, branch=None):
        return "aaa111"

    def touches_gate(self, env_dir, patterns, branch=None):
        return False

    def diff_check(self, env_dir, branch=None):
        return ""


class V3StackShellTest(unittest.TestCase):
    """Req: F213 A 类锚 v3 面吸收（§3.2 条6）：壳契约经 v3 栈（V3Stack
    git 后端＋serverv3 legacy 根路由）驱动——错误档映射/透传/发现面与
    v2 段同套断言（断言面经 stack.storage/board 而非 v2 app 内部）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._saved = {k: os.environ.get(k) for k in ("AGORAD_URL",
                                                      "AGORA_HOME")}
        self.stub = StubOpencode()
        self.stub.start()
        for sub in ("state", "state/messages", "wiki", ".agora",
                    "credentials"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.stack = compose.V3Stack(
            self.tmp, oc=Oc(self.stub.base_url), gitx=FakeGitx(),
            runner=ok_runner, backend="git",
            anchor_reader=lambda env: {"head": "abc123", "base": "bbb111",
                                       "clean": True})
        self.stack.start()
        self.root = (self.stack.root_token
                     or self.stack.auth.token_for("root"))
        self.serv = serverv3.make_server_v3(self.stack)
        threading.Thread(target=self.serv.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()
        os.environ["AGORAD_URL"] = (
            f"http://127.0.0.1:{self.serv.server_address[1]}")

    def tearDown(self):
        try:
            self.serv.shutdown()
            self.serv.server_close()
        finally:
            try:
                self.stack.close()
            finally:
                self.stub.stop()
                shutil.rmtree(self.tmp, ignore_errors=True)
                for k, v in self._saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def rpc(self, method, params=None, rid=1):
        req = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            req["params"] = params
        resp = agora_mcp.handle(req)
        self.assertIsNotNone(resp)
        return resp

    def call_tool(self, name, arguments, rid=1):
        return self.rpc("tools/call", {"name": name, "arguments": arguments},
                        rid)

    def result_of(self, resp):
        return json.loads(resp["result"]["content"][0]["text"])

    def mk(self):
        # Req: F218——恒 v3 路由：task_create 用 contracts 嵌套规范形
        # （tools/list 动态 schema 同形；v2 扁平面随静态壳删）
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "g",
                            "execution": {"project_dir": "/repo"},
                            "verify": {"cmd": "true"}}
        ))["task"]
        return tid

    def row(self, tid):
        t = self.stack.storage.get_task(tid)
        self.assertIsNotNone(t)
        return t

    def test_tools_list_catalog_and_schemas(self):  # Req: F213/F218
        tools = self.rpc("tools/list")["result"]["tools"]
        names = [t["name"] for t in tools]
        want = set(contracts.CATALOG) | set(contracts.LEGACY_TO_V3)
        self.assertEqual(set(names), want)  # 服务端 contracts 单源（v2 静态面已删）
        schema = {t["name"]: t for t in tools}
        self.assertEqual(schema["post"]["inputSchema"]["required"],
                         ["kind", "body"])
        self.assertEqual(schema["task_wait"]["inputSchema"]["required"],
                         ["task"])
        self.assertEqual(schema["task_wait"]["inputSchema"]["properties"]
                         ["wait_on"]["type"], ["string", "null"])

    def test_create_dispatch_roundtrip_and_board(self):  # Req: F213
        tid = self.mk()
        self.assertEqual(self.row(tid).goal, "g")  # 服务真落库（git 账本）
        self.call_tool("task_dispatch", {"_token": self.root, "task": tid})
        self.assertEqual(self.row(tid).state, "dispatched")
        r = self.call_tool("board", {"_token": self.root})
        self.assertIn("buckets", self.result_of(r))
        self.assertIn("age_rank", self.result_of(
            self.call_tool("doctor", {"_token": self.root})))

    def test_bad_token_401_with_server_message(self):  # Req: F213
        r = self.call_tool("task_create", {"_token": "junk", "goal": "g",
                                           "project_dir": "/repo"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[401])
        self.assertIn("无牌", r["error"]["message"])

    def test_error_tiers_400_403_404(self):  # Req: F213（错误档映射核心）
        r = self.call_tool("wiki_read", {"_token": self.root,
                                         "path": "../secret"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[400])
        r = self.call_tool("task_create", {"_token": self.root, "goal": 123})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[400])
        self.assertIn("goal", r["error"]["message"])
        r = self.call_tool("wiki_read", {"_token": self.root,
                                         "path": "notes/none.md"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[404])
        tid = self.mk()  # v3 worker 牌须携带签发任务（authsvc 口径）
        wtok, _ = self.stack.auth.issue("ses-w9", "worker", task_id=tid)
        r = self.call_tool("enforce", {"_token": wtok, "on": False})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[403])
        self.assertIn("role=worker", r["error"]["message"])
        self.assertTrue(self.stack.enforce_on())  # 旗标未被拨动

    def test_unknown_tool_and_missing_token_shell_errors(self):  # Req: F213
        r = self.call_tool("merge", {"_token": self.root})
        self.assertEqual(r["error"]["code"], -32602)  # 壳内直错≠404 档
        r = self.call_tool("board", {})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[401])
        self.assertIn("_token", r["error"]["message"])

    def test_service_json_discovery_on_v3(self):  # Req: F213（发现面）
        os.environ.pop("AGORAD_URL", None)
        os.environ["AGORA_HOME"] = str(self.tmp)
        r = self.call_tool("doctor", {"_token": self.root})
        self.assertIn("age_rank", self.result_of(r))

    def test_task_wait_passthrough_and_worker_denied(self):  # Req: F124
        dep = self.mk()
        self.call_tool("task_dispatch", {"_token": self.root, "task": dep})
        self._worker_note(dep)
        tid = self.mk()
        self.call_tool("task_dispatch", {"_token": self.root, "task": tid})
        self._worker_note(tid)
        r = self.result_of(self.call_tool(
            "task_wait", {"_token": self.root, "task": tid, "wait_on": dep}))
        self.assertEqual(r, {"ok": True, "waiting_on": dep})
        self.assertEqual(self.row(tid).waiting_on, dep)
        wtok = self.stack.storage.get_credential(
            self.row(tid).worker_sid).token
        resp = self.call_tool(
            "task_wait", {"_token": wtok, "task": tid, "wait_on": dep})
        self.assertEqual(resp["error"]["code"],
                         agora_mcp.ERROR_CODES[403])  # 403→-32003 透传

    def _worker_note(self, tid):  # F124：受控等待仅 running——worker 开工面
        cred = self.stack.storage.get_credential(self.row(tid).worker_sid)
        self.assertIsNotNone(cred)  # dispatch 已签发（authsvc 缓存须 reload
        wtok = cred.token  # ——测试直读 storage 免序依赖）
        self.call_tool("post", {"_token": wtok, "task": tid,
                                "kind": "note", "body": "开工"})
        self.assertEqual(self.row(tid).state, "running")

    def test_sid_argument_binds_dispatcher(self):  # Req: F4（R25-A v3 面）
        r = self.call_tool("task_create", {"_token": self.root,
                                           "_sid": "ses-mcp",
                                           "goal": "g",
                                           "execution": {"project_dir":
                                                         "/repo"}})
        self.assertIn("result", r)
        tid = self.result_of(r)["task"]
        self.assertEqual(self.row(tid).dispatcher_sid, "ses-mcp")


if __name__ == "__main__":
    unittest.main()
