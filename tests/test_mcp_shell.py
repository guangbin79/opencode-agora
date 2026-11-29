"""T1 MCP 壳契约：stdio newline-JSON-RPC ↔ 真 agorad（make_server）全链。

壳＝薄代理零逻辑（sleep 例外，壳层本地休眠不走 HTTP）：12 工具根级路由 POST /<name>、_token 剥除→X-Agora-Token、
HTTP 错误档→JSON-RPC 负数区 code（message 服务原文）；未知工具/缺牌壳内
直错（不打服务）。夹具形态同 test_transport_httpd（假 gitx/锚/runner＋
StubOpencode，root 牌 sid=main）。
Req: F213 A 类锚 v3 面吸收（Task 0 §3.2 条6）：V3StackShellTest 经
V3Stack（git 后端）＋serverv3 legacy 根路由驱动同套壳契约——F214 删
v2/SQLite 后本文件存续的等价锚；v2 段（McpShellTest 族）按删除保护
清单保护至 F214。
"""
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

import agora_mcp
from agorad import compose, serverv3
from agorad.access.oc import Oc
from agorad.main import assemble
from agorad.transport.httpd import _TOOLS, make_server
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


class McpShellTest(unittest.TestCase):
    """真 agorad 夹具：壳经 AGORAD_URL 指向 make_server 端口。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._saved = {k: os.environ.get(k) for k in ("AGORAD_URL", "AGORA_HOME")}
        self.stub = StubOpencode()
        self.stub.start()
        self.app = assemble(self.tmp, oc_url=self.stub.base_url,
                            gitx=FakeGitx(),
                            read_anchor=lambda env: {"head": "abc123",
                                                     "clean": True},
                            runner=ok_runner)
        self.root = self.app.auth.issue("main", "root")
        self.httpd = make_server(self.app)
        threading.Thread(target=self.httpd.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()
        os.environ["AGORAD_URL"] = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.stub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---- 夹具 ----

    def rpc(self, method, params=None, rid=1):
        req = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            req["params"] = params
        resp = agora_mcp.handle(req)
        self.assertIsNotNone(resp)
        return resp

    def call_tool(self, name, arguments, rid=1):
        return self.rpc("tools/call", {"name": name, "arguments": arguments}, rid)

    def result_of(self, resp):
        return json.loads(resp["result"]["content"][0]["text"])


class TestHandshakeAndList(McpShellTest):
    def test_initialize_echoes_client_protocol_version(self):  # Req: F2
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertEqual(r["result"]["serverInfo"]["name"], "agora")

    def test_initialize_defaults_version_when_absent(self):  # Req: F2
        r = self.rpc("initialize", {})
        self.assertEqual(r["result"]["protocolVersion"],
                         agora_mcp.PROTOCOL_VERSION)

    def test_tools_list_exactly_11_matching_httpd_routes(self):  # Req: F2
        names = [t["name"] for t in self.rpc("tools/list")["result"]["tools"]]
        self.assertEqual(len(names), 17)  # 16 服务端 + 1 壳层本地 sleep（Req: F124 增 task_wait；Req: F190 增 marks）
        self.assertEqual(set(names) - {"sleep"}, set(_TOOLS))  # 服务端五族与 httpd 同集；sleep＝壳层本地
        for t in self.rpc("tools/list")["result"]["tools"]:
            self.assertTrue(t.get("description"))
            self.assertEqual(t["inputSchema"]["type"], "object")

    def test_wiki_write_param_is_text_per_httpd(self):  # Req: F2
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(schema["wiki_write"]["inputSchema"]["required"],
                         ["path", "text"])  # httpd 实参名 text（非 plan 的 content）
        self.assertEqual(schema["post"]["inputSchema"]["required"],
                         ["kind", "body"])  # F22：kind=peer 无 task（其余缺 task 服务侧 400）
        self.assertEqual(schema["task_create"]["inputSchema"]["properties"]
                         ["target_branch"]["type"], "string")  # gt-132747 外部工作流
        self.assertEqual(schema["task_create"]["inputSchema"]["properties"]
                         ["req_id"]["type"], "string")  # F34 req 编号服务端发放

    def test_notification_silent_parse_error_reported(self):  # Req: F2
        out = io.StringIO()
        agora_mcp.serve(io.StringIO(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"), out)
        self.assertEqual(out.getvalue(), "")  # 通知不应答
        out = io.StringIO()
        agora_mcp.serve(io.StringIO("{broken json\n"), out)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], -32700)


class TestSchemaContract(McpShellTest):
    """F13 参数契约硬化：kind 枚举/body sha 契约/角色可用性标注进 schema。"""

    def test_post_kind_enum_and_body_sha_contract(self):  # Req: F13
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        props = schema["post"]["inputSchema"]["properties"]
        self.assertEqual(props["kind"]["enum"],
                         ["note", "question", "answer", "done", "verify",
                          "verify_reject", "peer"])  # F22 追加 peer 留言面
        self.assertIn("40 位", props["body"]["description"])  # done＝纯 sha 契约

    def test_task_create_after_describes_b7_chain(self):  # Req: F13
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        desc = schema["task_create"]["inputSchema"]["properties"]["after"]["description"]
        self.assertIn("前驱任务 id", desc)
        self.assertIn("B7", desc)

    def test_task_create_deliverable_enum_and_passthrough(self):  # Req: F89
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        prop = schema["task_create"]["inputSchema"]["properties"]["deliverable"]
        self.assertEqual((prop["type"], prop["enum"]),
                         ("string", ["out_of_band", "external_branch"]))  # Req: F94
        r = self.call_tool("task_create", {"_token": self.root, "goal": "评审-only",
                                           "project_dir": "/repo",
                                           "deliverable": "out_of_band"})
        tid = self.result_of(r)["task"]
        self.assertEqual(self.app.state.get(tid)["deliverable"], "out_of_band")

    def test_task_create_deliverable_external_branch_passthrough(self):  # Req: F94
        r = self.call_tool("task_create", {"_token": self.root, "goal": "外支交付",
                                           "project_dir": "/repo",
                                           "deliverable": "external_branch"})
        tid = self.result_of(r)["task"]
        t = self.app.state.get(tid)
        self.assertEqual(t["deliverable"], "external_branch")
        self.assertEqual(t["delivery"]["mode"], "external_branch")  # 投影随建单入行
        self.assertEqual(t["target_branch"], "main")  # MCP→HTTP→task 建单钉支全链

    def test_task_create_client_key_schema_and_passthrough(self):  # Req: F95
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        prop = schema["task_create"]["inputSchema"]["properties"]["client_key"]
        self.assertEqual(prop["type"], "string")
        self.assertIn("幂等", prop["description"])  # 幂等语义入 schema
        self.assertIn("冲突", prop["description"])  # 载荷冲突行为入 schema
        args = {"_token": self.root, "goal": "重试建单", "project_dir": "/repo",
                "verify_cmd": "true", "client_key": "issue-1"}
        tid = self.result_of(self.call_tool("task_create", args))["task"]
        again = self.result_of(self.call_tool("task_create", args))["task"]
        self.assertEqual(again, tid)  # MCP→HTTP→task 全链幂等

    def test_task_timeout_schema_described(self):  # Req: F51
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        tc = schema["task_create"]["inputSchema"]["properties"]["timeout"]
        self.assertEqual(tc["type"], "integer")
        self.assertIn("正整数秒", tc["description"])
        self.assertIn("AGORA_VERIFY_TIMEOUT", tc["description"])
        self.assertIn("worker", tc["description"])  # 写权限与 verify_cmd 同权标注
        tu = schema["task_update"]["inputSchema"]["properties"]["timeout"]
        self.assertEqual(tu["type"], "integer")
        self.assertIn("正整数秒", tu["description"])

    def test_worker_availability_marked_in_descriptions(self):  # Req: F13/F30/F37
        descs = {t["name"]: t["description"] for t in
                 self.rpc("tools/list")["result"]["tools"]}
        self.assertIn("worker 仅限己建子任务", descs["task_cancel"])
        self.assertIn("全局 worker 角色永拒", descs["task_update"])  # F37 验收录回
        for name in ("board", "doctor"):
            self.assertIn("worker 不可用", descs[name])
        self.assertIn("仅 root", descs["enforce"])


class TestPassthrough(McpShellTest):
    def test_task_create_passes_token_via_header(self):  # Req: F2
        r = self.call_tool("task_create", {"_token": self.root, "goal": "g",
                                           "project_dir": "/repo"})
        tid = self.result_of(r)["task"]
        self.assertEqual(self.app.state.get(tid)["goal"], "g")  # 服务真落库

    def test_sid_argument_binds_main_and_stripped(self):  # Req: F4（R25-A）
        r = self.call_tool("task_create", {"_token": self.root, "_sid": "ses-mcp",
                                           "goal": "g", "project_dir": "/repo"})
        self.assertIn("result", r)
        tid = self.result_of(r)["task"]
        self.assertEqual(self.app.main_sid, "ses-mcp")  # 壳透传 X-Agora-Sid→绑定
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "ses-mcp")

    def test_bad_token_gets_server_401_not_shell(self):  # Req: F2
        r = self.call_tool("task_create", {"_token": "junk", "goal": "g",
                                           "project_dir": "/repo"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[401])
        self.assertIn("无牌", r["error"]["message"])  # 服务原文——差分自证头已透传

    def test_dispatch_roundtrip_result_shape(self):  # Req: F3
        r = self.call_tool("task_create", {"_token": self.root, "goal": "g",
                                           "project_dir": "/repo"})
        tid = self.result_of(r)["task"]
        self.call_tool("task_update", {"_token": self.root, "task": tid,
                                       "verify_cmd": "true"})
        r = self.call_tool("task_dispatch", {"_token": self.root, "task": tid})
        payload = self.result_of(r)
        self.assertEqual(payload, {"task": tid})
        self.assertNotIn("token", json.dumps(payload))  # 公共响应不带凭据

    def test_board_and_doctor_pass_through(self):  # Req: F3
        self.assertIn("buckets", self.result_of(
            self.call_tool("board", {"_token": self.root})))
        self.assertIn("age_rank", self.result_of(
            self.call_tool("doctor", {"_token": self.root})))


class TestErrorMapping(McpShellTest):
    def test_403_worker_enforce_denied(self):  # Req: F3
        wtok = self.app.auth.issue("w9", "worker")
        r = self.call_tool("enforce", {"_token": wtok, "on": False})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[403])
        self.assertIn("role=worker", r["error"]["message"])  # 服务原文透传
        self.assertTrue(self.app.auth.enforce_on())  # 旗标未被拨动

    def test_400_wiki_escape_and_missing_field(self):  # Req: F3
        r = self.call_tool("wiki_read", {"_token": self.root,
                                         "path": "../secret"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[400])
        r = self.call_tool("task_create", {"_token": self.root, "goal": "g"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[400])
        self.assertIn("缺字段", r["error"]["message"])

    def test_404_wiki_missing_file(self):  # Req: F3
        r = self.call_tool("wiki_read", {"_token": self.root,
                                         "path": "notes/none.md"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[404])

    def test_409_and_500_table_negative_distinct(self):  # Req: F3
        # 409（InvalidTransition）经壳工具面不可达（worker 开工迁移三态皆合法），
        # 500 为兜底档——两档映射表驱动直验；负数区且互异防串档。
        codes = agora_mcp.ERROR_CODES
        self.assertEqual(sorted(codes), [400, 401, 403, 404, 409, 500])
        self.assertTrue(all(v < 0 for v in codes.values()))
        self.assertEqual(len(set(codes.values())), 6)
        self.assertEqual(codes[409], -32009)
        self.assertEqual(codes[500], -32603)

    def test_unknown_tool_shell_error_not_404(self):  # Req: F3
        r = self.call_tool("merge", {"_token": self.root})
        self.assertEqual(r["error"]["code"], -32602)  # ≠ 404 档 -32004：壳内直错
        self.assertIn("merge", r["error"]["message"])

    def test_missing_token_shell_error_not_server_401(self):  # Req: F3
        r = self.call_tool("board", {})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[401])
        self.assertIn("_token", r["error"]["message"])  # 壳文案，非服务「无牌或牌无效」


class TestUrlDiscovery(McpShellTest):
    def test_service_json_port_used_when_no_env_url(self):  # Req: F3
        os.environ.pop("AGORAD_URL")
        os.environ["AGORA_HOME"] = str(self.tmp)
        sj = self.tmp / ".agora" / "service.json"
        sj.parent.mkdir(exist_ok=True)
        sj.write_text(json.dumps({"port": self.httpd.server_address[1]}),
                      encoding="utf-8")
        r = self.call_tool("doctor", {"_token": self.root})
        self.assertIn("age_rank", self.result_of(r))

    def test_service_json_missing_reports_unreachable(self):  # Req: F3
        os.environ.pop("AGORAD_URL")
        os.environ["AGORA_HOME"] = str(self.tmp / "absent")
        r = self.call_tool("doctor", {"_token": self.root})
        self.assertEqual(r["error"]["code"], -32000)
        self.assertIn("服务不可达", r["error"]["message"])

    def test_env_url_wins_over_service_json(self):  # Req: F3
        os.environ["AGORAD_URL"] = "http://127.0.0.1:1"  # 必连拒＝不可达档
        r = self.call_tool("doctor", {"_token": self.root})
        self.assertEqual(r["error"]["code"], -32000)


class TestTaskDeliverMcp(McpShellTest):
    """Req: F101 task_deliver MCP 面：schema 契约＋delivered/non_ff/失败全链透传。"""

    SHA_40 = "a1b2c3d4e5f6a7b8c9d0e1f2a3b2c3d4e5f6a9b0"

    def schema_of(self):
        return {t["name"]: t for t in
                self.rpc("tools/list")["result"]["tools"]}

    def seed_awaiting(self, tid, commit=None):
        st = self.app.state
        st.transition(tid, "dispatched")
        st.transition(tid, "running")
        st.transition(tid, "done", commit=commit or self.SHA_40)
        st.set_fields(tid, target_branch="issue/7-fix",
                      delivery={"mode": "external_branch",
                                "status": "awaiting_external",
                                "commit": commit or self.SHA_40,
                                "base": "b" * 40,
                                "target_branch": "issue/7-fix",
                                "attempt": 1,
                                "local_status": "not_required",
                                "error": None})

    def test_task_deliver_schema_contract(self):  # Req: F101
        td = self.schema_of()["task_deliver"]["inputSchema"]
        self.assertEqual(td["properties"]["outcome"]["enum"],
                         ["delivered", "non_ff", "failed"])
        self.assertEqual(td["required"], ["task", "outcome", "commit"])
        self.assertIn("40 位", td["properties"]["commit"]["description"])
        self.assertIn("non_ff", td["properties"]["base"]["description"])
        desc = self.schema_of()["task_deliver"]["description"]
        self.assertIn("awaiting_external", desc)

    def test_delivered_passthrough_closes(self):  # Req: F101
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "外支",
                            "project_dir": "/repo", "verify_cmd": "true",
                            "deliverable": "external_branch",
                            "target_branch": "issue/7-fix"}))["task"]
        self.seed_awaiting(tid)
        r = self.call_tool("task_deliver",
                           {"_token": self.root, "task": tid,
                            "outcome": "delivered",
                            "commit": self.SHA_40})
        self.assertEqual(self.result_of(r),
                         {"ok": True, "outcome": "delivered"})
        t = self.app.state.get(tid)
        self.assertEqual(t["state"], "closed")
        self.assertEqual(t["delivery"]["status"], "delivered")

    def test_non_ff_passthrough_diverged_terminal(self):  # Req: F110
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "外支2",
                            "project_dir": "/repo", "verify_cmd": "true",
                            "deliverable": "external_branch",
                            "target_branch": "issue/7-fix"}))["task"]
        self.seed_awaiting(tid)
        r = self.call_tool("task_deliver",
                           {"_token": self.root, "task": tid,
                            "outcome": "non_ff", "commit": self.SHA_40,
                            "base": "d" * 40})
        out = self.result_of(r)
        self.assertEqual((out["ok"], out["outcome"], out["error"]),
                         (True, "failed", "diverged"))
        self.assertNotIn("requeued", out)  # F110：确认点终局，不进门队列
        d = self.app.state.get(tid)["delivery"]
        self.assertEqual((d["status"], d["attempt"], d["commit"]),
                         ("failed", 1, self.SHA_40))

    def test_worker_denied_and_stale_rejected(self):  # Req: F101
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "外支3",
                            "project_dir": "/repo", "verify_cmd": "true",
                            "deliverable": "external_branch",
                            "target_branch": "issue/7-fix"}))["task"]
        self.seed_awaiting(tid)
        r = self.call_tool("task_deliver",
                           {"_token": "junk", "task": tid,
                            "outcome": "delivered", "commit": self.SHA_40})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[401])
        r = self.call_tool("task_deliver",
                           {"_token": self.root, "task": tid,
                            "outcome": "delivered", "commit": "e" * 40})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[403])
        self.assertIn("过期", r["error"]["message"])


class TestTaskWaitMcp(McpShellTest):
    """Req: F124 task_wait MCP 面：schema 契约＋全链透传＋worker 拒。"""

    def make_running(self):
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "g",
                            "project_dir": "/repo", "verify_cmd": "true"}))["task"]
        self.call_tool("task_dispatch", {"_token": self.root, "task": tid})
        wtok = self.app.auth.token_for(self.app.state.get(tid)["worker_sid"])
        self.call_tool("post", {"_token": wtok, "task": tid,
                                "kind": "note", "body": "开工"})
        self.assertEqual(self.app.state.get(tid)["state"], "running")
        return tid

    def test_schema_contract(self):  # Req: F124
        schema = {t["name"]: t for t in
                  self.rpc("tools/list")["result"]["tools"]}
        props = schema["task_wait"]["inputSchema"]["properties"]
        self.assertEqual(props["wait_on"]["type"], ["string", "null"])  # null＝清除（与服务端契约一致）
        self.assertEqual(schema["task_wait"]["inputSchema"]["required"],
                         ["task"])

    def test_full_chain_and_worker_rejected(self):  # Req: F124
        dep = self.make_running()
        tid = self.make_running()
        r = self.result_of(self.call_tool(
            "task_wait", {"_token": self.root, "task": tid, "wait_on": dep}))
        self.assertEqual(r, {"ok": True, "waiting_on": dep})
        self.assertEqual(self.app.state.get(tid)["waiting_on"], dep)
        wtok = self.app.auth.token_for(self.app.state.get(tid)["worker_sid"])
        resp = self.call_tool("task_wait",
                              {"_token": wtok, "task": tid, "wait_on": dep})
        self.assertEqual(resp["error"]["code"],
                         agora_mcp.ERROR_CODES[403])  # 403→-32003 透传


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
        tid = self.result_of(self.call_tool(
            "task_create", {"_token": self.root, "goal": "g",
                            "project_dir": "/repo", "verify_cmd": "true"}
        ))["task"]
        return tid

    def row(self, tid):
        t = self.stack.storage.get_task(tid)
        self.assertIsNotNone(t)
        return t

    def test_tools_list_17_and_schemas(self):  # Req: F213（v2 段同锚）
        tools = self.rpc("tools/list")["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(names), 17)  # 16 服务端＋壳层 sleep
        self.assertEqual(set(names) - {"sleep"}, set(_TOOLS))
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
        r = self.call_tool("task_create", {"_token": self.root, "goal": "g"})
        self.assertEqual(r["error"]["code"], agora_mcp.ERROR_CODES[400])
        self.assertIn("缺字段", r["error"]["message"])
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
                                           "project_dir": "/repo"})
        self.assertIn("result", r)
        tid = self.result_of(r)["task"]
        self.assertEqual(self.row(tid).dispatcher_sid, "ses-mcp")


if __name__ == "__main__":
    unittest.main()
