#!/usr/bin/env node
/**
 * driver.mjs（Req: F189）——pi 容器级验证的 RPC 驱动（JSONL 最小客户端）。
 *
 * 动力/装载均按任务契约：spawn pi --mode rpc（GLM 动力经 agent-dir models.json
 * ${GLM_API_KEY} 插值；扩展经 -e 显式装载）。协议纪律（F185 设计输入④）：帧
 * 严格 LF JSONL——按字节 0x0A 切帧（禁 Node readline，其会在 U+2028/U+2029
 * 误分帧）；命令携 id，应答按 id 配对；extension_ui_request 即答（V6：RPC
 * 转发面不僵死——confirm/select/input 自动应答，fire-and-forget 方法忽略）。
 *
 * 用法（环境变量配置，argv 全为 prompt 文本，依序逐回合发送）：
 *   PI_BIN（缺省 pi） PI_CWD PI_AGENT_DIR PI_MODEL PI_EXTENSIONS（冒号分隔，
 *   依序 -e） PI_OUT（事件归档目录） PI_UI_ANSWER（yes|no，缺省 yes）
 *   PI_TIMEOUT（秒，缺省 240） node driver.mjs "<prompt>"...
 *
 * 产物（PI_OUT 目录）：events.jsonl（stdout 原始记录流逐行归档）、stderr.log、
 * summary.json（sid/每回合 settled/工具调用投影——验证断言的机器面）。
 */
import { spawn } from "node:child_process"
import { mkdirSync, writeFileSync, appendFileSync } from "node:fs"
import { join } from "node:path"

const env = process.env
const PI_BIN = env.PI_BIN || "pi"
// 宿主冒烟入口：PI_NODE_CLI＝node 装载 pi cli 绝对路径（容器内走 PI_BIN=pi）
const PI_NODE_CLI = env.PI_NODE_CLI || ""
const PI_CWD = env.PI_CWD || process.cwd()
const PI_AGENT_DIR = env.PI_AGENT_DIR || ""
const PI_MODEL = env.PI_MODEL || "glm-gptload/glm-5.3"
const EXTENSIONS = (env.PI_EXTENSIONS || "").split(":").filter(Boolean)
const OUT = env.PI_OUT || "/tmp/opencode/pi-driver-out"
const UI_ANSWER = env.PI_UI_ANSWER === "no" ? "no" : "yes"
const TIMEOUT_S = Number(env.PI_TIMEOUT || 240)

const prompts = process.argv.slice(2)
if (prompts.length === 0) {
  console.error("driver: 至少一个 prompt（argv）")
  process.exit(2)
}

mkdirSync(OUT, { recursive: true })
const eventsPath = join(OUT, "events.jsonl")
const stderrPath = join(OUT, "stderr.log")
writeFileSync(eventsPath, "")
writeFileSync(stderrPath, "")

const args = [
  "--mode", "rpc",
  // 不加 --no-extensions：pi 的 MCP 支持本体是内建扩展（builtin:mcp），关掉即
  // register_mcp_server 报「no loaded extension connects MCP servers」（冒烟实证）。
  // --no-approve＝projectTrustOverride=false：任务 env 的 .pi 动态配置（worker
  // 可写面）恒不信任（W-1 修复；且 ro agent-dir 下 trust store 锁短路零落盘）。
  "--no-approve",
  "--agent-dir", PI_AGENT_DIR,
  "--model", PI_MODEL,
]
for (const ext of EXTENSIONS) args.push("--extension", ext)

const child = PI_NODE_CLI
  ? spawn("node", [PI_NODE_CLI, ...args], {
      cwd: PI_CWD,
      env: { ...env, HOME: env.HOME || PI_CWD },
      stdio: ["pipe", "pipe", "pipe"],
    })
  : spawn(PI_BIN, args, {
      cwd: PI_CWD,
      env: { ...env, HOME: env.HOME || PI_CWD },
      stdio: ["pipe", "pipe", "pipe"],
    })

const events = [] // 逐行 JSON 对象（归档＋断言面）
let nextId = 0
const pending = new Map() // id → {resolve, reject, timer, command}
let settledCount = 0
let sessionId = null
let exited = null
let finishing = false // driver 主动收尾（SIGTERM）——退出码不计失败
let stderrTail = ""

child.stderr.setEncoding("utf8")
child.stderr.on("data", (d) => {
  stderrTail = (stderrTail + d).slice(-8000)
  appendFileSync(stderrPath, d)
})

// ── 严格 LF JSONL 切帧（设计输入④：按字节 0x0A 切，禁 readline） ──
let buf = Buffer.alloc(0)
child.stdout.on("data", (chunk) => {
  buf = Buffer.concat([buf, chunk])
  for (;;) {
    const i = buf.indexOf(0x0a)
    if (i === -1) break
    const line = buf.subarray(0, i).toString("utf8")
    buf = buf.subarray(i + 1)
    if (line.trim()) handleLine(line)
  }
})

function handleLine(line) {
  appendFileSync(eventsPath, line + "\n")
  let data
  try {
    data = JSON.parse(line)
  } catch {
    return
  }
  events.push(data)

  // 应答按 id 配对
  if (data.type === "response" && data.id && pending.has(data.id)) {
    const p = pending.get(data.id)
    pending.delete(data.id)
    clearTimeout(p.timer)
    p.resolve(data)
    return
  }

  // V6：UI 转发面——对话类即答（不僵死）；fire-and-forget 方法忽略（无需应答）。
  // B2 修复：应答 send 尽力而为——pi 即死时 EPIPE 不入 unhandled rejection（防
  // 崩进程绕过 summary 落盘；此时 pi 已死，应答丢失无语义）。
  if (data.type === "extension_ui_request") {
    const resp = { type: "extension_ui_response", id: data.id }
    if (data.method === "confirm") Object.assign(resp, { confirmed: UI_ANSWER === "yes" })
    else if (data.method === "select") Object.assign(resp, { value: (data.options || [])[0] })
    else if (data.method === "input" || data.method === "editor") Object.assign(resp, { value: "driver-auto" })
    else return // notify/setStatus/setWidget/setTitle/set_editor_text：无应答
    send(resp).catch(() => {})
    return
  }

  if (data.type === "agent_settled") settledCount++
}

function send(obj) {
  const line = JSON.stringify(obj)
  return new Promise((resolve, reject) => {
    child.stdin.write(line + "\n", (err) => (err ? reject(err) : resolve()))
  })
}

function command(cmd, label, timeoutMs = 60_000) {
  const id = `drv_${++nextId}`
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id)
      reject(new Error(`driver: ${label} 超时（${timeoutMs / 1000}s）stderr尾=${stderrTail.slice(-600)}`))
    }, timeoutMs)
    pending.set(id, { resolve, reject, timer, command: label })
    send({ ...cmd, id }).catch(reject)
  })
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// pi 起活探测：get_state 轮询（RPC 进程即起后应答）
async function waitReady() {
  const deadline = Date.now() + 60_000
  for (;;) {
    if (child.exitCode !== null) throw new Error(`driver: pi 进程早退（code=${child.exitCode}）stderr尾=${stderrTail.slice(-600)}`)
    try {
      const r = await command({ type: "get_state" }, "get_state", 10_000)
      if (r.success !== false) {
        sessionId = r.data?.sessionId ?? null
        return
      }
    } catch {
      /* 起活前命令超时/拒——继续轮询 */
    }
    if (Date.now() > deadline) throw new Error("driver: pi 60s 内未就绪")
    await sleep(500)
  }
}

async function runPrompt(text) {
  const r = await command({ type: "prompt", message: text }, "prompt", 30_000)
  if (r.success === false) throw new Error(`driver: prompt 被拒：${JSON.stringify(r)}`)
  // 等 agent_settled（回合闭合；prompt disposition handled 时无回合——直接返回）
  if (r.data?.disposition === "handled") return
  const target = settledCount + 1
  const deadline = Date.now() + TIMEOUT_S * 1000
  while (settledCount < target) {
    if (child.exitCode !== null) throw new Error(`driver: 回合中 pi 退出（code=${child.exitCode}）`)
    if (Date.now() > deadline) throw new Error(`driver: 回合 ${TIMEOUT_S}s 未 settled（stderr尾=${stderrTail.slice(-600)}）`)
    await sleep(250)
  }
}

function summarize() {
  // 工具调用投影（断言面）：外层/嵌套、参数是否带注入位、结果错误态
  const calls = events
    .filter((e) => e.type === "tool_execution_start")
    .map((e) => ({
      tool: e.toolName,
      toolCallId: e.toolCallId,
      parentToolCallId: e.parentToolCallId ?? null,
      argsHasToken: e.args && typeof e.args === "object" && "_token" in e.args,
    }))
  const results = events
    .filter((e) => e.type === "tool_execution_end")
    .map((e) => ({
      tool: e.toolName,
      toolCallId: e.toolCallId,
      isError: e.isError ?? false,
      resultText: JSON.stringify(e.result ?? null).slice(0, 600),
    }))
  const uiRequests = events
    .filter((e) => e.type === "extension_ui_request")
    .map((e) => ({ method: e.method, title: e.title ?? null }))
  return {
    piBin: PI_BIN,
    cwd: PI_CWD,
    agentDir: PI_AGENT_DIR,
    model: PI_MODEL,
    extensions: EXTENSIONS,
    sessionId,
    prompts: prompts.length,
    settledEvents: settledCount,
    calls,
    results,
    uiRequests,
    exitCode: exited,
    stderrTail: stderrTail.slice(-600),
  }
}

async function main() {
  await waitReady()
  for (const p of prompts) await runPrompt(p)
  const summary = summarize()
  writeFileSync(join(OUT, "summary.json"), JSON.stringify(summary, null, 2))
  finishing = true
  child.kill("SIGTERM")
  // B1 修复：pi 已自退（exitCode 非空）时 'exit' 事件不再触发——先验后等防永挂。
  if (child.exitCode !== null || exited !== null) {
    process.exit(0)
  }
  await new Promise((r) => child.on("exit", r))
  process.exit(0)
}

child.on("exit", (code) => {
  exited = code
  if (finishing) return // 主动收尾：pending 清账即可
  for (const p of pending.values()) {
    clearTimeout(p.timer)
    p.reject(new Error(`driver: pi 退出（code=${code}）`))
  }
})

main().catch((e) => {
  console.error(String(e && e.message ? e.message : e))
  writeFileSync(join(OUT, "summary.json"), JSON.stringify({ ...summarize(), error: String(e && e.message ? e.message : e) }, null, 2))
  child.kill("SIGKILL")
  process.exit(1)
})
