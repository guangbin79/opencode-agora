/**
 * pi 记忆适配器拦截位探针（Req: F217）——非生产面（探针独立文件，不接闸逻辑，
 * 零 block 零改写：一切 handler log-only 返回 undefined）。
 * 目的：为 silicon-memory 常驻适配器实测 pi 会话循环的「轮次级拦截位」——
 * 逐事件打印名称＋载荷形状，重点面＝出站消息/轮次边界/上下文获取/会话生命周期。
 * 覆盖纪律：tool_call 的 block 语义已实证（F185 写闸在用）不重复——本探针对
 * tool_call/tool_result 只作观察者；生成前注入位候选＝context / context_with_system
 * / before_provider_request / before_agent_start。
 * 事件清单来源：@earendil-works/pi-coding-agent@1.7.0 dist/core/extensions/
 * types.d.ts ExtensionAPI.on 枚举（40 键中订阅 39——project_trust 已证面 F189 不
 * 重复），实测输出归档见 docs/probe/memory-hooks-dsh-pi.md §2。已知约束复用（F185，勿重踩）：pi RPC 帧按字节 0x0A 切帧；流式期 prompt 直拒
 * （探针只观察不发送，无此面）。
 * 形态：pi 扩展（-e 经 jiti 直载，与 agora-pi-shim.ts 同款 default export）；运行配方＝
 * run-pi-worker.sh 同形态容器（GLM 动力＋任务 env 挂载）＋pi-shim/driver.mjs（严格
 * LF JSONL RPC 驱动）逐回合发 prompt。
 * 输出：每事件一行 JSONL（AGORA_PROBE_OUT 文件＋stderr 双落）——前 3 次全量形状、
 * 此后每 20 次一行计数、进程收尾 beforeExit/exit 双钩汇总（message_update 流式
 * 高频防刷屏；driver SIGTERM→process.exit 收尾靠 exit 钩——emit 全同步钩内安全）。
 */
import { appendFileSync } from "node:fs"

/** pi 扩展面本地面类型（只注本探针消费面；不 import pi 包运行时值——全结构化）。 */
type LoosePi = { on: (ev: string, fn: (...args: unknown[]) => unknown) => () => void }

/** 探测事件面（ExtensionAPI.on 全枚举——观察者；无 block/改写）。 */
const EVENTS: string[] = [
  // 会话生命周期
  "session_start", "session_info_changed", "session_shutdown",
  "session_before_switch", "session_before_fork",
  "session_before_compact", "session_compact", "session_compact_failed",
  "session_before_tree", "session_tree",
  // 上下文获取（生成前注入位候选——ContextEventResult 可改 messages）
  "context", "context_with_system", "cache_warming_decision",
  // 出站 LLM 请求/响应边界
  "before_provider_request", "before_provider_headers",
  "after_provider_response", "provider_stream_event",
  // 轮次边界（agent 循环）
  "before_agent_start", "agent_start", "agent_end",
  "agent_before_settle", "agent_settled",
  "turn_start", "turn_end",
  // 出站消息流（MessageEndEventResult 可改最终消息——捕获位）
  "message_start", "message_update", "message_end",
  // 工具执行观察（tool_call block 语义已实证 F185，此处仅观察）
  "tool_execution_start", "tool_execution_update", "tool_execution_end",
  "tool_call", "tool_result",
  // 其余会话循环面
  "model_select", "thinking_level_select",
  "user_bash", "mcp_servers_change", "resources_discover",
  "ui_prompt_start", "ui_prompt_end",
]

/** 高频事件同样走前 3 全量＋每 20 tick 限流。 */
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

/** 载荷形状摘要（与 dsh 探针同款：深度 2、字符串截 60、数组记长度＋首元素（同样
 * 受深度帽）；bigint 转字符串（JSON.stringify 直抛 TypeError——评审环 R1）。 */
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

export default function (pi: LoosePi): void {
  let summaryFired = false
  emit({
    ev: "__probe__", pid: process.pid, ppid: process.ppid,
    cwd: process.cwd(), node: process.version,
    subscribed: EVENTS.length, pi: "1.7.0",
  })

  for (const ev of EVENTS) {
    try {
      pi.on(ev, handlerFor(ev))
    } catch (e) {
      // 单名注册失败不杀探针（面外名只影响该事件缺测——如实记录）
      emit({ ev: "__subscribe_failed__", name: ev, error: e instanceof Error ? e.message : String(e) })
    }
  }

  function handlerFor(ev: string) {
    return async (...args: unknown[]): Promise<undefined> => {
      const n = (counts.get(ev) ?? 0) + 1
      counts.set(ev, n)
      // 限流：前 3 次全量形状，其后每 20 次一行 tick（message_update/provider_stream_event 防刷屏）
      if (n <= DETAIL_FIRST || (n - DETAIL_FIRST) % TICK_EVERY === 0) {
        emit({ ts: Date.now(), ev, seq: n, args: args.map(shapify) })
      }
      return undefined // 观察者：永不 block、永不改写（可改写面的语义由报告静态引证）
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
  // R4（评审环）：canonical 运行配方（driver.mjs）以 SIGTERM 收尾且 pi 走
  // process.exit 路径——beforeExit 不触发，exit 钩补（emit 全同步，钩内安全）。
  process.on("exit", summary)
}
