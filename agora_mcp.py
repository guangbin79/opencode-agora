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
Req: F230——冷启动竞态容错：v3 tools 面首败（连接拒/未发现）＝daemon 未
就绪，自 lift agorad 恰一次（flock 单实例保与插件 lift 并发无害）＋3 次
退避重试（每试重读 service.json——lift 换口自愈），耗尽才报 -32000。
错误映射（负数区，message 服务原文）：400→-32602、401→-32001、403→-32003、
404→-32004、409→-32009、500→-32603；未知工具/缺牌壳内直错；服务不可达→
-32000（默认拒，安全方向）。
"""
import json
import os
import subprocess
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


def _home():
    """AGORA_HOME 优先，缺省 ~/.agents-agora-plaza（发现/指针/lift 共源）。"""
    return os.environ.get("AGORA_HOME") or str(Path.home() / ".agents-agora-plaza")


def resolve_service():
    """服务地址：AGORAD_URL 优先；缺省读 $AGORA_HOME/.agora/service.json
    的 port（lift 惰性拉起后每调用重读）。"""
    url = os.environ.get("AGORAD_URL")
    if url:
        return url.rstrip("/")
    path = Path(_home()) / ".agora" / "service.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port = data.get("port")
    except (OSError, ValueError, AttributeError, TypeError):
        port = None
    if not port:
        raise OSError(f"agorad 未发现（{path} 无 port 且未设 AGORAD_URL）")
    return f"http://127.0.0.1:{port}"


_V3_TOOLS = None
_TOOLS_RETRY_BACKOFF = (0.5, 1.0, 2.0)  # Req: F230 冷启动退避重试（backoff retry 覆盖 lift 就绪窗口）
_LIFTED = False  # Req: F230——本壳进程至多自 lift 一次（lift.ts ensureOnce memo 同款）


def _agorad_script():
    """agorad 脚本解析序（lift.ts resolveScript 同款）：AGORAD_SCRIPT env
    逐字生效——/dev/null＝worker 隔离面毒丸防拉契约（F182，dsh/pi 容器
    传此值防误拉真 agorad；is_file 过滤会击穿它回退真脚本）；其后候选
    （$AGORA_HOME/.agora/agorad/main.py install 载荷位 → 同仓 dev 布局）
    须在盘才算。"""
    script = os.environ.get("AGORAD_SCRIPT")
    if script:
        return script
    for cand in (Path(_home()) / ".agora" / "agorad" / "main.py",
                 Path(__file__).resolve().parent / "agorad" / "main.py"):
        if cand.is_file():
            return str(cand)
    return None


def _maybe_lift():
    """Req: F230 冷启动自 lift：daemon 不在跑（tools 面首败信号）时 detached
    拉起 agorad 一次。flock 单实例（agorad.lock）保与插件 lift 并发在飞只
    活一个；AGORAD_URL 显式定位面（测试/远程）不越权代拉；OC 发现由
    agorad 自解析（main.env_config），壳零复制。"""
    global _LIFTED
    if _LIFTED or os.environ.get("AGORAD_URL"):
        return
    _LIFTED = True
    script = _agorad_script()
    if script is None:
        print("[agora_mcp] self-lift: agorad 脚本未发现（载荷位/dev 布局均缺）",
              file=sys.stderr)
        return
    try:
        subprocess.Popen(  # 故意不 wait（短命子进程成 zombie 持至壳退——每壳恰一、零 fd，评审 B 册 suggestion 接受面）
            ["python3", script], start_new_session=True,  # 脱会话（lift.ts detached 同款）
            env={**os.environ, "AGORA_HOME": _home()},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError as e:
        # 诊断留痕（模块约定「stderr 留诊断」）：最终 -32000 只含连接层因，
        # lift 失败因不经此即丢失
        print(f"[agora_mcp] self-lift 失败: {e}", file=sys.stderr)


def _fetch_v3_tools(url):
    """单次 GET /v3/tools：应答形状异常 raise ValueError。"""
    with urllib.request.urlopen(f"{url}/v3/tools", timeout=30) as r:
        data = json.loads(r.read() or b"{}")
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        raise ValueError(f"/v3/tools 应答形状异常: {str(data)[:80]}")
    return [t for t in data["tools"] if isinstance(t, dict)]


def _v3_tools():
    """v3 模式 tools/list：服务端 contracts 单源生成面（惰性缓存一次）；
    应答形状异常 raise ValueError（调用方守卫 OSError|ValueError→rid 内
    -32000，不落 serve 兜底的 id:null 应答）。
    Req: F230 冷启动竞态：opencode 会话先于 daemon lift 就绪——首败（连接
    拒/发现失）自 lift 一次＋退避重试（每试重解析 service.json，lift 换口
    自愈），重试期间不抛错不退出（stdio 挂起等就绪属正常冷启动语义），
    耗尽才抛最后错误；HTTPError/ValueError＝服务已应答，非竞态不重试。"""
    global _V3_TOOLS
    if _V3_TOOLS is not None:
        return _V3_TOOLS
    last = None
    for i, backoff in enumerate((0.0,) + _TOOLS_RETRY_BACKOFF):
        time.sleep(backoff)  # 首轮 0：零重试路径（立即成功）零新增延迟
        try:
            tools = _fetch_v3_tools(resolve_service())  # 每试重读（半写/换口自愈）
        except (urllib.error.HTTPError, ValueError):
            raise  # 服务已应答（4xx/5xx/坏形状）：非冷启动竞态
        except OSError as e:
            last = e
            if i == 0:
                _maybe_lift()
            continue
        _V3_TOOLS = tools
        return _V3_TOOLS
    raise last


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
            tools = _v3_tools()  # 冷启动容错（Req: F230）：内含自 lift＋退避重试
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
        tools = _v3_tools()  # 冷启动容错同 tools/list（Req: F230）
        url = resolve_service()  # 名集校验用缓存面、调用用本次读（异读无害：contracts 服务端单源）
        if name not in {t.get("name") for t in tools}:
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
    home = _home()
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
