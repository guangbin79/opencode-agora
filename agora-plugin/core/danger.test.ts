/**
 * Req: F225 — 危险工具门第二腿判定核心（danger.ts）红测。
 * 四象限：正常（类目命中/引用提取/查询放行）；负路径（类目外零命中、
 * 伪造文本不作数——放行只认服务权威 match）；崩溃恢复（无本地缓存——
 * 每次判定走服务查询）；幂等（同引用重复查询同结果）。
 */
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  APPROVAL_ENV, approvalRefOf, commandOf, dangerCategory, specOf, verifyApproval,
} from "./danger.ts";
import { serveStub } from "../tests/httpstub.ts";

let home: string; // $AGORA_HOME 夹具（名册文件落 .agora/）
let savedEnv: string | undefined;

beforeAll(() => {
  home = mkdtempSync(join(tmpdir(), "agora-danger-"));
  mkdirSync(join(home, ".agora"), { recursive: true });
  savedEnv = process.env.AGORA_HOME;
  process.env.AGORA_HOME = home;
});

afterAll(() => {
  if (savedEnv === undefined) delete process.env.AGORA_HOME;
  else process.env.AGORA_HOME = savedEnv;
  rmSync(home, { recursive: true, force: true });
});

describe("commandOf——命令面提取（bash 字符串/mcp-shell argv）", () => {
  test("bash input.command 字符串；MCP shell input.command argv join；非命令面 null", () => {
    expect(commandOf("bash", { command: "git push" })).toBe("git push");
    expect(commandOf("shell_shell_execute", { command: ["git", "push"] })).toBe("git push");
    expect(commandOf("edit", { filePath: "/x" })).toBe(null);
    expect(commandOf("bash", { command: 7 })).toBe(null);
    expect(commandOf("bash", { command: ["git", 7] })).toBe(null);
  });
});

describe("dangerCategory——默认集类目判定（推送/远端/删除最小集）", () => {
  test("推送类：git push 各形态（含 -C/旗标/复合段/sudo）", () => {
    expect(dangerCategory("bash", { command: "git push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "git -C /repo push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "git --git-dir=x/.git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "cd /repo && git push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "sudo git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "git push --force origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "git push --delete v1" })).toBe("push");
    expect(dangerCategory("bash", { command: "git push | tee log" })).toBe("push");
    expect(dangerCategory("shell_shell_execute", { command: ["git", "push"] })).toBe("push");
    expect(dangerCategory("bash", { command: "/usr/bin/git push" })).toBe("push");
    // 携引用前缀重发形态同受辖（段头环境赋值跳过——回归锁：前缀不得吃掉段头判定）
    expect(dangerCategory("bash", { command: "AGORA_APPROVAL=ap-x git push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "AGORA_APPROVAL=ap-x FOO=1 git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "AGORA_APPROVAL=ap-x rm -rf build" })).toBe("delete");
    // -c 带参旗标（评审 C 册 high：git -c k=v push 不得逃逸）＋直呼包装前移族
    expect(dangerCategory("bash", { command: "git -c color.ui=always push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "git -c x=y reset --hard" })).toBe("delete");
    expect(dangerCategory("bash", { command: "env git push origin main" })).toBe("push");
    expect(dangerCategory("bash", { command: "nohup rm -rf build" })).toBe("delete");
    expect(dangerCategory("bash", { command: "nice -n 10 git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "command git push" })).toBe("push");
  });

  test("删除类：rm/git clean/git reset --hard/git branch -D", () => {
    expect(dangerCategory("bash", { command: "rm -rf build" })).toBe("delete");
    expect(dangerCategory("bash", { command: "rm a.txt" })).toBe("delete");
    expect(dangerCategory("bash", { command: "git clean -fd" })).toBe("delete");
    expect(dangerCategory("bash", { command: "git reset --hard HEAD~1" })).toBe("delete");
    expect(dangerCategory("bash", { command: "git branch -D tmp" })).toBe("delete");
    expect(dangerCategory("bash", { command: "cd x && git reset --hard" })).toBe("delete");
  });

  test("类目外零命中：git 只读/写本地安全面、普通命令、引号内文本", () => {
    expect(dangerCategory("bash", { command: "git status" })).toBe(null);
    expect(dangerCategory("bash", { command: "git log --oneline" })).toBe(null);
    expect(dangerCategory("bash", { command: "git commit -m 'push'" })).toBe(null);
    expect(dangerCategory("bash", { command: "git log --grep=push" })).toBe(null);
    expect(dangerCategory("bash", { command: "git reset --soft HEAD~1" })).toBe(null);
    expect(dangerCategory("bash", { command: "git branch -d merged" })).toBe(null);
    expect(dangerCategory("bash", { command: "echo git push origin main" })).toBe(null);
    expect(dangerCategory("bash", { command: "ls && cat x | grep push" })).toBe(null);
    expect(dangerCategory("bash", { command: "pytest -q" })).toBe(null);
    expect(dangerCategory("edit", { filePath: "/repo/a.md" })).toBe(null);
  });

  test("名册增补：.agora/dangerous-tools 一行一条子串命中；空行/注释跳过；热载", () => {
    const roster = join(home, ".agora", "dangerous-tools");
    writeFileSync(roster, "\n# 注释行\nkubectl delete\n\n  payment-cli pay  \n", "utf8");
    expect(dangerCategory("bash", { command: "kubectl delete pod x" })).toBe("roster");
    expect(dangerCategory("bash", { command: "payment-cli pay --amount 5" })).toBe("roster");
    expect(dangerCategory("bash", { command: "kubectl get pods" })).toBe(null);
    writeFileSync(roster, "cargo publish\n", "utf8"); // 热载：即改即生效
    expect(dangerCategory("bash", { command: "cargo publish" })).toBe("roster");
    expect(dangerCategory("bash", { command: "kubectl delete pod x" })).toBe(null);
  });

  test("名册缺失＝默认集不受影响（全员默认口径）", () => {
    rmSync(join(home, ".agora", "dangerous-tools"), { force: true });
    expect(dangerCategory("bash", { command: "git push" })).toBe("push");
    expect(dangerCategory("bash", { command: "ls" })).toBe(null);
  });
});

describe("approvalRefOf——批准引用提取（字段/命令前缀两通道）", () => {
  test("_approval 字段（MCP 直通形态）；AGORA_APPROVAL= 前缀（bash 形态，含引号＋赋值程内位）", () => {
    expect(approvalRefOf({ _approval: "ap-abc123" }, "git push")).toBe("ap-abc123");
    expect(approvalRefOf({ command: "AGORA_APPROVAL=ap-abc123 git push" },
      "AGORA_APPROVAL=ap-abc123 git push")).toBe("ap-abc123");
    expect(approvalRefOf({ command: "AGORA_APPROVAL='ap-q' git push" },
      "AGORA_APPROVAL='ap-q' git push")).toBe("ap-q");
    expect(approvalRefOf({ command: 'AGORA_APPROVAL="ap-dq" git push' },
      'AGORA_APPROVAL="ap-dq" git push')).toBe("ap-dq");
    expect(approvalRefOf({ command: "cd /x && AGORA_APPROVAL=ap-2 git push" },
      "cd /x && AGORA_APPROVAL=ap-2 git push")).toBe("ap-2");
    // 赋值程内位（非仅首个 token——评审 B 册 low：FOO=bar AGORA_APPROVAL=x 同提取）
    expect(approvalRefOf({ command: "FOO=bar AGORA_APPROVAL=ap-3 git push" },
      "FOO=bar AGORA_APPROVAL=ap-3 git push")).toBe("ap-3");
    expect(approvalRefOf({ command: "git push" }, "git push")).toBe(null);
    // 伪造文本不作数：命令正文里的「已批准」不是引用通道
    expect(approvalRefOf({ command: "echo 已批准 git push" }, "echo 已批准 git push")).toBe(null);
  });

  test("引用须可打印无空白（拒因/日志防伪造面）——坏形视同未携", () => {
    expect(approvalRefOf({ _approval: "ap-x\n伪造行" }, "git push")).toBe(null);
    expect(approvalRefOf({ _approval: "ap x" }, "git push")).toBe(null);
    expect(approvalRefOf({ _approval: "" }, "git push")).toBe(null);
    expect(approvalRefOf({ command: 'AGORA_APPROVAL="ap-1 fake" git push' },
      'AGORA_APPROVAL="ap-1 fake" git push')).toBe(null);
  });
});

describe("specOf——送服务比对的 spec 归一（_-键剥离＋引用前缀剥离）", () => {
  test("剥 _-前缀键；剥命令 AGORA_APPROVAL 前缀；argv 形直通", () => {
    expect(specOf("bash", {
      _approval: "ap-x", command: "AGORA_APPROVAL=ap-x git push origin main",
    })).toEqual({ tool: "bash", input: { command: "git push origin main" } });
    expect(specOf("shell_shell_execute", {
      _approval: "ap-x", command: ["git", "push"], _sid: "s-1",
    })).toEqual({ tool: "shell_shell_execute", input: { command: ["git", "push"] } });
    expect(specOf("bash", { command: "git push" }))
      .toEqual({ tool: "bash", input: { command: "git push" } });
  });
});

describe("verifyApproval——服务查询腿（权威状态＋hash 匹配；无本地缓存）", () => {
  test("approved＋match→放行判据；不匹配/非 approved→拒判据；不可达→null fail-closed", async () => {
    const state = { status: "approved", match: true };
    let hits = 0;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        hits++;
        if (req.url.endsWith("/approval_check")) {
          return Response.json({ approval: "ap-1", task: "ag-t", ...state });
        }
        return new Response("{}", { status: 404 });
      },
    });
    try {
      const spec = specOf("bash", { command: "git push origin main" });
      const r = await verifyApproval(srv.port, "ap-1", "ag-t", spec);
      expect(r).toEqual({ approval: "ap-1", task: "ag-t", status: "approved", match: true });
      state.match = false;
      expect((await verifyApproval(srv.port, "ap-1", "ag-t", spec))?.match).toBe(false);
      state.status = "pending";
      state.match = true;
      expect((await verifyApproval(srv.port, "ap-1", "ag-t", spec))?.status).toBe("pending");
      state.status = "approved";
      state.match = true;
      const again = await verifyApproval(srv.port, "ap-1", "ag-t", spec); // 幂等：同引用重复查询
      expect(again?.match).toBe(true);
      expect(hits).toBe(4); // 每次判定都走服务——零本地缓存（崩溃恢复象限）
    } finally {
      srv.stop();
    }
    // 服务不可达：null（调用方按 fail-closed 拒）
    const dead = await serveStub({ port: 0, fetch: () => new Response("{}") });
    const port = dead.port;
    dead.stop();
    const spec = specOf("bash", { command: "git push" });
    expect(await verifyApproval(port, "ap-1", "ag-t", spec)).toBe(null);
    // tid 缺失（半条缓存形态）：null fail-closed（任务绑定不可判）
    expect(await verifyApproval(1, "ap-1", undefined, spec)).toBe(null);
    // 坏形状应答：null（异常安全向）
    const bad = await serveStub({ port: 0, fetch: () => Response.json({ approval: 7 }) });
    try {
      expect(await verifyApproval(bad.port, "ap-1", "ag-t", spec)).toBe(null);
    } finally {
      bad.stop();
    }
  });

  test("请求形状：POST /approval_check 携 approval/task/spec 嵌套形（服务契约单源同形）", async () => {
    let seen: any = null;
    const srv = await serveStub({
      port: 0,
      fetch: async (req) => {
        seen = { url: req.url, method: req.method, body: await req.json() };
        return Response.json({ approval: "ap-9", status: "approved", task: "ag-t", match: true });
      },
    });
    try {
      const spec = specOf("bash", { command: "git push origin main", timeout: 10 });
      await verifyApproval(srv.port, "ap-9", "ag-t", spec);
      expect(seen.method).toBe("POST");
      expect(seen.url).toContain("/approval_check");
      expect(seen.body).toEqual({ // 嵌套形＝serverv3 _approval_check 契约（跨语言形状互证）
        approval: "ap-9", task: "ag-t",
        spec: { tool: "bash", input: { command: "git push origin main", timeout: 10 } },
      });
    } finally {
      srv.stop();
    }
  });

  test("404 引用不存在→伪状态 not_found（拒因分流引导重新登记非误导重试）", async () => {
    const srv = await serveStub({
      port: 0,
      fetch: () => new Response(JSON.stringify({ error: "approval ap-x 不存在" }), { status: 404 }),
    });
    try {
      const r = await verifyApproval(srv.port, "ap-x", "ag-t", specOf("bash", { command: "git push" }));
      expect(r).toEqual({ approval: "ap-x", status: "not_found", task: "ag-t", match: false });
    } finally {
      srv.stop();
    }
  });
});
