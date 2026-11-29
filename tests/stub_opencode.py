"""可脚本化的 opencode v2 API 本地 HTTP stub（单测线程内用，e2e 亦可作进程跑）。

形状对账自真 opencode v2.1.4（T5 探针 tests/e2e/oc_probe.ts，/tmp/opencode/oc-probe.json）：
- 全路径挂 /api 前缀；POST /session {}→{data:{id}}（多余字段忽略）；move 绑目录→204；
- prompt {text}→{data:{delivery:"steer"}}，busy 排队按序（stub 恒收）；未知/已删 sid→404
  SessionNotFoundError；synthetic {text,resume}→204（ag-3016f1：记 (text,resume) 于
  sessions[sid]["synthetics"]，404/400 判定同 prompt）；GET /session/{sid}→{data:{id,location,time:{created,updated,idle}}}
  （F28：sessions[sid]["busy"]=True ⇒ updated>idle＝回合进行中）；GET /session/active→{data:{}}
  （idle 不在 map）；GET /info→{version,...}（真服务无 /health）；
  GET /session/{sid}/message→{data:[...]}（F52 消息面：sessions[sid]["messages"] 脚本化，空缺省 []）；
  GET /agent→{location, data:[...]} 信封（F56 热修二真机形状：agents 拨杆＝data 列表，模型键
  id）、GET /config→顶层裸数组（F56 热修真机形状：config_docs 拨杆＝config 文档列表，缺省
  model＋policies 白名单）。
脚本化接口＝StubOpencode 实例：create 注册会话、kill() 即删（死＝GET/prompt 404）、
sessions[sid]["injects"] 记录注入序、sessions[sid]["busy"] 拨 busy 探测面、stop() 停机；
password 拨密码面（None＝不校验；拨定后 Basic 错凭据一律 401——凭据轮换自愈测试面）。
作进程跑：`python3 tests/stub_opencode.py`（stdout 打印监听端口，kill 进程即停）。
"""
import base64
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "stub-0.1.0"


class StubOpencode:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}  # sid -> {"injects": [text, ...], "directory": str,
    #                     "req": dict, "busy": bool（F28 探测面拨杆）}
        self.poison_html = False  # T5 修正：置 True 时 GET /api/info 回 200 text/html（SPA 兜底同族面）
        self.fail_prompt = False  # F55：置 True 时 prompt 一律 400（坏 model 串失败面），不记录
        self.msg_raw = False  # F57：置 True 时 /message 回顶层裸数组（信封宽容分支拨杆）
        self.password = None  # 凭据面：None＝不校验；拨定后 Basic 错凭据一律 401（轮换自愈拨杆）
        # F56 模型面拨杆（缺省＝2026-11-06 真机 v2.2.5 实测本机形状）：
        self.agents = [  # GET /agent→信封 data 列表（拨杆）：build/general 绑 flash、plan 绑 glm-5.3
            {"id": "build", "name": "Build", "mode": "all",
             "model": {"providerID": "zai-coding-plan", "id": "glm-5.3-flash"}},
            {"id": "plan", "name": "Plan", "mode": "primary",
             "model": {"providerID": "zai-coding-plan", "id": "glm-5.3"}},
        ]
        self.config_docs = [  # GET /config→顶层裸数组（config 文档列表）：缺省 model＋provider.use 白名单
            {"type": "document", "path": "opencode.json",
             "info": {"model": {"providerID": "zai-coding-plan", "model": "glm-5.3-flash"},
                      "agents": {},
                      "policies": [{"action": "provider.use",
                                    "resource": "kimi-code-plan-cn", "effect": "allow"},
                                   {"action": "provider.use",
                                    "resource": "zai-coding-plan", "effect": "allow"}]}}]
        self.httpd = None
        self.thread = None

    def start(self) -> int:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # 静音，保持测试输出 pristine
                pass

            def _auth(self) -> bool:
                if stub.password is None:
                    return True
                want = "Basic " + base64.b64encode(f"opencode:{stub.password}".encode()).decode()
                if self.headers.get("Authorization") == want:
                    return True
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False

            def _json(self, code, obj):
                if stub.poison_html:  # T5 修正：毒化＝全端点 200 text/html（SPA 兜底同族面）
                    body = b"<!doctype html><html>spa-fallback</html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                n = int(self.headers.get("Content-Length", 0))
                return json.loads(self.rfile.read(n) or b"{}")

            def _route(self):
                """路径剥 /api 前缀后分派；回 (method, parts, body)。"""
                parts = [p for p in self.path.strip("/").split("/") if p]
                if parts and parts[0] == "api":
                    parts = parts[1:]
                return parts, self._body() if self.command == "POST" else None

            def do_POST(self):
                if not self._auth():
                    return
                parts, req = self._route()
                with stub.lock:
                    if parts == ["session"]:  # 真 shape：多余字段（cwd/message）静默忽略；title 接受
                        sid = uuid.uuid4().hex[:12]
                        stub.sessions[sid] = {"injects": [], "directory": "/",
                                              "req": req, "title": (req or {}).get("title")}
                        self._json(200, {"data": {"id": sid, "location": {"directory": "/"}}})
                    elif len(parts) == 3 and parts[0] == "session" and parts[2] == "move":
                        s = stub.sessions.get(parts[1])
                        if not s or s.get("dead"):
                            self._json(404, self._not_found(parts[1]))
                            return
                        s["directory"] = req.get("directory", s["directory"])
                        self.send_response(204)  # 204 无体（对齐真服务）
                        self.end_headers()
                    elif len(parts) == 3 and parts[0] == "session" and parts[2] == "synthetic":
                        # ag-3016f1：真 v2.2.6 端点——synthetic 落消息，resume 决定是否调度回合；
                        # 记录 (text, resume) 供 notify/silent 两通道形状断言（204 无体对齐真服务）
                        s = stub.sessions.get(parts[1])
                        if s and s.get("dead"):
                            s = None  # 墓碑＝死会话（F144 kill）：synthetic 同拒
                        if s:
                            s.setdefault("synthetics", []).append(
                                (req.get("text", ""), bool(req.get("resume"))))
                            self.send_response(204)
                            self.end_headers()
                        elif not parts[1].startswith("ses_"):
                            self._json(400, {"error": "Bad Request"})
                        else:
                            self._json(404, self._not_found(parts[1]))
                    elif len(parts) == 3 and parts[0] == "session" and parts[2] == "prompt":
                        s = stub.sessions.get(parts[1])
                        if s and s.get("dead"):
                            s = None  # 墓碑＝死会话：prompt 同 404（F144 kill）
                        if s and stub.fail_prompt:  # F55：prompt 400 拨杆（坏 model 串面），不记录
                            self._json(400, {"error": "Bad Request"})
                        elif s:  # busy 排队按序＝stub 恒收（delivery:steer）
                            s.setdefault("prompt_models", []).append(req.get("model"))
                            s["injects"].append(req.get("text", ""))
                            # Req: F144 通知覆盖矩阵：直投注入时间戳（credential
                            # 指针经注入送达的通道覆盖窗判定）
                            s.setdefault("inject_ts", []).append(time.time())
                            self._json(200, {"data": {"id": "msg_" + uuid.uuid4().hex[:8],
                                                      "delivery": "steer"}})
                        elif not parts[1].startswith("ses_"):  # T6 实测：非 ses_ 形 sid→400（非 404）
                            self._json(400, {"error": "Bad Request"})
                        else:
                            self._json(404, self._not_found(parts[1]))
                    else:
                        self._json(404, {"error": "not found"})

            def do_GET(self):
                if not self._auth():
                    return
                parts, _ = self._route()
                with stub.lock:
                    if parts == ["info"]:  # 真服务无 /health：version 来源即 /info
                        self._json(200, {"version": VERSION, "pid": 0, "urls": [], "paths": {}})
                    elif parts == ["session", "active"]:
                        self._json(200, {"data": {}})  # idle 会话不在 active map
                    elif parts == ["agent"]:  # F56 热修二：真机回 {location, data:[...]} 信封（模型键 id）
                        self._json(200, {"location": "stub", "data": stub.agents})
                    elif parts == ["config"]:  # F56 热修：真机回顶层裸数组（config 文档列表），无信封
                        self._json(200, stub.config_docs)
                    elif len(parts) == 2 and parts[0] == "session":
                        s = stub.sessions.get(parts[1])
                        if not s or s.get("dead"):  # 墓碑＝死会话（F144 kill）
                            self._json(404, self._not_found(parts[1]))
                            return
                        self._json(200, {"data": {"id": parts[1],
                                                  "location": {"directory": s["directory"]},
                                                  # F28 busy 探测面：updated>idle＝回合进行中
                                                  "time": {"created": 0,
                                                           "updated": 1 if s.get("busy") else 0,
                                                           "idle": 0}}})
                    elif len(parts) == 3 and parts[0] == "session" and parts[2] == "message":
                        s = stub.sessions.get(parts[1])
                        if not s or s.get("dead"):
                            self._json(404, self._not_found(parts[1]))
                            return
                        # F52 消息面：记录脚本化（sessions[sid]["messages"]），服务原样回 {data:[...]}
                        # F57 拨杆：msg_raw=True 回顶层裸数组（真机漂移形状族，信封宽容分支覆盖）
                        body = s.get("messages", [])
                        self._json(200, body if stub.msg_raw else {"data": body})
                    else:
                        self._json(404, {"error": "not found"})

            def do_DELETE(self):
                if not self._auth():
                    return
                parts, _ = self._route()
                with stub.lock:
                    if len(parts) == 2 and parts[0] == "session":
                        s = stub.sessions.get(parts[1])
                        if not s or s.get("dead"):
                            # 未知/墓碑＝404（对齐真服务 SessionNotFoundError；
                            # Req: F223 terminate 幂等判死面）
                            self._json(404, self._not_found(parts[1]))
                            return
                        stub.sessions.pop(parts[1], None)
                        self.send_response(204)
                        self.end_headers()
                    else:
                        self._json(404, {"error": "not found"})

            @staticmethod
            def _not_found(sid):
                return {"_tag": "SessionNotFoundError", "sessionID": sid,
                        "message": f"Session not found: {sid}"}

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        return self.port

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def kill(self, sid: str) -> None:
        """死会话（对齐真服务 DELETE 语义：GET/prompt 均 404）。

        Req: F144 墓碑而非删除——会话记录保留（dead 旗），injects/inject_ts
        注入史不灭（差分器覆盖矩阵的 v2 credential 直投证据须跨死亡存活）；
        GET/prompt 按 404 判死不变。"""
        with self.lock:
            s = self.sessions.get(sid)
            if s is not None:
                s["dead"] = True

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.httpd = None


if __name__ == "__main__":
    stub = StubOpencode()
    print(stub.start(), flush=True)
    stub.thread.join()  # serve_forever 持续运行，进程被 kill 即停
