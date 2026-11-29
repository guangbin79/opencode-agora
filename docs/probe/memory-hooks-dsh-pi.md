# dsh/pi 记忆适配器拦截位探针报告（Req: F217）

**目的**：为 silicon-memory 常驻适配器（integrations/ 多宿主架构）摸清 dsh/pi 会话循环的「轮次级拦截位」——每轮生成前召回的注入位、边干边捕获的落点位。全部结论来自真实容器实测（事件清单＋载荷形状非纸面调研），静态类型引证仅补语义（可改写能力）。

**探针**：`dsh-shim/probe-memory-hooks.ts`（cordis overlay，`-insert` 装载，与生产 shim 同机制）、`pi-shim/probe-memory-hooks.ts`（pi 扩展，`-e` jiti 直载）。均为纯观察者：一切 waterfall log-then-`next()` 透传、pi handler 恒返回 `undefined`，零 block 零改写。事件清单来源：dsh 0.2.2-rc.5 全包 `Events` 接口静态扫描（dsh-agent/-loop/-session/-llm/-system-prompt/-workflow/-subagent/-tools/-api-session-controller，110 键全目录）＋ pi 1.7.0 `dist/core/extensions/types.d.ts` `ExtensionAPI.on` 枚举 40 键中订阅 39（`project_trust` 已证面 F189 不重复）；实测＝探针订阅后在真实回合里看谁真触发。

**运行形态**（可复跑）：run-worker.sh / run-pi-worker.sh 同款容器——`--network=host`＋`-u` 宿主 UID＋GLM 经 `-e` 进程 env（零落盘）＋任务 env 挂载 `/work/task-env`＋仓 ro 挂载 `/work/repo`；dsh 探针 overlay yml 与 `cordis.worker.yml` 同源（仅 insert 探针），pi 探针经 `PI_EXTENSIONS` 装载、`pi-shim/driver.mjs`（严格 0x0A 字节切帧 RPC）驱动。场景＝每宿主一个「read README.txt → write note.txt → 总结」回合（pi 另加第二回合复读 note.txt）。**实测结果（评审环修复后终跑）：dsh rc=0、note.txt 落盘、21 事件种 68 行＋`__summary__` 真值计数；pi rc=0、两回合 settled、23 事件种 70 行＋exit 钩 `__summary__` 真值计数**（流式帧计数逐跑漂移——assistant-stream 145↔178、message_update 112↔148，属 LLM 流非确定性，结构面稳定）。事件清单与计数来自探针原始 JSONL（留运行目录；「实测次数」一律取 `__summary__` 计数——落盘行数是限流投影非频次，见 §6.5）。

## 1. dsh 拦截位清单（0.2.2-rc.5，实测）

模式：wf＝waterfall（可改写，须 `next()` 透传）；emit＝通知；serial＝顺序 await（可拒建）；parallel＝全 await 无否决。

| 事件 | 模式 | 实测载荷形状（截引） | 记忆适配语义 | 实测次数 |
|---|---|---|---|---|
| `agent/created` | serial | `{agent:{id:"session-…"}, source:"startup", signal}` | **会话启动**：source 区分 startup/resume/clear/compact；listener throw＝拒建回滚 | 1 |
| `agent/disposed` | emit | `{agent}` | 会话结束（agent 面拆卸通知） | 1 |
| `agent/status` | emit | `{agent, status:"running"⇄"idle"}` | **轮次边界**（用户回合级：running 起、idle 止） | 2 |
| `agent/pre-step` | wf | `{messages:[UserMessage], turn:1, step:1, signal, modelSelection, agent}` → 返回 `{kind:"enter", messages:[…]}` | **每步生成前**（step＝LLM 调用）：可拒步或**替换入步用户消息批**——召回注入主位 | 3 |
| `agent/request` | wf | `{turn, step, signal, agent}` → `{provider, model}` | 调用配置替换；**JSDoc 标 deprecated 勿新增监听** | 3 |
| `agent/assistant-stream` | emit | `{frame:{type:"start"/"end", attemptId, revision, turn, step, index, outcome}}` | 流式帧级捕获（assistant 出站） | 178 |
| `agent/turn-stopping` | async | `{turn, signal}` | 回合停止边界 | 1 |
| `agent/inbox/inserted` / `claimed` | emit | `{message:{role:"user",…}}` / `＋turn` | 用户入信箱/认领（捕获用户输入的最早位） | 1/1 |
| `session/created` / `disposed` | emit | `(session)`，`session.header:{id, createdAt, cwd}` | 会话生命周期（store 面） | 1/1 |
| `session/event` | emit | `(session, event:{type, seq, time, data})` | **捕获主流**：post-commit 全事件流（见下直方图） | 28 |
| `session/flush` | parallel | `(session)` | **持久化检查点**（awaited——落盘窗口） | 13 |
| `system-prompt/assemble` | wf | `(assembly:{sections:19, contexts:6, variables:{provider,model}}, context:{agent, modelSelection, toolSet}, next)` → 返回值 authoritative | **生成前系统提示注入位**（见 §5 ②限制） | 3 |
| `system-prompt/change` | emit | `()` | 提示注册变更通知 | 38 |
| `llm/stream` | wf | `(GenerateOptions:{provider, model, maxTokens, messages, toolHistory, tools:23, sessionId, signal, [purpose:"session-title", system]}, next)` | **生成前只读快照**（含 sessionId、逐调用 messages 增长 3→5）；可包流（见 §6 铁律） | 4 |
| `tools/execute` / `tools/post-execute` | wf | `({token, callId, rootCallId, name, signal, agent}, result, next)` | 工具执行/结果可改写位（判定面 pre-execute/change 已证 F181/F182 不列） | 2/2 |
| `tools/result` | 同步 emit | `(exec, result)` | **工具结果捕获**（只读、无 next） | 2 |
| `subagent/provider-added` / `removed` | emit | `("spawn"/"fork", {capabilities, inheritsParentContext})` | 嵌套 agent 供给面观察 | 2/2 |
| `workflow/*`、`api-session/*`、`session-telemetry/record`、`agent/inbox/discarded`、`agent/error`、`agent/request-error`、`agent-loop/config-start-failed`、`llm/models-updated`、`llm/adapters-updated` | — | — | 事件面存在、本场景未触发（无编排/API 面/错误路径） | 0 |

`session/event` 完整流直方图（session.v4.jsonl 持久日志 28 事件，与 `session/event` 计数同源）：`session(1) permission/preset(1) sandbox/mode(1) approval/policy(1) agent/inbox/spliced(2) turn/start(1) step/start(3) system/message(1) user/message(2) request/header(1) request/context(1) session/title(2) session/title-llm-request(1) assistant/message(3) tool/call(2) tool/result(2) step/end(3) turn/end(1)`——**用户/assistant 消息、工具调用与结果、轮步边界全部经此一条流可捕获**。

## 2. pi 拦截位清单（1.7.0，实测）

handler 统一 `(event, ctx)`——`ctx` 携带 `ui.*` 与 `sessionManager`（同 sid 稳定）。Result 型＝返回值可改写；其余为通知。

| 事件 | 实测载荷形状（截引） | 记忆适配语义 | 实测次数 |
|---|---|---|---|
| `session_start` | `{reason:"startup", previousSessionFile?}` | **会话启动**（reason: startup/reload/new/resume/fork） | 1 |
| `session_shutdown` | `{reason}` | 会话结束通知（reason: quit/reload/new/resume/fork） | 1 |
| `before_agent_start` | `{messageType:"user", prompt:"…", systemPromptOptions:{…}}` → **Result `{message?:CustomMessage, systemPrompt?:string}`** | **用户回合前**：可注 custom message 或**整替本轮系统提示**——回合级召回注入位 | 2 |
| `agent_start` / `agent_end` | `{type}` / `{messages:AgentMessage[]}` | 用户回合边界 | 2/2 |
| `agent_before_settle` | `BoundaryState{entries, continue, context:{contextEntries, contextMessages}, outcome}` → Result `{entries?, continue?}` | 回合收口前（可续一轮：continue） | 2 |
| `agent_settled` | `{aborted}` | 回合终态（无自动续行后） | 2 |
| `turn_start` / `turn_end` | `{turnIndex, timestamp}` / `BoundaryState＋{message, toolResults, messageEntryId, toolResultEntryIds}` → BoundaryResult | **LLM 轮边界**（turn＝一次模型回合）；turn_end 携全轮消息＋工具结果＋上下文预览 | 5/5 |
| `message_start` / `update` / `end` | `({message:{role, content, …}})`；message_end → **Result `{message?}`** | **出站消息流**（role: system/user/assistant/toolResult；assistant 含 usage/stopReason 等） | 11/112/11 |
| `context` / `context_with_system` | `{messages:AgentMessage[]}`（5 次调用逐次增长，实测 1→3→5→…） → **Result `{messages?}`** | **每次 LLM 调用前**：可替换全对话（不含/含 system）——**逐调用召回注入主位** | 5/5 |
| `before_provider_request` | `{payload:unknown}` → Result | 出站请求体边界（provider 私有形状） | 5 |
| `before_provider_headers` | `{headers}` | 出站请求头原位改（注入 session 头） | 5 |
| `after_provider_response` / `provider_stream_event` | 响应/流帧通知 | 出站响应捕获（流帧级） | 5/108 |
| `tool_call` | `{toolName, toolCallId, input, parentToolCallId?}` → Result `{block, reason}` | 工具调用拦截（**block 语义 F185 已证在用**——本探针只观察） | 3 |
| `tool_result` | 分工具类型 Result `{content, details, structuredContent, isError, usage}` | **工具结果捕获＋可改写** | 3 |
| `tool_execution_start` / `end` | `{toolCallId, toolName, args, parentToolCallId?}` | 工具执行观察（RPC stdout 同源流） | 3/3 |
| `resources_discover` | 启动时 | 资源发现位 | 1 |
| 未触发 | `session_info_changed`、`session_before_switch/fork/compact`、`session_compact*`、`session_before_tree/tree`、`mcp_servers_change`、`cache_warming_decision`、`model_select`、`thinking_level_select`、`user_bash`、`ui_prompt_*`、`tool_execution_update` | 事件面存在、本场景未涉及（切换/压缩/MCP 变更/工具过程更新等路径） | 0 |

## 3. 拦截位×宿主矩阵（记忆适配需求视图）

| 记忆适配需求 | dsh 0.2.2-rc.5 | pi 1.7.0 |
|---|---|---|
| 会话启动钩 | `agent/created`（serial，source 四值，可拒建）＋`session/created` | `session_start`（reason 五值） |
| 每轮生成前召回注入 | `agent/pre-step`（wf，换入步 UserMessage 批）＋`system-prompt/assemble`（wf，整替组装） | `context`/`context_with_system`（Result.messages 换全对话）＋`before_agent_start`（Result.systemPrompt/message） |
| 生成前只读快照 | `llm/stream`（GenerateOptions.messages＋sessionId） | `context`（messages 快照）＋`before_provider_request` |
| 轮次边界 | `session/event`（turn/step 四事件）＋`agent/status` | `turn_start/end`＋`agent_start/end/settled/before_settle` |
| 出站消息捕获 | `session/event`（assistant/message）＋`agent/assistant-stream`（帧级） | `message_start/update/end`（end 可改写） |
| 工具结果捕获 | `tools/result`（同步只读）＋`tools/post-execute`（wf 可改） | `tool_execution_end`＋`tool_result`（Result 可改） |
| 持久化落盘窗口 | `session/flush`（parallel，awaited） | **无对等钩**（见 §5 ②） |
| 会话结束 | `session/disposed`＋`agent/disposed` | `session_shutdown` |
| 折叠后上下文读取 | session 对象派生面（surfaceManager/log 投影） | `turn_end.context{contextEntries, contextMessages}` |
| 嵌套 agent 隔离 | `subagent/provider-*`＋`workflow/*`＋agent-scoped 事件过滤 | **无**（见 §5 ③） |

**粒度术语对齐**（适配器「轮次」定义须按宿主对齐，勿混淆）：dsh `turn`＝用户回合、`step`＝LLM 调用（一 turn 内 3 step 实测）；pi `turn`＝LLM 回合、`agent_start`＝用户回合（一 agent 回合内 1-2 turn 实测）。

## 4. 最小实证片段（可用钩位）

dsh——召回注入（pre-step 换入步消息批，UserMessage 形同 inbox 消息）：

```ts
// dsh-shim/probe-memory-hooks.ts 实测同款管线（观察者改注入版）
ctx.on("agent/pre-step", async (p, next) => {
  const recall = await memory.recall(sessionIdOf(p.agent), p.messages)
  if (recall) return { kind: "enter", messages: [...p.messages, recallMsg(recall)] }
  return next()
})
```

dsh——捕获（session/event 单流全覆盖＋flush 落盘窗口）：

```ts
ctx.on("session/event", (session, ev) => { if (ev.type === "assistant/message" || ev.type === "tool/result") capture(ev) })
ctx.on("session/flush", async () => { await memory.persist() })  // parallel：宿主 await
```

pi——逐调用召回注入（context 换全对话）＋回合级系统提示注入：

```ts
pi.on("context", async (ev) => {
  const recall = await memory.recall(sid, ev.messages)
  return recall ? { messages: [...ev.messages, recallMsg(recall)] } : undefined
})
pi.on("before_agent_start", async (ev) => ({ systemPrompt: basePrompt(ev) + recallHeader }))
```

pi——捕获（turn_end 全轮快照＋message_end 出站消息）：

```ts
pi.on("turn_end", (ev) => capture({ msg: ev.message, tools: ev.toolResults, entry: ev.messageEntryId }))
pi.on("message_end", (ev) => { if (ev.message.role === "assistant") capture(ev.message) })
```

## 5. 结论分级

**① 适配器可全自动的面**
- pi：`context`/`context_with_system` 逐 LLM 调用注入（实测 5 次全触发、messages 快照逐调用增长）；`before_agent_start` systemPrompt 整替；turn/message/tool 捕获全套；session 生命周期。
- dsh：`session/event`＋`session/flush` 捕获与落盘窗口（实测 28 事件/13 次全触发）；`tools/result`；`agent/pre-step` 召回注入（实测 3 次全触发、可换消息批）；`agent/created`（startup/resume 可判）。

**② 须降级 BOOT 纪律的面**
- dsh 系统提示级常驻注入：`system-prompt/assemble` 在注册了 complete section 的 scope 会被宿主恢复（官方 JSDoc 口径；本实测 headless 缺省 scope 无 complete section 故可替，但**适配器不可依赖此缺省**）——常驻记忆指令走 BOOT prompt / pre-step 消息批，勿押系统提示层。
- pi 会话尾落盘：`session_shutdown` 是通知面（无 awaited 持久化窗口，对等 dsh `session/flush` 缺失）——捕获须边干边落（turn/message 级），禁攒会话尾；汇总/统计类收尾可挂 `process.on("exit")`（emit 全同步即安全——本探针 exit 钩实测在 SIGTERM 收尾下落表）。
- dsh `agent/request` deprecated（上游口径勿新增监听）——模型/推理配置走 `agent.model.select()` 服务面，事件面勿依赖。

**③ 宿主能力天花板（须上游出钩子）**
- dsh：`agent/pre-step` 只能换「入步用户消息批」，不能改历史对话；系统提示层受 complete-section 限制；`llm/stream` 监听器必须**同步返回** AsyncIterable（见 §6）——包流注入只能同步 generator。
- pi：无 subagent/workflow 事件面——多 agent 记忆隔离无钩子（dsh 有 provider/事件面过滤，pi 须上游补）；`context` 不能删宿主 prompt/tool state（pi 恢复——只可增不可删）。
- pi 侧宿主无终态钩（beforeExit 在 RPC 驱动 SIGTERM→process.exit 路径不触发）——终态动作挂 `process.on("exit")`（同步面）可达，本探针实证；宿主层无更早的「settled 后落盘窗口」仍是天花板。

## 6. 已知坑（实测判据，适配器直取）

1. **dsh `llm/stream` 同步返回铁律**（首跑实测炸点）：dispatch 直接 `yield*` 监听器返回值，不解包 Promise——async handler 即报 `yield* (intermediate value) is not async iterable` 炸整回合。必须同步 `return next()`；包流须同步返回 async generator。
2. **pi RPC 帧纪律**（复用 F185，勿重踩）：帧按字节 0x0A 切（禁 readline/read(n) 攒帧）；流式期 `prompt` 直拒（按 `get_state.isStreaming` 分流）——适配器侧驱 pi 会话照 `pi-shim/driver.mjs` 抄。
3. **dsh waterfall 注册面**：pre-step 缺省监听器（model-selection）先于探针运行且会改消息批（实测 1 消息入、2 消息出）——适配器注入要考虑与缺省监听器的叠加顺序（先注册先生效）。
4. **高频流面限流**：assistant-stream 百帧级/回合（实测 145↔178 帧逐跑漂移）、message_update 112 帧/两回合——记忆捕获勿逐帧做 I/O，攒回合末（turn_end/session/event 批）落盘。
5. **探针计数语义（评审环 R4 实证坑）**：限流探针的落盘行数≠事件发生次数（前 3 全量＋每 20 tick——发生 4-22 次的事件只留 3 行）；dsh 侧真值取 `__summary__` 计数（自然退出 beforeExit 落表），pi 侧 canonical 配方（driver SIGTERM→process.exit）必须经 exit 钩汇总——适配器复用同款探针时勿拿行数当频次做容量规划。

## 7. 证据与复跑

实测容器输出（探针 JSONL＋dsh --json 流＋session.v4.jsonl 解压直方图＋pi driver summary）留运行目录 `/tmp/opencode/f217/{dsh-run,pi-run}/out/`（容器临时 home——dsh-home/pi-home——按任务边界用后即清）。复跑：探针脚本头注含完整 docker 配方（overlay yml/PI_EXTENSIONS/driver 形态），凭据纪律同 F182/F189（GLM key 只进 `-e` 进程 env）。
