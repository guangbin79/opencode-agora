"""F14→F104 agora CLI dispatch/watch/cancel 契约：派发＋等待一体与终态阻塞谓词。

extensionless 脚本经 SourceFileLoader 载入直测状态分类/取数/轮询缝；
壳与 --help 走子进程真连 stub agorad（test_board_tui 同法）。
"""
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


def _stub(states, code=200, commit=None, dispatch_code=200, dispatch_error=None,
          dispatch_reset=False, dispatch_codes=None):
    """按请求数走 states 序列的 /board 单任务视图；耗尽后停在末态。

    F64：/task_dispatch 代理目标（回 {"task","token"}），dispatch_code 模拟
    派发被拒（dispatch_error＝服务拒因体）；dispatch_reset＝断连模拟瞬断；
    dispatch_codes（ag-67650e）＝逐跳派发码序列（首跳受理、重发被拒等形态）。
    """
    count = {"n": 0, "paths": [], "bodies": []}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            count["paths"].append(self.path.strip("/"))
            if self.path.strip("/") == "task_dispatch":
                count["bodies"].append(json.loads(raw or b"{}"))
                if dispatch_reset:  # 断连（RemoteDisconnected＝OSError 族瞬态）
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                dc = dispatch_code
                if dispatch_codes:  # 逐跳码序列：越界粘末位（与 states 同口径）
                    dc = dispatch_codes[min(len(count["bodies"]) - 1,
                                            len(dispatch_codes) - 1)]
                if dc != 200:
                    data = json.dumps({"error": dispatch_error or "拒"}).encode()
                else:
                    data = json.dumps({"task": "t1", "token": "w-tok"}).encode()
                self.send_response(dc)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if code != 200:
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            state = states[min(count["n"], len(states) - 1)]
            count["n"] += 1
            task = {"state": state}
            if commit:
                task["commit"] = commit
            data = json.dumps({"task": task, "events": [],
                               "done_body": None}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return H, count


class _Srv:
    def __init__(self, states, code=200, commit=None, dispatch_code=200,
                 dispatch_error=None, dispatch_reset=False, dispatch_codes=None):
        h, count = _stub(states, code, commit, dispatch_code, dispatch_error,
                         dispatch_reset, dispatch_codes)
        self.count = count
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _detail_stub(task, stale=(), code=200, drop_stale=False):
    """F28 status 双端点 stub：POST /board 单任务视图＋/doctor（僵态候选）。"""

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if code != 200:
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.strip("/") == "board":
                data = json.dumps({"task": task, "events": [],
                                   "done_body": None})
            elif drop_stale:  # 旧 daemon 版本偏差：/doctor 无 stale_candidates 键
                data = json.dumps({"age_rank": [], "last_seen_rank": [],
                                   "env": []})
            else:
                data = json.dumps({"age_rank": [], "last_seen_rank": [],
                                   "stale_candidates": [[t, 0.0] for t in stale],
                                   "env": []})
            raw = data.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    return H


class _DetailSrv:
    def __init__(self, task, stale=(), code=200, drop_stale=False):
        self.srv = http.server.HTTPServer(("127.0.0.1", 0),
                                          _detail_stub(task, stale, code,
                                                       drop_stale))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    @property
    def port(self):
        return self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _cancel_stub(resp, code=200):
    """F104 /task_cancel stub：记请求体回固定 resp；code 非 200＝拒（空体）。"""
    count = {"bodies": []}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            count["bodies"].append(json.loads(raw or b"{}"))
            data = json.dumps(resp).encode() if code == 200 else b""
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return H, count


class _CancelSrv:
    def __init__(self, resp, code=200):
        h, self.count = _cancel_stub(resp, code)
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _dead_port():  # Req: F14
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def mkhome(port, token="tok"):  # Req: F14
    home = Path(tempfile.mkdtemp())
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
    (home / ".agora" / "root.token").write_text(token + "\n")  # token=""＝牌缺失
    return home


def run_cli(args, home):  # Req: F14
    env = dict(os.environ, AGORA_HOME=str(home))
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                          capture_output=True, text=True, env=env, cwd=str(ROOT),
                          timeout=60)


class TestClassify(unittest.TestCase):
    def test_terminal_four_vs_inflight_six(self):  # Req: F14
        for s in ("merged", "closed", "blocked", "cancelled"):
            self.assertEqual(agora.classify(s), 0, s)
        for s in ("todo", "dispatched", "running", "done",
                  "verify_failed", "reopened"):
            self.assertEqual(agora.classify(s), 1, s)


class TestFetch(unittest.TestCase):
    def test_returns_state_and_commit(self):  # Req: F14
        srv = _Srv(["merged"], commit="a" * 40)
        try:
            self.assertEqual(agora.fetch(srv.base, "tok", "t1"),
                             ("merged", "a" * 40))
            srv2 = _Srv(["running"])
            try:
                self.assertEqual(agora.fetch(srv2.base, "tok", "t1"),
                                 ("running", None))
            finally:
                srv2.stop()
        finally:
            srv.stop()

    def test_404_is_fatal(self):  # Req: F14
        srv = _Srv(["running"], code=404)
        try:
            with self.assertRaises(agora.Fail) as cm:
                agora.fetch(srv.base, "tok", "gt-none")
            self.assertIn("404", str(cm.exception))
        finally:
            srv.stop()


class TestWait(unittest.TestCase):
    def _fake(self):  # Req: F14  假时钟：pause 只推进不真睡
        t = [0.0]
        return (lambda: t[0]), (lambda dt: t.__setitem__(0, t[0] + dt))

    def test_polls_until_terminal_then_zero(self):  # Req: F14
        srv = _Srv(["running", "running", "merged"], commit="b" * 40)
        clock, pause = self._fake()
        try:
            self.assertEqual(
                agora.wait("t1", srv.base, "tok", timeout=100,
                           clock=clock, pause=pause),
                (0, "merged @" + "b" * 12))
        finally:
            srv.stop()

    def test_terminal_without_commit_prints_state_only(self):  # Req: F14
        srv = _Srv(["blocked"])
        clock, pause = self._fake()
        try:
            self.assertEqual(agora.wait("t1", srv.base, "tok",
                                        clock=clock, pause=pause),
                             (0, "blocked"))
        finally:
            srv.stop()

    def test_timeout_expiry_still_inflight_is_one(self):  # Req: F14
        srv = _Srv(["running"])
        clock, pause = self._fake()
        try:
            self.assertEqual(
                agora.wait("t1", srv.base, "tok", timeout=30,
                           clock=clock, pause=pause),
                (1, "in-flight: running"))
        finally:
            srv.stop()

    def test_once_single_query(self):  # Req: F14
        srv = _Srv(["running"])
        clock, pause = self._fake()
        try:
            self.assertEqual(agora.wait("t1", srv.base, "tok", once=True,
                                        clock=clock, pause=pause),
                             (1, "in-flight: running"))
            self.assertEqual(srv.count["n"], 1)  # 单查不轮询
            srv2 = _Srv(["cancelled"])
            try:
                self.assertEqual(agora.wait("t1", srv2.base, "tok", once=True,
                                            clock=clock, pause=pause),
                                 (0, "cancelled"))
            finally:
                srv2.stop()
        finally:
            srv.stop()

    def test_transient_retry_exhausts_to_fail(self):  # Req: F14
        clock, pause = self._fake()
        with self.assertRaises(agora.Fail):
            agora.wait("t1", f"http://127.0.0.1:{_dead_port()}", "tok",
                       timeout=30, clock=clock, pause=pause)

    def test_follows_pointer_rotation_on_transient(self):  # Req: F14  换模跟随
        dead = f"http://127.0.0.1:{_dead_port()}"
        srv = _Srv(["merged"], commit="c" * 40)
        try:
            reads = {"n": 0}

            def reread():
                reads["n"] += 1
                return (srv.base, "tok2") if reads["n"] > 1 else (dead, "tok")

            clock, pause = self._fake()
            self.assertEqual(
                agora.wait("t1", dead, "tok", timeout=100,
                           clock=clock, pause=pause, reread=reread),
                (0, "merged @" + "c" * 12))
        finally:
            srv.stop()

    def test_reread_failure_keeps_old_endpoint(self):  # Req: F14  半写/缺失瞬间
        srv = _Srv(["merged"], commit="c" * 40)
        try:
            def broken():
                raise FileNotFoundError("service.json")

            clock, pause = self._fake()
            self.assertEqual(
                agora.wait("t1", srv.base, "tok", timeout=100,
                           clock=clock, pause=pause, reread=broken),
                (0, "merged @" + "c" * 12))
        finally:
            srv.stop()

    def test_reread_incomplete_pair_keeps_old(self):  # Req: F14  空端点/空牌不采纳
        srv = _Srv(["merged"], commit="c" * 40)
        try:
            clock, pause = self._fake()
            self.assertEqual(
                agora.wait("t1", srv.base, "tok", timeout=100,
                           clock=clock, pause=pause,
                           reread=lambda: ("", "")),
                (0, "merged @" + "c" * 12))
        finally:
            srv.stop()

    def test_auth_rejection_absorbed_when_following(self):  # Req: F14  撕裂对窗口
        bad = _Srv(["running"], code=403)
        try:
            good = _Srv(["merged"], commit="e" * 40)
            try:
                reads = {"n": 0}

                def reread():
                    reads["n"] += 1
                    return ((bad.base, "tok") if reads["n"] == 1
                            else (good.base, "tok2"))

                clock, pause = self._fake()
                self.assertEqual(
                    agora.wait("t1", bad.base, "tok", timeout=100,
                               clock=clock, pause=pause, reread=reread),
                    (0, "merged @" + "e" * 12))
            finally:
                good.stop()
        finally:
            bad.stop()

    def test_auth_rejection_fatal_without_reread(self):  # Req: F14  语义保持
        srv = _Srv(["running"], code=403)
        try:
            clock, pause = self._fake()
            with self.assertRaises(agora.Fail) as cm:
                agora.wait("t1", srv.base, "tok", timeout=100,
                           clock=clock, pause=pause)
            self.assertIn("403", str(cm.exception))
        finally:
            srv.stop()

    def test_discover_rejects_torn_pointer(self):  # Req: F14  半写形状不外溢 fetch
        for port, token in [("abc", "tok"), ([], "tok"), (8080, "a\nb"),
                            (8080, "a\rb")]:
            with self.subTest(port=port, token=token):
                home = mkhome(port, token)
                self.addCleanup(shutil.rmtree, home, True)
                with self.assertRaises((ValueError, TypeError)):
                    agora.discover(home)

    def test_discover_json_form_rejects_non_string_token(self):  # Req: F161  F159 ②口径
        for tok in ['{"token": null}', '{"token": 123}', '{"token": ""}',
                    '{"token": {"a": 1}}', '{"token": [1]}']:
            with self.subTest(token=tok):
                home = mkhome(8080, tok)
                self.addCleanup(shutil.rmtree, home, True)
                with self.assertRaises(ValueError):
                    agora.discover(home)
        home = mkhome(8080, '{"token": "tok-v3"}')  # 收紧不过度：串值形态照取
        self.addCleanup(shutil.rmtree, home, True)
        self.assertEqual(agora.discover(home)[1], "tok-v3")

    def test_reread_type_error_keeps_old_endpoint(self):  # Req: F14  非 dict JSON
        srv = _Srv(["merged"], commit="c" * 40)
        try:
            def nondict():  # service.json 半写成形如 5 / [] 的合法非对象 JSON
                json.loads("5")["port"]

            clock, pause = self._fake()
            self.assertEqual(
                agora.wait("t1", srv.base, "tok", timeout=100,
                           clock=clock, pause=pause, reread=nondict),
                (0, "merged @" + "c" * 12))
        finally:
            srv.stop()

    def test_auth_rejection_head_labels_auth(self):  # Req: F14  排障口径不混可达性
        srv = _Srv(["running"], code=403)
        try:
            clock, pause = self._fake()
            with self.assertRaises(agora.Fail) as cm:
                agora.wait("t1", srv.base, "tok", timeout=30,
                           clock=clock, pause=pause, reread=lambda: (srv.base, "tok"))
            self.assertIn("认牌失败", str(cm.exception))
        finally:
            srv.stop()


class TestTimeoutResolve(unittest.TestCase):
    """F61 wait 超时解析：--timeout 旗 > AGORA_WAIT_TIMEOUT env > 缺省 3600。"""

    def test_flag_beats_env(self):  # Req: F61
        with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "999999"}):
            self.assertEqual(agora._resolve_timeout(7), 7)

    def test_env_overrides_default(self):  # Req: F61
        with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "45.5"}):
            self.assertEqual(agora._resolve_timeout(None), 45.5)

    def test_no_env_default_3600(self):  # Req: F61  缺省 1800 → 3600（F61 supersede F14）
        with patch.dict(os.environ):
            os.environ.pop("AGORA_WAIT_TIMEOUT", None)
            self.assertEqual(agora._resolve_timeout(None), 3600)

    def test_env_invalid_fails(self):  # Req: F61  env 走 _timeout_arg 同一道校验
        for bad in ("abc", "nan", "inf", "-1"):
            with self.subTest(bad=bad), patch.dict(
                    os.environ, {"AGORA_WAIT_TIMEOUT": bad}):
                with self.assertRaises(agora.Fail) as cm:
                    agora._resolve_timeout(None)
            self.assertIn("AGORA_WAIT_TIMEOUT", str(cm.exception))


class TestCli(unittest.TestCase):
    def setUp(self):
        self.homes = []

    def tearDown(self):
        for h in self.homes:
            shutil.rmtree(h, ignore_errors=True)

    def home(self, srv, token="tok"):  # Req: F14
        port = srv.srv.server_address[1] if srv else _dead_port()
        h = mkhome(port, token)
        self.homes.append(h)
        return h

    def test_terminal_states_exit_zero(self):  # Req: F14
        cases = [("merged", "a" * 40, "merged @" + "a" * 12),
                 ("closed", None, "closed"),
                 ("blocked", None, "blocked"),
                 ("cancelled", None, "cancelled")]
        for state, commit, want in cases:
            srv = _Srv([state], commit=commit)
            try:
                p = run_cli(["watch", "t1"], self.home(srv))
            finally:
                srv.stop()
            self.assertEqual((p.returncode, p.stdout.strip()), (0, want), state)

    def test_once_inflight_exit_one(self):  # Req: F14
        srv = _Srv(["running"])
        try:
            p = run_cli(["watch", "t1", "--once"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: running"))

    def test_timeout_expiry_exit_one(self):  # Req: F14
        srv = _Srv(["running"])
        try:
            p = run_cli(["watch", "t1", "--timeout", "1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: running"))

    def test_404_exit_two(self):  # Req: F14
        srv = _Srv(["running"], code=404)
        try:
            p = run_cli(["watch", "gt-none", "--once"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)
        self.assertEqual(p.stdout, "")

    def test_unreachable_retries_then_exit_two(self):  # Req: F14
        p = run_cli(["watch", "t1", "--timeout", "1"], self.home(None))
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")

    def test_follows_service_json_repoint_after_remodel(self):  # Req: F14
        a = _Srv(["running"])
        home = self.home(a)
        a.stop()  # 换模：CLI 首轮 discover 读到的是死端口 A
        b = _Srv(["merged"], commit="d" * 40)
        try:
            def repoint():  # 进程起后才改指新端口——钉住 reread=discover 接线
                time.sleep(1)
                (home / ".agora" / "service.json").write_text(
                    json.dumps({"port": b.srv.server_address[1]}))
            threading.Thread(target=repoint, daemon=True).start()
            p = run_cli(["watch", "t1", "--timeout", "30"], home)
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "merged @" + "d" * 12))
        finally:
            b.stop()

    def test_once_auth_rejected_exit_two(self):  # Req: F14  单查认牌失败仍终局
        srv = _Srv(["running"], code=403)
        try:
            p = run_cli(["watch", "t1", "--once"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("403", p.stderr)

    def test_missing_token_exit_two(self):  # Req: F14
        srv = _Srv(["running"])
        try:
            p = run_cli(["watch", "t1", "--once"], self.home(srv, token=""))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("牌", p.stderr)

    def test_usage_errors_exit_two(self):  # Req: F14
        p = run_cli([], self.home(None))
        self.assertEqual(p.returncode, 2)
        p = run_cli(["watch"], self.home(None))
        self.assertEqual(p.returncode, 2)
        p = run_cli(["watch", "t1", "--timeout", "abc"], self.home(None))
        self.assertEqual(p.returncode, 2)
        self.assertIn("须为非负有限秒数", p.stderr)  # 归一中文报错（非 argparse 英文默认）
        for bad in ("nan", "inf", "-1"):  # nan deadline 比较恒 False＝热轮询
            p = run_cli(["watch", "t1", "--timeout", bad], self.home(None))
            self.assertEqual(p.returncode, 2, bad)

    def test_env_timeout_override_and_flag_priority(self):  # Req: F61  壳级
        srv = _Srv(["running"])
        try:
            home = self.home(srv)
            with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "1"}):
                p = run_cli(["watch", "t1"], home)  # env 覆盖生效
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (1, "in-flight: running"))
            with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "999999"}):
                p = run_cli(["watch", "t1", "--timeout", "1"], home)  # 旗优先
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (1, "in-flight: running"))
        finally:
            srv.stop()

    def test_env_timeout_invalid_exit_two(self):  # Req: F61  非法 env 不发请求
        srv = _Srv(["running"])
        try:
            home = self.home(srv)
            with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "abc"}):
                p = run_cli(["watch", "t1", "--once"], home)
            self.assertEqual(p.returncode, 2)
            self.assertIn("AGORA_WAIT_TIMEOUT 须为正数秒", p.stderr)
            self.assertIn("'abc'", p.stderr)
        finally:
            srv.stop()

    def test_help_usage_and_exit_code_table(self):  # Req: F14
        p = run_cli(["watch", "--help"], self.home(None))
        self.assertEqual(p.returncode, 0)
        for frag in ("agora watch", "task-id", "--timeout", "--once",
                     "退出码", "非 MCP agora sleep", "同事任务",
                     "AGORA_WAIT_TIMEOUT", "3600"):  # F61 缺省＋env 提及
            self.assertIn(frag, p.stdout, frag)
        self.assertIn("本回合派发用 dispatch", p.stdout)  # F64 用途分面互指

    def test_help_dispatch_one_shot_contract(self):  # Req: F64 派发＋等待一体
        p = run_cli(["dispatch", "--help"], self.home(None))
        self.assertEqual(p.returncode, 0)
        for frag in ("agora dispatch", "task-id", "--timeout", "退出码",
                     "派发", "AGORA_WAIT_TIMEOUT", "3600", "防调用方永挂"):
            self.assertIn(frag, p.stdout, frag)


class TestDispatch(unittest.TestCase):
    """F64 dispatch 子命令：薄代理 /task_dispatch＋进程内 wait 阻塞；退出码三态。"""

    def setUp(self):
        self.homes = []

    def tearDown(self):
        for h in self.homes:
            shutil.rmtree(h, ignore_errors=True)

    def home(self, srv, token="tok"):
        port = srv.srv.server_address[1] if srv else _dead_port()
        h = mkhome(port, token)
        self.homes.append(h)
        return h

    def test_proxies_endpoint_then_waits_terminal(self):  # Req: F64
        srv = _Srv(["merged"], commit="f" * 40)
        try:
            p = run_cli(["dispatch", "t1"], self.home(srv))
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "merged @" + "f" * 12))
            self.assertEqual(srv.count["bodies"], [{"task": "t1"}])  # 端点代理实参
            self.assertEqual(srv.count["paths"],
                             ["task_dispatch", "board"])  # 派发一跳＋等待轮询
        finally:
            srv.stop()

    def test_timeout_transparent_exit_one(self):  # Req: F64 --timeout 透传 wait()
        srv = _Srv(["running"])
        try:
            p = run_cli(["dispatch", "t1", "--timeout", "1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: running"))

    def test_env_timeout_transparent_exit_one(self):  # Req: F64 AGORA_WAIT_TIMEOUT 平移
        srv = _Srv(["running"])
        try:
            with patch.dict(os.environ, {"AGORA_WAIT_TIMEOUT": "1"}):
                p = run_cli(["dispatch", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: running"))

    def test_dispatch_rejected_exit_two_no_wait(self):  # Req: F64 派发被拒＝终局
        srv = _Srv(["running"], dispatch_code=403)
        try:
            p = run_cli(["dispatch", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("403", p.stderr)
        self.assertEqual(srv.count["paths"], ["task_dispatch"])  # 拒后不进等待轮询

    def test_dispatch_rejection_carries_server_reason(self):  # Req: F64 拒因透传
        srv = _Srv(["running"], dispatch_code=403,
                   dispatch_error="verify 未登记——create 传 verify_cmd 原子登记")
        try:
            p = run_cli(["dispatch", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("verify 未登记", p.stderr)  # 服务拒因直达调用方（免翻审计）

    def test_dispatch_hop_transient_falls_through_to_wait(self):  # Req: F64 对账
        # 派发跳瞬断≠未受理（假失败真在飞）：不终局 exit 2，落 wait() 对账续等
        srv = _Srv(["merged"], commit="a" * 40, dispatch_reset=True)
        try:
            p = run_cli(["dispatch", "t1"], self.home(srv))
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "merged @" + "a" * 12))
        finally:
            srv.stop()

    def test_unknown_task_exit_two(self):  # Req: F64 任务未知同样终局
        srv = _Srv(["running"], dispatch_code=404)
        try:
            p = run_cli(["dispatch", "gt-none"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)


class TestDispatchRedispatch(unittest.TestCase):
    """ag-67650e 派发自愈：等待期连续 ≥2 次成功取数仍 todo → 重发 /task_dispatch
    恰一次（11-23 事故：首跳瞬断后恒 todo，CLI 静默轮询 1h41m）；watch 零重发、
    至多一次不循环、deadline 到期不重发、重发跳瞬态续等、认牌/闸拒终局。"""

    def setUp(self):
        self.homes = []

    def tearDown(self):
        for h in self.homes:
            shutil.rmtree(h, ignore_errors=True)

    def home(self, srv, token="tok"):
        port = srv.srv.server_address[1] if srv else _dead_port()
        h = mkhome(port, token)
        self.homes.append(h)
        return h

    def _clock(self):  # 假时钟：pause 只推进不真睡
        t = [0.0]
        return (lambda: t[0]), (lambda dt: t.__setitem__(0, t[0] + dt))

    def test_transient_double_todo_resends_once_to_terminal(self):  # a) 自愈主线
        # 首跳瞬断（假失败真未落）＋连续两次 todo → 重发恰一次 → dispatched 续等终态
        srv = _Srv(["todo", "todo", "dispatched", "merged"], commit="r" * 40,
                   dispatch_reset=True)
        try:
            p = run_cli(["dispatch", "t1"], self.home(srv))
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "merged @" + "r" * 12))
            self.assertEqual(len(srv.count["bodies"]), 2)  # 首跳瞬断＋重发一次
        finally:
            srv.stop()

    def test_redispatch_bounded_by_once_and_deadline(self):  # b) d) 不循环/到期不重发
        for timeout, want in ((60, 1), (15, 0)):
            with self.subTest(timeout=timeout):
                calls, srv = [], _Srv(["todo"])
                try:
                    clock, pause = self._clock()
                    self.assertEqual(
                        agora.wait("t1", srv.base, "tok", timeout=timeout,
                                   clock=clock, pause=pause,
                                   redispatch=lambda b, t: calls.append(b)),
                        (1, "in-flight: todo"))
                    self.assertEqual(len(calls), want)
                finally:
                    srv.stop()

    def test_watch_mode_zero_redispatch(self):  # c) watch 盯他人任务零重发
        srv = _Srv(["todo", "todo", "merged"], commit="w" * 40)
        try:
            p = run_cli(["watch", "t1"], self.home(srv))
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "merged @" + "w" * 12))
            self.assertNotIn("task_dispatch", srv.count["paths"])
        finally:
            srv.stop()

    def test_redispatch_rejected_is_fatal(self):  # 重发被闸拒＝终局 exit 2
        srv = _Srv(["todo"], dispatch_codes=[200, 403])
        try:
            p = run_cli(["dispatch", "t1", "--timeout", "60"], self.home(srv))
            self.assertEqual(p.returncode, 2)
            self.assertIn("403", p.stderr)
            self.assertEqual(len(srv.count["bodies"]), 2)  # 首跳＋重发无第三跳
        finally:
            srv.stop()

    def test_redispatch_hop_transient_absorbed(self):  # 重发跳瞬态自消化续等
        srv = _Srv(["todo"], dispatch_reset=True)
        rej = _Srv(["todo"], dispatch_code=403)
        try:
            agora._redispatch("t1")(srv.base, "tok")  # 瞬断不外溢
            with self.assertRaises(agora.Fail):  # 认牌/闸拒按终局
                agora._redispatch("t1")(rej.base, "tok")
        finally:
            srv.stop()
            rej.stop()


class TestCancel(unittest.TestCase):
    """F104 cancel 子命令：薄代理 /task_cancel；退出码 0/1/2 三态契约。"""

    def setUp(self):
        self.homes = []

    def tearDown(self):
        for h in self.homes:
            shutil.rmtree(h, ignore_errors=True)

    def home(self, srv, token="tok"):
        port = srv.srv.server_address[1] if srv else _dead_port()
        h = mkhome(port, token)
        self.homes.append(h)
        return h

    def test_cancel_success_exit_zero(self):  # Req: F104
        srv = _CancelSrv({"cancelled": 2})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "cancel t1: cancelled=2"))
        self.assertEqual(srv.count["bodies"], [{"task": "t1"}])  # 缺省不带 force 键

    def test_dependency_skip_confirmed_exit_zero(self):  # Req: F104
        srv = _CancelSrv({"cancelled": 0, "reason": "dependency_skip_confirmed"})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "cancel t1: cancelled=0 reason=dependency_skip_confirmed"))

    def test_terminal_noop_exit_one(self):  # Req: F104
        srv = _CancelSrv({"cancelled": 0})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "cancel t1: cancelled=0"))

    def test_worker_busy_without_force_exit_one(self):  # Req: F104
        srv = _CancelSrv({"cancelled": 0, "reason": "worker_busy",
                          "hint": "worker 会话回合进行中——确认强杀请携 force:true 重试"})
        try:
            p = run_cli(["cancel", "t1"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 1)
        self.assertIn("reason=worker_busy", p.stdout)
        self.assertIn("加 --force 重试", p.stdout)  # hint 一行
        self.assertEqual(srv.count["bodies"], [{"task": "t1"}])  # 请求体不含 force 键

    def test_worker_busy_with_force_exit_zero(self):  # Req: F104
        srv = _CancelSrv({"cancelled": 1})
        try:
            p = run_cli(["cancel", "t1", "--force"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "cancel t1: cancelled=1"))
        self.assertEqual(srv.count["bodies"],
                         [{"task": "t1", "force": True}])  # 强杀确认透传

    def test_unknown_task_exit_two(self):  # Req: F104
        srv = _CancelSrv({}, code=404)
        try:
            p = run_cli(["cancel", "gt-none"], self.home(srv))
        finally:
            srv.stop()
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("404", p.stderr)

    def test_help_smoke_lists_cancel(self):  # Req: F104
        p = run_cli(["--help"], self.home(None))
        self.assertEqual(p.returncode, 0)
        self.assertIn("cancel", p.stdout)  # 顶层子命令清单
        p = run_cli(["cancel", "--help"], self.home(None))
        self.assertEqual(p.returncode, 0)
        for frag in ("agora cancel", "task-id", "--force", "退出码",
                     "worker_busy", "dependency_skip_confirmed"):
            self.assertIn(frag, p.stdout, frag)


class TestMcpSchema(unittest.TestCase):
    def test_sleep_rename_points_to_dispatch_watch(self):  # Req: F64 改名不减数
        import agora_mcp
        tools = {t["name"]: t for t in agora_mcp._TOOLS}
        self.assertEqual(len(tools), 17)  # Req: F124 增 task_wait（ag-d68faf 曾增 reverify；Req: F190 增 marks）
        self.assertNotIn("wait", tools)
        desc = tools["sleep"]["description"]
        self.assertNotIn("agora wait", desc)  # 不引用已退役 CLI wait
        self.assertIn("agora dispatch", desc)
        self.assertIn("agora watch", desc)
        self.assertIn("CLI agora dispatch",
                      tools["task_dispatch"]["description"])


class TestStatus(unittest.TestCase):
    """F28 agora status 三态判读：数据 /board＋/doctor，分类客户端推导。"""

    NOW = 1_000_000.0

    @staticmethod
    def _task(state, last_seen=None, worker="s-w1"):
        return {"state": state, "last_seen": last_seen, "worker_sid": worker}

    def test_status_three_classes_and_edges(self):  # Req: F28
        cases = [
            (self._task("running", self.NOW - 60), set(), "fresh"),  # 心跳近
            (self._task("running", self.NOW - 3600), set(), "busy_round"),  # 心跳冷＋非候选
            (self._task("running", self.NOW - 3600), {"t1"}, "stale_candidate"),
            (self._task("running", None), set(), "busy_round"),  # 无心跳＝冷
            (self._task("cancelled", self.NOW - 3600), set(), None),  # 终态无判读
            (self._task("todo", None, worker=None), set(), None),  # 无 worker 无判读
        ]
        for task, stale, want in cases:
            v = agora.status_view("t1", task, stale, self.NOW)
            self.assertEqual(v["class"], want, task["state"])
            self.assertEqual(v["state"], task["state"])

    def test_status_last_seen_ago_seconds(self):  # Req: F28
        v = agora.status_view("t1", self._task("running", self.NOW - 90),
                              set(), self.NOW)
        self.assertEqual(v["last_seen_ago"], 90)

    def test_stale_after_parity_with_server(self):  # Req: F28 客户端锚不漂移
        from agorad.core import report
        self.assertEqual(agora._STALE_AFTER, report._STALE_AFTER)

    def test_classification_parity_with_server(self):  # Req: F64 三态同口径不漂移
        from agorad.core import report
        now = 1_000_000.0
        cases = [
            ({"state": "running", "last_seen": now - 60, "worker_sid": "w"},
             set()),  # fresh
            ({"state": "running", "last_seen": now - 3600, "worker_sid": "w"},
             set()),  # busy_round
            ({"state": "running", "last_seen": now - 3600, "worker_sid": "w"},
             {"t1"}),  # stale_candidate
            ({"state": "running", "last_seen": None, "worker_sid": "w"},
             set()),  # 无心跳＝冷
            ({"state": "merged", "last_seen": now - 60, "worker_sid": "w"},
             set()),  # 终态无判读
            ({"state": "todo", "last_seen": None, "worker_sid": None},
             set()),  # 无 worker 无判读
        ]
        for t, stale in cases:
            self.assertEqual(agora.status_view("t1", t, stale, now)["class"],
                             report.classify("t1", t, stale, now))

    def test_status_cli_text_and_json(self):  # Req: F28
        srv = _DetailSrv(self._task("running", time.time() - 60))  # fresh
        home = mkhome(srv.port)
        try:
            p = run_cli(["status", "t1"], home)
            self.assertEqual((p.returncode, p.stdout.strip()),
                             (0, "t1 state=running last_seen=60s class=fresh"))
            p = run_cli(["status", "t1", "--json"], home)
            self.assertEqual(p.returncode, 0)
            v = json.loads(p.stdout)
            self.assertEqual(v, {"task": "t1", "state": "running",
                                 "last_seen_ago": 60, "class": "fresh"})
        finally:
            srv.stop()

    def test_status_cli_busy_and_stale(self):  # Req: F28
        old = time.time() - 3600
        cases = [(_DetailSrv(self._task("running", old)), "busy_round"),
                 (_DetailSrv(self._task("running", old), ["t1"]),
                  "stale_candidate")]
        for srv, want in cases:
            try:
                p = run_cli(["status", "t1"], mkhome(srv.port))
                self.assertEqual(p.returncode, 0)
                self.assertIn(f"class={want}", p.stdout)
            finally:
                srv.stop()

    def test_status_cli_unknown_task_exit_two(self):  # Req: F28
        srv = _DetailSrv(self._task("running"), code=404)
        try:
            p = run_cli(["status", "gt-none"], mkhome(srv.port))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)
        self.assertIn("gt-none", p.stderr)  # 报因尾附 tid（镜像 fetch：看门狗可归任务）

    def test_status_cli_unreachable_carries_tid(self):  # Req: F28
        home = mkhome(_dead_port())
        p = run_cli(["status", "gt-lost"], home)
        shutil.rmtree(home, ignore_errors=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("gt-lost", p.stderr)  # 不可达同契约：归任务不悬空

    def test_status_cli_old_daemon_doctor_without_stale_key(self):  # Req: F28 版本偏差降级
        old = time.time() - 3600
        srv = _DetailSrv(self._task("running", old), drop_stale=True)
        try:
            p = run_cli(["status", "t1"], mkhome(srv.port))
        finally:
            srv.stop()
        self.assertEqual(p.returncode, 0)           # 缺键不裸 KeyError→exit 2
        self.assertIn("class=busy_round", p.stdout)  # 空集降级＝非候选，判读照常


class TestV3StackCli(unittest.TestCase):
    """Req: F213 A 类锚 v3 面吸收（Task 0 §3.2 条6）：F104 CLI wait 谓词经
    v3 栈（V3Stack git 后端＋serverv3）真驱动——discover（service.json
    v3 形）/watch/status/cancel（含 F28 busy 闸）全链对活栈；stub agorad
    段（v2 形状）按删除保护清单保护至 F214。"""

    def setUp(self):
        from agorad import compose, serverv3
        from agorad.access.oc import Oc
        from tests.stub_opencode import StubOpencode
        from tests.test_mcp_shell import FakeGitx, ok_runner
        self.home = Path(tempfile.mkdtemp())
        self.stub = StubOpencode()
        self.stub.start()
        for sub in ("state", "state/messages", "wiki", ".agora",
                    "credentials"):
            (self.home / sub).mkdir(parents=True, exist_ok=True)
        self.stack = compose.V3Stack(
            self.home, oc=Oc(self.stub.base_url), gitx=FakeGitx(),
            runner=ok_runner, backend="git",
            anchor_reader=lambda env: {"head": "abc123", "base": "bbb111",
                                       "clean": True})
        self.stack.start()
        self.token = (self.stack.root_token
                      or self.stack.auth.token_for("root"))
        self.serv = serverv3.make_server_v3(self.stack)
        threading.Thread(target=self.serv.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()

    def tearDown(self):
        try:
            self.serv.shutdown()
            self.serv.server_close()
        finally:
            try:
                self.stack.close()
            finally:
                self.stub.stop()
                shutil.rmtree(self.home, ignore_errors=True)

    def http(self, path, body, token=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.serv.server_address[1]}{path}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "X-Agora-Token": token or self.token}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def mk_task(self, goal="g"):
        st, r = self.http("/task_create", {"goal": goal, "title": "t",
                                           "project_dir": "/repo",
                                           "verify_cmd": "true"})
        self.assertEqual(st, 200, r)
        return r["task"]

    def cli(self, *args, timeout=60):
        env = dict(os.environ, AGORA_HOME=str(self.home),
                   AGORA_WAIT_TIMEOUT="3")
        return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                              capture_output=True, text=True, env=env,
                              cwd=str(ROOT), timeout=timeout)

    def test_watch_once_inflight_exit_one_then_terminal_zero(self):  # Req: F104
        tid = self.mk_task()
        st, _ = self.http("/task_dispatch", {"task": tid})
        self.assertEqual(st, 200)
        p = self.cli("watch", tid, "--once")
        self.assertEqual(p.returncode, 1, p.stderr)  # dispatched＝在飞
        self.assertIn(f"in-flight: dispatched", p.stdout)
        st, _ = self.http("/task_cancel", {"task": tid, "force": True})
        self.assertEqual(st, 200)
        p = self.cli("watch", tid, "--once")
        self.assertEqual(p.returncode, 0, p.stderr)  # cancelled＝终态
        self.assertIn("cancelled", p.stdout)

    def test_status_json_face_on_live_stack(self):  # Req: F28（cancel 前判读）
        tid = self.mk_task()
        st, _ = self.http("/task_dispatch", {"task": tid})
        self.assertEqual(st, 200)
        p = self.cli("status", tid, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        row = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(row["state"], "dispatched")

    def test_cancel_busy_gate_then_force(self):  # Req: F104/F28 真栈面
        tid = self.mk_task()
        st, _ = self.http("/task_dispatch", {"task": tid})
        self.assertEqual(st, 200)
        wsid = self.stack.storage.get_task(tid).worker_sid
        with self.stub.lock:  # F28 探测面拨杆：updated>idle＝回合进行中
            self.stub.sessions[wsid]["busy"] = True
        p = self.cli("cancel", tid)
        self.assertEqual(p.returncode, 1, p.stderr)  # busy 拒（hint --force）
        self.assertIn("worker_busy", p.stdout)
        self.assertEqual(self.stack.storage.get_task(tid).state, "dispatched")
        p = self.cli("cancel", tid, "--force")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.stack.storage.get_task(tid).state, "cancelled")

    def test_dispatch_waits_then_times_out_inflight(self):  # Req: F64
        tid = self.mk_task()
        p = self.cli("dispatch", tid)  # AGORA_WAIT_TIMEOUT=3：stub worker
        # 零产出→在飞到点（派发受理＋阻塞谓词双面真栈实证）
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(self.stack.storage.get_task(tid).state, "dispatched")


if __name__ == "__main__":
    unittest.main()
