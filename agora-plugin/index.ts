/**
 * opencode v2.1.4 插件入口——T5 探针实证接线（/tmp/opencode/oc-probe.json）：
 * 稳定运行时＝plain-object `{id, setup(ctx)}`（async-Hooks 形态静默失效，禁用）；
 * 钩子＝ctx.session.hook("prompt", ev)（ev {sessionID, prompt:{text}, delivery}）＋
 * ctx.tool.hook("execute.before", ev)（ev {tool, sessionID, input}——MCP 工具同名覆盖，
 * tool 名＝"<server>_<tool>"；改 ev.input 直达 MCP 服务端，已实测）。
 * 会话 cwd＝ctx.session.get({sessionID}).location.directory（异步取，失败回落 process.cwd()）。
 * 语义与 agorad 服务侧一致：豁免面 B3、读引导、主会话例外、服务不可达默认拒；
 * Req: F225 危险工具门第二腿（写闸姊妹腿）——危险类目调用须携经服务核验的
 * 批准引用（协议式：hash 绑定走 /approval_check 权威查询，判定核心在 core/）。
 */
import { onShellCreate, type ShellCreatePayload } from "./core/envPath";
import { getCredential, pullCredential, readRootToken, type PullResult } from "./core/cred";
import { onInject } from "./core/inject";
import {
  AGORAD_TIMEOUT_MS, agoradUrl, ensureOnce, resetLift, LIFT_RECOVER, type LiftResult,
} from "./core/lift";
import { isDormant } from "./scope";
import { reportDeny } from "./core/audit";
import {
  approvalDenyHint, dangerGate,
  enforceRelevant, fold, isWriteTool, mailQuestion, NO_CRED_HINT, questionGate, readishGated, shouldBlock,
} from "./core/hook";
import {
  approvalRefOf, commandOf, dangerCategory, specOf, verifyApproval,
} from "./core/danger";

// 稳定运行时 ctx 本地面类型（只注本插件消费面，不引 @opencode 包）
interface OcToolEvent {
  tool: string;
  sessionID: string;
  input?: Record<string, unknown>;
}
interface OcPromptEvent {
  sessionID: string;
  prompt?: { text?: string };
}
export interface OcCtx {
  tool: { hook(name: "execute.before", fn: (ev: OcToolEvent) => Promise<void>): void };
  session: {
    hook(name: "prompt", fn: (ev: OcPromptEvent) => Promise<void>): void;
    get(args: { sessionID: string }): Promise<{ location?: { directory?: string } } | undefined>;
  };
  /** v2.2.0 起 shell 工具/终端 spawn 前钩子；旧运行时缺省（可选挂载）。 */
  shell?: {
    hook(name: "create.before", fn: (ev: ShellCreatePayload) => void | Promise<void>): void;
  };
}

let enforceOverride: boolean | null = null; // 测试/特殊接线显式旗；生产置 null 走服务持旗拉取

export function setEnforce(on: boolean | null): void {
  enforceOverride = on; // null＝清除显式旗，恢复服务持旗拉取
}

/** 服务持旗拉取（设计 §5.1 核验面，lift/doctor 接线）：lift 定端口→doctor 查询面读
 * /health.enforce_on（root 牌接管文件授权）；服务不可达/异常一律 true＝默认拒（安全向）。 */
async function pullEnforce(): Promise<boolean> {
  const lift = await ensureOnce();
  if (!lift.ok) return true;
  try {
    const tok = readRootToken();
    if (tok === null) return true;
    const r = await fetch(agoradUrl(lift.port, "/health"), {
      headers: { "X-Agora-Token": tok },
      signal: AbortSignal.timeout(AGORAD_TIMEOUT_MS),
    });
    if (!r.ok) return true;
    return ((await r.json()) as { enforce_on?: boolean }).enforce_on !== false;
  } catch {
    return true;
  }
}

export default {
  id: "agora",
  setup(ctx: OcCtx): void {
    ctx.session.hook("prompt", async (event) => {
      onInject({ sessionID: event.sessionID, text: event.prompt?.text ?? "" });
    });
    // F18 worker PATH 补全：shell spawn 前 payload.env 按引用直改（补 ~/.bun/bin、~/.local/bin）；
    // 旧运行时无 shell 命名空间→可选挂载静默跳过。
    ctx.shell?.hook("create.before", (event) => onShellCreate(event));
    ctx.tool.hook("execute.before", async (event) => {
      // ag-4f03df 原生 question 三分支（ag-f51f40 事故：headless worker 弹框无人应答僵死）：
      // worker 凭据→拒并引导 post(kind=question)（发完即结束回合）；dispatcher/root→放行＋
      // 邮件外呼联动；无凭据→零新行为。本面只读凭据缓存——先于休眠/enforce/lift，零 HTTP 零会话读。
      if (event.tool === "question") {
        const qCred = getCredential(event.sessionID);
        const qHint = questionGate(qCred);
        if (qHint) throw new Error(qHint);
        if (qCred) void mailQuestion(event.sessionID, qCred.tid, event.input); // 不 await：弹框不等外呼
        return;
      }
      // R29：休眠分支短路在 lift/pullEnforce/attach/readGuide 之前——休眠仓零 HTTP 零文件读（除名册缓存）。
      const isAgora = /^agora_/.test(event.tool);
      let cwd = process.cwd();
      try {
        cwd = (await ctx.session.get({ sessionID: event.sessionID }))?.location?.directory || cwd;
      } catch {
        // 会话读取失败按服务 cwd 兜底：envDir 含括判定走 deny 安全向
      }
      if (isDormant(cwd)) {
        // F12 启用域：名册内休眠仓——普通工具直通；agora_* 直接拒（不 ensureOnce，零 HTTP）。
        if (isAgora) throw new Error("此仓未启用 agora");
        return;
      }
      // 服务不可达默认拒：lift 失败静默，判定链按无凭据走引导；拒因携 resetLift 恢复指引。
      // 旗按需拉取（T6 评审）：预过滤先行——非引导类工具（MCP/grep 等）零开销直过。
      // F27：agora_* 附牌面也需 lift 端口（attach 分流拉取），不论 enforce 旗。
      // Req: F225 危险命令面（bash/任意携 input.command 的 MCP shell 工具）同入拉旗
      // 集——纯判定先行（dangerCategory 零 HTTP），命中才付 /health 拉旗开销。
      const input = event.input ?? {};
      // Req: F225 危险类目一次判定两用：拉旗预过滤＋门判定（名册热载——每调用现读）
      const dangerous = dangerCategory(event.tool, input);
      const on = enforceOverride
        ?? (enforceRelevant(event.tool) || dangerous !== null
            ? await pullEnforce() : false);
      let lift: LiftResult | null = null;
      if (on || isAgora) lift = await ensureOnce();
      if (isAgora && !lift.ok) {
        // 冷启动（设计 §5.4）：首个 agora_* 调用即拉起 agorad；败态即复位 memo——
        // 下轮 edit 重探自愈（免重启恢复，兑现 lift.ts LIFT_RECOVER 承诺）。
        resetLift();
      }
      const target =
        (typeof input.filePath === "string" && input.filePath) ||
        (typeof input.path === "string" && input.path) ||
        "";
      let cred = getCredential(event.sessionID);
      let credSrc = !cred?.token || !cred.envDir ? "miss" : "cache"; // 与拉取未命中判定同口径（半条缓存＝miss，分诊不误报 cache）
      let pull: PullResult | null = null;
      // F27 拉取闭合三面：write/readish 判定面（enforce on 才消费凭据）＋agora_* 附牌面
      // （不论旗——附牌语义独立于判定旗）。节流按 sid，多面共用不重复拉。
      // F32 半条缓存竞态无害化：未命中判定从 !cred 放宽为缺 token 或缺 envDir 即未命中——
      // v2.2.2 PluginHooks 注册表按 location 冷启（SessionPrompt.prepare 只等全局激活闸，
      // supervisor 激活另带 100ms debounce），dispatch 两注任一可撞空窗：BOOT 缺→envDir 缺
      // （ag-442743 实证，缓存={token,envDir缺}→MCP 可用而写恒拒），credential 缺→token 缺
      // （ag-fed303/F32 实证）。写判定即触发 cred_for_sid 拉取自愈；节流（每 sid 30s）/
      // 2s 短超时/404 路由不动。
      // Req: F225 第四面：危险命令面（dangerous 顶部纯判定——危险即拉取身份数据，
      // 不论工具类是否 write/readish：MCP shell 直呼 push 的冷缓存形态同自愈）。
      if ((!cred?.token || !cred?.envDir) && lift?.ok && (
          isAgora || dangerous !== null
          || (on && (isWriteTool(event.tool) || readishGated(event.tool, target))))) {
        pull = await pullCredential(event.sessionID, lift.port);
        if (pull.cred) {
          cred = pull.cred;
          credSrc = "pulled";
        }
      }
      // 派发方增强①（2026-10-29）：AGORA_HOOK_DEBUG=1 时 stderr 记判定链触发与凭据
      // 来源——分诊「钩子没触发」vs「缓存空」两态（2.2.0 病灶）；stderr 入服务日志不污染 TUI。
      if (process.env.AGORA_HOOK_DEBUG) {
        process.stderr.write(
          `[agora-plugin] tool=${event.tool} sid=${event.sessionID} cred=${credSrc} pull=${pull?.reason ?? "-"} enforce=${on}\n`);
      }
      // 附牌主案（T5 实证②：改 ev.input 直达 MCP）：仅 agora MCP 工具面附 _token。
      // lift 换牌（ag-32a5e2）后本面只附会话牌——worker 拉取牌或主会话换得的
      // dispatcher 牌（统一出自 cred 缓存），root 牌接管文件不再进附牌面（多窗口
      // 混 sid 修复）；换牌落空即不附（MCP 壳 -32001 安全向，与不可达同口径）。
      // _sid 携调用者真实会话 id（R25-A：服务登记主会话绑定，拍人注入真会话）。
      if (isAgora) {
        const token = cred?.token;
        if (token) {
          input._token = token;
          input._sid = event.sessionID;
        }
      }
      let hint = shouldBlock(event.tool, target, cwd, cred, on, pull?.reason ?? null);
      // Req: F225 危险工具门第二腿（写闸姊妹腿）：写闸拒因优先（env 边界），
      // 无写面拒因才进危险门。纯判定（dangerGate）先行——无引用即拒（零 HTTP）；
      // 携引用→服务权威核验（approved∧hash 匹配才放行；无本地缓存每调用现查）。
      // 拒因走 hint 同一出口：审计（reportDeny）＋结构化拒因回流模型复用。
      if (!hint && on) {
        const cmd = commandOf(event.tool, input);
        const approvalRef = cmd !== null ? approvalRefOf(input, cmd) : null;
        const dv = dangerGate(cred, dangerous, approvalRef, pull?.reason ?? null);
        if (dv.kind === "deny") {
          hint = dv.hint;
        } else if (dv.kind === "verify") {
          const r = lift?.ok
            ? await verifyApproval(lift.port, dv.approval, cred?.tid, specOf(event.tool, input))
            : null;
          if (!r || r.status !== "approved" || !r.match) {
            hint = approvalDenyHint(r, dv.approval);
          }
        }
      }
      if (hint) {
        // F38 W-1 灰度观察：拒绝落 AGORA_HOOK_DEBUG 日志（target＋拒因）——上线初期
        // 保留相关拒绝日志供跨仓拒/门记录缺失/评审环异常三类信号计数（现无其他日志面）。
        if (process.env.AGORA_HOOK_DEBUG) {
          // F49 S-2：target 模型可控——记 fold() 后路径＋控制字符压平，恰一行不可伪造。
          // 类含 DEL/C1/Unicode 行分隔符（Python splitlines 行界），显式 \uXXXX 转义保证可见。
          const logged = (target ? fold(target) : "").replace(
            /[\x00-\x1f\x7f-\x9f\u2028\u2029]/g,
            (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"),
          );
          process.stderr.write(`[agora-plugin] deny tool=${event.tool} sid=${event.sessionID} target=${logged} hint=${hint}\n`);
        }
        // F27 拒因分诊（信息量增量，语义不变）：write 面 NO_CRED_HINT 剩不可达/节流两态
        // ——404（not_worker）已由裁定 A 镜像路由进 DISPATCH_HINT，真非 worker 附文退役。
        if (hint === NO_CRED_HINT && pull && pull.reason !== "ok") {
          const why = pull.reason === "throttled"
            ? "拉取节流中（30s 窗，稍候重试）"
            : "agorad 拉取不可达/异常（安全向拒）";
          hint = `${hint}（${why}）`;
        }
        // Req: F176 拒绝审计异步上报：fire-and-forget——同 (sid,tool,reason) 键
        // 30s 节流；失败/不可达静默吞、禁在判定路径 await、不改拒因文案与判定
        // 语义。端口复用 lift 既有机制（与 /cred_for_sid 同源）；lift 败态零上报
        // （不可达无从发，恢复后首次拒绝照常首发）。
        reportDeny(lift?.ok ? lift.port : null, {
          sid: event.sessionID, tool: event.tool, target, reason: hint,
        });
        throw new Error(lift && !lift.ok ? `${hint}（${LIFT_RECOVER}；拒因：${lift.reason}）` : hint);
      }
    });
  },
};
