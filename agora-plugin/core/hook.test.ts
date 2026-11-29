/**
 * hook/cred/index 判定链红测——F1 强制隔离执行（插件面）。
 * 判定语义须与 agorad 服务侧一致：非 git 豁免、临时目录豁免、主会话同拦、读引导。
 */
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  agoraHome, APPROVAL_HINT, APPROVAL_UNREACHABLE_HINT, approvalDenyHint, dangerGate, DISPATCH_HINT,
  GATE_SCOPE_HINT, NO_CRED_HINT, READ_HINT, shouldBlock, wrongDoorHint,
} from "./hook.ts";
import {
  cacheCredential, getCredential, pullCredential, resetCredPull, type Cred,
} from "./cred.ts";
import { resetLift } from "./lift.ts";
import { default as entry, setEnforce } from "../index.ts";
import { serveStub } from "../tests/httpstub.ts";

let root: string; // 非豁免夹具根（/tmp 下但不在 /tmp/opencode 内）
let repo: string; // git 仓夹具（.git 目录桩）
let plain: string; // 非 git 目录夹具
let repo2: string; // 另一 git 仓夹具——worker cwd 合法但 target 越界的第二形态
let envDir: string; // worker 任务环境夹具
let home: string; // $AGORA_HOME 夹具
let tmpRepo: string; // /tmp/opencode 下带 .git 的目录——临时豁免压过 git 判定
let savedEnv: string | undefined;
let savedOc: string | undefined;
let savedState: string | undefined;
const worker: Cred = { token: "tok-w", sid: "s-worker", role: "worker", envDir: "" };
const rootCred: Cred = { token: "tok-r", sid: "s-root", role: "root" };

beforeAll(() => {
  mkdirSync("/tmp/opencode", { recursive: true });
  root = mkdtempSync(join(tmpdir(), "agora-hook-"));
  repo = join(root, "repo");
  plain = join(root, "plain");
  repo2 = join(root, "repo2");
  envDir = join(root, "env-wt");
  home = join(root, "plaza");
  // F38：envDir 带 .git——env 腿（cred.envDir/仓根）判定需 env 具仓形态，非 B3 豁免误绿
  for (const d of [join(repo, ".git"), plain, join(repo2, ".git"), join(envDir, ".git"), join(home, "state", "messages"), join(home, "wiki"), join(home, ".agora")]) {
    mkdirSync(d, { recursive: true });
  }
  writeFileSync(join(repo, "a.md"), "x");
  writeFileSync(join(repo2, "b.md"), "x");
  writeFileSync(join(home, "events.jsonl"), "");
  writeFileSync(join(home, "state", "tasks.jsonl"), "");
  writeFileSync(join(home, "state", "messages", "00000001.md"), "x");
  writeFileSync(join(home, "wiki", "p.md"), "x");
  symlinkSync(join(repo, "a.md"), join(plain, "link.md")); // 符号链接→git 仓内
  tmpRepo = mkdtempSync(join("/tmp/opencode", "agora-hook-tmp-"));
  mkdirSync(join(tmpRepo, ".git"));
  writeFileSync(join(tmpRepo, "b.md"), "x");
  worker.envDir = envDir;
  savedEnv = process.env.AGORA_HOME;
  process.env.AGORA_HOME = home;
  savedOc = process.env.AGORA_OC_URL;
  delete process.env.AGORA_OC_URL; // ensureService 走必传快速拒：判定链测试不真拉 agorad
  savedState = process.env.XDG_STATE_HOME;
  process.env.XDG_STATE_HOME = join(root, "state-home"); // T5：隔离服务发现源（真机有在跑的 opencode）
  mkdirSync(join(root, "state-home"), { recursive: true });
});

afterAll(() => {
  if (savedEnv === undefined) delete process.env.AGORA_HOME;
  else process.env.AGORA_HOME = savedEnv;
  if (savedOc === undefined) delete process.env.AGORA_OC_URL;
  else process.env.AGORA_OC_URL = savedOc;
  if (savedState === undefined) delete process.env.XDG_STATE_HOME;
  else process.env.XDG_STATE_HOME = savedState;
  rmSync(root, { recursive: true, force: true });
  rmSync(tmpRepo, { recursive: true, force: true });
});

describe("shouldBlock 判定链", () => {
  test("enforce off→放行（git 仓无凭据也不拦）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, false)).toBeNull();
  });

  test("非 git 目录→放行", () => {
    // Req: F1
    expect(shouldBlock("edit", join(plain, "x.md"), plain, null, true)).toBeNull();
  });

  test("临时目录 /tmp/opencode→放行（即使带 .git，豁免压过 git 判定）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(tmpRepo, "b.md"), tmpRepo, null, true)).toBeNull();
  });

  test("F33 门记录目录豁免（F38 位置约束口径）：当前仓根内 .omo/.req-gate/.review-loop 放行；控制组非豁免 dotdir 仍拒", () => {
    // Req: F38（F33 基线用例随位置约束修：cwd=repo＝当前仓根腿；null cred 走豁免先行）
    expect(shouldBlock("write", join(repo, ".omo", "req-gate", "s1.md"), repo, null, true)).toBeNull();
    expect(shouldBlock("edit", join(repo, ".req-gate", "s2.md"), repo, null, true)).toBeNull();
    expect(shouldBlock("write", join(repo, ".review-loop", "e1.md"), repo, null, true)).toBeNull(); // F-PROC-1 收编锚（1224fbd 一行收编，本例钉死）
    expect(shouldBlock("write", join(repo, ".superpowers", "sdd", "progress.md"), repo, null, true)).toBeNull(); // SDD 账本/workspace 面（2026-11-02 实测误伤面）
    expect(shouldBlock("write", join(repo, ".not-gate", "x.md"), repo, null, true)).toBe(NO_CRED_HINT);
    // ocr 评审钉死：嵌套同名目录亦豁免＝刻意广度（basename 级）——F38 后仅在当前 env/仓根内保留
    expect(shouldBlock("write", join(repo, "src", ".omo", "x.md"), repo, null, true)).toBeNull();
  });

  test("F38 W-1 位置约束：worker env 内三门目录放行（env 腿）", () => {
    // Req: F38
    expect(shouldBlock("write", join(envDir, ".omo", "x.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("edit", join(envDir, ".req-gate", "x.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("write", join(envDir, ".review-loop", "e.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("write", join(envDir, ".superpowers", "progress.md"), envDir, worker, true)).toBeNull();
  });

  test("F38 W-1 位置约束：跨 env/跨仓门记录目录命中一律拒（含收编面 .review-loop）", () => {
    // Req: F38——主会话（无凭据）cwd=repo 写他仓门记录目录（原 basename 豁免逃逸/投毒面）
    expect(shouldBlock("write", join(envDir, ".req-gate", "x.md"), repo, null, true)).toBe(GATE_SCOPE_HINT);
    // worker cwd∈env 跨仓写主仓门记录目录——位置判定先于 cwd∈env 放行，不落穿
    expect(shouldBlock("write", join(repo, ".req-gate", "x.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("write", join(repo, ".review-loop", "e.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("edit", join(repo, ".omo", "x.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    // 路径中段命中（src/.omo）跨 env 同拒；非门目录跨仓走写入目标越界拒（不再放行）
    expect(shouldBlock("write", join(repo, "src", ".omo", "y.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, worker, true)).toContain("写入目标");
  });

  test("F47 GATE_SCOPE_HINT 文案列全四目录（含 .superpowers）", () => {
    // Req: F47
    for (const d of [".omo", ".req-gate", ".review-loop", ".superpowers"]) {
      expect(GATE_SCOPE_HINT).toContain(d);
    }
  });

  test("git 仓无凭据 edit/write→拒＋无凭据专属文案（write 目标可尚未存在）", () => {
    // Req: F26
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, true)).toBe(NO_CRED_HINT);
    expect(shouldBlock("write", join(repo, "new.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });

  test("realpath 折叠：非 git 目录下符号链接指向仓内文件→拒（折叠后入链）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(plain, "link.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });

  test("持活动凭据 cwd/target 同在 env→放行；target 越界或 cwd∉env→拒因 wrong-door", () => {
    // Req: F1/F84——放行必须同时约束 cwd 与写入目标，缺一即越界
    expect(shouldBlock("edit", join(envDir, "a.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, worker, true)).toContain("写入目标");
    expect(shouldBlock("write", join(repo2, "b.md"), envDir, worker, true)).toContain("写入目标");
    expect(shouldBlock("edit", join(repo, "a.md"), plain, worker, true)).toBe(wrongDoorHint(envDir, plain));
    // 退化形态：envDir 不符 {repo}__wt-* 命名约定→仅列两侧实值，无换算
    expect(wrongDoorHint(envDir, plain)).toContain(plain);
    expect(wrongDoorHint(envDir, plain)).toContain(envDir);
    expect(wrongDoorHint(envDir, plain)).not.toContain("对应副本路径");
  });

  test("wrong-door 换算：命名约定可推导→附副本对应路径；cwd 也不在主仓→退化", () => {
    // Req: F26
    const envWt = join(root, "repo__wt-task-t1__1029"); // 命名约定形：{repo}__wt-*
    const cred: Cred = { token: "tok-c", sid: "s-conv", role: "worker", envDir: envWt };
    const cwdInRepo = join(repo, "sub");
    const hint = shouldBlock("edit", join(repo, "a.md"), cwdInRepo, cred, true);
    expect(hint).toBe(wrongDoorHint(envWt, cwdInRepo));
    expect(hint).toContain(cwdInRepo); // 实值：工作目录
    expect(hint).toContain(envWt); // 实值：任务 env
    expect(hint).toContain(`对应副本路径＝${join(envWt, "sub")}`); // 换算：主仓相对路径映射进副本
    // cwd 不在推导出的主仓根内→换算退化
    expect(wrongDoorHint(envWt, plain)).not.toContain("对应副本路径");
  });

  test("生产实证形态钉死：location=env 而凭据缓存空（BOOT/credential 注册未达）→拒 a 分支", () => {
    // Req: F26——worker 人已在 env 内、凭据没到：仍拒（安全向），但拒因自解释
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, null, true)).toBe(NO_CRED_HINT);
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, { token: "", sid: "s-e", role: "worker", envDir }, true)).toBe(NO_CRED_HINT);
  });

  test("主会话（root 牌）对仓库代码写入同拦——保留 DISPATCH_HINT 原文", () => {
    // Req: F1
    expect(shouldBlock("edit", join(repo, "a.md"), plain, rootCred, true)).toBe(DISPATCH_HINT);
  });

  test("读引导：read/bash 直读 state/tasks.jsonl 与 messages/→拒＋工具面引导", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, null, true)).toBe(READ_HINT);
    expect(shouldBlock("read", join(home, "state", "messages", "00000001.md"), plain, null, true)).toBe(READ_HINT);
    expect(shouldBlock("bash", join(home, "state", "tasks.jsonl"), plain, null, true)).toBe(READ_HINT);
  });

  test("读引导例外：events/wiki 裸读开放，主会话 state 读放行", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "events.jsonl"), plain, null, true)).toBeNull();
    expect(shouldBlock("read", join(home, "wiki", "p.md"), plain, null, true)).toBeNull();
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, rootCred, true)).toBeNull();
  });

  test("bash 写 git 仓不拦（接受面：同机直写由 verify 门＋审计兜底）", () => {
    // Req: F1
    expect(shouldBlock("bash", join(repo, "a.md"), plain, null, true)).toBeNull();
  });

  test("enforce off 同压读引导", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, null, false)).toBeNull();
  });

  test("F27 readish 三态（纯函数）：not_worker 放行；worker cred/pull 缺省/不可达/节流仍拒", () => {
    // Req: F27
    const ledger = join(home, "state", "tasks.jsonl");
    expect(shouldBlock("read", ledger, plain, null, true, "not_worker")).toBeNull(); // 裁定 A：非在飞 worker＝可信主类
    expect(shouldBlock("read", ledger, plain, worker, true, "ok")).toBe(READ_HINT); // worker 走工具面（设计本意）
    expect(shouldBlock("read", ledger, plain, null, true, "unreachable")).toBe(READ_HINT); // fail-closed
    expect(shouldBlock("read", ledger, plain, null, true, "throttled")).toBe(READ_HINT);
    expect(shouldBlock("read", ledger, plain, null, true)).toBe(READ_HINT); // 缺省＝既有形态零漂移
    expect(shouldBlock("bash", ledger, plain, null, true, "not_worker")).toBeNull(); // bash 同面
  });

  test("F27 收殓 write 面 main_write 三态：not_worker→DISPATCH_HINT；worker 凭据判定不回归；不可达/节流 fail-closed", () => {
    // Req: F27
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true, "not_worker")).toBe(DISPATCH_HINT); // 主会话直改：正确指引＝派任务
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, true, "not_worker")).toBe(DISPATCH_HINT); // edit 同面
    // 拉取 200 命中：worker 牌已填缓存，走既有 env 判定（零漂移）
    expect(shouldBlock("write", join(envDir, "a.md"), envDir, worker, true, "ok")).toBeNull();
    expect(shouldBlock("edit", join(repo, "a.md"), plain, worker, true, "ok")).toBe(wrongDoorHint(envDir, plain));
    // 不可达/节流/缺省：未知身份 fail-closed，不给主会话指引
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true, "unreachable")).toBe(NO_CRED_HINT);
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true, "throttled")).toBe(NO_CRED_HINT);
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });
});

describe("F225 危险工具门（写闸姊妹腿）——dangerGate 纯函数＋拒因分流", () => {
  const worker2: Cred = { token: "tok-w", sid: "s-worker", role: "worker", envDir: "", tid: "ag-t01" };
  const dispatcher: Cred = { token: "tok-d", sid: "s-d", role: "dispatcher" };

  test("姊妹判定：worker＋危险无引用→拒＋协议引导；有引用→verify；非 worker/类目外→放行；身份未知 fail-closed", () => {
    // Req: F225
    expect(dangerGate(worker2, "push", null, null)).toEqual({ kind: "deny", hint: APPROVAL_HINT });
    expect(dangerGate(worker2, "delete", null, null)).toEqual({ kind: "deny", hint: APPROVAL_HINT });
    expect(dangerGate(worker2, "push", "ap-1", null)).toEqual({ kind: "verify", approval: "ap-1" });
    expect(dangerGate(null, "push", null, null)).toEqual({ kind: "deny", hint: APPROVAL_UNREACHABLE_HINT }); // 未知身份 fail-closed（写闸同哲学）
    expect(dangerGate(null, "push", null, "not_worker")).toEqual({ kind: "pass" }); // 拉取证实主会话
    expect(dangerGate(null, "push", null, "unreachable")).toEqual({ kind: "deny", hint: APPROVAL_UNREACHABLE_HINT });
    expect(dangerGate(rootCred, "push", null, null)).toEqual({ kind: "pass" }); // 主会话不受辖（批准方）
    expect(dangerGate(dispatcher, "push", null, null)).toEqual({ kind: "pass" });
    expect(dangerGate(worker2, null, null, null)).toEqual({ kind: "pass" }); // 类目外零打扰
  });

  test("approvalDenyHint 拒因分流：不可达/状态非 approved/hash 不匹配三态文案", () => {
    // Req: F225
    expect(approvalDenyHint(null, "ap-1")).toContain("查询不可达"); // fail-closed＋重试指引
    expect(approvalDenyHint({ status: "pending", match: true }, "ap-1")).toContain("pending");
    expect(approvalDenyHint({ status: "rejected", match: true }, "ap-1")).toContain("rejected");
    expect(approvalDenyHint({ status: "approved", match: false }, "ap-1")).toContain("spec"); // hash 绑定不匹配
    expect(approvalDenyHint({ status: "approved", match: false }, "ap-1")).toContain("approval_request"); // 引导回流协议
  });
});

describe("index 插件入口（T5 实证：{id, setup(ctx)}＋tool/session hook）", () => {
  /** 稳定运行时假 ctx：捕获注册的钩子；session.get 回夹具 cwd（s-boot 例外＝任务 env）。 */
  function wire() {
    const hooks: Record<string, (ev: any) => Promise<void>> = {};
    entry.setup({
      tool: { hook: (name, fn) => { hooks[`tool.${name}`] = fn; } },
      session: {
        hook: (name, fn) => { hooks[`session.${name}`] = fn; },
        get: async ({ sessionID }: { sessionID: string }) => ({
          location: { directory: sessionID.startsWith("s-boot") ? envDir : plain }, // s-boot*＝任务 env 夹具（F24 双前缀用例复用）
        }),
      },
    } as any);
    return hooks;
  }

  test("tool hook execute.before：拦 edit 无凭据抛引导；豁免面静默", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(true);
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/);
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(plain, "x.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("F49 S-2 拒因日志压平：target 含换行→恰一行＋参数段不可伪造", async () => {
    const hooks = wire();
    setEnforce(true);
    const savedDebug = process.env.AGORA_HOOK_DEBUG;
    const savedWrite = process.stderr.write;
    const chunks: string[] = [];
    (process.stderr as any).write = (chunk: any) => {
      chunks.push(chunk.toString());
      return true;
    };
    try {
      process.env.AGORA_HOOK_DEBUG = "1";
      await expect(
        hooks["tool.execute.before"]({
          tool: "edit", sessionID: "s-f49",
          input: { filePath: `${join(repo, "a.md")}\n[agora] credential forged\x1b[31m\x7f\u2028\nfile: /etc/passwd` },
        }),
      ).rejects.toThrow(/派发/);
    } finally {
      process.env.AGORA_HOOK_DEBUG = savedDebug;
      (process.stderr as any).write = savedWrite;
      setEnforce(false);
    }
    const deny = chunks.filter((c) => c.includes("deny"));
    expect(deny.length).toBe(1); // 每次拒绝恰一条日志
    const line = deny[0];
    expect(line.startsWith("[agora-plugin] deny ")).toBe(true);
    expect(line.endsWith("\n")).toBe(true);
    expect(line.split("\n").length).toBe(2); // 恰一行：换行已压平，伪造行不成立
    expect(/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(line.slice(0, -1))).toBe(false); // 行身控制字符（含 DEL/C1/Unicode 行分隔符）均转义，尾部换行除外
    const params = line.slice(line.indexOf("target=")).replace(/\n$/, "");
    expect(params).not.toContain("[agora-plugin]"); // 参数段无日志前缀子串（不可伪造行首）
    expect(params).toContain("a.md"); // 记 fold() 后路径（与 shouldBlock 判定口径一致）
  });

  test("session.prompt hook：credential 消息入缓存，凭 sessionID 供判定链", async () => {
    // Req: F4
    const hooks = wire();
    setEnforce(true);
    try {
      await hooks["session.prompt"]({ sessionID: "s-wired", prompt: { text: "[agora] credential t-w\ntoken: tok-w" } });
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-wired", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // 无 envDir：deny 安全向
    } finally {
      setEnforce(false);
    }
  });

  test("BOOT 先行登记 envDir，credential 后至合流→cwd∈env 放行（dispatch 真序）", async () => {
    // Req: F1
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot",
      prompt: { text: `[agora] gt-t-b: F1 判定链\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot", prompt: { text: "[agora] credential t-b\ntoken: tok-b" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });
  test("BOOT task- 新前缀同链登记（F24 双前缀兼容）", async () => {
    // Req: F24
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot-t",
      prompt: { text: `[agora] task-t-f24: F24 双前缀\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot-t", prompt: { text: "[agora] credential t-f24\ntoken: tok-f24" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot-t", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("BOOT ag- 新前缀同链登记（F29 三前缀兼容）", async () => {
    // Req: F29
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot-a",
      prompt: { text: `[agora] ag-t-f29: F29 三前缀\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot-a", prompt: { text: "[agora] credential t-f29\ntoken: tok-f29" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot-a", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("enforce 服务持旗拉取：/health on→拒；off→放行；root.token 缺失默认拒（T6 接线）", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(null); // 清显式旗：前测 finally 的 false 残留会压过服务持旗拉取
    let flag = true;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (req.headers.get("x-agora-token") !== "tok-root") {
          return new Response(JSON.stringify({ error: "无牌或牌无效" }), { status: 401 });
        }
        return Response.json({ ok: true, enforce_on: flag });
      },
    });
    const port = srv.port;
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${port}`; // lift 直达探活
    resetLift();
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // on（缺省）→拒
      flag = false;
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }); // off→放行
      rmSync(join(home, ".agora", "root.token"));
      flag = true;
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // 非授权 401→默认拒
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      srv.stop();
    }
  });

  test("热路径预过滤＋拉旗计时：非引导类零 HTTP；edit 冷/热拉取 <100ms（T6 评审②）", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(null); // 生产形态：服务持旗拉取
    let hits = 0;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        hits++;
        if (req.headers.get("x-agora-token") !== "tok-root") {
          return new Response(JSON.stringify({ error: "无牌" }), { status: 401 });
        }
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    try {
      await hooks["tool.execute.before"]({ tool: "grep", sessionID: "s-hot", input: { pattern: "x" } });
      expect(hits).toBe(0); // 预过滤：grep 等非 agora 非引导类零 HTTP 直过
      const before = hits;
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-hot", input: {} });
      expect(hits).toBe(before + 3); // agora_* 冷启动探活＋F27 attach 分流拉取＋memo 轻校验 probe（stub 401→unreachable 不附牌，安全向）
      const cold0 = performance.now();
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-hot", input: { filePath: join(plain, "x.md") } });
      const cold = performance.now() - cold0;
      expect(hits).toBeGreaterThan(0); // 引导类工具拉旗（lift 探活＋/health）
      expect(cold).toBeLessThan(100); // 冷路径预算：root.token 读＋HTTP RTT＋本桩往返
      const warm0 = performance.now();
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-hot", input: { filePath: join(plain, "x.md") } });
      const warm = performance.now() - warm0;
      expect(warm).toBeLessThan(100);
      console.log(`[t6-fix] pullEnforce 冷=${cold.toFixed(1)}ms 热=${warm.toFixed(1)}ms（预算 100ms）`);
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      srv.stop();
    }
  });

  test("附牌（T5 实证②改参直达）：agora_* 工具附 _token，其余工具不动 input", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(true);
    try {
      const mcpIn: Record<string, unknown> = { task: "t-1" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-wired", input: mcpIn });
      expect(mcpIn._token).toBe("tok-w"); // session.prompt 用例已缓存 s-wired 凭据
      const plainIn: Record<string, unknown> = { filePath: join(plain, "x.md") };
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-wired", input: plainIn });
      expect(plainIn._token).toBeUndefined();
    } finally {
      setEnforce(false);
    }
  });

  test("cred_for_sid 拉取自愈：write 未命中→拉取命中填缓存放行；404 默认拒；节流窗内零新拉（F25 修正）", async () => {
    // Req: F25
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    const pulls: string[] = [];
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (!req.headers.get("x-agora-token")) pulls.push(sid); // 换牌面（ag-32a5e2 root 头）不计拉取
            if (sid === "s-boot-pull-w") {
              return Response.json({ tid: "t-pull", env_dir: envDir, token: "tok-pull" });
            }
            return new Response("{}", { status: 404 });
          });
        }
        if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 2.2.0 病灶回归锚（派发方增强②）：本用例全程不发 session.prompt——即
      // 「prompt 钩子未填充但 tool 钩子在触发」形态，拉取自愈须独立于推送通道成立。
      // 未命中→拉取命中→填缓存→cwd∈env 放行（s-boot* 前缀＝wire 桩回任务 env cwd）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-pull-w", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-pull-w")?.token).toBe("tok-pull");
      // 404 未命中→主会话路由 DISPATCH_HINT（F27 收殓，不是 NO_CRED_HINT 死路文案）；
      // 同 sid 立即重试→节流窗内不再拉
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-pull-none", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/任务面派发/);
      expect(pulls).toEqual(["s-boot-pull-w", "s-boot-pull-none"]);
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-pull-none", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/任务面派发/); // 窗内回放 not_worker：路由不降级
      expect(pulls.length).toBe(2); // 节流：同 sid 窗内零新拉
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F32 半条缓存自愈：BOOT env 位已缓存 token 空→写判定触发 cred_for_sid 拉取→同调用放行；404 路由不回归", async () => {
    // Req: F32
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    const pulls: string[] = [];
    let credMode: "ok" | "404" = "ok";
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (!req.headers.get("x-agora-token")) pulls.push(sid); // 换牌面不计拉取
            if (credMode === "ok" && sid === "s-boot-half") {
              return Response.json({ tid: "t-half", env_dir: envDir, token: "tok-half" });
            }
            return new Response("{}", { status: 404 });
          });
        }
        if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 伪造半条缓存：BOOT env 位已入（envDir 有）而 credential token 缺——
      // 会话创建期注入与插件加载竞态的产物（ag-fed303 开工即撞形态）
      cacheCredential({ token: "", sid: "s-boot-half", role: "worker", tid: "t-half", envDir });
      // 写判定路径触发拉取→同调用放行（cwd∈env）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-half")?.token).toBe("tok-half"); // 拉取补全缓存
      expect(pulls).toEqual(["s-boot-half"]);
      // 404 形态：半条缓存＋服务侧无在飞绑定→写面仍走 DISPATCH_HINT 主会话路由（不回归）
      credMode = "404";
      cacheCredential({ token: "", sid: "s-boot-half404", role: "worker", tid: "t-half", envDir });
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half404", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/任务面派发/);
      expect(pulls).toEqual(["s-boot-half", "s-boot-half404"]); // 判定放宽后 404 亦先拉取分流
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F25 逆半条缓存自愈：credential 牌已入而 envDir 缺（BOOT 撞 location 冷注册表，ag-442743 实证）→写判定触发拉取→同调用放行；404 仍 DISPATCH_HINT", async () => {
    // Req: F25
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    const pulls: string[] = [];
    let credMode: "ok" | "404" = "ok";
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (!req.headers.get("x-agora-token")) pulls.push(sid); // 换牌面不计拉取
            if (credMode === "ok" && sid === "s-boot-half-inv") {
              return Response.json({ tid: "t-half", env_dir: envDir, token: "tok-half-inv" });
            }
            return new Response("{}", { status: 404 });
          });
        }
        if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 伪造逆半条缓存：credential 牌已入（MCP 附牌可用）而 BOOT env 位缺——v2.2.2
      // PluginHooks 按 location 冷启（prepare 只等全局激活闸），BOOT 静默丢、credential
      // 后至命中（ag-442743 探针实证：裸 NO_CRED_HINT＋零 cred_pull 审计行）
      cacheCredential({ token: "tok-half-inv", sid: "s-boot-half-inv", role: "worker", tid: "t-half" });
      // 写判定路径触发拉取→env 位补全→同调用放行（cwd∈env）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half-inv", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-half-inv")?.envDir).toBe(envDir);
      expect(pulls).toEqual(["s-boot-half-inv"]);
      // 404 形态：无在飞绑定→拉取分流后仍拒，路由 DISPATCH_HINT（非 NO_CRED_HINT 死路文案）
      credMode = "404";
      cacheCredential({ token: "tok-half-inv", sid: "s-boot-half-inv404", role: "worker", tid: "t-half" });
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half-inv404", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/任务面派发/);
      expect(pulls).toEqual(["s-boot-half-inv", "s-boot-half-inv404"]);
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("ag-6099ba 根修：并发 agora_* 附牌单飞——首拉在途时并发第二调共享同一拉取，不落空窗 throttled 拒附牌", async () => {
    // Req: ag-6099ba（事故 2026-11-05 08:30 派发方 answer 丢投实证：Promise.all 并发
    // agora_post＋agora_wiki_write，第二调撞 30s 节流空窗（lastVerdict 尚空）→ 无牌
    // 即时拒「缺 _token」→ Promise.all 首拒取消在途首拉的兄弟调用 → post 从未发出）
    const hooks = wire();
    setEnforce(false);
    const pulls: string[] = [];
    const exchanges: string[] = [];
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          const isExchange = req.headers.get("x-agora-token") !== null;
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            // 30ms 在途窗：放大竞态面，让并发第二调落在首拉未归期
            const slow = (r: Response) =>
              new Promise<Response>((res) => setTimeout(() => res(r), 30));
            if (isExchange) {
              // lift 换牌面（ag-32a5e2）：root 牌头→签发本会话牌
              exchanges.push(sid);
              return slow(Response.json({ token: "tok-disp", role: "dispatcher" }));
            }
            pulls.push(sid);
            return slow(new Response("{}", { status: 404 }));
          });
        }
        return Response.json({ ok: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      const sid = "s-race-main"; // 主会话形态：404→root 头换会话牌（ag-32a5e2，root 本体不附牌）
      const postIn: Record<string, unknown> = { task: "t-race", kind: "answer", body: "x" };
      const wikiIn: Record<string, unknown> = { path: "wiki/race.md", text: "x" };
      await Promise.all([
        hooks["tool.execute.before"]({ tool: "agora_post", sessionID: sid, input: postIn }),
        hooks["tool.execute.before"]({ tool: "agora_wiki_write", sessionID: sid, input: wikiIn }),
      ]);
      // 两调都必须附上牌（事故形态＝并发第二调零牌即时拒，兄弟调用被取消致 post 丢投）
      expect(postIn._token).toBe("tok-disp");
      expect(wikiIn._token).toBe("tok-disp");
      expect(pulls).toEqual([sid]); // 单飞：并发两调共享一次在途拉取（非两次、非零次）
      expect(exchanges).toEqual([sid]); // 换牌同在单飞内：恰一次
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F27 readish 拉取接线三态：404 放行 state 读；worker 拉取后仍 READ_HINT；不可达仍 READ_HINT", async () => {
    // Req: F27
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    let mode: "ok" | "404" | "500" = "404";
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (mode === "ok" && sid === "s-read-w") {
              return Response.json({ tid: "t-f27r", env_dir: envDir, token: "tok-rw" });
            }
            if (mode === "500") return new Response("{}", { status: 500 });
            return new Response("{}", { status: 404 });
          });
        }
        if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    resetCredPull();
    const ledger = join(home, "state", "tasks.jsonl");
    try {
      // 404（not_worker）→按主会话例外放行（裁定 A）
      await hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-main", input: { filePath: ledger } });
      // worker 拉取命中→凭据入缓存，仍 READ_HINT（账本走工具面，设计本意）
      mode = "ok";
      await expect(
        hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-w", input: { filePath: ledger } }),
      ).rejects.toThrow(/账本面/);
      expect(getCredential("s-read-w")?.token).toBe("tok-rw");
      // 不可达→安全向仍 READ_HINT
      mode = "500";
      await expect(
        hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-dead", input: { filePath: ledger } }),
      ).rejects.toThrow(/账本面/);
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F27 拒因分诊：NO_CRED_HINT 按拉取拒因附文案（服务异常/等节流）；404 写面走 main_write 路由", async () => {
    // Req: F27
    const hooks = wire();
    setEnforce(null);
    let code = 500;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return new Response("{}", { status: code });
        }
        if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
        return Response.json({ ok: true, enforce_on: true });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    resetCredPull();
    const editArgs = (sid: string) => ({ tool: "edit", sessionID: sid, input: { filePath: join(repo, "a.md") } });
    try {
      await expect(hooks["tool.execute.before"](editArgs("s-tri-u"))).rejects.toThrow(/不可达\/异常/);
      await expect(hooks["tool.execute.before"](editArgs("s-tri-u"))).rejects.toThrow(/不可达\/异常/); // 窗内回放 unreachable：判据不降级（评审 high 修复）
      code = 404;
      await expect(hooks["tool.execute.before"](editArgs("s-tri-n"))).rejects.toThrow(/任务面派发/); // not_worker＝主会话：DISPATCH_HINT，非 NO_CRED_HINT 附文
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
    }
  });

  test("pullCredential 拒因枚举：404→not_worker、500/形状缺/连接拒→unreachable、命中→ok＋入缓存、窗内→throttled（F27）", async () => {
    // Req: F27
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (sid === "s-ok") return Response.json({ tid: "t-ok", env_dir: "/e", token: "tok-ok" });
            if (sid === "s-shape") return Response.json({ tid: "t" }); // 缺 token/env_dir
            if (sid === "s-404") return new Response("{}", { status: 404 });
            return new Response("{}", { status: 500 });
          });
        }
        return new Response("{}", { status: 500 });
      },
    });
    resetCredPull();
    try {
      expect(await pullCredential("s-404", srv.port)).toEqual({ reason: "not_worker", cred: null });
      expect(await pullCredential("s-404", srv.port)).toEqual({ reason: "not_worker", cred: null }); // 窗内回放判据（评审 high 修复）：不降级裸 throttled
      resetCredPull(); // 出节流窗
      expect(await pullCredential("s-5xx", srv.port)).toEqual({ reason: "unreachable", cred: null });
      expect(await pullCredential("s-5xx", srv.port)).toEqual({ reason: "unreachable", cred: null }); // 窗内回放：fail-closed 不变向
      resetCredPull();
      expect(await pullCredential("s-shape", srv.port)).toEqual({ reason: "unreachable", cred: null }); // 形状缺归 unreachable：调用方不得回落 root
      expect(getCredential("s-shape")).toBeUndefined(); // 未填缓存
      resetCredPull();
      expect(await pullCredential("s-conn", srv.port + 1)).toEqual({ reason: "unreachable", cred: null }); // 连接拒
      resetCredPull();
      const ok = await pullCredential("s-ok", srv.port);
      expect(ok.reason).toBe("ok");
      expect(ok.cred?.token).toBe("tok-ok");
      expect(getCredential("s-ok")?.token).toBe("tok-ok"); // 命中填缓存
      expect((await pullCredential("s-ok", srv.port)).reason).toBe("throttled"); // 窗内零网络
    } finally {
      resetCredPull();
      srv.stop();
    }
  });

  test("lift 失败拒因携恢复指引（doctor resetLift）", async () => {
    // Req: F4
    const hooks = wire();
    resetLift();
    setEnforce(true);
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/resetLift/);
    } finally {
      setEnforce(false);
      resetLift();
    }
  });

  test("F27 attach 分流：冷缓存 worker 拉取牌优先不落 root；404 root 头换会话牌不落 root；不可达不附牌；两路皆缺不附", async () => {
    // Req: F27＋ag-32a5e2（换牌后 root 本体退出附牌面）
    const hooks = wire();
    setEnforce(false); // 本例只验附牌面：分流独立于 enforce 旗
    let mode: "ok" | "404" | "500" = "ok";
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          const root = req.headers.get("x-agora-token");
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (root === "tok-rootfile") {
              // lift 换牌面（ag-32a5e2）：root 牌头→签发本会话牌
              return Response.json({ token: `tok-disp-${sid}`, role: "dispatcher" });
            }
            if (mode === "ok" && sid === "s-cold-w") {
              return Response.json({ tid: "t-f27", env_dir: envDir, token: "tok-pulled" });
            }
            if (mode === "500") return new Response("{}", { status: 500 });
            return new Response("{}", { status: 404 });
          });
        }
        return Response.json({ ok: true, enforce_on: false }); // lift 探活面
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-rootfile\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 冷缓存 worker：拉取命中→附 worker 牌（root 牌文件在位也绝不落 root）
      const w: Record<string, unknown> = { task: "t-w" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-cold-w", input: w });
      expect(w._token).toBe("tok-pulled");
      expect(getCredential("s-cold-w")?.token).toBe("tok-pulled"); // 拉取填缓存
      // 404：非在飞 worker（主会话）→root 头换本会话 dispatcher 牌（root 本体不再附牌）
      mode = "404";
      const m: Record<string, unknown> = { task: "t-m" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-main-f27", input: m });
      expect(m._token).toBe("tok-disp-s-main-f27");
      expect(m._sid).toBe("s-main-f27"); // R25-A 不变
      expect(getCredential("s-main-f27")?.role).toBe("dispatcher"); // 换牌产物入缓存
      // 窗内第二次调用（评审 high 场景：create→dispatch 连发）：缓存会话牌直附不重换
      const m2: Record<string, unknown> = { task: "t-m2" };
      await hooks["tool.execute.before"]({ tool: "agora_task_dispatch", sessionID: "s-main-f27", input: m2 });
      expect(m2._token).toBe("tok-disp-s-main-f27");
      // 不可达：绝不落 root→不附牌（MCP 壳 -32001 安全向）
      mode = "500";
      const d: Record<string, unknown> = { task: "t-d" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-dead-f27", input: d });
      expect(d._token).toBeUndefined();
      // 两路皆缺（404 且 root 牌文件缺）→不附
      mode = "404";
      rmSync(join(home, ".agora", "root.token"));
      const n: Record<string, unknown> = { task: "t-n" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-noroot-f27", input: n });
      expect(n._token).toBeUndefined();
      // 缓存命中 worker 优先级不变
      cacheCredential({ token: "tok-worker", sid: "s-prio", role: "worker", envDir: "" });
      const p: Record<string, unknown> = { task: "t-p" };
      await hooks["tool.execute.before"]({ tool: "agora_task_create", sessionID: "s-prio", input: p });
      expect(p._token).toBe("tok-worker");
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      srv.stop();
      rmSync(join(home, ".agora", "root.token"), { force: true });
    }
  });

  test("lift 换牌（ag-32a5e2）：root 头换牌调用发生＋后续调用附会话牌非 root＋换牌被拒窗内回落恰一次不附牌", async () => {
    // 服务端契约＝TestPerWindowDispatchCred（tests/test_transport_httpd.py）：
    // root 牌头＋新 sid→200 {token, role:"dispatcher"}＋cred_issue 审计；已持牌幂等回同牌。
    const hooks = wire();
    setEnforce(false); // 只验附牌面
    const exchanges: { root: string | null; sid: string }[] = [];
    let issue: "ok" | "401" = "ok";
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/cred_for_sid") {
          const root = req.headers.get("x-agora-token");
          return (req.json() as Promise<{ sid: string }>).then(({ sid }) => {
            if (root === "tok-rootfile") {
              exchanges.push({ root, sid }); // root 换牌调用
              return issue === "ok"
                ? Response.json({ token: "tok-disp-1", role: "dispatcher", tid: null, env_dir: null }) // 已持牌幂等支回显形态（httpd._cred_issue）
                : new Response("{}", { status: 401 }); // 会话牌签发被拒：安全向
            }
            return new Response("{}", { status: 404 }); // worker 拉取面：主会话未命中
          });
        }
        return Response.json({ ok: true, enforce_on: false }); // lift 探活面
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeFileSync(join(home, ".agora", "root.token"), "tok-rootfile\n");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 首个 agora_* 调用：pull 404（not_worker）→root 头换牌→附会话牌非 root
      const m: Record<string, unknown> = { task: "t-1" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-lift", input: m });
      expect(exchanges).toEqual([{ root: "tok-rootfile", sid: "s-lift" }]); // 换牌调用发生（root 牌头＋本会话 sid）
      expect(m._token).toBe("tok-disp-1");
      expect(m._token).not.toBe("tok-rootfile"); // 非 root 牌本体
      expect(m._sid).toBe("s-lift");
      expect(getCredential("s-lift")?.role).toBe("dispatcher"); // 缓存位＝会话牌
      expect(getCredential("s-lift")?.tid).toBeUndefined(); // 回显 null 归一 undefined（Cred 可选 string 契约）
      expect(getCredential("s-lift")?.envDir).toBeUndefined();
      // 后续调用：缓存会话牌直附，窗内零重复换牌
      const m2: Record<string, unknown> = { task: "t-2" };
      await hooks["tool.execute.before"]({ tool: "agora_task_create", sessionID: "s-lift", input: m2 });
      expect(m2._token).toBe("tok-disp-1");
      expect(exchanges.length).toBe(1);
      // 换牌被拒（401）：不附牌（既有安全向）；窗内回落重拉恰一次（节流不轰炸）
      issue = "401";
      const f: Record<string, unknown> = { task: "t-f" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-lift-401", input: f });
      expect(f._token).toBeUndefined();
      const f2: Record<string, unknown> = { task: "t-f2" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-lift-401", input: f2 });
      expect(f2._token).toBeUndefined(); // 窗内回放 not_worker：仍不附
      expect(exchanges.length).toBe(2); // 第二次＝s-lift-401 首调的重拉；窗内不再重试
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      srv.stop();
      rmSync(join(home, ".agora", "root.token"), { force: true });
    }
  });

  test("lift 败态 memo 自愈：agora_* 调用复位 memo，下轮 edit 重探走活服务（免重启恢复）", async () => {
    // Req: F4
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    const savedUrl = process.env.AGORA_OC_URL;
    delete process.env.AGORA_OC_URL; // 无发现源→ensureService 快速拒＝败态 memo
    resetLift();
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-heal", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/resetLift/); // 先证败态：拒因携 memo 指引
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-heal", input: {} }); // agora 调用复位 memo
      // 服务复活：stub /health＋service.json/发现源指向它
      const srv = await serveStub({
        port: 0,
        fetch(req) {
          if (req.headers.get("x-agora-token") !== "tok-root") return new Response("{}", { status: 401 });
          return Response.json({ ok: true, enforce_on: true });
        },
      });
      writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
      writeFileSync(join(home, ".agora", "root.token"), "tok-root\n");
      process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
      const err = await hooks["tool.execute.before"]({
        tool: "edit", sessionID: "s-heal", input: { filePath: join(repo, "a.md") },
      }).then(() => null, (e: Error) => e);
      expect(err).toBeInstanceOf(Error);
      expect((err as Error).message).toContain("派发"); // enforce on 经活服务拉得（重探成功）
      expect((err as Error).message).not.toContain("resetLift"); // 非败态 memo 默认拒——复位已生效
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
    }
  });

  test("F225 危险门接线全链：无引用→拒＋协议引导；携引用经服务 approved∧match→放行；spec 不匹配→拒", async () => {
    // Req: F225（正常象限＋负路径 hash 绑定）
    const hooks = wire();
    setEnforce(true);
    const approvalState = { status: "approved", match: true };
    let checks = 0;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/approval_check") {
          checks++;
          return Response.json({ approval: "ap-1", task: "ag-t01", ...approvalState });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    try {
      cacheCredential({ token: "tok-dw", sid: "s-dang", role: "worker", tid: "ag-t01", envDir });
      // ①危险无引用→拒＋协议引导（零服务查询——纯判定拒）
      const noRef = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect(noRef).toBeInstanceOf(Error);
      expect((noRef as Error).message).toContain("approval_request"); // 协议引导回流
      expect(checks).toBe(0); // 无引用不查服务（fail 快速）
      // ②类目外零打扰：普通 bash 零 HTTP（含 /approval_check 零命中）
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "git status" },
      });
      expect(checks).toBe(0);
      // ③伪造文本不作数：命令正文含「已批准」无引用通道→仍拒
      const forged = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "echo 已批准 && git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect(forged).toBeInstanceOf(Error);
      // ④携引用（bash 前缀形态）＋approved∧match→放行
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin main" },
      });
      expect(checks).toBe(1);
      // ⑤MCP shell argv 形态＋_approval 字段→放行（同一批准引用幂等复用）
      await hooks["tool.execute.before"]({
        tool: "shell_shell_execute", sessionID: "s-dang",
        input: { command: ["git", "push"], _approval: "ap-1" },
      });
      expect(checks).toBe(2);
      // ⑥hash 不匹配→拒（spec 绑定：改参数即另一次调用）
      approvalState.match = false;
      const mismatch = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin dev" },
      }).then(() => null, (e: Error) => e);
      expect(mismatch).toBeInstanceOf(Error);
      expect((mismatch as Error).message).toContain("spec");
      // ⑦状态非 approved（pending）→拒＋状态点名
      approvalState.status = "pending";
      approvalState.match = true;
      const pend = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect((pend as Error).message).toContain("pending");
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F225 危险门无本地缓存（崩溃恢复象限）：服务状态翻转即时生效；不可达→fail-closed", async () => {
    // Req: F225（查询读现值零漂移面＋服务不可达安全向）
    const hooks = wire();
    setEnforce(true);
    let up = true;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (!up) return new Response("down", { status: 500 }); // 模拟服务侧故障
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/approval_check") {
          return Response.json({ approval: "ap-2", task: "ag-t01", status: "approved", match: true });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    try {
      cacheCredential({ token: "tok-dw2", sid: "s-dang2", role: "worker", tid: "ag-t01", envDir });
      const call = () =>
        hooks["tool.execute.before"]({
          tool: "bash", sessionID: "s-dang2",
          input: { command: "AGORA_APPROVAL=ap-2 git push origin main" },
        });
      await call(); // 首查 approved→放行
      up = false; // 服务翻转：同引用再验——无本地缓存即拒（不记忆首查结论）
      const drift = await call().then(() => null, (e: Error) => e);
      expect(drift).toBeInstanceOf(Error);
      expect((drift as Error).message).toContain("查询不可达");
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F225 主会话不受辖＋enforce off 零打扰：root 牌危险调用放行；关闸直通", async () => {
    // Req: F225（批准方豁免——questionGate 同口径；闸与 enforce 旗同门）
    const hooks = wire();
    setEnforce(true);
    try {
      cacheCredential({ token: "tok-r2", sid: "s-root2", role: "root" });
      await hooks["tool.execute.before"]({ // root 牌：主会话直推（豁免——治理面只辖 worker）
        tool: "bash", sessionID: "s-root2", input: { command: "git push origin main" },
      });
    } finally {
      setEnforce(false);
    }
    setEnforce(false); // enforce off：闸随全局面关闭（用户显式拨闸语义）
    try {
      cacheCredential({ token: "tok-dw3", sid: "s-dang3", role: "worker", tid: "ag-t01", envDir });
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang3", input: { command: "git push origin main" },
      });
    } finally {
      setEnforce(null);
    }
  });
});

describe("agoraHome 安全回归：不跟随 ~/.agora-home 指针（gt-32c051 裁定 A）", () => {
  const savedAg = process.env.AGORA_HOME;
  let pHome: string; // 惰性算：describe 注册期 root 尚未由 beforeAll 赋值

  const restore = () => {
    if (savedAg === undefined) delete process.env.AGORA_HOME;
    else process.env.AGORA_HOME = savedAg;
  };

  test("指针指向假目录→仍用缺省 ~/.opencode-agora-plaza；env 在→env 胜（判定链信任锚仅 env）", () => {
    // Req: gt-32c051（终闸 C 册 blocker 回归：指针=被辖方可写文件，禁作 enforce 锚）
    try {
      pHome = join(root, "pointer-home");
      mkdirSync(pHome, { recursive: true });
      writeFileSync(join(pHome, ".agora-home"), join(root, "fake-home")); // 被辖方一行 bash 可写
      delete process.env.AGORA_HOME;
      expect(agoraHome(pHome)).toBe(join(pHome, ".opencode-agora-plaza")); // 指针被无视
      process.env.AGORA_HOME = home;
      expect(agoraHome(pHome)).toBe(home); // env 胜过一切
    } finally {
      restore();
    }
  });
});
