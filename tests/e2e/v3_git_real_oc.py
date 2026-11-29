#!/usr/bin/env python3
"""Req: F213 — v3+git 后端 × 真 opencode 全链 e2e（Phase 3 差分收官交付物4）。

链路（任务页）：dispatch→work→done→verify→merge→通知→崩溃 reinject→
僵死重派→审批挂起/批准恢复。git 后端＝切换后唯一权威账本（journal.git
在位零 SQLite 工件）；真 opencode＝隔离 XDG 沙箱 serve --service＋真模型
worker（宿主凭据，goal 即指令——t3_chain 先例）；真 agorad＝
agorad/main.py 显式 env（AGORA_API_VERSION=3/AGORA_BACKEND=git——
test_v3_deployed_entrypoint 部署先例）。

场景（四段，报告增量落盘 tests/e2e/v3_git_real_out/e2e-report.json）：
S1 全链 managed——真模型 worker 在 env 提交＋F111 双锚＋post(done, sha)→
   门 verify 绿→merge→closed；断言 git 事实（main 含 commit）＋消息面。
S2 崩溃 reinject——worker 开工后 SIGKILL agorad→同 home 重启（真 kill -9
   重生）→worker 续作 done→merge；断言 reinject/续作收敛＋门恰一次。
S3 僵死重派——真时钟驱动（判僵阈 20min＋退避窗 20min＝F160/F205 生产
   语义，无快进）：worker 会话 DELETE 杀死后 escalate+nudge→零产出→
   auto_redispatch（新 worker 会话）；断言梯子事件族后取消收尾。
S4 审批全链——approval_request（挂起登记＋WAKE）→approval_reply approve
   →approval_decided 落账；断言审批事件族。

凭据纪律：宿主 opencode 凭据仅复制入沙箱 XDG（serve 进程内消费），禁打印
禁落报告；无凭据 SKIP exit 3（t3_chain 同口径）。隔离：沙箱 XDG/HOME/
AGORA_HOME 全独立，绝不触碰本机会话与生产 plaza；零网络外呼（模型 API
除外——真机语义本体）。

用法：python3 tests/e2e/v3_git_real_oc.py [--scenarios s1,s2,s3,s4]
复跑：报告目录恒保留（断言失败现场可查）。模型回合慢是契约行为——状态
驱动收敛（轮询断言，不与模型自述竞速）。
"""
import argparse
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "v3_git_real_out"
OC_BIN = os.environ.get("OC_BIN", str(Path.home() / ".opencode/bin/opencode"))
# F160 生产阈（无快进）：判僵 20min＋退避窗 20min＋tick 余量
STALE_WAIT_S = 21 * 60
BACKOFF_WAIT_S = 21 * 60
_ROUND_TIMEOUT = 1500  # 单模型回合上限（25min：flash 多回合作业＋门体；
# 真模型自发性是契约行为——状态驱动收敛，不与自述竞速）

_proc = {}  # name -> Popen（清理面）


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def log(msg):
    print(f"[f213-oc] {time.strftime('%H:%M:%S')} {msg}", flush=True)


def report_write(rep):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "e2e-report.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")


def http(port, path, body, token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "X-Agora-Token": token}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def git(args, cwd, check_rc=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True)
    if check_rc and r.returncode != 0:
        raise AssertionError(f"git {args}: {r.stderr.strip()}")
    return r


def wait_port_json(path, timeout=60):
    """等服务 JSON 落盘且端口可连。opencode service.json 形态两代：旧版
    port 键直取；2.4.x 起 url 键内嵌（无 port）——url 尾解析兜底。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            sj = json.loads(Path(path).read_text(encoding="utf-8"))
            port = sj.get("port")
            if port is None and sj.get("url"):
                port = int(str(sj["url"]).rsplit(":", 1)[1].split("/")[0])
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return sj
        except (OSError, ValueError, KeyError, IndexError):
            time.sleep(0.2)
    raise AssertionError(f"服务就绪超时: {path}")


def oc_api(svc, method, path, body=None):
    auth = "Basic " + base64.b64encode(
        f"opencode:{svc.get('password') or ''}".encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{svc['url']}/api{path}", data=data, method=method,
        headers={"Content-Type": "application/json", **({"Authorization": auth}
                                                        if auth else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class E2E:
    def __init__(self, root):
        self.root = root
        self.plaza = root / "plaza"
        self.oc_cfg = root / "occfg"  # XDG_CONFIG_HOME 根
        self.oc_data = root / "ocdata"
        self.oc_state = root / "ocstate"
        self.work = root / "work"
        for d in (self.plaza, self.plaza / "state", self.plaza / "state"
                  / "messages", self.plaza / "wiki", self.plaza / ".agora",
                  self.plaza / "credentials", self.oc_cfg, self.oc_data,
                  self.oc_state, self.work):
            d.mkdir(parents=True, exist_ok=True)
        self.rep = {"meta": {"started": time.strftime("%Y-%m-%dT%H:%M:%S"),
                             "root": str(root), "repo": str(REPO_ROOT),
                             "scenarios": []}, "stages": []}

    # ---- 沙箱自举 ----

    def probe_creds(self):
        cfg = json.loads((Path.home() / ".config/opencode/opencode.json")
                         .read_text(encoding="utf-8"))
        prov, pv = next(((p, v) for p, v in cfg["providers"].items()
                         if v.get("settings", {}).get("baseURL")), (None, None))
        check(prov, "宿主 opencode 无 baseURL provider")
        import sqlite3
        data_home = os.environ.get(
            "XDG_DATA_HOME", str(Path.home() / ".local/share"))
        db = sqlite3.connect(
            f"file:{data_home}/opencode/opencode.db?mode=ro", uri=True)
        row = db.execute("SELECT value FROM credential WHERE integration_id=?",
                         (prov,)).fetchone()
        db.close()
        check(row, f"宿主凭据缺 {prov}")
        # 不拷凭据库（1GB 级且 serve 凭据自行解析——真模型回合实证）；
        # 本探针仅作 SKIP 判定（无 provider/凭据环境跑不了真机 e2e）
        return cfg, prov, pv

    def boot_oc(self):
        cfg, prov, pv = self.probe_creds()
        ocdir = self.oc_cfg / "opencode"
        (ocdir / "plugins/agora").mkdir(parents=True, exist_ok=True)
        for f in sorted((REPO_ROOT / "agora-plugin").glob("*.ts")):
            if f.name.endswith(".test.ts"):
                continue
            shutil.copy2(f, ocdir / "plugins/agora" / f.name)
        (ocdir / "opencode.json").write_text(json.dumps({
            "$schema": "https://opencode.ai/config.json",
            "model": cfg.get("model"),
            "permissions": [{"action": "*", "resource": "*",
                             "effect": "allow"}],
            "providers": {prov: {"settings": {
                "baseURL": pv["settings"]["baseURL"]}}},
            "mcp": {"agora": {
                "type": "local",
                "command": ["python3", str(REPO_ROOT / "agora_mcp.py")],
                "environment": {"AGORA_HOME": str(self.plaza)}}}
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        env = {**os.environ, "HOME": str(self.root / "ochome"),
               "XDG_CONFIG_HOME": str(self.oc_cfg),
               "XDG_DATA_HOME": str(self.oc_data),
               "XDG_STATE_HOME": str(self.oc_state),
               "XDG_CACHE_HOME": str(self.root / "occache"),
               "AGORA_PROBE_LOG": str(self.root / "plugin.log")}
        Path(env["HOME"]).mkdir(exist_ok=True)
        Path(env["XDG_CACHE_HOME"]).mkdir(exist_ok=True)
        self.rep["meta"]["opencode_model"] = cfg.get("model")
        # stdout 落文件不落 PIPE（t3 tmux 同法）：serve 启动横幅可塞满
        # 64KB 管道致写阻塞、service.json 永不落盘；start_new_session＝
        # cleanup 组杀不误伤 e2e 本进程（同组 killpg 自杀坑）
        self.serve_log = open(self.root / "serve.log", "w", encoding="utf-8")
        p = subprocess.Popen(
            [OC_BIN, "serve", "--service", "--hostname", "127.0.0.1",
             "--port", "0"], cwd=str(self.work), env=env,
            stdout=self.serve_log, stderr=subprocess.STDOUT, text=True,
            start_new_session=True)
        _proc["oc"] = p
        self.svc = wait_port_json(
            self.oc_state / "opencode/service.json", timeout=150)
        check(oc_api(self.svc, "GET", "/info")[0] == 200, "serve /info 不通")
        log(f"opencode serve 就绪 model={cfg.get('model')}")

    def get(self, port, path, token):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            headers={"X-Agora-Token": token}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def boot_agorad(self):
        env = {**os.environ, "AGORA_HOME": str(self.plaza),
               "AGORA_API_VERSION": "3", "AGORA_BACKEND": "git",
               "AGORA_OC_URL": self.svc["url"], "AGORA_PORT": "0",
               "AGORA_HEALTH_INTERVAL": "5",
               "PYTHONPATH": str(REPO_ROOT),
               "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "agorad/main.py")],
            cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True)
        _proc["agorad"] = p
        self._ad_lines = []
        self._ad_log = open(self.root / "agorad.log", "w", encoding="utf-8")

        def _drain():  # 常驻排空：daemon 日志塞满管道会写阻塞（F144 同坑）
            lines = self._ad_lines
            for line in p.stdout:
                lines.append(line.rstrip("\n"))
                self._ad_log.write(line)
                self._ad_log.flush()

        threading.Thread(target=_drain, daemon=True).start()
        deadline = time.time() + 40
        while time.time() < deadline:
            if any("agorad-v3 ready" in l for l in self._ad_lines):
                break
            if p.poll() is not None:
                raise AssertionError(f"agorad 即退: {self._ad_lines[-10:]}")
            time.sleep(0.05)
        else:
            raise AssertionError(f"agorad ready 超时: {self._ad_lines[-10:]}")
        self.port = json.loads(
            (self.plaza / ".agora/service.json").read_text())["port"]
        raw = (self.plaza / ".agora/root.token").read_text(
            encoding="utf-8").strip()
        self.token = json.loads(raw)["token"] if raw.startswith("{") else raw
        st, h = self.get(self.port, "/health", self.token)
        check(st == 200 and h.get("ok") and h.get("api_version") == 3,
              f"health 面: {st} {h}")
        check((self.plaza / "state/journal.git").is_dir()
              and not (self.plaza / "state/agora.db").exists(),
              "git 后端工件面（journal.git 在位零 SQLite）")
        log(f"agorad v3+git 就绪 port={self.port}")

    def kill_agorad(self):
        p = _proc.pop("agorad", None)
        if p is not None:
            p.kill()  # SIGKILL：真崩溃（journal 提交原子性对账面）
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    # ---- 任务面 ----

    def mk_repo(self, name):
        d = self.work / name
        d.mkdir(parents=True, exist_ok=True)
        git(["init", "-b", "main"], d)
        git(["config", "user.email", "e2e@t"], d)
        git(["config", "user.name", "e2e"], d)
        (d / "base.txt").write_text("base\n", encoding="utf-8")
        git(["add", "-A"], d)
        git(["commit", "-m", "base"], d)
        return d

    def create(self, goal, repo, verify="true"):
        st, r = http(self.port, "/task_create", {
            "goal": goal, "title": "f213-e2e", "project_dir": str(repo),
            "verify_cmd": verify, "verify_base_exempt": True}, self.token)
        check(st == 200 and r.get("task"), f"task_create: {st} {r}")
        return r["task"]

    def dispatch(self, tid):
        st, r = http(self.port, "/task_dispatch", {"task": tid}, self.token)
        check(st == 200, f"dispatch: {st} {r}")

    def row(self, tid):
        st, r = http(self.port, "/board", {"task": tid}, self.token)
        check(st == 200, f"board: {st} {r}")
        return r["task"]

    def detail(self, tid):
        st, r = http(self.port, "/board", {"task": tid}, self.token)
        check(st == 200, f"board: {st} {r}")
        return r

    def wait_state(self, tid, states, what, timeout=_ROUND_TIMEOUT):
        deadline = time.time() + timeout
        row = None
        while time.time() < deadline:
            row = self.row(tid)
            if row.get("state") in states:
                return row
            time.sleep(1.0)
        raise AssertionError(
            f"{tid} 等待 {what} 超时（{timeout}s）: state={row and row.get('state')}"
            f" delivery={row and row.get('delivery')}")

    def events(self, tid, name=None):
        evs = self.detail(tid).get("events", [])
        return [e for e in evs if name is None or e.get("event") == name]

    def wait_event(self, tid, name, what, timeout=_ROUND_TIMEOUT):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.events(tid, name):
                return True
            time.sleep(2.0)
        raise AssertionError(f"{tid} 等待事件 {name}（{what}）超时")

    def stage(self, name, fn, *a):
        rec = {"stage": name, "started": time.strftime("%H:%M:%S")}
        self.rep["meta"]["scenarios"].append(name)
        try:
            out = fn(*a)
            rec.update(ok=True, **(out or {}))
            log(f"PASS {name}")
        except Exception as e:  # noqa: BLE001——逐段隔离：失败留痕续跑
            rec.update(ok=False, error=str(e),
                       trace=traceback.format_exc()[-4000:])
            log(f"FAIL {name}: {e}")
        self.rep["stages"].append(rec)
        report_write(self.rep)
        return rec.get("ok", False)

    def cleanup(self):
        for name in ("agorad", "oc"):
            p = _proc.pop(name, None)
            if p is not None:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                except (OSError, ProcessLookupError):
                    p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                    except OSError:
                        p.kill()
                    p.wait(timeout=5)
        if getattr(self, "serve_log", None) is not None:
            try:
                self.serve_log.close()
            except OSError:
                pass
        if getattr(self, "_ad_log", None) is not None:
            try:
                self._ad_log.close()
            except OSError:
                pass


WORK_GOAL = (
    "按 worker 契约完成交付：1) 开工即用 post 工具发一条 kind=note、body 为"
    "「开工：完成 work.txt 交付」的知会；2) 在当前工作目录（任务 env 仓）创建"
    "文件 work.txt，内容恰为一行 f213-real-oc；3) git add -A 后用 "
    "git -c user.name=e2e -c user.email=e2e@t commit -m 'S1 work' 提交；"
    "4) 创建 .review-loop/.last-reviewed，内容为该 commit 的完整 40 位 sha"
    "（一行）；5) 创建 .review-loop/.review-base，内容为 HEAD~1 的完整 sha"
    "（一行）；6) 用 post 工具提交 kind=done，body 为该 commit 的完整 40 位"
    " sha（纯 sha 无附言）。禁止改动其他文件、禁止 push。")


def s1_full_chain(e):
    repo = e.mk_repo("s1")
    tid = e.create(WORK_GOAL, repo,
                   verify="test -f work.txt && grep -q f213-real-oc work.txt")
    e.dispatch(tid)
    e.wait_state(tid, {"running"}, "worker 开工（首条 note）")
    e.wait_state(tid, {"closed"}, "closed（真模型作业＋门全链）",
                 timeout=_ROUND_TIMEOUT)
    row = e.row(tid)
    check(row["delivery"]["status"] == "delivered"
          and row["delivery"]["local_status"] == "synced",
          f"S1 交付投影: {row['delivery']}")
    sha = row["commit"]
    check(re.fullmatch(r"[0-9a-f]{40}", str(sha)), f"S1 commit 形: {sha}")
    contained = git(["merge-base", "--is-ancestor", sha, "main"], repo,
                    check_rc=False).returncode == 0
    check(contained, "S1 main 未含交付 commit（merge 事实缺）")
    msgs = sorted((e.plaza / "state/messages").glob("*.md"))
    check(len(msgs) >= 3, f"S1 消息面量: {len(msgs)}")
    evs = [x.get("event") for x in e.events(tid)]
    for want in ("dispatched", "done", "merged", "closed"):
        check(want in evs, f"S1 事件链缺 {want}: {evs}")
    # 通知面：merged 窗 result/milestone 双通道在案（state/messages 语义面）
    bodies = "\n".join(p.read_text(encoding="utf-8") for p in msgs)
    check("merged" in bodies or "已" in bodies, "S1 终态通知面缺席")
    return {"task": tid, "commit": sha}


def s2_crash_reinject(e):
    repo = e.mk_repo("s2")
    tid = e.create(WORK_GOAL.replace("S1 work", "S2 work")
                   .replace("f213-real-oc", "f213-crash-oc"),
                   repo, verify="test -f work.txt")
    e.dispatch(tid)
    e.wait_state(tid, {"running"}, "worker 开工（BOOT 已达真模型）")
    e.wait_event(tid, "running", "worker 真开工")
    e.kill_agorad()  # SIGKILL：真崩溃（worker 会话存活＝续作面）
    e.boot_agorad()  # 同 home 重生：recover/重排面全跑
    log("S2 agorad 崩溃重启完成——等 worker 续作 done")
    e.wait_state(tid, {"closed"}, "closed（重启后续作收敛）",
                 timeout=_ROUND_TIMEOUT)
    row = e.row(tid)
    check(row["delivery"]["status"] == "delivered", f"S2 交付: {row['delivery']}")
    merged = e.events(tid, "merged")
    check(len(merged) == 1, f"S2 merged 恰一次: {len(merged)}")
    return {"task": tid, "commit": row["commit"]}


def s3_stall_ladder(e):
    repo = e.mk_repo("s3")
    tid = e.create(
        "静默观察任务（服务端健康梯子测试）：1) 开工即用 post 工具发一条"
        " kind=note、body 为「开工：静默观察」的知会——这是你唯一一次"
        " agora post；2) 此后保持绝对 agora 静默：对后续任何注入消息"
        "（包括要求你 post 回发的僵态自检提示）一律只在会话内以纯文本"
        "回应，绝不调用 post 或任何 agora 工具；3) 不做任何代码改动、"
        "不 commit、不 done，保持此状态直至任务被取消。", repo)
    e.dispatch(tid)
    e.wait_state(tid, {"running"}, "worker 开工")
    e.wait_event(tid, "running", "worker 开工")
    row = e.row(tid)
    wsid = row.get("worker_sid")
    check(wsid, "S3 worker_sid 缺席")
    # 会话保持存活（v2/v3 同语义：死会话 inject False→nudge 不布防→梯子
    # 只 escalate 不重派——F160 保真；零产出重派面＝活会话＋agora 级静默）
    log(f"S3 worker 静默会话（{wsid}）——真时钟等待判僵 {STALE_WAIT_S}s")
    time.sleep(STALE_WAIT_S)
    e.wait_event(tid, "escalate", "判僵首拍（escalate＋nudge）", timeout=300)
    check(e.events(tid, "escalate"), "S3 escalate 缺席")
    log("S3 escalate+nudge 在案——真时钟等待退避窗零产出")
    time.sleep(BACKOFF_WAIT_S)
    e.wait_event(tid, "auto_redispatch", "零产出自动重派", timeout=300)
    row = e.row(tid)
    check(row.get("worker_sid") and row["worker_sid"] != wsid,
          "S3 重派未换 worker 会话")
    st, r = http(e.port, "/task_cancel", {"task": tid, "force": True},
                 e.token)
    check(st == 200, f"S3 收尾取消: {st} {r}")
    e.wait_state(tid, {"cancelled"}, "cancelled 收尾", timeout=60)
    return {"task": tid, "old_worker": wsid,
            "new_worker": row.get("worker_sid")}


def s4_approval_chain(e):
    repo = e.mk_repo("s4")
    tid = e.create("等待审批任务：收到指令后不要做任何改动，用 post 工具提交一条"
                   " kind=note、body 为「开工」的知会后保持空闲。", repo)
    e.dispatch(tid)
    e.wait_state(tid, {"running"}, "worker 开工")
    st, r = http(e.port, "/v3/approval_request", {
        "task": tid, "business_action": "publish-release",
        "reason": "f213 e2e 审批全链"}, e.token)
    check(st == 200 and r.get("status") == "pending",
          f"S4 挂起登记: {st} {r}")
    aid = r["approval"]
    check(e.events(tid, "approval_created"), "S4 approval_created 缺席")
    check(any("approval" in p.read_text(encoding="utf-8")
              for p in (e.plaza / "state/messages").glob("*.md")),
          "S4 审批 WAKE 消息面缺席")
    time.sleep(2)
    st, r = http(e.port, "/v3/approval_reply", {
        "approval_id": aid, "decision": "approve", "reason": "同意"},
        e.token)
    check(st == 200, f"S4 批准: {st} {r}")
    check(e.events(tid, "approval_decided"), "S4 approval_decided 缺席")
    st, r = http(e.port, "/task_cancel", {"task": tid, "force": True},
                 e.token)
    check(st == 200, f"S4 收尾取消: {st} {r}")
    return {"task": tid, "approval": aid}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", default="s1,s2,s3,s4")
    args = ap.parse_args()
    wanted = {s.strip() for s in args.scenarios.split(",") if s.strip()}
    if not Path(OC_BIN).exists():
        log(f"SKIP：opencode 二进制缺席（{OC_BIN}）")
        return 3
    try:
        (Path.home() / ".config/opencode/opencode.json").exists()
    except OSError:
        pass
    base = Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None
    root = Path(tempfile.mkdtemp(prefix="f213-oc-", dir=base))
    e = E2E(root)
    try:
        try:
            e.probe_creds()
        except Exception as ex:  # noqa: BLE001
            log(f"SKIP：宿主 opencode 凭据不可用（{ex}）——真机 e2e 依赖真模型")
            return 3
        e.boot_oc()
        e.boot_agorad()
        report_write(e.rep)  # 开弓即写：后续段失败时 boot 面已留档
        ok = True
        for name, fn in (("s1_full_chain", s1_full_chain),
                         ("s2_crash_reinject", s2_crash_reinject),
                         ("s3_stall_ladder", s3_stall_ladder),
                         ("s4_approval_chain", s4_approval_chain)):
            short = name.split("_")[0]
            if short not in wanted:
                continue
            ok = e.stage(name, fn, e) and ok
        e.rep["meta"]["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        e.rep["meta"]["all_ok"] = ok
        report_write(e.rep)
        log(f"{'ALL GREEN' if ok else '有段失败'} 报告: {OUT}/e2e-report.json")
        return 0 if ok else 1
    finally:
        e.cleanup()
        report_write(e.rep)
        shutil.rmtree(root, ignore_errors=True) if e.rep.get(
            "stages") and all(s.get("ok") for s in e.rep["stages"]) else None


if __name__ == "__main__":
    sys.exit(main())
