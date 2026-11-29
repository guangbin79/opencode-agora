/**
 * dsh 记忆适配器拦截位探针（Req: F217）——非生产面（探针独立文件，不接任何
 * 闸逻辑，零 deny 零改写：一切 waterfall 一律 log-then-next() 透传）。
 * 目的：为 silicon-memory 常驻适配器实测 dsh 会话循环的「轮次级拦截位」——
 * 逐事件打印名称＋载荷形状，重点面＝生成前/轮次边界/会话生命周期/上下文组装。
 * 覆盖纪律：tools/pre-execute 与 tools/change 已实证（F181/F182 写闸与 MCP 附牌
 * 在用）不重复；本探针专攻 agents/session/system-prompt/llm 层未知面＋捕获面
 * （tools/execute、tools/post-execute、tools/result）。
 * 事件清单来源：dsh 0.2.2-rc.5 全包 Events 接口静态扫描（dsh-agent/-loop/-session/
 * -llm/-system-prompt/-workflow/-subagent/-tools/-api-session-controller），
 * 实测输出归档见 docs/probe/memory-hooks-dsh-pi.md §1。
 * 形态：cordis overlay（-insert，与 agora-shim.ts 同款 apply(ctx)）；运行配方＝
 * run-worker.sh 同形态容器（GLM 动力＋任务 env 挂载＋AGORA_PROBE_OUT 落盘）。
 * 输出：每事件一行 JSONL（AGORA_PROBE_OUT 文件＋stderr 双落）——前 3 次全量
 * 形状、此后每 20 次一行计数、进程收尾 beforeExit/exit 双钩汇总（流式事件高频
 * 防刷屏；SIGTERM→process.exit 收尾路径靠 exit 钩——emit 全同步钩内安全）。
 * 实测铁律（首跑判据）：llm/stream 监听器必须同步返回 next()——dispatch 直接
 * yield* 监听器返回值（AsyncIterable），不解包 Promise；async handler 即报
 * 「yield* (intermediate value) is not async iterable」炸整回合。
 */
import { appendFileSync } from "node:fs"

export const name = "agora-memory-probe"
export const inject = ["agents", "tools"]

/** 探测事件面（勿含 tools/pre-execute、tools/change——已实证面不重复）。 */
const EVENTS: string[] = [
  // agents 层（dsh-agent / dsh-agent-loop）
  "agent/created", "agent/disposed", "agent/status",
  "agent/pre-step", "agent/request", "agent/request-error",
  "agent/error", "agent/turn-stopping", "agent/assistant-stream",
  "agent/inbox/inserted", "agent/inbox/claimed", "agent/inbox/discarded",
  "agent-loop/config-start-failed",
  // 会话生命周期（dsh-session）＋捕获流
  "session/created", "session/disposed", "session/event", "session/flush",
  "session-telemetry/record",
  // 上下文/系统提示组装（dsh-system-prompt）——生成前注入位候选
  "system-prompt/assemble", "system-prompt/change",
  // LLM 层（dsh-llm）
  "llm/stream", "llm/models-updated", "llm/adapters-updated",
  // 工具层捕获面（判定/注册面已实证，此处只探 post/result）
  "tools/execute", "tools/post-execute", "tools/result",
  // 编排层（workflow/subagent——多 agent 记忆隔离位候选）
  "workflow/start", "workflow/phase", "workflow/agent-start", "workflow/agent-end",
  "workflow/end", "workflow/log",
  "subagent/start", "subagent/end", "subagent/provider-added", "subagent/provider-removed",
]

/** waterfall 事件（log 后必须 next() 透传，否则劫持循环语义）。 */
const WATERFALL = new Set([
  "agent/pre-step", "agent/request", "agent/request-error",
  "system-prompt/assemble",
  "tools/execute", "tools/post-execute",
  "llm/stream",
])

/** 事件流水量上限：前 3 次全量、其后每 20 次一行 tick（assistant-stream/session/event 等）。 */
const DETAIL_FIRST = 3
const TICK_EVERY = 20

const counts = new Map<string, number>()

function emit(rec: Record<string, unknown>): void {
  // R1/R2（评审环）：探针自身异常绝不得逃逸宿主 dispatch——emit 整体兜底
  //（探针本职是探未知载荷面，exotic 值先于任何预期出现）。
  try {
    const line = JSON.stringify(rec)
    process.stderr.write(`[memory-probe] ${line}\n`)
    const out = process.env.AGORA_PROBE_OUT
    if (out) {
      try {
        appendFileSync(out, line + "\n")
      } catch {
        /* 落盘尽力而为——stderr 已有底账 */
      }
    }
  } catch {
    /* 序列化失败＝该行丢弃，探针不炸宿主 */
  }
}

/** 载荷形状摘要（递归深度 2；字符串截 60；数组记长度＋首元素（同样受深度帽）；
 * bigint 转字符串（JSON.stringify 直抛 TypeError——评审环 R1）。 */
function shapeOf(v: unknown, depth = 0): unknown {
  if (v === null) return "null"
  const t = typeof v
  if (t === "string") {
    const s = v as string
    return s.length > 60 ? s.slice(0, 60) + `…(${s.length}b)` : s
  }
  if (t === "bigint") return `${v}n`
  if (t === "number" || t === "boolean") return v
  if (t === "function") return `fn(${(v as (...a: unknown[]) => unknown).length} args)`
  // R2（评审环）：深度帽先于数组递归——纯数组环（a[0]=a）否则无界递归栈溢出。
  if (depth >= 2 && (Array.isArray(v) || t === "object")) {
    return { _obj: Object.keys(v as object).slice(0, 16) }
  }
  if (Array.isArray(v)) {
    return { _arr: v.length, _head: v.length ? shapeOf(v[0], depth + 1) : null }
  }
  if (t !== "object") return t
  const o = v as Record<string, unknown>
  const keys = Object.keys(o)
  // message 型对象投影 role＋content 首段（记忆适配器最关心的形状）
  if (typeof o.role === "string") {
    return {
      role: o.role,
      contentType: Array.isArray(o.content) ? `arr(${o.content.length})` : typeof o.content,
      _keys: keys.slice(0, 16),
    }
  }
  const out: Record<string, unknown> = {}
  for (const [k, val] of Object.entries(o).slice(0, 16)) out[k] = shapeOf(val, depth + 1)
  out._keys = keys.slice(0, 16)
  return out
}

/** R2-W1（评审环 round2）：shapeOf 求值点在 emit 兜底之外（实参先求值）——
 * 抛错 getter/Proxy 陷阱载荷会逃逸 handler 炸宿主 dispatch；包一层后 exotic
 * 载荷降级为占位符，探针恒不炸宿主。 */
function shapify(a: unknown): unknown {
  try {
    return shapeOf(a)
  } catch {
    return "‹unshapable›"
  }
}

export function apply(ctx: unknown): void {
  const c = ctx as { on: (ev: string, fn: (...args: unknown[]) => unknown) => void }
  let summaryFired = false
  emit({
    ev: "__probe__", pid: process.pid, ppid: process.ppid,
    cwd: process.cwd(), node: process.version,
    subscribed: EVENTS.length, dsh: "0.2.2-rc.5",
  })

  for (const ev of EVENTS) {
    const isWf = WATERFALL.has(ev)
    try {
      // llm/stream 特例（实测判据：async handler 会把返回值包成 Promise，dispatch
      // 直接 yield* 监听器返回值＝AsyncIterable，不解包 Promise——「yield* (intermediate
      // value) is not async iterable」）。必须同步 next() 直通；其余 waterfall 均可 async。
      c.on(ev, ev === "llm/stream" ? streamHandlerFor(ev) : handlerFor(ev, isWf))
    } catch (e) {
      // 单名注册失败不杀探针（cordis 面外名只影响该事件缺测——如实记录）
      emit({ ev: "__subscribe_failed__", name: ev, error: e instanceof Error ? e.message : String(e) })
    }
  }

  function streamHandlerFor(ev: string) {
    return (...args: unknown[]): unknown => {
      const n = (counts.get(ev) ?? 0) + 1
      counts.set(ev, n)
      const detailed = n <= DETAIL_FIRST || (n - DETAIL_FIRST) % TICK_EVERY === 0
      if (detailed) emit({ ts: Date.now(), ev, seq: n, args: args.map(shapify) })
      const next = args[args.length - 1]
      if (typeof next !== "function") return undefined
      return (next as () => unknown)() // AsyncIterable 同步直通，绝不劫持
    }
  }

  function handlerFor(ev: string, isWf: boolean) {
    return async (...args: unknown[]): Promise<unknown> => {
      const n = (counts.get(ev) ?? 0) + 1
      counts.set(ev, n)
      // 限流：前 3 次全量形状，其后每 20 次一行 tick（流式/捕获流防刷屏）；
      // waterfall 事件限流下仍必须 next() 透传（否则劫持循环语义）。
      const detailed = n <= DETAIL_FIRST || (n - DETAIL_FIRST) % TICK_EVERY === 0
      if (detailed) emit({ ts: Date.now(), ev, seq: n, args: args.map(shapify) })
      // R3（评审环）：非 wf 事件若实测带末参函数（静态 mode 误判/未知面），
      // 同样按 next 透传——守卫对称化，绝不吞链。
      const next = args[args.length - 1]
      if (typeof next !== "function") return undefined
      const res = await (next as () => Promise<unknown>)()
      if (detailed && isWf) emit({ ts: Date.now(), ev: `${ev}/res`, seq: n, res: shapify(res) })
      return res
    }
  }

  function summary(): void {
    // S1（评审环 round2）：自然退出 beforeExit＋exit 双钩都会触发——守卫防
    // naive 消费端累加双计（内容幂等，但输出恰一条更干净）。
    if (summaryFired) return
    summaryFired = true
    emit({ ev: "__summary__", counts: Object.fromEntries(counts) })
  }

  process.on("beforeExit", summary)
  // R4（评审环）：SIGTERM/process.exit 路径 beforeExit 不触发——exit 钩补
  //（emit 全同步，钩内安全；防孤儿 docker stop 场景丢量表）。
  process.on("exit", summary)
}
