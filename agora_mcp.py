#!/usr/bin/env python3
"""agora MCP 壳：stdio newline-JSON-RPC ↔ agorad HTTP 薄代理（零自身逻辑）。

独立单文件（Python 3 stdlib ONLY，不进 agorad 包——opencode 拉起的独立
stdio 进程）。每行一请求一应答；通知（无 id）不应答；stderr 留诊断。
Req: F218——v3+git 唯一栈（v2 静态面已删，恒 v3 模式）：tools/list 由服务端
contracts 单源生成（GET /v3/tools：20＋sleep＋旧别名，Req: F190 marks）；
tools/call 路由 `POST /v3/<name>`（服务端收旧名，壳零翻译；`sleep` 壳层本地
休眠不走 HTTP）；arguments 内 `_token` 剥除→X-Agora-Token 头。服务地址：
env AGORAD_URL 优先，缺省读 `$AGORA_HOME/.agora/service.json` 的 port
（lift 惰性拉起后每调用重读）。
错误映射（负数区，message 服务原文）：400→-32602、401→-32001、403→-32003、
404→-32004、409→-32009、500→-32603；未知工具/缺牌壳内直错；服务不可达→
-32000（默认拒，安全方向）。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROTOCOL_VERSION = "2024-11-05"
_VERSION = "1.0.0"  # Req: F223 对齐 pyproject 单源（agorad.main._VERSION；独立单文件不 import agorad——字面量防再漂移）

_ERROR_CODES = {400: -32602, 401: -32001, 403: -32003, 404: -32004,
                409: -32009, 500: -32603}
# 测试锚（常量别名）；映射全档负数区且互异
ERROR_CODES = _ERROR_CODES


def _err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": code, "message": message}}


def resolve_service():
    """服务地址：AGORAD_URL 优先；缺省读 $AGORA_HOME/.agora/service.json
    的 port（lift 惰性拉起后每调用重读）。"""
    url = os.environ.get("AGORAD_URL")
    if url:
        return url.rstrip("/")
    home = os.environ.get("AGORA_HOME") or str(Path.home() / ".opencode-agora-plaza")
    path = Path(home) / ".agora" / "service.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port = data.get("port")
    except (OSError, ValueError, AttributeError, TypeError):
        port = None
    if not port:
        raise OSError(f"agorad 未发现（{path} 无 port 且未设 AGORAD_URL）")
    return f"http://127.0.0.1:{port}"


_V3_TOOLS = None


def _v3_tools(url):
    """v3 模式 tools/list：服务端 contracts 单源生成面（惰性缓存一次）；
    应答形状异常 raise ValueError（调用方守卫 OSError|ValueError→rid 内
    -32000，不落 serve 兜底的 id:null 应答）。"""
    global _V3_TOOLS
    if _V3_TOOLS is None:
        with urllib.request.urlopen(f"{url}/v3/tools", timeout=30) as r:
            data = json.loads(r.read() or b"{}")
        if not isinstance(data, dict) or not isinstance(
                data.get("tools"), list):
            raise ValueError(f"/v3/tools 应答形状异常: {str(data)[:80]}")
        _V3_TOOLS = [t for t in data["tools"] if isinstance(t, dict)]
    return _V3_TOOLS


def http_call(name, arguments, url=None):
    """POST v3/<name>：_token/_sid 剥除→头（_sid＝R25-A
    调用者真实会话 sid，服务绑主会话）；返回 (status, body)。HTTPError 亦为值。
    url＝调用方已解析位（免二次读盘＋校验/路由同源）；缺省自解析。"""
    args = dict(arguments)
    token = args.pop("_token", None)
    sid = args.pop("_sid", None)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Agora-Token"] = token
    if sid:
        headers["X-Agora-Sid"] = sid
    if url is None:
        url = resolve_service()
    req = urllib.request.Request(
        f"{url}/v3/{name}",
        data=json.dumps(args, ensure_ascii=False).encode(),
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def handle(msg):
    """一条请求→一条应答 dict；通知（无 id 的非 initialize 面）返回 None。"""
    if not isinstance(msg, dict):
        return _err(None, -32600, "请求须为 JSON 对象")
    rid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        params = msg.get("params") or {}
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agora", "version": _VERSION}}}
    if method == "tools/list":
        try:
            url = resolve_service()
            tools = _v3_tools(url)
        except (OSError, ValueError) as e:  # 不可达/形状异常（rid 内报因）
            return _err(rid, -32000, f"服务不可达（v3 tools）: {e}")
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}
    if method == "tools/call":
        return _tools_call(rid, msg.get("params") or {})
    if rid is None:  # 其余通知：静默
        return None
    if method is None:
        return _err(rid, -32600, "缺 method")
    return _err(rid, -32601, f"未知方法: {method}")


def _tools_call(rid, params):
    name = params.get("name")
    if name == "sleep":  # 壳层本地休眠（Code Mode 无 setTimeout 的补偿）
        secs = max(0, min(params.get("arguments", {}).get("seconds", 30), 120))
        time.sleep(secs)
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text",
                                        "text": json.dumps({"ok": True, "waited": secs})}]}}
    args = params.get("arguments")
    if not isinstance(args, dict) or not args.get("_token"):
        return _err(rid, -32001, "缺 _token（插件未附牌）——本次调用未送达 agorad（非服务拒），稍候重试即自愈")
    try:
        url = resolve_service()
        if name not in {t.get("name") for t in _v3_tools(url)}:
            return _err(rid, -32602, f"未知工具: {name}")  # 服务端名集壳内直错（不烧服务 404）
        status, body = http_call(name, args, url)
    except OSError as e:  # 连接拒/发现失败：lift 线索报因
        return _err(rid, -32000, f"服务不可达: {e}")
    except ValueError as e:  # v3 tools 应答形状异常（rid 内报因，不落 id:null）
        return _err(rid, -32000, f"服务不可达（v3 tools）: {e}")
    print(f"[agora_mcp] {name} -> {status}", file=sys.stderr)
    if status != 200:
        return _err(rid, _ERROR_CODES.get(status, -32000),
                    str(body.get("error", body)) if isinstance(body, dict)
                    else str(body))
    text = json.dumps(body, ensure_ascii=False)
    return {"jsonrpc": "2.0", "id": rid,
            "result": {"content": [{"type": "text", "text": text}]}}


def serve(lines=None, out=None):
    """stdio 主循环：一行一请求一应答；EOF 即退；坏行报 -32700 不死循环。"""
    lines = sys.stdin if lines is None else lines
    out = sys.stdout if out is None else out
    while True:
        line = lines.readline()
        if not line:  # EOF
            break
        line = line.strip()
        if not line:
            continue
        try:
            resp = handle(json.loads(line))
        except ValueError:
            resp = _err(None, -32700, f"坏 JSON 行: {line[:80]}")
        except Exception as e:  # 壳内兜底：不让单请求杀进程
            resp = _err(None, -32603, f"壳内错误: {e}")
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


def write_pointer():
    """启动桥（gt-32c051）：解析出的 AGORA_HOME 落 ~/.agora-home 指针（单行覆盖）——
    MCP 壳是配置 env 的唯一必有进程，写指针供插件/agorad/board 无 env 时统一发现。
    桥面失败（HOME 只读等）不阻壳启动。"""
    home = os.environ.get("AGORA_HOME") or str(Path.home() / ".opencode-agora-plaza")
    target = Path.home() / ".agora-home"
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(home + "\n", encoding="utf-8")
        os.replace(tmp, target)  # 原子替换：并发读者不见 truncate 空窗（评审环 B3）
    except (OSError, ValueError):  # ValueError＝env 含坏字节的 UnicodeEncodeError 同不阻壳
        pass  # 残留 tmp 无害：下次启动覆盖


def main():
    write_pointer()
    serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
