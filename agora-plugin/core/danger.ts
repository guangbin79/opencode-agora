/**
 * Req: F225 — 危险工具门第二腿（写闸姊妹腿）的判定核心。
 * 类目判定纯函数（三 shim 共享——F194 后一处实现三宿主受益）＋批准引用
 * 提取＋服务查询腿。哲学对齐写闸（F84 拦越界写）：本闸拦未批危险动作——
 * 「LLM 握方向盘，机器握刹车」。协议式（用户裁定）：门上 hash 绑定桥接
 * 「批准与执行的两次独立表达」——门只保「批的才执行」（服务查询 approved
 * ∧spec 匹配才放行），不保「批了必执行」（漂移窗口为安全向残差）。
 *
 * 默认集（最小集——以 mcp_shell 白名单与 git 面实证为准）：push＝git push
 * 全形态（含 --force/--delete——推送/远端类）；delete＝rm／git clean／
 * git reset --hard／git branch -D（删除类）。支付类当前无面（mcp_shell
 * 白名单与宿主工具面均无支付工具——后续有面再入默认集）。可配置＝名册
 * $AGORA_HOME/.agora/dangerous-tools 一行一条子串模式（ignore.roster 先例
 * ——热载即改即生效；空行/# 注释跳过；名册只增不减——默认集收紧走代码）。
 *
 * 批准引用两通道（_token/_sid 先例＋bash 不可携额外字段的兜底）：
 * ①input._approval 字段（MCP 工具直通形态）；②bash 命令前缀
 * AGORA_APPROVAL=<id>（env 赋值段，含引号形态）。引用是门元数据不是命令
 * 语义——specOf 送服务比对前剥离（服务侧 _norm_spec 双面同规镜像）。
 * 查询腿 POST /approval_check（serverv3 插件拉取面——回环单用户无鉴权
 * 先例）；match 恒服务权威计算，调用方文本不作数。
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { agoradUrl, AGORAD_TIMEOUT_MS } from "./lift.ts";
import { agoraHome } from "./hook.ts";

export const APPROVAL_ENV = "AGORA_APPROVAL"; // bash 命令前缀形态的引用通道名

/** 命令面提取：bash＝input.command 字符串；MCP shell＝argv（string[]）join；
 * 其余工具/坏形状＝null（非命令面零打扰）。 */
export function commandOf(tool: string, input: Record<string, unknown>): string | null {
  const c = input.command;
  if (typeof c === "string") return c;
  if (Array.isArray(c) && c.length > 0 && c.every((x) => typeof x === "string")) {
    return (c as string[]).join(" ");
  }
  return null;
}

/** 段切分：复合命令（&&/||/;/|/换行）逐段判——管道后段同受辖。 */
function segments(cmd: string): string[][] {
  return cmd
    .split(/\n|&&|\|\||;|\|/g)
    .map((s) => s.trim().split(/\s+/).filter(Boolean));
}

/** 单段类目：git 子命令（跳过全局旗标——-C/-c 带参）/rm/sudo·env·nohup·nice·
 * command 前移＋段头 VAR=VALUE 环境赋值跳过（shell 语义——含 AGORA_APPROVAL=
 * 引用前缀）。wrapper 带参旗标表：sudo -u／nice -n 连值同跳。 */
const HEAD_SKIP = new Set(["sudo", "env", "nohup", "nice", "command"]);
const WRAPPER_ARGS: Record<string, Set<string>> = {
  sudo: new Set(["-u"]), nice: new Set(["-n"]),
};
const _ENV_ASSIGN = /^[A-Za-z_][A-Za-z0-9_]*=/;

function categoryOfTokens(toks: string[]): string | null {
  let t = toks;
  while (t.length > 0 && HEAD_SKIP.has(t[0])) { // 直呼包装前移（带参旗标连值）
    const wrapper = t[0];
    t = t.slice(1);
    if (t.length > 1 && (WRAPPER_ARGS[wrapper] ?? new Set()).has(t[0])) {
      t = t.slice(2); // -u <user>/-n <val> 旗标值对
    }
  }
  while (t.length > 0 && _ENV_ASSIGN.test(t[0])) t = t.slice(1);
  const name = (t[0] ?? "").split("/").pop() ?? ""; // /usr/bin/git 同辖
  const rest = t.slice(1);
  if (name === "git") {
    let i = 0;
    while (i < rest.length && rest[i].startsWith("-")) {
      i += rest[i] === "-C" || rest[i] === "-c" ? 2 : 1; // -C/-c 均带一参
    }
    const sub = rest[i] ?? "";
    if (sub === "push") return "push"; // 含 --force/--delete（推送/远端类）
    if (sub === "clean") return "delete";
    if (sub === "reset") return rest.includes("--hard") ? "delete" : null;
    if (sub === "branch") return rest.includes("-D") ? "delete" : null;
    return null; // commit/log/merge 等本地安全面不辖
  }
  if (name === "rm") return "delete";
  return null;
}

/** 名册（危险工具增补集）：一行一条子串模式，热载（inactive-repos 先例）；
 * 缺失/坏行安全向跳过（默认集不受影响）。 */
function loadDangerRoster(): string[] {
  try {
    return readFileSync(join(agoraHome(), ".agora", "dangerous-tools"), "utf8")
      .split("\n")
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
  } catch {
    return [];
  }
}

/** 危险类目判定（纯函数）：默认集命中先于名册；null＝类目外（零打扰）。
 * 段头 VAR=VALUE 环境赋值（含 AGORA_APPROVAL= 引用前缀）在类目判定内剥
 * ——门元数据不属命令语义，携引用重发同受辖。 */
export function dangerCategory(tool: string, input: Record<string, unknown>): string | null {
  const cmd = commandOf(tool, input);
  if (cmd === null) return null;
  for (const seg of segments(cmd)) {
    const c = categoryOfTokens(seg);
    if (c !== null) return c;
  }
  for (const pat of loadDangerRoster()) {
    if (cmd.includes(pat)) return "roster";
  }
  return null;
}

/** 批准引用提取：_approval 字段（MCP 形态）先于 AGORA_APPROVAL= 命令前缀
 * （含引号形态，扫段头环境赋值整程——FOO=bar AGORA_APPROVAL=x git push 同
 * 提取）。引用须为可打印无空白（模型可控字段——防拒因/日志伪造面），
 * 否则视同未携（fail-closed 走协议引导）。null＝未携引用。 */
export function approvalRefOf(input: Record<string, unknown>, cmd: string): string | null {
  const valid = (r: string) => /^[\x21-\x7e]+$/.test(r);
  const f = input._approval;
  if (typeof f === "string" && valid(f)) return f;
  for (const seg of segments(cmd)) {
    for (const tok of seg) {
      if (!_ENV_ASSIGN.test(tok)) break; // 只扫段头赋值程
      if (!tok.startsWith(APPROVAL_ENV + "=")) continue;
      const raw = tok.slice(APPROVAL_ENV.length + 1);
      const m = /^(['"])(.*)\1$/.exec(raw); // 引号形须闭合（token 化已切引号内空白）
      const val = m ? m[2] : raw;
      const clean = !m && /['"]/.test(raw) ? null : val; // 半引号/裸中缀引号＝坏形
      if (clean !== null && valid(clean)) return clean;
    }
  }
  return null;
}

/** 送服务比对的 spec 归一（TS 侧只剥携带面；hash 语义全在服务 _norm_spec
 * 单源——跨语言漂移面为零）：剥 _-前缀键＋命令 AGORA_APPROVAL 前缀段。 */
export function specOf(tool: string, input: Record<string, unknown>): {
  tool: string;
  input: Record<string, unknown>;
} {
  const clean: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(input)) {
    if (!k.startsWith("_")) clean[k] = v;
  }
  if (typeof clean.command === "string") {
    clean.command = clean.command
      .split(/(&&|\|\||;|\|)/)
      .map((part) =>
        part === "&&" || part === "||" || part === ";" || part === "|"
          ? part
          : part.replace(/(^|\n)[ \t]*AGORA_APPROVAL=(?:"[^"]*"|'[^']*'|\S+)[ \t]*/, "$1"),
      )
      .join("");
  }
  return { tool, input: clean };
}

/** 服务查询腿：POST /approval_check → {approval,status,task,match}｜null。
 * 请求信封＝{approval, task, spec: {tool, input}}（嵌套形——与服务面
 * _approval_check/approvalsvc.check 契约单源同形，跨语言形状由两侧测试
 * 各自锁死＋Python HTTP 面测试同形互证）。
 * null＝不可达/坏形状/tid 缺（任务绑定不可判）——调用方一律按 fail-closed 拒
 * （写闸 NO_CRED_HINT 同哲学）；非 null 时放行判据＝status==="approved"
 * ∧match（合成归调用方）。404（引用不存在）回伪状态 not_found——拒因
 * 分流引导重新登记而非误导重试。无本地缓存——每次判定走服务（崩溃恢复
 * 零漂移面）。 */
export async function verifyApproval(
  port: number,
  approval: string,
  task: string | undefined,
  spec: { tool: string; input: Record<string, unknown> },
): Promise<{ approval: string; status: string; task: string; match: boolean } | null> {
  if (!task) return null;
  try {
    const r = await fetch(agoradUrl(port, "/approval_check"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        approval, task: task, spec: { tool: spec.tool, input: spec.input },
      }),
      signal: AbortSignal.timeout(AGORAD_TIMEOUT_MS),
    });
    if (r.status === 404) {
      return { approval, status: "not_found", task, match: false };
    }
    if (!r.ok) return null;
    const d = (await r.json()) as Record<string, unknown>;
    if (typeof d.approval !== "string" || typeof d.status !== "string"
        || typeof d.task !== "string" || typeof d.match !== "boolean") {
      return null; // 形状缺＝异常安全向
    }
    return d as { approval: string; status: string; task: string; match: boolean };
  } catch {
    return null;
  }
}
