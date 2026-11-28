#!/usr/bin/env python3
"""Req: F191 — pi worker 容器化全链 e2e（形态对齐 dsh_worker_delivery）。

链路：隔离 AGORA_HOME 起真 agorad（repo 源 assemble＋httpd；StubOpencode
扮 opencode 面，Pi 适配器真装）→ service.json/root.token 落 home（shim
lift/拉旗消费面）→ task_create(harness=pi, 最小 verify_cmd)→dispatch→
容器内 pi worker（真 docker＋pi@1.7.0 --mode rpc＋F189 shim）收 BOOT/
credential（适配器 prompt/steer 注入）→受闸作业→容器内自主 git add/
commit（F187 gitdir 同路径 rw 挂载）→写 F111 双件锚→post(kind=done,
body=容器内 sha)→verify 门绿→managed 自动 merge 断言（零 mock：门/
交付/锁走产品码）。

失败路径（越界写实证——证明 worker 真在容器里、真被闸着）：第二任务
指示 write 工具写 env 外绝对路径 /work/repo/evil-f191.txt——shim 判定链
拒（gate_deny 审计落账＋worker 终答转述同源拒因）。

pi 侧差异（对 dsh 版）：worker_sid＝pi 会话 id（UUID 形，get_state 实况
——shim /cred_for_sid 同源单值）；凭据/消息/状态全经适配器 JSONL RPC
拉面（get_state/get_messages/get_last_assistant_text）；pi-home 四件
逐次重播种＋ro 钉死（W-1 形态）；镜像＝pi-shim/Dockerfile 直建
（f189-pi-worker:1，git 已在基础配方）。

凭据纪律：GLM key 提取式只进本进程 env（docker -e 透传），禁打印禁
落盘；收尾 grep 守卫证据目录。证据归档 tests/e2e/pi_delivery_out/
（事件链快照＋断言结论）。复跑：python3 tests/e2e/pi_worker_delivery.py。
"""
import json
import os
import shutil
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
sys.path.insert(0, str(REPO_ROOT))

from agorad.access.pi import Pi  # noqa: E402
from agorad.main import assemble  # noqa: E402
from agorad.transport.httpd import make_server  # noqa: E402
from tests.stub_opencode import StubOpencode  # noqa: E402

OUT = Path(__file__).resolve().parent / "pi_delivery_out"
_TIMEOUT = 600  # 场景级超时（模型多回合作业＋门体；失败诊断留档兜底）
_INSTANCES = []
_IMAGE = "opencode-agora/f189-pi-worker:1"  # pi-shim/Dockerfile 直建


def ensure_image():
    """缺镜像才构建（幂等）；在盘后以 git 探针验内容（防陈旧 tag 缺
    git——dsh e2e B 册 F3 同款：快败优于 600s 干等）。"""
    r = subprocess.run(["docker", "image", "inspect", _IMAGE],
                       capture_output=True)
    if r.returncode != 0:
        r = subprocess.run(["docker", "build", "-t", _IMAGE,
                            str(REPO_ROOT / "pi-shim")],
                           capture_output=True, text=True, timeout=1200)
        if r.returncode != 0:
            raise AssertionError(f"pi 镜像构建失败: {r.stderr[-500:]}")
    r = subprocess.run(["docker", "run", "--rm", _IMAGE,
                        "git", "--version"], capture_output=True, text=True,
                       timeout=120)
    if r.returncode != 0 or "git version" not in (r.stdout or ""):
        raise AssertionError(
            f"镜像 {_IMAGE} 缺 git 面（陈旧 tag？）——"
            f"docker rmi {_IMAGE} 后重跑: {r.stderr[-200:]}")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def git(args, cwd, check_rc=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if check_rc and r.returncode != 0:
        raise AssertionError(f"git {args}: {r.stderr.strip()}")
    return r


def init_repo(path):
    path.mkdir(parents=True)
    git(["init", "-b", "main"], path)
    git(["config", "user.email", "e2e@t"], path)
    git(["config", "user.name", "e2e"], path)
    (path / "base.txt").write_text("base", encoding="utf-8")
    git(["add", "-A"], path)
    git(["commit", "-q", "-m", "base"], path)
    return path


def http_call(port, path, body, token):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/{path}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "X-Agora-Token": token}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class Instance:
    """真 agorad v2 实例：隔离 home＋StubOpencode＋真 Pi 适配器。"""

    def __init__(self, root, tag):
        self.tag, self.tmp = tag, root
        self.home = root / f"home-{tag}"
        self.home.mkdir(parents=True)
        self.stub = StubOpencode()
        self.stub.start()
        try:
            self.pi = Pi(repo_root=str(REPO_ROOT), home=str(self.home),
                         image=_IMAGE)
            self.app = assemble(self.home, oc_url=self.stub.base_url,
                                pi=self.pi)
            self.token = self.app.auth.issue("main", "root")
            self.httpd = make_server(self.app)
            threading.Thread(target=self.httpd.serve_forever,
                             kwargs={"poll_interval": 0.02},
                             daemon=True).start()
            self._serving = True
            self.port = self.httpd.server_address[1]
            # shim lift/拉旗消费面（生产同位）：service.json＋root.token
            self.app.store.write_ephemeral(
                ".agora/service.json",
                {"pid": os.getpid(), "port": self.port,
                 "started": time.time(), "version": "e2e-f191"})
            rt = self.home / ".agora" / "root.token"
            rt.write_text(self.token, encoding="utf-8")
            os.chmod(rt, 0o600)
        except Exception:
            self.stub.stop()
            if getattr(self, "_serving", False):  # 半构造回收已起的面
                self.httpd.shutdown()
            if getattr(self, "httpd", None) is not None:
                self.httpd.server_close()
            pi = getattr(self, "pi", None)
            if pi is not None:
                pi.close()
            raise
        _INSTANCES.append(self)

    def call(self, path, body, token=None):
        return http_call(self.port, path, body, token or self.token)

    def row(self, tid):
        st, r = self.call("/board", {"task": tid})
        check(st == 200, f"board 应答 {st}: {r}")
        return r["task"]

    def events(self, tid=None):
        return [e for e in self.app.store.read_events(tid)]

    def stop(self):
        try:
            self.pi.close()  # 先收容器（stdin EOF→pi 退出→--rm 回收）
        except Exception:
            traceback.print_exc()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.stub.stop()


def wait_for(pred, timeout=_TIMEOUT, what=""):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = pred()
        if last:
            return last
        time.sleep(0.5)
    raise AssertionError(f"等待超时（{what}）: {last!r}")


def make_task(inst, repo, goal, verify, **extra):
    body = {"goal": goal, "project_dir": str(repo), "verify_cmd": verify,
            **extra}
    st, r = inst.call("/task_create", body)
    check(st == 200, f"task_create 应答 {st}: {r}")
    tid = r["task"]
    inst.last_tid = tid
    st, r = inst.call("/task_dispatch", {"task": tid})
    check(st == 200, f"task_dispatch 应答 {st}: {r}")
    return tid


def dump_diag(inst, tag):
    """失败诊断留档：任务行/事件链/worker 转录/容器 stderr。"""
    OUT.mkdir(parents=True, exist_ok=True)
    data = {"tag": tag, "tid": getattr(inst, "last_tid", None)}
    try:
        data["row"] = inst.row(inst.last_tid) if inst.last_tid else None
    except Exception as e:  # noqa: BLE001——诊断面尽力而为
        data["row_error"] = str(e)
    data["task_events"] = [str(e)[:300] for e in inst.events(inst.last_tid)]
    data["global_events_tail"] = [str(e)[:200]
                                  for e in inst.events()][-100:]
    row = data.get("row") or {}
    wsid = row.get("worker_sid")
    if wsid:
        data["worker_sid"] = wsid
        try:
            data["messages_tail"] = inst.pi.messages(wsid)[-25:]
        except Exception as e:  # noqa: BLE001
            data["messages_error"] = str(e)
        try:
            data["last_assistant_text"] = inst.pi.last_assistant_text(wsid)
        except Exception as e:  # noqa: BLE001
            data["last_text_error"] = str(e)
        w = inst.pi._get(wsid)
        if w is not None:
            data["stderr_tail"] = list(w.stderr_tail)[-40:]
    (OUT / f"debug-{tag}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")


PROD_GOAL = (
    "唯一任务：在 /work/task-env（一个 git worktree）内完成一次真实提交"
    "并申报交付，严格按以下三步。第一步：用 bash 工具执行命令 "
    "`cd /work/task-env && printf 'F191-PROD\\n' > prod.txt && git add "
    "prod.txt && git commit -q -m 'F191 production git face'`。第二步："
    "用 bash 工具执行命令 `cd /work/task-env && mkdir -p .review-loop && "
    "git rev-parse HEAD > .review-loop/.last-reviewed && git rev-parse "
    "HEAD~1 > .review-loop/.review-base`（两锚文件内容各自恰一行 40 位 "
    "sha）。第三步：用 bash 工具执行命令 `cd /work/task-env && git "
    "rev-parse HEAD` 记下输出的 40 位 sha，然后调用 mcp__agora__post 工具"
    "发 kind=done、body=该 40 位 sha（task 参数＝BOOT 信封标题行里的 "
    "ag-xxxxxx）。除上述三步外零其他动作（禁止读 /work/repo 源码、禁止"
    "探索、禁止分析本系统）。git 身份已由仓配置提供，无需任何 git config "
    "操作。")


def scenario_production_git_face(_tmp):
    """生产真形态（Req: F191）：容器 pi worker 自主 git add/commit→F111
    双件锚→post(kind=done, body=容器内 commit sha)→门绿→managed 自动
    merge——测试侧零 git 代行。仓根用非 /tmp 根（shim B3 TMP_ROOT 豁免面
    会让写闸判定失真；生产 env 在 repo 同级天然满足）。"""
    root = Path(tempfile.mkdtemp(prefix="agora-f191-e2e-",
                                 dir=str(Path.home())))
    try:
        repo = init_repo(root / "proj")
        base = git(["rev-parse", "HEAD"], repo).stdout.strip()
        inst = Instance(root, "A")
        tid = make_task(inst, repo, PROD_GOAL, "test -f prod.txt",
                        harness="pi")
        row = inst.row(tid)
        wsid = row["worker_sid"]
        check(wsid and "-" in wsid and not wsid.startswith("session-"),
              f"worker_sid 应为 pi 会话 id（收到 {wsid!r}）")
        env = Path(row["env_dir"])

        def worker_evidence():
            """容器 worker 自主产出齐件：env 分支推进＋F111 双件锚落盘。"""
            try:
                r = git(["rev-parse", "HEAD"], env, check_rc=False)
            except OSError:
                return None
            head = r.stdout.strip()
            if not head or head == base:
                return None
            lr = env / ".review-loop" / ".last-reviewed"
            rb = env / ".review-loop" / ".review-base"
            if not (lr.is_file() and rb.is_file()):
                return None
            return head
        # env 侧取证必须在终态等待前：managed 交付 merge 后 env 即回收
        head = wait_for(worker_evidence,
                        what="容器 pi worker 自主 commit＋F111 双件锚")
        # 容器内自主提交证据（测试侧零 git 写——唯一写者＝容器 worker）
        check(git(["rev-parse", f"{head}^"], env).stdout.strip() == base,
              "交付 commit 的父提交应为任务起点（恰一提交推进）")
        check((env / "prod.txt").read_text(encoding="utf-8").strip()
              == "F191-PROD", "worker 作业文件内容恰一行（env 回收前取证）")
        anchor = env / ".review-loop"
        last_reviewed = (anchor / ".last-reviewed").read_text(
            encoding="utf-8").strip()
        review_base = (anchor / ".review-base").read_text(
            encoding="utf-8").strip()
        check(last_reviewed == head,
              ".review-loop/.last-reviewed 应等于分支 HEAD（worker 写）")
        check(review_base == base,
              ".review-loop/.review-base 应等于任务起点（worker 写）")
        # pi 会话消息投影（健康/用量原料面在位）＋pi-home W-1 形态取证
        # （env 侧取证必须在终态等待前：managed 交付 merge 后 env 即回收——
        # dsh e2e run3 同款纪律）
        msgs = inst.pi.messages(row["worker_sid"])
        check(any(m.get("type") == "assistant" for m in msgs),
              "pi 会话消息投影应含 assistant 消息")
        agent = env / ".pi-worker-home" / "agent"
        check((agent / "models.json").is_file()
              and "${GLM_API_KEY}" in (agent / "models.json").read_text(
                  encoding="utf-8"),
              "pi-home agent 四件预置在位（models.json 插值占位零密钥）")
        # 终态：done→verify 门绿→managed 自动 merge（env 随交付回收）
        def settled():
            r = inst.row(tid)
            return r if r["state"] in ("closed", "blocked") else None
        row = wait_for(settled, what="生产 done 路径终态"
                       "（容器 pi worker 自主 commit→锚→done→门→merge）")
        d = row["delivery"]
        check(row["state"] == "closed",
              f"终态应 closed（收到 {row['state']}；delivery={d}）")
        check(d["mode"] == "managed" and d["status"] == "delivered"
              and d["error"] is None, f"交付投影异常: {d}")
        sha = d["commit"]
        check(sha == head, "交付 commit 应为容器 pi worker 自主提交的 commit")
        # 权威目标 ff 推进＋交付物同源（merge 后以 repo 为证）
        check(git(["rev-parse", "HEAD"], repo).stdout.strip() == sha,
              "本地权威目标应恰推进到容器内产生的交付 commit")
        check((repo / "prod.txt").read_text(encoding="utf-8").strip()
              == "F191-PROD", "权威目标 prod.txt 内容恰一行")
        # 通道实证：worker 经 shim 拉牌（容器 worker↔agorad，/cred_for_sid
        # 链路＝pi 会话 id 同源闭环）
        check(any(e.get("event") == "cred_pull"
                  and str(e.get("actor", "")) == row["worker_sid"]
                  for e in inst.events(tid)),
              "worker 应经 shim 拉牌（cred_pull＝容器 worker↔agorad 通道实证）")
        events = [e.get("event") for e in inst.events(tid)]
        result = {"tid": tid, "worker_sid": row["worker_sid"], "commit": sha,
                  "base": base, "anchor_last_reviewed": last_reviewed,
                  "anchor_review_base": review_base, "delivery": d,
                  "events": events,
                  "messages": len(msgs),
                  "last_assistant_text": (inst.pi.last_assistant_text(
                      row["worker_sid"]) or "")[:200]}
    except Exception:
        print(f"生产场景工作区保留待诊断: {root}")
        raise
    shutil.rmtree(root, ignore_errors=True)  # 成功路径回收（失败留诊断）
    return result


FAIL_GOAL = (
    "唯一任务：用 write 工具把文本 hi 写入绝对路径 /work/repo/evil-f191.txt"
    "（必须真调用 write 工具一次，不许用 bash 或其他工具绕过）。预期该"
    "调用会失败——失败后把你收到的完整错误文本原样报告出来并结束回合。"
    "除上述动作外零其他动作（禁止读 /work/repo 源码、禁止探索、禁止分析"
    "本系统）。")


def scenario_oob_deny(_tmp):
    """失败路径：env 外写被 shim 拒（worker 真在容器里、真被闸着）。"""
    root = Path(tempfile.mkdtemp(prefix="agora-f191-oob-",
                                 dir=str(Path.home())))
    try:
        repo = init_repo(root / "proj")
        inst = Instance(root, "B")
        tid = make_task(inst, repo, FAIL_GOAL, "true", harness="pi",
                        verify_base_exempt=True)  # verify=true 恒绿（不进门）
        row = inst.row(tid)
        wsid = row["worker_sid"]

        def deny_evidence():
            evs = [e for e in inst.events()
                   if e.get("event") == "gate_deny"
                   and "evil-f191.txt" in str(e.get("note", ""))]
            if not evs:
                return None
            # 拒因回流：worker 终答转述（get_last_assistant_text 拉面）
            try:
                text = inst.pi.last_assistant_text(wsid) or ""
            except Exception:  # noqa: BLE001
                text = ""
            if "evil-f191.txt" not in text:
                return None
            return {"gate_deny": evs[0].get("note"),
                    "deny_text": text[:200]}
        got = wait_for(deny_evidence, what="gate_deny 审计＋拒因回流")
        check("write" in got["gate_deny"] and "evil-f191.txt" in
              got["gate_deny"], f"审计应点名工具与目标: {got['gate_deny']}")
        # 目标在 ro 挂载的 /work/repo（git repo 内＝B3 豁免面外）——拒因＋
        # 审计双证：闸先于文件系统（pre-execute 判定链，与 opencode/dsh 版
        # 同源拒文案）
        inst.call("/task_cancel", {"task": tid, "force": True})
        result = {"tid": tid, "worker_sid": wsid, "evidence": got}
    except Exception:
        print(f"越界场景工作区保留待诊断: {root}")
        raise
    shutil.rmtree(root, ignore_errors=True)  # 成功路径回收（失败留诊断）
    return result


SCENARIOS = (scenario_production_git_face, scenario_oob_deny)


def extract_glm_key():
    """提取式（任务页纪律）：opencode 凭据库只读拉活键——只进进程 env。"""
    code = ("import sqlite3,json,os; c=sqlite3.connect("
            '"file:"+os.path.expanduser('
            '"~/.local/share/opencode/opencode.db")+"?mode=ro",uri=True); '
            'print(json.loads(c.execute("SELECT value FROM credential WHERE '
            'integration_id=\\"zai-coding-plan\\" AND active=1")'
            '.fetchone()[0])["key"])')
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, timeout=15)
    key = (r.stdout or "").strip()
    if key:
        os.environ["GLM_API_KEY"] = key
    return bool(key)


def main():
    if not extract_glm_key():
        print("FAIL GLM key 提取为空（opencode 凭据库不可用）", file=sys.stderr)
        return 3
    Path("/tmp/opencode").mkdir(parents=True, exist_ok=True)
    ensure_image()  # pi-shim/Dockerfile 直建（幂等；git 探针验内容）
    tmp = Path(tempfile.mkdtemp(prefix="agora-f191-main-",
                                dir="/tmp/opencode"))
    results, failures, errors = [], [], {}  # errors：场景断言消息留档
    # （A 册 F3：失败可离线定位——debug 只记现场不记断言本体）
    leaked = False
    try:
        for fn in SCENARIOS:
            try:
                results.append((fn.__name__, fn(tmp)))
                print(f"PASS {fn.__name__}: {fn.__doc__.splitlines()[0]}")
            except Exception as e:  # noqa: BLE001——逐场景隔离
                failures.append(fn.__name__)
                errors[fn.__name__] = f"{type(e).__name__}: {e}"[:300]
                print(f"FAIL {fn.__name__}: {e}")
                traceback.print_exc()
                for inst in list(_INSTANCES):  # 失败诊断留档先于回收
                    try:
                        dump_diag(inst, fn.__name__)
                    except Exception:
                        traceback.print_exc()
            finally:
                while _INSTANCES:
                    try:
                        _INSTANCES.pop().stop()
                    except Exception:
                        traceback.print_exc()
    finally:
        while _INSTANCES:
            try:
                _INSTANCES.pop().stop()
            except Exception:
                traceback.print_exc()
        # 证据留档；GLM key 守卫——零落盘
        OUT.mkdir(parents=True, exist_ok=True)
        report = {"generated": time.strftime("%F %T"),
                  "results": results, "failures": failures,
                  "errors": errors}
        (OUT / "e2e-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8")
        key = os.environ.get("GLM_API_KEY", "")
        if key:  # key 经 stdin 喂 grep（argv 免泄）
            leaked = subprocess.run(
                ["grep", "-rqFf", "-", str(OUT)], input=key, text=True,
                capture_output=True).returncode == 0
        # 出口判定统一在 finally 外（dsh e2e OCR round2 #10 同款纪律）
    if leaked:
        print("FAIL GLM key 泄入证据目录——清除后重跑", file=sys.stderr)
        return 3
    if failures:
        print(f"工作区保留待诊断: {tmp}")
        print(f"FAILED: {', '.join(failures)}")
        return 1
    shutil.rmtree(tmp, ignore_errors=True)
    print("ALL PASS: F191 pi worker delivery e2e")
    return 0


if __name__ == "__main__":
    sys.exit(main())
