"""T11 transport/httpd＋main 装配契约：真 HTTP 全链/鉴权/后台门/健康定时/携带补齐。

真 agorad HTTPServer（urllib 客户端打 127.0.0.1）；StubOpencode 走真 HTTP；
gitx/read_anchor/runner 假注入（main.assemble 单一装配路径，R2）。
携带项（装配期补齐）：gate 尾 cancel 凭据作废＋终止通知、dispatch 凭据
直投失败落库兜底、enforce 端点、anchors 默认实现。
"""
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from agorad.access import anchors
from agorad.main import assemble, start_health_thread
from agorad.transport.httpd import make_server
from tests.stub_opencode import VERSION, StubOpencode


SHA = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"


RUNNER_CALLS = []  # (cwd, cmd) 门体验证实调记录（验收④取证用）


def ok_runner(cwd, cmd, timeout=None, ceiling=None):
    RUNNER_CALLS.append((cwd, cmd))
    return 0, "pass"


def fail_runner(cwd, cmd, timeout=None, ceiling=None):
    return 1, "boom"


class FakeGitx:
    """build_env 造真环境目录＋.review-loop（镜像生产：建环境含评审钩装配）。"""

    def __init__(self, base):
        self.base = Path(base)
        self.removed, self.branch = [], None
        self.landed = False  # ag-54bd98：最终推进落地后目标支含任务提交（G2 探针口径）

    def build_env(self, project_dir, tid, branch=None):
        self.branch = branch
        env = self.base / "envs" / tid
        (env / ".review-loop").mkdir(parents=True)
        return str(env)

    def local_branch_sha(self, repo_dir, branch):  # Req: F100 本地权威定基
        return "c" * 40

    def is_ancestor(self, repo_dir, base, commit):  # ag-b5f2e9 崩窗探针严格本地
        return self.landed  # 与 contains 同口径：最终推进落地后目标支才含交付

    def build_env_at(self, project_dir, tid, branch=None,
                     base_sha=None):  # Req: F100 委托同款 env 目录模型
        return self.build_env(project_dir, tid, branch)

    def head(self, repo_dir, branch=None):  # ag-1ae0f1：env 起点 base 捕获
        return "b" * 40

    def materialize_checkout(self, tree_dir, source_dir):  # Req: ag-0d2daa
        self.materials = getattr(self, "materials", [])
        self.materials.append((tree_dir, source_dir))
        return ""

    def symref(self, repo_dir):
        return "main"

    def remove_env(self, env_dir):
        self.removed.append(env_dir)
        shutil.rmtree(env_dir, ignore_errors=True)

    def env_on_disk(self, env_dir):  # Req: F71 真目录假件＝isdir 即真相
        return bool(env_dir) and Path(env_dir).is_dir()

    def check_branch(self, repo_dir, branch):
        pass

    def status_records(self, repo_dir):  # ag-9a680b 派发前脏仓预警取数面
        self.status_reads = getattr(self, "status_reads", [])
        self.status_reads.append(repo_dir)
        return list(getattr(self, "status_records_value", []))

    def checkout(self, repo_dir, branch):  # Req: F94 钉支任务走显式支还原面
        self.checkouts = getattr(self, "checkouts", [])
        self.checkouts.append((repo_dir, branch))
        return True

    def contains(self, repo_dir, commit, branch=None):
        if self.landed:  # ag-54bd98：一次消费——最终推进落地恰由本门 merged 前终检
            self.landed = False  # 读取即还原：不跨任务/跨门泄漏给受理探针
            return True
        return False

    def ensure_clean(self, repo_dir, exempt=()):
        pass

    def clean_ignore(self, repo_dir, env_value=""):
        return []

    def build_integration(self, target_dir, integration_dir, branch=None):
        Path(integration_dir).mkdir(parents=True, exist_ok=True)
        return integration_dir

    def build_integration_at(self, target_dir, integration_dir,
                             base_sha=None):  # Req: F100 本地定基集成同款
        Path(integration_dir).mkdir(parents=True, exist_ok=True)
        return integration_dir

    def advance_local_target(self, repo_dir, branch, sha,
                             expected_old):  # Req: F100 本地权威推进落地
        # 不置 landed：新交付路径无 _succeed 的 contains 终检消费点，置位会
        # 泄漏进后续 accept_done 空集探针（B 册终闸：父任务假 vacuous 崩 500）
        return "synced"

    def delivery_lock(self, repo_dir):  # Req: F100 假件恒可得锁
        return FakeDeliveryLock()

    def remove_integration(self, integration_dir, target_dir):
        shutil.rmtree(integration_dir, ignore_errors=True)

    def merge_ff(self, env_dir, target, branch=None):
        if branch is not None:  # ag-54bd98：最终推进（试合并 branch=None）落地即含
            self.landed = True
        return "ok"

    def ff_sha(self, target, sha, branch=None):  # ag-28f327：sha 级试合并/推进同款
        if branch is not None:
            self.landed = True
        return "ok"

    def head(self, repo_dir, branch=None):
        # Req: F100 交付落账读 head(integration)——生产 ff 直通＝env 头＝交付
        # sha；断言落账 commit 的用例经 env_head 注入该值（缺省旧口径 aaa111）
        return getattr(self, "env_head", "aaa111")

    def touches_gate(self, env_dir, patterns, branch=None):
        return False

    def diff_check(self, env_dir, branch=None):
        return ""


class FakeDeliveryLock:  # Req: F100 门体本地交付锁假件
    def acquire(self, blocking=False):
        return True

    def release(self):
        pass


class DeadInjectOc:
    """create 成功但 inject 一律拒——凭据直投失败路径。"""

    def create(self, cwd, boot, title=None, model=None):  # F55：签名随 Oc 加性扩展
        return "sw1"

    def inject(self, sid, text, model=None):
        return False

    def alive(self, sid):
        return False

    def session(self, sid):
        return None

    def probe(self):
        return {"ok": True, "oc_version": "fake"}


def call(port, method, path, body=None, token=None, sid=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Agora-Token"] = token
    if sid:
        headers["X-Agora-Sid"] = sid  # R25-A：MCP 壳透传调用者真实会话 sid
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            if r.headers.get("Content-Type", "").startswith("application/json"):
                return r.status, json.loads(raw or b"{}")
            return r.status, raw.decode()
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def wait_until(fn, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(0.02)
    return False


class HttpdTest(unittest.TestCase):
    """真服务夹具：StubOpencode＋假 gitx/锚/runner，root 牌 sid=main。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.stub = StubOpencode()
        self.stub.start()
        self.gitx = FakeGitx(self.tmp)
        self.app = assemble(self.tmp, oc_url=self.stub.base_url,
                            gitx=self.gitx,
                            read_anchor=lambda env: {"head": SHA,
                                                     "base": "aaa111",  # F111：链根==FakeGitx 缺省 env_head（任务起点）
                                                     "clean": True},
                            runner=getattr(self, "gate_runner", ok_runner),
                            # F116 全局槽缺省 1＝生产口径；TestGateLanes 显式
                            # 抬高以证 F112 车道语义（跨仓并行受槽上限另测于
                            # tests/test_gate_resource.py）
                            gate_max_concurrent=getattr(
                                self, "gate_max_concurrent", 1))
        self.root = self.app.auth.issue("main", "root")
        self.httpd = make_server(self.app)
        threading.Thread(target=self.httpd.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.stub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 夹具 ----

    def create_task(self, body=None):
        # Req: F107 缺省豁免 base-red 探针：本文件 verify 恒绿（"true"/ok_runner）
        # ——门全链夹具测 HTTP 面，探针行为归 test_core_gate 与 e2e
        st, r = call(self.port, "POST", "/task_create",
                     body or {"goal": "g", "project_dir": "/repo",
                              "verify_base_exempt": True}, self.root)
        self.assertEqual(st, 200)
        return r["task"]

    def test_task_create_missing_project_dir_rejected_for_root(self):  # Req: F37
        st, r = call(self.port, "POST", "/task_create", {"goal": "g"}, self.root)
        self.assertEqual(st, 400)
        self.assertIn("project_dir", r["error"])  # 受信角色仍必填；worker 走继承

    def test_target_branch_flows_to_dispatch(self):  # Req: gt-132747
        tid = self.create_task({"goal": "g", "project_dir": "/repo",
                                "target_branch": "issue/7"})
        self.dispatch_task(tid)
        self.assertEqual(self.gitx.branch, "issue/7")  # httpd→task→gitx 全链透传
        tid2 = self.create_task()
        self.dispatch_task(tid2)
        self.assertEqual(self.gitx.branch, "main")  # Req: F94 缺省＝建单钉死 symref 支

    def dispatch_task(self, tid):
        st, r = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": "true"}, self.root)
        self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/task_dispatch", {"task": tid},
                     self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"task": tid})  # 公共响应不回传 worker token
        self.assertNotIn("token", r)
        wsid = self.app.state.get(tid)["worker_sid"]
        return self.app.auth.token_for(wsid)


class TestHttpSmoke(HttpdTest):
    def test_dispatch_dirty_target_repo_warns_only(self):  # ag-9a680b (d)
        # 派发前只读脏仓预警：spawn 前 porcelain 非空→响应附「target repo is
        # dirty」警行＋三形摘要＋路径计数——warn-only，派发绝不被拦
        tid = self.create_task({"goal": "g", "project_dir": "/repo",
                                "verify_cmd": "true",
                                "verify_base_exempt": True})
        self.gitx.status_records_value = ["?? linux-arm64-out/",
                                          " M a.py"]
        st, r = call(self.port, "POST", "/task_dispatch", {"task": tid},
                     self.root)
        self.assertEqual(st, 200)  # 脏仓不拦派发（warn-only）
        self.assertIn("target repo is dirty", r.get("warning", ""))
        self.assertIn("tracked_dirty", r["warning"])
        self.assertIn("1 tracked + 1 untracked", r["warning"])
        self.assertIn("linux-arm64-out/", r["warning"])
        self.assertEqual(self.app.state.get(tid)["state"], "dispatched")
        self.assertEqual(self.gitx.status_reads, ["/repo"])  # 只读探针恰一次

    def test_dispatch_clean_target_repo_no_warning(self):  # ag-9a680b
        tid = self.create_task({"goal": "g", "project_dir": "/repo",
                                "verify_cmd": "true",
                                "verify_base_exempt": True})
        st, r = call(self.port, "POST", "/task_dispatch", {"task": tid},
                     self.root)
        self.assertEqual((st, r), (200, {"task": tid}))  # 全净：响应零增键

    def test_full_chain_create_dispatch_done_gate_close(self):  # Req: F2/F4/F7
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        # Req: F100 本地权威交付落账读 head(integration)——env 头＝交付 sha
        self.app.gitx.env_head = SHA
        wsid = self.app.state.get(tid)["worker_sid"]
        # T5 真形状：boot 随 create 走 prompt 通道，先于 dispatch 的 credential 注入（F43 指针形态）
        self.assertEqual(self.stub.sessions[wsid]["injects"][-1],
                         f"[agora] credential {tid}"
                         f"\nfile: {self.app.store.home}/credentials/{tid}.token")
        boot_text = self.stub.sessions[wsid]["injects"][0]
        self.assertTrue(boot_text.startswith("[agora] ") and tid in boot_text)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"result": "accepted"})
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tid)["state"] == "closed"))
        t = self.app.state.get(tid)
        self.assertEqual(t["commit"], SHA)  # 证据指针落行
        self.assertIs(t["verify_base_exempt"], True)  # Req: F107 旗标全链入行
        self.assertEqual(self.app.gitx.removed,
                         [self.app.state.get(tid)["env_dir"]])  # 环境回收
        self.assertIn("merged", self.stub.sessions[wsid]["injects"][-1])
        st, r = call(self.port, "POST", "/board", {}, self.root)
        self.assertIn(tid, r["buckets"]["已合并"])
        self.assertEqual(r["chain"], [tid])
        st, r = call(self.port, "POST", "/board", {"task": tid}, self.root)
        self.assertEqual(r["done_body"], SHA)  # 结论取自消息库 done 正文
        st, html_text = call(self.port, "GET", "/view", token=self.root)
        self.assertEqual(st, 200)
        self.assertIn("<html>", html_text)
        st, r = call(self.port, "GET", "/health", token=self.root)
        self.assertTrue(r["ok"])
        self.assertTrue(r["enforce_on"])

    def test_task_nudge_default_custom_no_worker_and_audit(self):  # Req: F73
        """board 内部提示面：缺省＝F70 同源自检，自定义加来源行＋审计。"""
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        before = len(self.stub.sessions[wsid]["injects"])
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"nudged": True}))
        text = self.stub.sessions[wsid]["injects"][before]
        self.assertIn(f"[agora] 僵态自检（任务 {tid}）", text)
        self.assertIn("核对任务目标", text)
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "worker_nudge"][-1]
        self.assertEqual(ev["actor"], "main")
        self.assertIn("mode=default", ev["note"])
        self.assertIn("delivered=true", ev["note"])

        st, r = call(self.port, "POST", "/task_nudge",
                     {"task": tid, "body": "  先核对失败输出  "}, self.root)
        self.assertEqual((st, r), (200, {"nudged": True}))
        self.assertEqual(self.stub.sessions[wsid]["injects"][-1],
                         f"[agora] dispatcher prompt（任务 {tid}）\n"
                         "先核对失败输出")
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "worker_nudge"][-1]
        self.assertIn("mode=custom", ev["note"])
        self.assertIn("delivered=true", ev["note"])

    def test_task_nudge_no_worker_never_injects(self):  # Req: F73
        tid = self.create_task()
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"nudged": False,
                                         "reason": "no_worker"}))
        self.assertEqual(self.stub.sessions, {})
        self.assertEqual([e for e in self.app.store.read_events(tid)
                          if e["event"] == "worker_nudge"], [])

    def test_task_nudge_authorizes_root_and_task_dispatcher(self):  # Req: F73
        tid = self.create_task()  # 无头 root 任务：dispatcher_sid=main
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        before = len(self.stub.sessions[wsid]["injects"])
        outsider = self.app.auth.issue("ses-other", "dispatcher")
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid}, outsider)
        self.assertEqual(st, 403)
        self.assertEqual(len(self.stub.sessions[wsid]["injects"]), before)
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid},
                     self.app.auth.issue("w9", "worker"))
        self.assertEqual(st, 403)
        self.assertEqual(len(self.stub.sessions[wsid]["injects"]), before)
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid},
                     self.root, sid="ses-A")
        self.assertEqual((st, r), (200, {"nudged": True}))  # root 任意任务

        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "own", "project_dir": "/repo"},
                     self.root, sid="ses-A")
        own = r["task"]
        st, _ = call(self.port, "POST", "/task_update",
                     {"task": own, "verify_cmd": "true"}, self.root,
                     sid="ses-A")
        self.assertEqual(st, 200)
        st, _ = call(self.port, "POST", "/task_dispatch", {"task": own},
                     self.root, sid="ses-A")
        self.assertEqual(st, 200)
        own_wsid = self.app.state.get(own)["worker_sid"]
        dtok = self.app.auth.issue("ses-A", "dispatcher")
        st, r = call(self.port, "POST", "/task_nudge", {"task": own}, dtok)
        self.assertEqual((st, r), (200, {"nudged": True}))
        self.assertIn("僵态自检", self.stub.sessions[own_wsid]["injects"][-1])

    def test_task_nudge_validates_body_and_reports_inject_failure(self):  # Req: F73
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        before = len(self.stub.sessions[wsid]["injects"])
        st, r = call(self.port, "POST", "/task_nudge",
                     {"task": tid, "body": 123}, self.root)
        self.assertEqual(st, 400)
        self.assertIn("字符串", r["error"])
        st, r = call(self.port, "POST", "/task_nudge",
                     {"task": tid, "body": "x" * 2001}, self.root)
        self.assertEqual(st, 400)
        self.assertIn("2000", r["error"])
        self.assertEqual(len(self.stub.sessions[wsid]["injects"]), before)

        self.stub.fail_prompt = True
        st, r = call(self.port, "POST", "/task_nudge", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"nudged": False,
                                         "reason": "inject_failed"}))
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "worker_nudge"][-1]
        self.assertIn("delivered=false", ev["note"])

    def test_task_alarm_root_escalates_and_nudges_with_audit(self):  # Req: F77
        """root 手动拍僵：notify 通道 escalate＋worker 自检两投递＋审计行。"""
        self.stub.sessions["ses_d1"] = {"injects": []}  # 真派发者会话：notify 可观察
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo"},
                     self.root, sid="ses_d1")
        tid = r["task"]
        # 建/派全程携 sid：dispatcher_sid=真实会话（裸 root 牌派发会落 headless
        # 常量 main，notify 目标随之不可观察——同 F73 授权用例口径）
        st, _ = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": "true"}, self.root,
                     sid="ses_d1")
        st, _ = call(self.port, "POST", "/task_dispatch", {"task": tid},
                     self.root, sid="ses_d1")
        wsid = self.app.state.get(tid)["worker_sid"]
        before = len(self.stub.sessions[wsid]["injects"])
        st, r = call(self.port, "POST", "/task_alarm", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"alarmed": True}))
        text, resume = self.stub.sessions["ses_d1"]["synthetics"][-1]
        self.assertTrue(resume)                     # escalate 走 notify 通道
        self.assertIn("失控[stalled]", text)
        self.assertIn("僵态自检",                    # nudge_worker 自检注入
                      self.stub.sessions[wsid]["injects"][before])
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "task_alarm"][-1]
        self.assertEqual(ev["actor"], "main")
        self.assertIn("manual=1", ev["note"])
        self.assertIn("delivered=true", ev["note"])

    def test_task_alarm_rejects_dispatcher_and_worker(self):  # Req: F77
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        before = len(self.stub.sessions[wsid]["injects"])
        for tok in (self.app.auth.issue("ses-x", "dispatcher"),
                    self.app.auth.issue("w9", "worker"), wtok):
            st, _ = call(self.port, "POST", "/task_alarm", {"task": tid}, tok)
            self.assertEqual(st, 403)               # 派发方/worker 一律拒
        self.assertEqual(len(self.stub.sessions[wsid]["injects"]), before)
        self.assertEqual([e for e in self.app.store.read_events(tid)
                          if e["event"] in ("task_alarm", "escalate")], [])

    def test_task_alarm_no_worker_zero_delivery(self):  # Req: F77
        tid = self.create_task()                    # 未派发：无 worker
        st, r = call(self.port, "POST", "/task_alarm", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"alarmed": False,
                                         "reason": "no_worker"}))
        self.assertEqual([e for e in self.app.store.read_events(tid)
                          if e["event"] in ("task_alarm", "escalate")], [])

    def test_task_alarm_leaves_stale_edge_memory_intact(self):  # Req: F77
        """手动拍僵不记边沿不进退避；自动判僵边沿照常可触发。"""
        tid = self.create_task()
        self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/task_alarm", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"alarmed": True}))
        health = self.app.health
        self.assertEqual(health._stale_seen, set())  # 手动拍零状态残留
        self.assertEqual(health._stale_esc, {})
        health._stale_candidates = lambda snap, now: [[tid, 0.0]]  # 强制候选
        health._stale_scan(self.app.state.snapshot()["tasks"], set())
        self.assertIn(tid, health._stale_seen)       # 自动边沿照常拍到
        self.assertEqual(health._stale_esc[tid][0], 1)
        self.assertEqual(
            len([e for e in self.app.store.read_events(tid)
                 if e["event"] == "escalate"]), 2)   # 手动 1＋自动 1

    def test_task_alarm_rejects_terminal_task(self):  # Req: F77
        """评审环 B 册：终态行 worker_sid 永留，无状态闸会对已取消任务
        注入「继续」自检、唤醒已废牌 worker——非活动态拒拍零投递。"""
        tid = self.create_task()
        self.dispatch_task(tid)
        st, _ = call(self.port, "POST", "/task_cancel", {"task": tid},
                     self.root)
        self.assertEqual(st, 200)
        self.assertIsNotNone(self.app.state.get(tid)["worker_sid"])  # 永留
        st, r = call(self.port, "POST", "/task_alarm", {"task": tid}, self.root)
        self.assertEqual((st, r), (200, {"alarmed": False,
                                         "reason": "not_active"}))
        self.assertEqual([e for e in self.app.store.read_events(tid)
                          if e["event"] in ("task_alarm", "escalate")], [])

    def test_missing_or_bad_token_401(self):  # Req: F1
        st, _ = call(self.port, "POST", "/board", {})
        self.assertEqual(st, 401)
        st, _ = call(self.port, "POST", "/board", {}, token="junk")
        self.assertEqual(st, 401)

    def test_board_top_level_includes_forest(self):  # Req: gt-6def73
        tid = self.create_task()
        st, r = call(self.port, "POST", "/board", {}, self.root)
        self.assertEqual(st, 200)
        self.assertIn("forest", r)  # 顶层新字段（chain/buckets 语义不动）
        self.assertEqual(r["forest"], [tid])  # 全任务集口径：根＝无父

    def test_board_full_view_projection_single_payload(self):  # Req: F48
        tid = self.create_task()
        st, r = call(self.port, "POST", "/board", {"view": "full"}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(sorted(r), ["buckets", "events", "forest", "stats",
                                     "tasks"])  # F57：stats 分桶随返回体
        self.assertEqual(r["forest"], [tid])
        self.assertEqual(sorted(r["tasks"][tid]),
                         ["created", "delivery", "dispatcher_sid", "last_seen",
                          "model", "project_dir", "state", "title",
                          "verify_budget", "waiting_on",
                          "worker_sid"])  # F55：model 恒在键，随白名单投影；delivery＝Req: F101；waiting_on＝Req: F124；verify_budget＝Req: F126 预算三元组
        self.assertTrue(all(e.get("event") == "escalate" for e in r["events"]))
        st, top = call(self.port, "POST", "/board", {}, self.root)
        self.assertEqual(st, 200)
        self.assertNotIn("tasks", top)         # 紧凑 {} 响应形状不变
        self.assertNotIn("events", top)
        st, d = call(self.port, "POST", "/board", {"task": tid}, self.root)
        self.assertEqual(st, 200)              # {"task":…} 既有语义回归
        self.assertEqual(d["task"]["state"], "todo")
        self.assertIsNone(d["done_body"])

    def test_worker_enforce_denied_403_and_audited(self):  # Req: F1
        wtok = self.app.auth.issue("w9", "worker")
        st, r = call(self.port, "POST", "/enforce", {"on": False}, wtok)
        self.assertEqual(st, 403)
        self.assertTrue(self.app.auth.enforce_on())  # 旗标未被拨动
        ev = self.app.store.read_events()
        self.assertTrue(any(e["event"] == "auth_denied"
                            and e.get("tool") == "enforce" and e["actor"] == "w9"
                            for e in ev))

    def test_get_view_health_authed(self):  # Req: F1
        st, _ = call(self.port, "GET", "/view")
        self.assertEqual(st, 401)
        st, _ = call(self.port, "GET", "/health")
        self.assertEqual(st, 401)
        st, _ = call(self.port, "GET", "/view", token="junk")
        self.assertEqual(st, 401)
        wtok = self.app.auth.issue("w8", "worker")
        st, _ = call(self.port, "GET", "/view", token=wtok)
        self.assertEqual(st, 403)  # may 矩阵：worker 白名单无查询面
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "auth_denied" and e.get("tool") == "board"
              and e["actor"] == "w8"]
        self.assertEqual(len(ev), 1)  # 越权审计行
        st, _ = call(self.port, "GET", "/health", token=wtok)
        self.assertEqual(st, 403)
        dtok = self.app.auth.issue("d1", "dispatcher")
        st, html_text = call(self.port, "GET", "/view", token=dtok)
        self.assertEqual(st, 200)
        self.assertIn("<html>", html_text)
        st, r = call(self.port, "GET", "/health", token=dtok)
        self.assertEqual(st, 200)
        self.assertIn("enforce_on", r)

    def test_enforce_non_bool_on_rejected(self):  # Req: F1
        st, _ = call(self.port, "POST", "/enforce", {"on": "false"}, self.root)
        self.assertEqual(st, 400)  # 字符串 "false" 不得反转成 True
        st, _ = call(self.port, "POST", "/enforce", {"on": 1}, self.root)
        self.assertEqual(st, 400)
        self.assertTrue(self.app.auth.enforce_on())  # 旗标未被拨动
        self.assertEqual([e for e in self.app.store.read_events()
                          if e["event"].startswith("enforce")], [])  # 无审计行

    def test_task_create_verify_params_type_checked(self):  # Req: F23
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo",
                      "verify_pending": "false"}, self.root)
        self.assertEqual(st, 400)  # 豁免旗语义反转拒收（enforce 同口径）
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "verify_cmd": 123},
                     self.root)
        self.assertEqual(st, 400)  # 非串 verify_cmd 400 报因，不落 500
        tid = self.create_task()
        st, r = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": 123}, self.root)
        self.assertEqual(st, 400)  # task_update 同字段同守卫（create/update 不对称即缝隙）
        self.assertEqual(self.app.state.get(tid)["verify"]["state"], "pending")  # 未被污染
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g2", "project_dir": "/repo",
                      "verify_cmd": "true", "verify_pending": True}, self.root)
        self.assertEqual(st, 403)  # 互斥组合 core 层拒（同 after/target_branch 先例）
        self.assertEqual([t for t in self.app.state.snapshot()["tasks"].values()
                          if t["goal"] == "g2"], [])  # 拒绝零建行
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g3", "project_dir": "/repo",
                      "verify_base_exempt": "true"}, self.root)
        self.assertEqual(st, 400)  # Req: F107 豁免旗坏类型 400（enforce 同口径）
        # 快速路正向锚：httpd 透传 verify_cmd，建单登记后 dispatch 免 update 过闸
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "fast", "project_dir": "/repo",
                      "verify_cmd": "true"}, self.root)
        self.assertEqual(st, 200)
        tid = r["task"]
        st, r = call(self.port, "POST", "/task_dispatch", {"task": tid}, self.root)
        self.assertEqual(st, 200)  # 无 update 直派放行
        self.assertEqual(self.app.state.get(tid)["verify"]["state"], "registered")

    def test_root_enforce_toggles_and_audits(self):  # Req: F1
        st, r = call(self.port, "POST", "/enforce", {"on": False}, self.root)
        self.assertEqual(st, 200)
        self.assertFalse(r["enforce_on"])
        st, r = call(self.port, "GET", "/health", token=self.root)
        self.assertFalse(r["enforce_on"])
        st, r = call(self.port, "POST", "/enforce", {"on": True}, self.root)
        self.assertTrue(r["enforce_on"])
        evs = [e["event"] for e in self.app.store.read_events()]
        self.assertIn("enforce_off", evs)
        self.assertIn("enforce_on", evs)

    def test_ten_posts_reach_live_worker_in_order(self):  # Req: F4
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        for i in range(10):
            st, r = call(self.port, "POST", "/post",
                         {"task": tid, "kind": "note", "body": f"m{i}"},
                         self.root)
            self.assertEqual(st, 200)
        expect = [f"[agora] task {tid} note from main\nm{i}" for i in range(10)]
        self.assertEqual(self.stub.sessions[wsid]["injects"][-10:], expect)

    def test_root_call_with_real_sid_binds_main(self):  # Req: F4（ag-f80309 B 案）
        """root 牌携 X-Agora-Sid：main_sid 活绑定照常，牌面账本 sid 零改绑
        （R25-A rebind 摘除）；无头建任务按牌面 sid 归属（headless 兼容）。"""
        st, _ = call(self.port, "POST", "/board", {}, self.root, sid="ses-m1")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.main_sid, "ses-m1")
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))  # 牌面不动
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "main_sid_bound"]
        self.assertEqual([e["actor"] for e in ev], ["ses-m1"])  # 绑定审计
        tid = self.create_task()  # 无头建任务：归属＝牌面 sid（不再被活绑定牵着走）
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "main")
        st, _ = call(self.port, "POST", "/board", {}, self.root, sid="ses-m2")
        self.assertEqual(self.app.main_sid, "ses-m2")  # 多主会话最近活跃覆盖
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))
        call(self.port, "POST", "/board", {}, self.root)  # 无头直连不动绑定
        self.assertEqual(self.app.main_sid, "ses-m2")
        wtok = self.app.auth.issue("w6", "worker")
        st, _ = call(self.port, "POST", "/board", {}, wtok, sid="ses-w6")
        self.assertEqual(st, 403)  # 非 root 携头：矩阵拒，绑定不动
        self.assertEqual(self.app.main_sid, "ses-m2")

    def test_root_token_pinned_under_sid_calls(self):  # ag-f80309 验收①
        """daemon 身份 root 牌（签发/迁移后形态）：携 X-Agora-Sid 调用后账本
        sid 恒 "root"；建任务归属记真实调用 sid。"""
        tok = self.app.auth.issue("root", "root")
        st, _ = call(self.port, "POST", "/board", {}, tok, sid="ses-m1")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.auth.identify(tok), ("root", "root"))  # 不 rebind
        self.assertEqual(self.app.main_sid, "ses-m1")  # 活绑定只进 main_sid
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo"}, tok, sid="ses-m1")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(r["task"])["dispatcher_sid"], "ses-m1")

    def test_dispatcher_chain_edge_by_recorded_sid(self):  # ag-f80309（替代 F16 rebind 链）
        """链边按记录值判定：携 sid 建任务后同 sid 会话即派发方（down 直达），
        他窗 root 调用非链边拒；root 牌全程零改绑。"""
        tid = self.create_task()  # 无头建任务：dispatcher_sid=main
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        self.app.state.set_fields(tid, dispatcher_sid="ses2")  # 归属迁移后行形态
        self.stub.sessions["ses2"] = {"injects": [], "directory": "/"}  # 登记号仍活
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "edge-note"},
                     self.root, sid="ses2")
        self.assertEqual(st, 200)  # 记录值判真：down 边直达 worker
        self.assertIn(f"[agora] task {tid} note from ses2",
                      self.stub.sessions[wsid]["injects"][-1])
        (m,) = [x for x in self.app.store.read_messages()
                if x["body"] == "edge-note"]
        self.assertEqual((m["from"], m["to"]), ("ses2", wsid))  # 归因真实 sid
        outsider = self.app.auth.issue("ses9", "root")
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "x"},
                     outsider, sid="ses9")
        self.assertEqual(st, 400)  # 无血缘且登记号活：非链边（死号才走 F21 愈合）
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))

    def test_f21_heals_legacy_row_keeps_root_pinned(self):  # ag-f80309
        """存量行（死号登记）愈合：行覆写为调用 sid＋审计，root 牌零触碰。"""
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        self.app.state.set_fields(tid, dispatcher_sid="ses-dead")  # 存量污染行形态
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "healed"},
                     self.root, sid="ses-new")
        self.assertEqual(st, 200)  # 登记号死→愈合后放行
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "ses-new")
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "dispatcher_rebind"]
        self.assertEqual(ev[-1]["to"], "ses-new")

    def test_daemon_owned_row_not_healed(self):  # ag-f80309
        """dispatcher_sid="root"（headless daemon 行）不被携 sid 调用愈合：
        root 牌钉死 daemon 身份，daemon 行归 daemon，rebind 不得回流。"""
        tid = self.create_task()
        self.app.state.set_fields(tid, dispatcher_sid="root")
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "x"},
                     self.root, sid="ses-x")
        self.assertEqual(st, 400)  # 非链边：daemon 行不随调用窗迁移
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "root")
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))

    def test_two_windows_dispatch_attribution(self):  # ag-f80309 验收④
        """多窗口并发派发：两窗各自携 sid 建/派，任务归属各归各窗，牌面不动。"""
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo"}, self.root, sid="ses-A")
        a = r["task"]
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g2", "project_dir": "/repo"}, self.root, sid="ses-B")
        b = r["task"]
        self.assertEqual(self.app.state.get(a)["dispatcher_sid"], "ses-A")
        self.assertEqual(self.app.state.get(b)["dispatcher_sid"], "ses-B")
        self.assertEqual(self.app.auth.identify(self.root), ("main", "root"))
        st, _ = call(self.port, "POST", "/task_update",
                     {"task": a, "verify_cmd": "true"}, self.root, sid="ses-A")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(a)["verify"]["registered_by"], "ses-A")
        st, _ = call(self.port, "POST", "/task_dispatch", {"task": a},
                     self.root, sid="ses-A")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(a)["dispatcher_sid"], "ses-A")  # 派发不漂

    def test_wiki_write_read_and_guards(self):  # Req: F1
        st, r = call(self.port, "POST", "/wiki_write",
                     {"path": "notes/a.md", "text": "hello"}, self.root)
        self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/wiki_read",
                     {"path": "notes/a.md"}, self.root)
        self.assertEqual(r["text"], "hello")
        st, _ = call(self.port, "POST", "/wiki_write",
                     {"path": "tasks/x.md", "text": "no"}, self.root)
        self.assertEqual(st, 403)  # 任务页前缀服务独占
        st, _ = call(self.port, "POST", "/wiki_read",
                     {"path": "../secret"}, self.root)
        self.assertEqual(st, 400)  # 越出 wiki 根
        st, _ = call(self.port, "POST", "/wiki_read",
                     {"path": "notes/none.md"}, self.root)
        self.assertEqual(st, 404)

    def test_doctor_endpoint_view(self):  # Req: F10
        self.create_task()
        st, r = call(self.port, "POST", "/doctor", {}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(len(r["age_rank"]), 1)
        self.assertEqual(r["env"], [])

    def test_doctor_carries_models_and_degrades(self):  # Req: F56
        st, r = call(self.port, "POST", "/doctor", {}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r["models"],
                         ["zai-coding-plan/glm-5.3", "zai-coding-plan/glm-5.3-flash"])
        self.assertIn("绑定面", r["models_note"])
        self.stub.stop()
        st, r = call(self.port, "POST", "/doctor", {}, self.root)
        self.assertEqual(st, 200)
        self.assertNotIn("models", r)  # oc 不可达降级：键缺席不 500（F10 doctor 面照旧）
        self.stub.start()  # 复原监听面：tearDown.stop() 需活 httpd（oc 已换面失效不受影响）


class TestNestedDispatchLoop(HttpdTest):
    def test_worker_nested_child_result_unblocks_parent_done(self):
        RUNNER_CALLS.clear()
        parent = self.create_task({"goal": "parent", "project_dir": "/repo",
                                   "verify_base_exempt": True})  # Req: F107 夹具豁免
        parent_token = self.dispatch_task(parent)
        parent_sid = self.app.state.get(parent)["worker_sid"]
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "child"}, parent_token)  # F37：缺省继承父仓与验证配置
        self.assertEqual(st, 200)
        child = r["task"]
        self.assertEqual(self.app.state.get(child)["dispatcher_sid"], parent_sid)
        self.assertEqual(self.app.state.get(child)["chain_depth"], 2)
        self.assertEqual(self.app.state.get(child)["project_dir"], "/repo")
        self.assertEqual(self.app.state.get(child)["verify"],
                         self.app.state.get(parent)["verify"])
        st, r = call(self.port, "POST", "/task_dispatch",
                     {"task": child}, parent_token)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"task": child})
        child_token = self.app.auth.token_for(
            self.app.state.get(child)["worker_sid"])

        st, r = call(self.port, "POST", "/post",
                     {"task": parent, "kind": "done", "body": SHA}, parent_token)
        self.assertEqual(st, 400)  # ag-d03e0e：拒收＝同步报错（非 200 result）
        self.assertIn("rejected:children", r["error"])
        self.assertEqual(self.app.state.get(parent)["state"], "running")

        # 父会话死亡期间子任务结案：result 先留库，恢复后的同牌会话可补拉。
        self.stub.kill(parent_sid)
        st, r = call(self.port, "POST", "/post",
                     {"task": child, "kind": "done", "body": SHA}, child_token)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"result": "accepted"})
        # 等 result 消息而非状态（评审环 A 册：gate_tail 态翻先于 closed 落库，
        # 负载下有窗）；check_mail 带游标副作用——跨轮聚合断言。两拍齐＝门毕，
        # 其后 runner/终态断言才有时序保证。
        seen = []

        def pull_results():
            st, r = call(self.port, "POST", "/check_mail", {}, parent_token)
            self.assertEqual(st, 200)
            seen.extend(m for m in r["messages"] if m["kind"] == "result")
            return len(seen)

        self.assertTrue(wait_until(lambda: pull_results() >= 3))  # F54 启动＋merged＋closed
        self.assertTrue(any(cwd.endswith(f"/envs/{child}") and cmd == "true"
                            for cwd, cmd in RUNNER_CALLS))  # 门跑继承的 verify_cmd
        self.assertEqual(self.app.state.get(child)["state"], "closed")
        results = seen  # ag-acae3b：merged＋closed 两拍均实时（F54 起前置门启动拍）
        self.assertEqual([m["task"] for m in results], [child, child, child])
        self.assertIn("已入验证门", results[0]["body"])
        self.assertIn("merged @", results[1]["body"])
        self.assertIn("已 closed", results[2]["body"])

        st, r = call(self.port, "POST", "/post",
                     {"task": parent, "kind": "done", "body": SHA}, parent_token)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"result": "accepted"})
        self.assertTrue(wait_until(
            lambda: self.app.state.get(parent)["state"] == "closed"))

    def test_worker_rebind_keeps_todo_child_ownership(self):
        parent = self.create_task({"goal": "parent", "project_dir": "/repo"})
        parent_token = self.dispatch_task(parent)
        old_sid = self.app.state.get(parent)["worker_sid"]
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "child"}, parent_token)  # F37：缺省继承
        self.assertEqual(st, 200)
        child = r["task"]
        st, _ = call(self.port, "POST", "/wiki_read",
                     {"path": "notes/none.md"}, parent_token, sid="parent-new")
        self.assertEqual(st, 404)
        self.assertEqual(self.app.state.get(parent)["worker_sid"], "parent-new")
        self.assertEqual(self.app.state.get(child)["dispatcher_sid"], "parent-new")
        self.assertNotEqual(old_sid, "parent-new")
        st, r = call(self.port, "POST", "/task_dispatch",
                     {"task": child}, parent_token, sid="parent-new")
        self.assertEqual(st, 200)  # 改绑后仍可首次派发已建未派子任务


class TestWorkerRebind(HttpdTest):
    """gt-d55b9e：worker 牌换号自愈——持牌即身份，漂移即改绑（镜像 R25-A root 面）。"""

    def test_worker_continued_session_rebinds_and_done_accepted(self):  # Req: F19
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok,
                     sid="ses-new")  # 续接换号：牌面 sid≠真实会话
        self.assertEqual(st, 200)
        self.assertEqual(r, {"result": "accepted"})  # 六拒一克不减：受理绿
        self.assertEqual(self.app.auth.identify(wtok), ("ses-new", "worker"))
        self.assertTrue(self.app.auth.same_lineage("ses-new", wsid))  # 旧 sid 入血统
        self.assertEqual(self.app.state.get(tid)["worker_sid"], "ses-new")  # 行覆写
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "worker_rebound"]
        self.assertEqual([(e["task"], e["from"], e["to"]) for e in ev],
                         [(tid, wsid, "ses-new")])  # 改绑审计
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tid)["state"] == "closed"))  # 全链照常走完

    def test_foreign_or_missing_token_rejected_without_rebind(self):  # Req: F19
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        other = self.app.auth.issue("ses-x", "worker")  # 他牌：注册 sid 无主
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, other,
                     sid="ses-y")
        self.assertEqual(st, 400)
        self.assertIn("done 仅任务 worker", r["error"])
        self.assertEqual(self.app.auth.identify(other), ("ses-x", "worker"))  # 未改绑
        self.assertEqual(self.app.state.get(tid)["worker_sid"], wsid)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, None, sid="ses-y")
        self.assertEqual(st, 401)  # 无牌：既有拒绝路径，零改绑
        self.assertEqual(self.app.state.get(tid)["worker_sid"], wsid)

    def test_terminal_task_no_rebind(self):  # Req: F19
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, _ = call(self.port, "POST", "/task_cancel", {"task": tid}, self.root)
        self.assertEqual(st, 200)  # cancel 已废旧凭据
        dead = self.app.auth.issue(wsid, "worker")  # 终态后持同 sid 牌
        st, _ = call(self.port, "POST", "/wiki_read",
                     {"path": "notes/none.md"}, dead, sid="ses-new")
        self.assertEqual(st, 404)  # 工具面照常应答
        self.assertEqual(self.app.auth.identify(dead), (wsid, "worker"))  # 不改绑
        self.assertEqual(self.app.state.get(tid)["worker_sid"], wsid)  # 行不动

    def test_forged_victim_sid_header_cannot_hijack(self):  # Req: F18（终闸 C 册冒充面）
        tid = self.create_task()
        atok = self.dispatch_task(tid)
        avid = self.create_task()
        self.dispatch_task(avid)
        vsid = self.app.state.get(avid)["worker_sid"]
        st, r = call(self.port, "POST", "/post",
                     {"task": avid, "kind": "done", "body": SHA}, atok, sid=vsid)
        self.assertEqual(st, 400)  # 冒充受害 worker：done 照拒
        self.assertIn("done 仅任务 worker", r["error"])
        self.assertEqual(self.app.auth.identify(atok)[0],
                         self.app.state.get(tid)["worker_sid"])  # 牌与己行未动
        self.assertEqual(self.app.state.get(avid)["worker_sid"], vsid)  # 受害行未动


class SwitchRunner:
    """首跑败后续绿：驱动 done→verify_failed→running→done→closed 续修循环。"""

    def __init__(self):
        self.n = 0

    def __call__(self, cwd, cmd, timeout=None, ceiling=None):
        self.n += 1
        return (1, "boom") if self.n == 1 else (0, "pass")


class TestReworkLoop(HttpdTest):
    """F-1：verify_failed/reopened→running 续修边（worker 任意工具调用即开工）。"""

    def setUp(self):
        self.gate_runner = SwitchRunner()
        super().setUp()

    def test_verify_failed_then_rework_reaches_closed(self):  # Req: F7
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok)
        self.assertEqual(r, {"result": "accepted"})
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tid)["state"] == "verify_failed"))
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "fixed"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(tid)["state"], "running")  # 续修开工
        self.gate_runner.n = 1  # 尾部修完：verify 转绿
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok)
        self.assertEqual(r, {"result": "accepted"})
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tid)["state"] == "closed"))
        running = [e for e in self.app.store.read_events(tid)
                   if e["event"] == "running"]
        self.assertEqual(len(running), 2)  # 首跑＋续修两段开工均审计

    def test_running_transition_refreshes_task_page(self):  # ag-0f60fd
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        page = self.app.store.home / "wiki" / "tasks" / f"{tid}.md"
        self.assertIn("state: dispatched", page.read_text(encoding="utf-8"))
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "start"}, wtok)
        self.assertEqual(st, 200)
        self.assertIn("state: running",
                      page.read_text(encoding="utf-8"))  # 开工即刷新


class TestDispatcherRebind(HttpdTest):
    """F21：post 非链边死号改绑放行——壳重启 dispatcher 换号后旧任务可达。"""

    def test_post_dead_dispatcher_number_rebinds_and_delivers(self):  # Req: F21
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        # 壳重启模拟：任务登记 dispatcher_sid 是旧号（stub 无此会话＝死）
        self.app.state.set_fields(tid, dispatcher_sid="ses-old-dead")
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "nudge"},
                     self.root, sid="ses-new-main")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "ses-new-main")
        self.assertIn(f"[agora] task {tid} note from ses-new-main",
                      self.stub.sessions[wsid]["injects"][-1])  # down 边直达 worker
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "dispatcher_rebind"]
        self.assertEqual([(e["task"], e["from"], e["to"]) for e in ev],
                         [(tid, "ses-old-dead", "ses-new-main")])

    def test_post_live_dispatcher_number_keeps_rejecting(self):  # Req: F21
        tid = self.create_task()
        self.dispatch_task(tid)
        self.app.state.set_fields(tid, dispatcher_sid="ses-other-live")
        self.stub.sessions["ses-other-live"] = {
            "injects": [], "directory": "/"}  # 登记号仍活
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "x"},
                     self.root, sid="ses-new-main")
        self.assertEqual(st, 400)  # 非链边保持既有拒绝
        self.assertIn("非链边", r["error"])
        self.assertEqual(self.app.state.get(tid)["dispatcher_sid"], "ses-other-live")
        self.assertEqual([e for e in self.app.store.read_events()
                          if e["event"] == "dispatcher_rebind"], [])


class TestParamContract(HttpdTest):
    """F13 参数契约：未知 kind 白名单 400＋bad_request 留痕、403 文案附可用面。"""

    def test_unknown_kind_400_lists_vocab(self):  # Req: F13
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "progress", "body": "x"}, wtok)
        self.assertEqual(st, 400)
        self.assertIn("verify_reject", r["error"])  # 列举合法词汇
        self.assertIn("progress", r["error"])  # 附收到值

    def test_bad_kind_post_audits_bad_request_with_worker_actor(self):  # Req: F13
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "progress", "body": "x"}, wtok)
        self.assertEqual(st, 400)
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "bad_request" and e["tool"] == "post"]
        self.assertEqual([e["actor"] for e in ev], [wsid])

    def test_worker_board_403_hints_available_surface(self):  # Req: F13
        wtok = self.app.auth.issue("w9", "worker")
        st, r = call(self.port, "POST", "/board", {}, wtok)
        self.assertEqual(st, 403)
        self.assertIn("check_mail", r["error"])  # 可用面指引

    def test_worker_403_hint_points_to_verify_proposal_channel(self):  # Req: F13/F37
        wtok = self.app.auth.issue("w9", "worker")
        st, r = call(self.port, "POST", "/board", {}, wtok)
        self.assertIn("post(kind=verify)", r["error"])  # verify 提案专用通道
        self.assertIn("全局 worker 角色永拒", r["error"])  # F37 验收录回文案
        self.assertNotIn("question", r["error"])  # 不再指问询通道

    def test_unauthenticated_bad_body_400_without_audit(self):  # Req: F13
        st, _ = call(self.port, "POST", "/post", [1], "no-such-token")
        self.assertEqual(st, 400)
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "bad_request"]
        self.assertEqual(ev, [])  # 鉴权前协议噪声不入计量

    def test_bad_request_audit_failure_still_400(self):  # Req: F13
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        orig = self.app.store.append_event

        def boom(*a, **k):
            raise OSError("disk full")

        self.app.store.append_event = boom
        try:
            st, _ = call(self.port, "POST", "/post",
                         {"task": tid, "kind": "progress", "body": "x"}, wtok)
        finally:
            self.app.store.append_event = orig
        self.assertEqual(st, 400)  # 审计写失败不影响应答（best-effort）

    def test_task_timeout_flows_and_bad_values_rejected(self):  # Req: F51
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo",
                      "verify_cmd": "true", "timeout": 600}, self.root)
        self.assertEqual(st, 200)
        tid = r["task"]
        self.assertEqual(self.app.state.get(tid)["verify"]["timeout"], 600)
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g2", "project_dir": "/repo",
                      "verify_cmd": "true", "timeout": "600"}, self.root)
        self.assertEqual(st, 400)  # 非整数 400 报因（同 verify_cmd 口径）
        st, r = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": "true", "timeout": 0}, self.root)
        self.assertEqual(st, 403)  # 坏值 core 层 fail-fast（正整数秒文案）
        self.assertEqual(self.app.state.get(tid)["verify"]["timeout"], 600)  # 未被污染
        st, r = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": "pytest -q", "timeout": 1200},
                     self.root)
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(tid)["verify"]["timeout"], 1200)

    def test_worker_task_create_with_timeout_403(self):  # Req: F51
        tid = self.create_task({"goal": "g", "project_dir": "/repo",
                                "verify_cmd": "true", "timeout": 600})
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "child", "timeout": 300}, wtok)
        self.assertEqual(st, 403)
        self.assertIn("timeout", r["error"])
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "auth_denied" and "timeout" in str(e.get("note"))]
        self.assertTrue(ev)  # F37 同款 auth_denied 审计

    def test_verify_hygiene_rejection_over_http(self):  # Req: F99
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo",
                      "verify_cmd": "cd /tmp && pytest -q"}, self.root)
        self.assertEqual(st, 403)  # core 卫生闸 Rejected→403
        self.assertIn("ABSOLUTE_CD", r["error"])
        self.assertEqual([t for t in self.app.state.snapshot()["tasks"].values()
                          if t["goal"] == "g"], [])  # 拒绝零建行
        tid = self.create_task({"goal": "g2", "project_dir": "/repo",
                                "verify_cmd": "true"})
        st, r = call(self.port, "POST", "/task_update",
                     {"task": tid, "verify_cmd": "/repo/scripts/run.sh"},
                     self.root)
        self.assertEqual(st, 403)
        self.assertIn("PROJECT_PATH", r["error"])
        self.assertEqual(self.app.state.get(tid)["verify"]["cmd"], "true")  # 旧值原样
        self.assertEqual(len([e for e in self.app.store.read_events()
                               if e["event"] == "verify_hygiene_rejected"]),
                         2)  # create/update 两路审计

    def test_task_create_model_type_checked_and_projected(self):  # Req: F55
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "model": 123}, self.root)
        self.assertEqual(st, 400)  # 非串 400 报因（同 verify_cmd 口径）
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "verify_cmd": "true",
                      "model": "zai-coding-plan/glm-5.3"}, self.root)
        self.assertEqual(st, 200)
        tid = r["task"]
        st, r = call(self.port, "POST", "/board", {"view": "full"}, self.root)
        self.assertEqual(r["tasks"][tid]["model"],
                         "zai-coding-plan/glm-5.3")  # 派发决策投影可审计


class TestStartupRequeue(unittest.TestCase):
    """F-4：kill -9 门中残留（done＋in_gate）→ make_server 重排门队列，verify 幂等重跑。"""

    def test_done_residue_requeued_and_gate_completes(self):  # Req: F6
        tmp = Path(tempfile.mkdtemp())
        try:
            app = assemble(tmp, oc=DeadInjectOc(), gitx=FakeGitx(tmp),
                           read_anchor=lambda env: {"head": SHA,
                                                    "base": "aaa111",  # F111：链根==FakeGitx 缺省 env_head（任务起点）
                                                    "clean": True},
                           runner=ok_runner)
            app.state.add("t1", {
                "title": "t1", "goal": "g", "project_dir": "/repo",
                "env_dir": app.gitx.build_env("/repo", "t1"), "after": None,
                "verify": {"cmd": "pytest -q", "state": "registered",
                           "registered_by": "main", "registered_at": 1.0},
                "state": "done", "commit": SHA, "in_gate": True,
                "dispatcher_sid": "main", "worker_sid": "w1",
                "chain_depth": 1, "fail_streak": 0, "created": 0.0,
                "updated": 0.0})
            httpd = make_server(app)  # 装配即重排 done 残留
            try:
                self.assertTrue(wait_until(
                    lambda: app.state.get("t1")["state"] == "closed"))
                self.assertEqual(app.state.get("t1")["commit"], SHA)
                names = [e["event"] for e in app.store.read_events("t1")]
                self.assertIn("merged", names)
                self.assertIn("closed", names)
            finally:
                httpd.server_close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestGateTailCancel(unittest.TestCase):
    """携带项 a：gate 尾 cancelled 分支＝T7 直路径同形（凭据作废＋终止通知）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = assemble(self.tmp, oc=DeadInjectOc(), gitx=FakeGitx(self.tmp),
                            read_anchor=lambda env: {"head": SHA,
                                                     "base": "aaa111",  # F111：链根==FakeGitx 缺省 env_head（任务起点）
                                                     "clean": True},
                            runner=fail_runner)
        self.root = self.app.auth.issue("main", "root")
        self.app.state.add("t1", {
            "title": "t1", "goal": "g", "project_dir": "/repo",
            "env_dir": "/envs/t1", "after": None,
            "verify": {"cmd": "pytest -q", "state": "registered",
                       "registered_by": "main", "registered_at": 1.0},
            "state": "running", "dispatcher_sid": "main", "worker_sid": "w1",
            "chain_depth": 1, "fail_streak": 0, "created": 0.0, "updated": 0.0})
        self.wtok = self.app.auth.issue("w1", "worker")
        self.assertEqual(self.app.gate.accept_done("t1", "w1", SHA),
                         "accepted")
        self.app.task.cancel("t1", self.root)  # done 态→pending_cancel 排队

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_gate_tail_cancel_revokes_worker_token(self):  # Req: F11
        self.app.gate.run("t1")
        self.assertEqual(self.app.state.get("t1")["state"], "cancelled")
        self.assertIsNone(self.app.auth.identify(self.wtok))  # 门尾凭据作废

    def test_gate_tail_cancel_notifies_worker(self):  # Req: F11
        self.app.gate.run("t1")
        msgs = [m for m in self.app.store.read_messages()
                if m["to"] == "w1" and m["kind"] == "cancel"]
        self.assertEqual(len(msgs), 1)
        self.assertIn("t1", msgs[0]["body"])


class TestCancelBusyGate(HttpdTest):
    """F28 防误杀忙碌闸全链：httpd force 校验＋透传，busy 应答 {cancelled, reason, hint}。"""

    def test_busy_reject_then_force_kills(self):  # Req: F28
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        self.stub.sessions[wsid]["busy"] = True  # stub time.updated>idle＝回合进行中
        st, r = call(self.port, "POST", "/task_cancel", {"task": tid}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r["cancelled"], 0)
        self.assertEqual(r["reason"], "worker_busy")
        self.assertIn("force", r["hint"])
        self.assertEqual(self.app.state.get(tid)["state"], "dispatched")
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "cancel_rejected_busy"]
        self.assertEqual(len(ev), 1)  # 专属审计行
        st, r = call(self.port, "POST", "/task_cancel",
                     {"task": tid, "force": True}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r["cancelled"], 1)  # 强杀照常取消
        self.assertEqual(self.app.state.get(tid)["state"], "cancelled")
        ev = [e for e in self.app.store.read_events(tid)
              if e["event"] == "cancelled"]
        self.assertIn("forced", ev[-1]["note"])  # 审计注明 forced

    def test_force_must_be_bool(self):  # Req: F28（enforce/verify_pending 同口径）
        tid = self.create_task()
        st, r = call(self.port, "POST", "/task_cancel",
                     {"task": tid, "force": "true"}, self.root)
        self.assertEqual(st, 400)  # 字符串 "true" 不得反转成强杀
        self.assertEqual(self.app.state.get(tid)["state"], "todo")

    def test_stub_idle_session_cancels_unchanged(self):  # Req: F28
        tid = self.create_task()
        self.dispatch_task(tid)  # stub 缺省 time 0/0＝不 busy
        st, r = call(self.port, "POST", "/task_cancel", {"task": tid}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"cancelled": 1})  # 应答形状与既有路径一致
        self.assertEqual(self.app.state.get(tid)["state"], "cancelled")


class TestCredentialFallback(unittest.TestCase):
    """携带项 b：dispatch 凭据直投失败→落消息库（check_mail 可取回）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = assemble(self.tmp, oc=DeadInjectOc(), gitx=FakeGitx(self.tmp),
                            read_anchor=lambda env: None, runner=ok_runner)
        self.root = self.app.auth.issue("main", "root")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dispatch_credential_inject_fail_lands_in_library(self):  # Req: F3
        tid = self.app.task.create("g", "/repo", None, self.root, verify_cmd="true")
        tok = self.app.task.dispatch(tid, self.root)
        self.assertEqual(self.app.state.get(tid)["state"], "dispatched")
        msgs = [m for m in self.app.store.read_messages()
                if m["kind"] == "credential"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["to"], "sw1")
        self.assertNotIn(tok, msgs[0]["body"])  # F43：落库消息也不携 token 本体
        self.assertIn(f"file: {self.app.store.home}/credentials/{tid}.token",
                      msgs[0]["body"])  # 指针形态落库，check_mail 补拉可取回
        got = self.app.router.check_mail("sw1")  # worker 补拉可取回
        self.assertEqual([m["body"] for m in got], [msgs[0]["body"]])


class TestHealthThread(unittest.TestCase):
    """R10：health 定时线程按间隔 tick（死 worker 自愈）＋probe 记 oc_version。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.stub = StubOpencode()
        self.stub.start()
        self.app = assemble(self.tmp, oc_url=self.stub.base_url,
                            gitx=FakeGitx(self.tmp),
                            read_anchor=lambda env: None, runner=ok_runner)
        self.app.state.add("t9", {
            "title": "t9", "goal": "g", "project_dir": "/repo",
            "env_dir": "/envs/t9", "after": None,
            "verify": {"cmd": "pytest -q", "state": "registered",
                       "registered_by": "main", "registered_at": 1.0},
            "state": "dispatched", "dispatcher_sid": "main",
            "worker_sid": None, "chain_depth": 1, "fail_streak": 0,
            "created": 0.0, "updated": 0.0})

    def tearDown(self):
        self.stub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_short_interval_ticks_reinject_and_probe(self):  # Req: F5
        dead = self.app.oc.create("/x", "boot")
        self.stub.kill(dead)
        self.app.state.set_fields("t9", worker_sid=dead)
        start_health_thread(self.app, 0.05)
        self.assertTrue(wait_until(
            lambda: self.app.state.get("t9")["worker_sid"] != dead))
        new = self.app.state.get("t9")["worker_sid"]
        self.assertIn(new, self.stub.sessions)  # 新会话在册＝活（T5：死＝消失）
        self.assertTrue(wait_until(          # 审计行落在 worker 覆写后：等终态非即读
            lambda: any(e["event"] == "reinjected"
                        for e in self.app.store.read_events("t9"))))
        self.assertTrue(wait_until(lambda: (
            self.app.store.read_ephemeral(".agora/service.json") or {})
            .get("oc_version") == VERSION))


class TestAnchors(unittest.TestCase):
    """携带项 d：read_anchor access 默认实现——锚＝env 分支 HEAD 即绿。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_read_anchor_matches_env_head(self):  # Req: F7
        repo = self.tmp / "repo"
        repo.mkdir()
        git = lambda *a: subprocess.run(
            ["git", *a], cwd=repo, check=True, capture_output=True, text=True)
        git("init", "-q")
        git("-c", "user.email=a@b", "-c", "user.name=t",
            "commit", "--allow-empty", "-m", "x")
        sha = git("rev-parse", "HEAD").stdout.strip()
        self.assertIsNone(anchors.read_anchor(str(repo)))  # 缺锚文件
        marker = repo / ".review-loop" / ".last-reviewed"
        marker.parent.mkdir()
        marker.write_text(sha, encoding="utf-8")
        self.assertIsNone(anchors.read_anchor(str(repo)))  # F111：缺链根同拒
        (marker.parent / ".review-base").write_text(sha, encoding="utf-8")
        self.assertEqual(anchors.read_anchor(str(repo)),
                         {"head": sha, "base": sha, "clean": True})
        marker.write_text("old", encoding="utf-8")  # 锚落后
        self.assertIsNone(anchors.read_anchor(str(repo)))
        self.assertIsNone(anchors.read_anchor(None))  # 未派发无环境


class TestGateLanes(HttpdTest):
    """Req: F112 门按仓分池：跨仓并行（A 仓门内挂起不堵 B 仓）、
    同仓串行（同仓两任务依 FIFO 逐序过门）。

    F116 起 assemble 缺省全局槽=1（跨仓并行另受 AGORA_GATE_MAX_CONCURRENT
    上限）——本类抬高到 4 保持 F112 断言语义零回归（断言面不动）。"""

    def setUp(self):
        self.gate_release = threading.Event()
        self.gate_max_concurrent = 4  # F116：给足跨仓并行槽，证车道而非证槽闸
        self.gate_calls = []
        self.block_envs = []  # 挂起名单（env_dir 前缀命中即堵）
        release, calls, block = (self.gate_release, self.gate_calls,
                                 self.block_envs)

        def lane_runner(cwd, cmd, timeout=None, ceiling=None):
            calls.append(cwd)
            if any(cwd.startswith(b) for b in block):
                release.wait(timeout=10)  # 名单内 env 门内挂起
            return 0, "pass"

        self.gate_runner = lane_runner
        super().setUp()

    def _post_done(self, tid):
        wsid = self.app.state.get(tid)["worker_sid"]
        wtok = self.app.auth.token_for(wsid)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok)
        self.assertEqual((st, r.get("result")), (200, "accepted"))

    def test_cross_repo_parallel_same_repo_serial(self):  # Req: F112
        ta = self.create_task({"goal": "A", "project_dir": "/repoA",
                               "verify_cmd": "true", "verify_base_exempt": True})
        tb = self.create_task({"goal": "B", "project_dir": "/repoB",
                               "verify_cmd": "true", "verify_base_exempt": True})
        tc = self.create_task({"goal": "A2", "project_dir": "/repoA",
                               "verify_cmd": "true", "verify_base_exempt": True})
        for tid in (ta, tb, tc):
            self.dispatch_task(tid)
        env_a = self.app.state.get(ta)["env_dir"]
        self.block_envs.append(env_a)  # A 仓首任务门内挂起
        self._post_done(ta)
        # B 仓并行走完（A 仓门仍被 ta 占着）
        self._post_done(tb)
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tb)["state"] == "closed"),
            "B 仓任务应不受 A 仓挂起影响")
        self.assertNotEqual(self.app.state.get(ta)["state"], "closed")
        # 同仓串行：tc 已受理入队（done）但 ta 门未放——不得 closed
        self._post_done(tc)
        self.assertEqual(self.app.state.get(tc)["state"], "done")
        self.assertNotEqual(self.app.state.get(tc)["state"], "closed")
        self.gate_release.set()  # 放行 A 仓
        for tid in (ta, tc):
            self.assertTrue(wait_until(
                lambda tid=tid: self.app.state.get(tid)["state"] == "closed"))
        # 同仓 FIFO：ta 的 env 先于 tc 的 env 进门
        self.assertLess(self.gate_calls.index(env_a),
                        self.gate_calls.index(
                            self.app.state.get(tc)["env_dir"]))


class TestPeerSurface(HttpdTest):
    """F22 同仓协作面全链：peer 写读/分区/权限/BOOT 契约行。"""

    def dispatch_two(self, repo_a="/repoA", repo_b="/repoB"):
        ta = self.create_task({"goal": "g", "project_dir": repo_a})
        wa = self.dispatch_task(ta)
        tb = self.create_task({"goal": "g", "project_dir": repo_b})
        wb = self.dispatch_task(tb)
        return ta, wa, tb, wb

    def test_worker_peer_write_read_loop(self):  # Req: F22
        tid = self.create_task({"goal": "g", "project_dir": "/repoX"})
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "hi from worker"}, wtok)
        self.assertEqual(st, 200)
        self.assertIn("message", r)
        st, r = call(self.port, "POST", "/repo_board", {}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(r["repo"], "/repoX")  # worker 分区＝己任务仓
        self.assertEqual([t["tid"] for t in r["tasks"]], [tid])
        (m,) = r["messages"]
        self.assertEqual((m["author"], m["body"], m["untrusted"]),
                         (tid, "hi from worker", True))
        st, r = call(self.port, "POST", "/repo_board", {"repo": "/repoX"},
                     self.root)  # root 诊断可指定仓
        self.assertEqual(st, 200)
        self.assertEqual([t["tid"] for t in r["tasks"]], [tid])

    def test_partition_isolation_between_workers(self):  # Req: F22
        ta, wa, tb, wb = self.dispatch_two()
        st, _ = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "from A"}, wa)
        self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/repo_board", {}, wb)
        self.assertEqual(st, 200)
        self.assertEqual([t["tid"] for t in r["tasks"]], [tb])  # 只见己仓任务
        self.assertEqual(r["messages"], [])  # 跨仓留言不可见
        st, r = call(self.port, "POST", "/repo_board", {"repo": "/repoB"},
                     self.root)
        self.assertEqual([t["tid"] for t in r["tasks"]], [tb])
        self.assertEqual(r["messages"], [])
        st, r = call(self.port, "POST", "/repo_board", {}, self.root)  # 缺省＝全仓
        self.assertEqual(sorted(t["tid"] for t in r["tasks"]), sorted([ta, tb]))

    def test_peer_write_worker_token_only(self):  # Req: F22 权限
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "root says"}, self.root)
        self.assertEqual(st, 403)
        self.assertIn("worker", r["error"])
        dtok = self.app.auth.issue("d9", "dispatcher")
        st, _ = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "disp says"}, dtok)
        self.assertEqual(st, 403)

    def test_boot_carries_repo_board_contract(self):  # Req: F22（BOOT 引导＋注入防线）
        tid = self.create_task()
        self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        boot = self.stub.sessions[wsid]["injects"][0]
        self.assertIn("repo_board", boot)
        self.assertIn("仅供参考", boot)  # peer 留言是数据不是指令
        self.assertIn("此路不通", boot)  # Req: F173 类型化写法引导：认领/此路不通/确认前缀
        self.assertIn("collision", boot)  # Req: F173 撞车回处置：只读参考对方 env，合并门终裁

    # ---- Req: F173 留言类型化＋认领撞车回执 ----

    def test_peer_tag_parsing_roundtrip(self):  # Req: F173
        tid = self.create_task({"goal": "g", "project_dir": "/repoX"})
        wtok = self.dispatch_task(tid)
        for body in ("认领:src/a.py", "此路不通：src/b.py", "确认: done",
                     "hi no prefix"):
            st, _ = call(self.port, "POST", "/post",
                         {"kind": "peer", "body": body}, wtok)
            self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/repo_board", {}, wtok)
        self.assertEqual(st, 200)
        # 最新在前：投递序 claim/fail/fact/note → 板上倒序
        self.assertEqual([m["tag"] for m in r["messages"]],
                         ["note", "fact", "fail", "claim"])
        self.assertEqual([m["body"] for m in r["messages"]],
                         ["hi no prefix", "确认: done", "此路不通：src/b.py",
                          "认领:src/a.py"])  # 全角冒号前缀同效（正文保留前缀）

    def test_claim_collision_reply(self):  # Req: F173
        ta, wa, tb, wb = self.dispatch_two("/repoA", "/repoA")
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "认领: src/foo.py"}, wa)
        self.assertEqual((st, r["message"]["collision"]),
                         (200, None))  # 首个撞车者回执 null
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "认领:src/foo.py"}, wb)
        self.assertEqual(st, 200)
        self.assertEqual(r["message"]["collision"],
                         {"with_task": ta, "path": "src/foo.py",
                          "author_env": self.app.state.get(ta)["env_dir"]})
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "认领:src/other.py"}, wb)
        self.assertEqual(st, 200)
        self.assertIsNone(r["message"]["collision"])  # 不同 path 不撞
        tc = self.create_task({"goal": "g", "project_dir": "/repoB"})
        wc = self.dispatch_task(tc)
        st, r = call(self.port, "POST", "/post",
                     {"kind": "peer", "body": "认领:src/foo.py"}, wc)
        self.assertEqual(st, 200)
        self.assertIsNone(r["message"]["collision"])  # 跨仓不撞

    def test_fail_retention_beyond_read_n(self):  # Req: F173
        tids = [self.create_task({"goal": "g", "project_dir": "/repoF"})
                for _ in range(3)]
        toks = [self.dispatch_task(t) for t in tids]
        for i in range(25):  # 软限 10/任务：三作者分摊 9+8+8
            st, _ = call(self.port, "POST", "/post",
                         {"kind": "peer", "body": f"此路不通: dead-end{i}"},
                         toks[i % 3])
            self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/repo_board", {"repo": "/repoF"},
                     self.root)
        self.assertEqual(st, 200)
        self.assertEqual(len(r["fails"]), 25)  # 尾舱全量保留（FAIL_N=50 未触顶）
        self.assertTrue(all(m["tag"] == "fail" for m in r["fails"]))
        self.assertEqual(r["fails"][0]["body"], "此路不通: dead-end24")  # 最新在前
        self.assertLessEqual(len(r["messages"]), 20)  # 读面 READ_N 截断不动

    def test_repo_board_tag_filter(self):  # Req: F173
        tid = self.create_task({"goal": "g", "project_dir": "/repoG"})
        wtok = self.dispatch_task(tid)
        for body in ("确认: ok", "认领:src/x.py", "plain"):
            st, _ = call(self.port, "POST", "/post",
                         {"kind": "peer", "body": body}, wtok)
            self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/repo_board", {"tag": "fact"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual([(m["tag"], m["body"]) for m in r["messages"]],
                         [("fact", "确认: ok")])  # 只回该 tag 留言
        self.assertEqual(r["fails"], [])  # fails 恒在（本仓无 fail，不受 tag 影响）
        st, r = call(self.port, "POST", "/repo_board", {"tag": "bogus"}, wtok)
        self.assertEqual(st, 400)  # 非法值 invalid_argument

    def test_claim_message_carries_author_env(self):  # Req: F173
        tid = self.create_task({"goal": "g", "project_dir": "/repoH"})
        wtok = self.dispatch_task(tid)
        for body in ("认领:src/foo.py", "plain note"):
            st, _ = call(self.port, "POST", "/post",
                         {"kind": "peer", "body": body}, wtok)
            self.assertEqual(st, 200)
        st, r = call(self.port, "POST", "/repo_board", {}, wtok)
        self.assertEqual(st, 200)
        by_body = {m["body"]: m for m in r["messages"]}
        self.assertEqual(by_body["认领:src/foo.py"]["author_env"],
                         self.app.state.get(tid)["env_dir"])  # 认领带作者 env
        self.assertNotIn("author_env", by_body["plain note"])  # 非 claim 不带


class TestNoopAutoArchive(HttpdTest):
    """Req: F174 no-op 申报自动归档：worker 上行 question 首行 no-op: 前缀＋
    零提交（done 零提交锚同口径）→ 落库不注入＋cancel 既有全链（cancel_reason=
    noop_confirmed:附申报首行）＋响应 auto_cancelled 回执；有提交/无前缀→
    照常规 question 投递零变化。"""

    def test_noop_auto_cancel_on_zero_commit(self):  # Req: F174
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        t = self.app.state.get(tid)
        wsid = t["worker_sid"]
        self.app.gitx.contains = lambda repo, commit, branch=None: True
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "question",
                      "body": "no-op: 上游已修，见 note"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual((r["auto_cancelled"], r["reason"]),
                         (True, "noop_confirmed"))
        self.assertIsInstance(r["message"], int)
        t = self.app.state.get(tid)
        self.assertEqual(t["state"], "cancelled")
        self.assertEqual(t["cancel_reason"],
                         "noop_confirmed:no-op: 上游已修，见 note")
        # 申报原文落库留案（kind=question、worker→dispatcher）供翻案
        (m,) = [x for x in self.app.store.read_messages()
                if x["body"] == "no-op: 上游已修，见 note"]
        self.assertEqual((m["kind"], m["from"], m["to"]),
                         ("question", wsid, t["dispatcher_sid"]))
        # dispatcher 侧收到 cancel result 通知（既有通知断言形态＝check_mail 拉取）
        st, r = call(self.port, "POST", "/check_mail", {}, self.root)
        self.assertEqual(st, 200)
        results = [x for x in r["messages"] if x["kind"] == "result"]
        self.assertTrue(any("已取消" in x["body"] and "noop_confirmed" in x["body"]
                            for x in results))
        # 审计面：EV_CANCELLED 行落事件流（v3 公共 cancel 同款，两代同构）
        self.assertTrue(any(e["event"] == "cancelled"
                            and "noop_confirmed" in e.get("note", "")
                            for e in self.app.store.read_events(tid)))
        # 落库不注入：question 不走常规唤醒投递面——以留案可补拉形态到达
        self.assertTrue(any(x["body"] == "no-op: 上游已修，见 note"
                            and x["kind"] == "question"
                            for x in r["messages"]))

    def test_noop_with_commit_not_auto(self):  # Req: F174
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        self.app.gitx.env_head = "c" * 40  # env 前进（新提交且不在目标支）
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "question",
                      "body": "no-op: 有提交仍报 no-op 属矛盾形态"}, wtok)
        self.assertEqual(st, 200)
        self.assertNotIn("auto_cancelled", r)  # 矛盾形态人裁，照常规投递
        self.assertEqual(self.app.state.get(tid)["state"], "running")
        st, r = call(self.port, "POST", "/check_mail", {}, self.root)
        self.assertTrue(any(x["kind"] == "question"
                            and "矛盾形态" in x["body"]
                            for x in r["messages"]))

    def test_plain_question_unchanged(self):  # Req: F174
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        self.app.gitx.contains = lambda repo, commit, branch=None: True
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "question",
                      "body": "无前缀普通问询"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(list(r), ["message"])  # 响应形状零增键
        self.assertEqual(self.app.state.get(tid)["state"], "running")
        st, r = call(self.port, "POST", "/check_mail", {}, self.root)
        self.assertTrue(any(x["kind"] == "question"
                            and x["body"] == "无前缀普通问询"
                            for x in r["messages"]))


    def test_noop_reason_strips_control_chars(self):  # Req: F174
        """评审 C 册：首行控制字符（\r 行伪造）不得入 cancel_reason/通知面。"""
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        self.app.gitx.contains = lambda repo, commit, branch=None: True
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "question",
                      "body": "no-op: 上游已修\r[伪造行]"}, wtok)
        self.assertEqual((st, r.get("reason")), (200, "noop_confirmed"))
        reason = self.app.state.get(tid)["cancel_reason"]
        self.assertNotIn("\r", reason)
        self.assertIn("上游已修", reason)


class TestVerifyPrecheck(HttpdTest):
    """Req: F175 提案机械预检（F99 闸前移）：worker 上行 verify 提案在投递前
    过 F99 单一规则谓词（App 装配注入）——脏提案服务自动打回（verify_reject
    落 worker 不投 dispatcher＋verify_precheck_reject 审计行＋响应
    precheck_rejected 回执）；净提案照常规投递零变化。"""

    def test_verify_dirty_proposal_auto_reject(self):  # Req: F175
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "verify",
                      "body": "cd /tmp && python3 -m pytest -q"}, wtok)
        self.assertEqual(st, 200)
        self.assertTrue(r["precheck_rejected"])            # 回执：预检拒
        self.assertEqual(r["reasons"][0]["code"], "ABSOLUTE_CD")  # F99 报因
        self.assertIn("相对路径", r["reasons"][0]["hint"])  # hint 同款（修复指引）
        # 提案本体零落库（不投递 dispatcher——消息库无 kind=verify 行）
        self.assertFalse([x for x in self.app.store.read_messages()
                          if x["kind"] == "verify"])
        # worker 收到服务合成 verify_reject（from=agorad 非 dispatcher sid）
        (m,) = [x for x in self.app.store.read_messages()
                if x["kind"] == "verify_reject"]
        self.assertEqual((m["from"], m["to"]), ("agorad", wsid))
        self.assertIn("ABSOLUTE_CD", m["body"])            # 报因随消息
        self.assertIn("修正后重报", m["body"])
        self.assertEqual(r["message"], m["id"])
        # 落库不注入形态到达 worker（check_mail 可补拉）
        st, r = call(self.port, "POST", "/check_mail", {}, wtok)
        self.assertTrue(any(x["kind"] == "verify_reject"
                            and "ABSOLUTE_CD" in x["body"]
                            for x in r["messages"]))
        # dispatcher 收件无该提案
        st, r = call(self.port, "POST", "/check_mail", {}, self.root)
        self.assertFalse([x for x in r["messages"] if x["kind"] == "verify"])
        # 审计行：event/task/actor=worker sid/报因
        evs = [e for e in self.app.store.read_events(tid)
               if e["event"] == "verify_precheck_reject"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["actor"], wsid)
        self.assertIn("ABSOLUTE_CD", evs[0]["note"])

    def test_verify_clean_proposal_unchanged(self):  # Req: F175
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "verify",
                      "body": "python3 -m pytest tests/ -q"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(list(r), ["message"])  # 净提案缺省无键（形状零增）
        self.assertEqual(self.app.state.get(tid)["state"], "running")
        # 照常规投递 dispatcher（注入败留库，check_mail 可拉——既有断言形态）
        st, r = call(self.port, "POST", "/check_mail", {}, self.root)
        self.assertTrue(any(x["kind"] == "verify"
                            and x["body"] == "python3 -m pytest tests/ -q"
                            for x in r["messages"]))

    def test_cross_chain_dirty_proposal_zero_writes(self):  # Req: F175
        """评审轮 1 锚：预检先于 Router._resolve 链边终审——跨链 sid 的脏提案
        必须落 NotChainEdge 400 零落库零注入（守卫镜像 _noop_archive）。"""
        tid = self.create_task()
        self.dispatch_task(tid)
        other = self.create_task()
        otok = self.dispatch_task(other)  # 他任务 worker 牌（may 矩阵放行 post）
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "verify",
                      "body": "cd /tmp && python3 -m pytest -q"}, otok)
        self.assertEqual(st, 400)
        self.assertIn("非链边", r["error"])
        # 零服务写入：无 verify_reject/verify 消息、无 verify_precheck_reject 审计
        self.assertFalse([x for x in self.app.store.read_messages()
                          if x["kind"] in ("verify", "verify_reject")
                          and x["task"] == tid])
        self.assertFalse([e for e in self.app.store.read_events(tid)
                          if e["event"] == "verify_precheck_reject"])
        self.assertEqual(self.app.state.get(tid)["state"], "dispatched")


class TestCredForSid(HttpdTest):
    """F25 修正推改拉：/cred_for_sid 插件拉取面——sid 是在飞任务 worker_sid 且牌活
    → {tid, env_dir, token}，否则 404；无牌调用放行（回环单用户模型），每请求一行审计。"""

    def test_hit_returns_cred_without_token_and_audits(self):  # Req: F25
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, r = call(self.port, "POST", "/cred_for_sid", {"sid": wsid})  # 无牌调用
        self.assertEqual(st, 200)
        self.assertEqual(r, {"tid": tid,
                             "env_dir": self.app.state.get(tid)["env_dir"],
                             "token": wtok})
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_pull"]
        self.assertEqual([(e["actor"], e.get("task")) for e in ev], [(wsid, tid)])  # 审计一行

    def test_unknown_sid_and_revoked_token_404(self):  # Req: F25
        st, _ = call(self.port, "POST", "/cred_for_sid", {"sid": "ses-nobody"})
        self.assertEqual(st, 404)  # 非任何在飞 worker：常态未命中
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        st, _ = call(self.port, "POST", "/task_cancel", {"task": tid}, self.root)
        self.assertEqual(st, 200)  # cancel 已废牌
        st, _ = call(self.port, "POST", "/cred_for_sid", {"sid": wsid})
        self.assertEqual(st, 404)  # 终态冻结＋牌废双守卫：不再签凭据
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_pull"]
        self.assertEqual(len(ev), 2)  # 未命中亦落一行（无 task 字段）

    def test_missing_sid_and_bad_body(self):  # Req: F13 同口径
        st, _ = call(self.port, "POST", "/cred_for_sid", {})
        self.assertEqual(st, 404)  # 缺 sid＝未命中
        st, _ = call(self.port, "POST", "/cred_for_sid", [1])
        self.assertEqual(st, 400)  # body 非 JSON 对象


class TestPerWindowDispatchCred(HttpdTest):
    """ag-af96bb① 每窗口独立派发牌：root 牌持有者经 /cred_for_sid 拉取面为
    新 sid（无牌）签发 dispatcher 牌（服务端单侧，插件 lift 适配属后续任务）——
    多窗口操作审计/邮件路由归各自 sid（混 sid 修复）。"""

    def test_root_issues_dispatcher_token_for_new_sid(self):  # ag-af96bb①
        st, r = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-b"}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r["role"], "dispatcher")
        self.assertEqual(self.app.auth.identify(r["token"]),
                         ("ses-win-b", "dispatcher"))  # issue(sid, role) 已有机制
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_issue"]
        self.assertEqual([(e["actor"], e["note"]) for e in ev],
                         [("main", "dispatcher:ses-win-b")])  # 签发审计一行

    def test_dispatched_task_attributes_to_own_sid(self):  # ag-af96bb① 混 sid 归位
        _, r = call(self.port, "POST", "/cred_for_sid",
                    {"sid": "ses-win-b"}, self.root)
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo"},
                     r["token"], sid="ses-win-b")
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(r["task"])["dispatcher_sid"],
                         "ses-win-b")  # 任务归本窗口 sid（非 root 绑定 sid）
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "task_created"]
        self.assertEqual([e["actor"] for e in ev], ["ses-win-b"])  # 审计同归位

    def test_issue_idempotent_pull_returns_same_token(self):  # ag-af96bb①
        _, r1 = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-b"}, self.root)
        _, r2 = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-b"}, self.root)
        self.assertEqual(r1["token"], r2["token"])  # 已持牌＝拉取不重签
        self.assertEqual(r2["role"], "dispatcher")
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_issue"]
        self.assertEqual(len(ev), 1)

    def test_bad_root_header_keeps_worker_pull_semantics(self):  # ag-af96bb①
        st, _ = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-b"}, "garbage")
        self.assertEqual(st, 404)  # 非 root 牌：回落原 worker 拉取面（未命中 404）
        st, _ = call(self.port, "POST", "/cred_for_sid", {"sid": ""}, self.root)
        self.assertEqual(st, 404)  # 空 sid 不签发


class TestRootPoisonReissue(HttpdTest):
    """ag-588eb8 裁决 A：会话 sid 持 root 牌（R25-A 活绑定产物）＝污染——
    cred_issue 换牌面幂等回 dispatcher 新牌；root 条目保留不撤（root 常为唯一
    治理牌，撤销即断 CLI/enforce/doctor）。换牌防膨胀：先扫该 sid 名下非 root
    活牌，有则幂等回它，无才新签（插件侧有牌缓存，换牌是低频事件）。"""

    def test_poisoned_sid_reissues_dispatcher_and_keeps_root_entry(self):
        tok_r = self.app.auth.issue("ses-win-p", "root")  # 预置污染条目
        st, r = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-p"}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r["role"], "dispatcher")  # 换牌回 dispatcher（非 root）
        self.assertNotEqual(r["token"], tok_r)
        self.assertEqual(self.app.auth.identify(r["token"]),
                         ("ses-win-p", "dispatcher"))
        self.assertEqual(self.app.auth.identify(tok_r),
                         ("ses-win-p", "root"))  # 污染条目保留不撤（裁决授权偏离）
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_issue"]
        self.assertEqual(ev[-1]["note"],
                         "dispatcher:ses-win-p root-poison reissue")  # 审计一行
        st, r2 = call(self.port, "POST", "/cred_for_sid",
                      {"sid": "ses-win-p"}, self.root)
        self.assertEqual(r2["token"], r["token"])  # 再问幂等回同牌不重铸
        self.assertEqual(r2["role"], "dispatcher")
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_issue"]
        self.assertEqual(len(ev), 1)  # 签发仅一次

    def test_reissue_prefers_existing_non_root_token(self):
        _, d1 = call(self.port, "POST", "/cred_for_sid",
                     {"sid": "ses-win-b"}, self.root)
        self.app.auth.issue("ses-win-b", "root")  # 事后污染叠加（双角色并存）
        st, d2 = call(self.port, "POST", "/cred_for_sid",
                      {"sid": "ses-win-b"}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(d2["role"], "dispatcher")
        self.assertEqual(d2["token"], d1["token"])  # 幂等回既有非 root 活牌
        ev = [e for e in self.app.store.read_events() if e["event"] == "cred_issue"]
        self.assertEqual(len(ev), 1)  # 不因污染叠加重签


class TestGateDeny(HttpdTest):
    """Req: F176 shim 拒绝审计上报面：POST /gate_deny 信息面（无鉴权，回环
    单用户口径同 /cred_for_sid）——字段校验（类型/长度上限/控制符压平）后落
    event=gate_deny 审计行（标注 shim 上报源）；服务端节流防线：同
    (sid,tool,reason) 30s 窗内后续丢弃（内存态——gt-a18ef6 教训：追加禁
    O(调用数) 无界，节流禁每事件全量落盘）。"""

    def test_report_lands_gate_deny_event(self):  # Req: F176
        st, r = call(self.port, "POST", "/gate_deny", {
            "sid": "s" * 300, "tool": "edit", "target": "/repo/a\u000a\ud800md",
            "reason": "被拦：无凭据", "ts": 1795000000123})
        self.assertEqual(st, 200)
        self.assertTrue(r.get("ok"))
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "gate_deny"]
        self.assertEqual(len(ev), 1)  # 正常上报落账（kind=gate_deny 一行）
        e = ev[0]
        self.assertEqual(e["actor"], "s" * 128)  # 长度上限（超长截断）
        self.assertIsNone(e.get("task"))
        self.assertIn("shim", e["note"])  # 标注 shim 上报源
        self.assertIn("edit", e["note"])
        self.assertIn("\\u000a", e["note"])  # 控制符压平（恰一行不可伪造）
        # 孤立代理压平（C 册 round1 实锤：JS/Python JSON 往返物化 \ud800，
        # 不压平则 utf-8 落账 UnicodeEncodeError 丢行＝选择性湮灭审计）
        self.assertIn("\\ud800", e["note"])
        self.assertNotIn("\n", e["note"])
        self.assertNotIn("\ud800", e["note"])
        self.assertIn("被拦：无凭据", e["note"])

    def test_bad_shape_rejected(self):  # Req: F176
        st, _ = call(self.port, "POST", "/gate_deny",
                     {"sid": 123, "tool": "edit"})
        self.assertEqual(st, 400)  # 坏类型拒（非 2xx）
        st, _ = call(self.port, "POST", "/gate_deny",
                     {"sid": "s", "tool": "edit", "target": "",
                      "reason": "r", "ts": "now"})
        self.assertEqual(st, 400)  # ts 非数字拒
        st, _ = call(self.port, "POST", "/gate_deny", [1])
        self.assertEqual(st, 400)  # body 非 JSON 对象（既有口径）

    def test_same_key_throttled_within_30s_window(self):  # Req: F176
        body = {"sid": "ses-deny-2", "tool": "edit", "target": "/x.md",
                "reason": "r", "ts": 1}
        st1, _ = call(self.port, "POST", "/gate_deny", body)
        st2, r2 = call(self.port, "POST", "/gate_deny", dict(body))
        self.assertEqual((st1, st2), (200, 200))
        self.assertTrue(r2.get("throttled"))  # 窗内合并＝丢后续
        ev = [e for e in self.app.store.read_events()
              if e["event"] == "gate_deny"]
        self.assertEqual(len(ev), 1)  # 账本零追加


class TestOutOfBandChain(HttpdTest):
    """ag-af96bb② 全链：deliverable 建单→派发→零提交 done→verify 绿→closed（零合入）。"""

    def test_full_chain_zero_commit_done_closes(self):  # ag-af96bb②
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "评审-only", "project_dir": "/repo",
                      "deliverable": "out_of_band",
                      "verify_base_exempt": True}, self.root)  # Req: F107 夹具豁免
        self.assertEqual(st, 200)
        tid = r["task"]
        self.assertEqual(self.app.state.get(tid)["deliverable"], "out_of_band")
        wtok = self.dispatch_task(tid)
        wsid = self.app.state.get(tid)["worker_sid"]
        boot = self.stub.sessions[wsid]["injects"][0]
        self.assertIn("零提交豁免", boot)  # BOOT done 行换装
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": "docs/review.md 在案"},
                     wtok)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"result": "accepted"})  # 零提交 done 受理
        self.assertTrue(wait_until(
            lambda: self.app.state.get(tid)["state"] == "closed"))
        t = self.app.state.get(tid)
        self.assertNotIn("commit", t)  # 无 sha 落账
        self.assertEqual(getattr(self.gitx, "pushes", []), [])  # 零合入零 push
        self.assertEqual(self.gitx.removed, [t["env_dir"]])  # 环境照常回收


class TestReqIdPassthrough(HttpdTest):
    """F34：req_id httpd→task 全链透传＋重复发放非 200 拒。"""

    def req_repo(self):
        repo = self.tmp / "repo"
        (repo / "docs" / "reqs").mkdir(parents=True, exist_ok=True)
        (repo / "docs" / "reqs" / "opencode-agora.md").write_text("### F33 x\n")
        return str(repo)

    def test_create_and_duplicate_403_with_pointer(self):  # Req: F34
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": self.req_repo(),
                      "req_id": "F34"}, self.root)
        self.assertEqual(st, 200)
        tid = r["task"]
        self.assertEqual(self.app.state.get(tid)["req_id"], "F34")
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": self.req_repo(),
                      "req_id": "F34"}, self.root)
        self.assertEqual(st, 403)  # 重复发放非 200
        self.assertIn(tid, r["error"])  # 报因含已发任务指针

    def test_non_string_req_id_400(self):  # Req: F34
        st, _ = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "req_id": 34},
                     self.root)
        self.assertEqual(st, 400)  # 非串 400 报因（同 verify_cmd 口径）


class TestStringParamContract(HttpdTest):
    """F89：公共字符串面坏类型一律 400，不 500、不落 str(dict) repr。"""

    def test_bad_string_fields_reject_400(self):  # Req: F89
        tid = self.create_task()
        cases = [
            ("/task_create", {"goal": 123, "project_dir": "/repo"}),
            ("/task_create", {"goal": "g", "project_dir": ["repo"]}),
            ("/task_create", {"goal": "g", "project_dir": "/repo",
                              "client_key": 123}),  # Req: F95
            ("/task_update", {"task": tid, "verify_cmd": 456}),
            ("/post", {"task": tid, "kind": "note", "body": {"x": 1}}),
            ("/wiki_read", {"path": 789}),
            ("/wiki_write", {"path": "notes/x.md", "text": {"evil": 1}}),
            ("/repo_board", {"repo": {"evil": 1}}),
            ("/task_deliver", {"task": tid, "outcome": 123, "commit": "x" * 40}),
            ("/task_deliver", {"task": tid, "outcome": "non_ff",
                               "commit": 456, "base": "y" * 40}),  # Req: F101
        ]
        for path, body in cases:
            st, r = call(self.port, "POST", path, body, self.root)
            self.assertEqual(st, 400, f"{path}: {r}")
            self.assertIn("须为字符串", r["error"])
        self.assertFalse((self.app.store.home / "wiki" / "notes" / "x.md")
                         .exists())  # 不落 Python dict repr

    def test_bad_task_id_rejected_before_row_lookup(self):  # Req: F89
        st, r = call(self.port, "POST", "/task_update",
                      {"task": ["not-a-string"], "verify_cmd": "true"}, self.root)
        self.assertEqual(st, 400)
        self.assertIn("task 须为字符串", r["error"])

    def test_empty_string_semantics_still_domain_owned(self):  # Req: F89
        tid = self.create_task()
        st, r = call(self.port, "POST", "/task_update",
                      {"task": tid, "verify_cmd": ""}, self.root)
        self.assertEqual(st, 403)  # 类型通过；空命令语义仍归域服务拒
        self.assertIn("verify 命令为空", r["error"])


class TestQuickMicro(HttpdTest):
    """F67 quick 微任务全链：端点布尔校验/透传＋账本历史判定原子登记＋BOOT 减配。"""

    def merged(self, cmd="true"):
        """播种判定证据：非 quick 任务建单带 cmd，直迁 merged（账本历史）。"""
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "verify_cmd": cmd},
                     self.root)
        assert st == 200, r
        tid = r["task"]
        self.app.state.transition(tid, "dispatched")
        self.app.state.transition(tid, "running")
        self.app.state.transition(tid, "done", commit="c" * 40)
        self.app.state.transition(tid, "merged")

    def test_quick_history_registers_and_boot_loses_three_lines(self):  # Req: F67
        self.merged()
        self.merged()
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "quick": True},
                     self.root)
        self.assertEqual(st, 200)
        tid = r["task"]
        t = self.app.state.get(tid)
        self.assertTrue(t["quick"])  # 行内落旗（快照随行）
        self.assertEqual(t["verify"]["state"], "registered")  # 建单原子登记
        self.assertEqual(t["verify"]["cmd"], "true")
        st, r = call(self.port, "POST", "/task_dispatch", {"task": tid}, self.root)
        self.assertEqual(st, 200)  # 登记即过派发硬闸（免两步舞）
        boot = self.stub.sessions[self.app.state.get(tid)["worker_sid"]]["injects"][0]
        for line in ("嵌套:", "协作:", "沉淀:"):
            self.assertNotIn(line, boot)  # F65 减配三行
        self.assertNotIn("发完即结束回合", boot)  # ag-4f03df：question 纪律行不入 quick 减配
        self.assertIn("开工:", boot)  # 其余行逐字不动
        self.assertIn("done:", boot)

    def test_normal_boot_keeps_three_lines(self):  # Req: F65
        tid = self.create_task()
        self.dispatch_task(tid)
        boot = self.stub.sessions[self.app.state.get(tid)["worker_sid"]]["injects"][0]
        for line in ("嵌套:", "协作:", "沉淀:"):
            self.assertIn(line, boot)  # 非 quick BOOT 不变

    def test_quick_without_history_403(self):  # Req: F67
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "quick": True},
                     self.root)
        self.assertEqual(st, 403)
        self.assertIn("证据不足", r["error"])
        self.assertNotIn("无该仓条目", r["error"])

    def test_quick_with_verify_cmd_403(self):  # Req: F65
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "quick": True,
                      "verify_cmd": "pytest -q"}, self.root)
        self.assertEqual(st, 403)
        self.assertIn("勿自带命令", r["error"])

    def test_quick_must_be_bool(self):  # Req: F65（verify_pending/enforce 同口径）
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "g", "project_dir": "/repo", "quick": "yes"},
                     self.root)
        self.assertEqual(st, 400)
        self.assertIn("quick", r["error"])


class TestF95ClientKeyHttp(HttpdTest):
    """Req: F95 HTTP 面幂等建单：同键重试同任务零重复事件；冲突 403 点名 client_key。"""

    def test_http_retry_returns_same_task_single_created_event(self):  # Req: F95
        body = {"goal": "g", "project_dir": "/repo", "verify_cmd": "true",
                "client_key": "issue-agent-7"}
        st, r = call(self.port, "POST", "/task_create", body, self.root)
        self.assertEqual(st, 200)
        st2, r2 = call(self.port, "POST", "/task_create", body, self.root)
        self.assertEqual(st2, 200)
        self.assertEqual(r2["task"], r["task"])  # 重试领回原任务
        created = [e for e in self.app.store.read_events()
                   if e["event"] == "task_created"]
        self.assertEqual(len(created), 1)  # 事件恰一次
        self.assertEqual(self.app.state.get(r["task"])["client_key"],
                         "issue-agent-7")  # 键随行持久化

    def test_http_conflict_403_names_client_key(self):  # Req: F95
        self.create_task({"goal": "g", "project_dir": "/repo",
                          "verify_cmd": "true", "client_key": "k"})
        st, r = call(self.port, "POST", "/task_create",
                     {"goal": "different", "project_dir": "/repo",
                      "verify_cmd": "true", "client_key": "k"}, self.root)
        self.assertEqual(st, 403)
        self.assertIn("client_key", r["error"])


class TestF101ExternalChain(HttpdTest):
    """Req: F101 HTTP 面全链：external_branch 派发本地定基→done→门内 handoff
    驻留 awaiting_external→task_deliver 确认（delivered 收口/non_ff 重排/worker 拒）。"""

    def seed_awaiting_via_gate(self):
        """建外部任务→派发→worker done→等门内 handoff 驻留。"""
        tid = self.create_task({"goal": "外支交付", "project_dir": "/repo",
                                "deliverable": "external_branch",
                                "target_branch": "issue/7-fix",
                                "verify_cmd": "true",
                                "verify_base_exempt": True})  # Req: F107 夹具豁免
        wtok = self.dispatch_task(tid)
        self.app.gitx.env_head = SHA  # ff 直通：integration 头＝env 头
        st, r = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "done", "body": SHA}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(r["result"], "accepted")
        self.assertTrue(wait_until(lambda: (
            self.app.state.get(tid).get("delivery") or {}
        ).get("status") == "awaiting_external"))
        return tid

    def test_full_chain_handoff_then_delivered_closes(self):  # Req: F101
        tid = self.seed_awaiting_via_gate()
        t = self.app.state.get(tid)
        self.assertEqual(t["state"], "done")  # 驻留不合并不 closed
        d = t["delivery"]
        self.assertEqual((d["commit"], d["base"], d["attempt"]),
                         (SHA, "c" * 40, 1))
        self.assertEqual(getattr(self.gitx, "pushes", []), [])  # 零推送
        self.assertEqual(self.gitx.removed, [])  # env 保留
        st, r = call(self.port, "POST", "/task_deliver",
                     {"task": tid, "outcome": "delivered", "commit": SHA,
                      "reason": "MR!9 merged"}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"ok": True, "outcome": "delivered"})
        self.assertEqual(self.app.state.get(tid)["state"], "closed")
        self.assertIn(self.app.state.get(tid)["env_dir"],
                      self.gitx.removed)  # 确认后回收

    def test_non_ff_diverged_terminal_without_gate_requeue(self):  # Req: F110
        tid = self.seed_awaiting_via_gate()
        tip = "d" * 40
        st, r = call(self.port, "POST", "/task_deliver",
                     {"task": tid, "outcome": "non_ff", "commit": SHA,
                      "base": tip}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual((r["outcome"], r["error"]), ("failed", "diverged"))
        self.assertNotIn("requeued", r)  # 确认点祖先预判终局，不投门队列
        row = self.app.state.get(tid)
        d = row["delivery"]
        self.assertEqual(row["state"], "blocked")
        self.assertEqual((d["status"], d["attempt"], d["commit"]),
                         ("failed", 1, SHA))  # attempt 不轮转，handoff 留痕

    def test_stale_commit_403_without_mutation(self):  # Req: F101
        tid = self.seed_awaiting_via_gate()
        st, r = call(self.port, "POST", "/task_deliver",
                     {"task": tid, "outcome": "delivered", "commit": "e" * 40},
                     self.root)
        self.assertEqual(st, 403)
        self.assertIn("过期", r["error"])
        t = self.app.state.get(tid)
        self.assertEqual((t["state"], t["delivery"]["status"]),
                         ("done", "awaiting_external"))  # 零状态改写

    def test_worker_and_missing_fields_rejected(self):  # Req: F101
        tid = self.seed_awaiting_via_gate()
        wsid = self.app.state.get(tid)["worker_sid"]
        wtok = self.app.auth.token_for(wsid)
        st, r = call(self.port, "POST", "/task_deliver",
                     {"task": tid, "outcome": "delivered", "commit": SHA},
                     wtok)
        self.assertEqual(st, 403)  # worker 角色永拒
        st, r = call(self.port, "POST", "/task_deliver",
                     {"task": tid, "commit": SHA}, self.root)
        self.assertEqual(st, 400)  # 缺 outcome
        self.assertIn("outcome", r["error"])


class TestTaskWaitHttp(HttpdTest):
    """Req: F124 task_wait HTTP 面：登记/清除全链＋权限＋坏参数＋投影。"""

    def running_task(self):
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        st, _ = call(self.port, "POST", "/post",
                     {"task": tid, "kind": "note", "body": "开工"}, wtok)
        self.assertEqual(st, 200)
        self.assertEqual(self.app.state.get(tid)["state"], "running")
        return tid

    def test_set_clear_and_projection(self):  # Req: F124
        dep = self.running_task()
        tid = self.running_task()
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": tid, "wait_on": dep}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(r, {"ok": True, "waiting_on": dep})
        t = self.app.state.get(tid)
        self.assertEqual(t["state"], "running")  # 不改状态机
        self.assertEqual(t["waiting_on"], dep)
        st, r = call(self.port, "POST", "/board", {"view": "full"}, self.root)
        self.assertEqual(r["tasks"][tid]["waiting_on"], dep)  # full_view 投影
        page = (self.app.store.home / "wiki" / "tasks" / f"{tid}.md"
                ).read_text(encoding="utf-8")
        self.assertIn(f"waiting_on: {dep}", page)  # 任务页（state 渲染面）
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": tid, "wait_on": None}, self.root)
        self.assertEqual(st, 200)  # null＝清除
        self.assertIsNone(self.app.state.get(tid)["waiting_on"])

    def test_worker_rejected_and_bad_params(self):  # Req: F124
        dep = self.running_task()
        tid = self.running_task()
        wtok = self.app.auth.token_for(self.app.state.get(tid)["worker_sid"])
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": tid, "wait_on": dep}, wtok)
        self.assertEqual(st, 403)  # worker 全局拒
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": tid, "wait_on": 123}, self.root)
        self.assertEqual(st, 400)  # 坏类型
        self.assertIn("wait_on", r["error"])
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": "", "wait_on": dep}, self.root)
        self.assertEqual(st, 404)  # 空 task
        st, r = call(self.port, "POST", "/task_wait",
                     {"wait_on": dep}, self.root)
        self.assertEqual(st, 400)  # 缺 task
        self.assertIn("task", r["error"])
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": tid, "wait_on": tid}, self.root)
        self.assertEqual(st, 403)  # 自身：域服务拒
        st, r = call(self.port, "POST", "/task_wait",
                     {"task": dep, "wait_on": "ag-nope"}, self.root)
        self.assertEqual(st, 403)  # 依赖不存在：域服务拒


class TestMarksSurface(HttpdTest):
    """Req: F190 轻量 marks 面（v2/v3 同构）：形状契约/非终态过滤/
    鉴权（同 board 口径）/规模健全性。"""

    def _seed(self, tid, state, dispatcher="main"):
        self.app.state.add(tid, {
            "title": tid, "goal": "g", "project_dir": "/repo",
            "state": state, "dispatcher_sid": dispatcher,
            "worker_sid": "w-" + tid, "after": None,
            "chain_depth": 1, "fail_streak": 0,
            "created": 0.0, "updated": 0.0})

    def test_marks_shape_and_non_terminal_filter(self):
        states = {"m-merged": "merged", "m-closed": "closed",
                  "m-cancel": "cancelled", "m-todo": "todo",
                  "m-disp": "dispatched", "m-run": "running",
                  "m-done": "done", "m-vf": "verify_failed",
                  "m-reop": "reopened", "m-block": "blocked"}
        for tid, st in states.items():
            self._seed(tid, st)
        st, r = call(self.port, "POST", "/marks", {}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual(set(r), {"tasks"})  # 单顶层键
        expected = {tid: st for tid, st in states.items()
                    if st not in ("merged", "closed", "cancelled")}
        self.assertEqual({t: row["state"] for t, row
                          in r["tasks"].items()}, expected)
        for row in r["tasks"].values():  # 两字段行形恒定（full_view 行同形）
            self.assertEqual(set(row), {"state", "dispatcher_sid"})
        self.assertEqual(r["tasks"]["m-block"],
                         {"state": "blocked", "dispatcher_sid": "main"})

    def test_marks_auth_board_parity(self):
        st, r = call(self.port, "POST", "/marks", {})
        self.assertEqual((st, r), (401, {"error": "无牌或牌无效"}))
        tid = self.create_task()
        wtok = self.dispatch_task(tid)
        st, r = call(self.port, "POST", "/marks", {}, wtok)
        self.assertEqual(st, 403)  # 鉴权口径同 board：worker 403＋hint
        self.assertIn("worker 面", r["error"])
        st, r = call(self.port, "POST", "/marks", {}, self.root)
        self.assertEqual(st, 200)

    def test_marks_non_string_task_400(self):  # C 册 W-1 回归锚（Req: F190）
        st, r = call(self.port, "POST", "/marks", {"task": ["x"]}, self.root)
        self.assertEqual(st, 400)  # board 同款字符串面：400 不 500
        self.assertIn("task", r["error"])

    def test_marks_scale_only_active_returned(self):
        for i in range(120):  # 大量终态（merged/closed/cancelled 轮转）
            self._seed(f"m-term-{i}",
                       ("merged", "closed", "cancelled")[i % 3],
                       dispatcher="ses-old")
        active = {"m-a": "todo", "m-b": "running", "m-c": "done"}
        for tid, st in active.items():
            self._seed(tid, st, dispatcher="ses-d1")
        st, r = call(self.port, "POST", "/marks", {}, self.root)
        self.assertEqual(st, 200)
        self.assertEqual({t: row["state"] for t, row
                          in r["tasks"].items()}, active)  # 响应恰含活跃
        self.assertEqual(r["tasks"]["m-b"]["dispatcher_sid"], "ses-d1")


if __name__ == "__main__":
    unittest.main()
