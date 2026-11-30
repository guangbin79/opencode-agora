# Multi-harness（opencode/dsh/pi 三 harness worker）

> Last updated: 2026-11-30
> 全弧知识 ingest（Req: F195，ag-c224b0）：F176-F191 十单全 merged（2026-11-27~29）。素材真源＝本仓 ./docs/reqs/entries/ 条目＋plaza wiki（下文 `plaza:wiki/…`＝/home/guangbin/.opencode-agora-plaza/wiki/…：probe 两页、orch 两页、reported.md、十张任务页）。「」内文字为素材逐字引用（共 19 处）。

## Overview

- 三 harness 全链在线（F191 收官）：dispatch→BOOT/credential→受闸作业→容器内自主 commit→F111 双件锚→done→verify→merge；opencode＝原生调度面，dsh/pi＝容器化 worker
- 十单序列：F176 核心显式化→dsh 弧（F181 探针→F182 shim→F184 服务侧→F187 git 面）→pi 弧（F185 探针→F189 shim→F191 服务侧）→F190 marks 面＋ag-097794 插件换用（tmux-opencode-sessions 仓）
- Key files: ./agora-plugin/core/（共享判定核心）、./dsh-shim/、./pi-shim/、./agorad/access/dsh.py（Dsh 适配器＋HarnessRouter＋_gitdir_mount）、./agorad/access/pi.py（Pi 适配器）、./tests/e2e/dsh_worker_delivery.py、./tests/e2e/pi_worker_delivery.py
- 同目录暂无其他模块页可互链；residue 语义跨仓详见 ~/.dotfiles/docs/agents/knowledge/modules/review-loop.md

## Decisions

### 判死探针 harness 路由＋oc 世代误杀闸（2026-11-30）

- **Id:** multi-harness/death-probe-routing
- **Source:** ./docs/reqs/entries/F231.md
- **Chosen:** 宿主级判死（确认死）按行 harness 路由——HarnessRouter.confirmed_dead（create 同款按行 harness 分流，非 sid 注册表）：oc＝世代比对（Task.worker_gen 在 dispatch/reinject 记账，**create 后读**：读先于 create 会把「读后重启」误记旧世代＝下轮误杀活会话，错杀方向反向取漏判回落慢梯子）；dsh/pi＝容器状态探针（确定性容器名 `<prefix>-<sha256(realpath(env))[:16]>`——spawn `--name`/docker inspect 探针/rm -f 收割共一判据，跨 agorad 重启稳定）；tick 快道＝宿主证据判死直落死会话处理（reinject），懒加载会话记录不算活；dispatch 旁路＝running+确认死放行重派（open_children/busy 闸语义零变化）
- **坑位：** ①oc 服务重启后 session() 照回会话记录（新进程懒加载）——「记录在＝活」是假象，判活面必须有宿主级证据通道；②oc 世代读取必须与实例绑定点交叉核验（发现面 URL≠实例 URL → None 免判）——无关本地 `opencode serve` 重启会把显式 URL 部署的远端活会话全数误判死（ocr 评审轮 1 拦截的 medium 误杀路径）；③合法非对象 JSON（`[]`/`42`）穿透 `(OSError, ValueError)` 守卫——损坏面判别要含 isinstance；④`docker run --name` 确定性名必须配双面回收：create 内清非 running 残名（幂等 rm -f，覆盖全 create 车道）＋重派/reinject 车道 create 前终止旧容器（stalled-live/重启活孤儿不收则 `--name` 硬冲突致 F160 梯子与恢复车道永久卡死——oc F223 终止面语义对等，终闸 B 册 W1/W2 拦截）；⑤改写 worker_sid 的写者要连带维护 worker_gen（dispatch/reinject 记新世代、bind_worker 换号清 None）——否则跨重启换号留旧世代＝误杀活 rebound worker
- **When to reuse:** 任何「宿主服务重启杀死全部子会话」的判活面设计；任何从本地发现文件取宿主世代/身份的读取面

### 判僵「结构活」门与判死快道并存（F232）（2026-11-30）

- **Id:** multi-harness/structural-alive-gate
- **Source:** ./docs/reqs/entries/F232.md
- **Chosen:** 判僵候选判定加结构活 OR 门（env 工作区文件 mtime〔F15 平移，含目录〕∪ oc 会话尾条 time.created〔F52 同源，HarnessRouter.last_message 按 sid 路由三 harness 通用〕任一在 stale 窗内＝活着不入候选）；懒采样——last_seen 基线超阈才 walk/HTTP；一切采样失败＝无信号 fail-open 不判活（宁误拍不误豁免）
- **坑位：** ①判死（F231）治「死了不知道」、结构活（F232）治「活着被冤枉」——同枚硬币两面，次序不可倒：tick 确认死快道在前、_stale_scan 结构活门在后，互不短路；②health 自身 nudge 会在 worker 会话落消息→尾条新鲜窗 ≤ stale_after（20min）恒被退避首档 GAP0（同 20min）覆盖，且 _zombie_scan 对离集布防任务窗尽照判——F160 梯子时序零扰动；**新增任何「会落会话消息」的活性信号前必须重证此覆盖论证**（新鲜窗一旦超退避首档，梯子会被自己的 nudge 致聋）；③F15 含目录口径＝空目录 mkdir 即活性——测试里「恢复在盘」场景须先老化目录才回「静默超阈」边沿（ag-ba7c22 实证翻红）；④oc 尾条 time.created 的 NaN/±Inf 绕得过 `isinstance(x,(int,float))`——NaN 炸 `int()`、Inf 使比较恒真＝永久免判，数字守卫一律配 `math.isfinite`（终闸 B 册 F1，`_task_msg_ts` 同口径先例）；⑤env 删盘任务不受结构活豁免（F72 env-gone 告警维度独立——豁免面只判「活着」，不吞「盘没了」，终闸 B 册 F2）
- **When to reuse:** 判僵/免判面加任何新活性信号；worker 埋头原生干活（不碰 agora 服务）被误报 stalled 的同类误报治理

### 三段式落地法：探针→shim→服务侧（2026-11-29）

- **Id:** multi-harness/three-phase-landing
- **Source:** ./docs/reqs/entries/F181.md、F182.md、F184.md、F185.md、F189.md、F191.md＋plaza:wiki/tasks/ 十张任务页
- **Chosen:** 新 harness 接入固定三段：①纯探针（out_of_band 零提交——装运行时、接动力、六项运行时实证、报告落 wiki）②worker 侧 shim 产品化＋容器配方（容器级六项验证）③服务侧指挥适配器＋harness 双代分流＋dockerized 全链 e2e
- **Alternatives:** 跳过探针直接产品化；仅源码级验证不跑运行时
- **Reason:** 运行时风险先出清再立项——探针六项口径双侧同题（P1 运行/P2 钩子链/P3 MCP 注册/P4 附牌 shadow/P5 注入唤醒与 busy 排队/P6 无 UI 权限面），dsh/pi 互为对照；探针产物随 env 回收、结论留 wiki，立项决策零仓负担
- **Tradeoff:** 每 harness 多两轮派发；换 shim/服务侧开工时坑位已知（无 sandbox 后端、codemode 嵌套、U+2028 分帧全是探针先出）
- pi 各单对齐 dsh 同构件（F189 对齐 F182、F191 对齐 F184）——第二 harness 起整弧模板可复用

### 共享核心契约：import 源级单份＋运行时纯净判据（2026-11-29）

- **Id:** multi-harness/shared-core-contract
- **Source:** ./docs/reqs/entries/F176.md、F182.md、F189.md
- **Chosen:** 判定核心（hook/cred/inject/envPath/lift＋audit）单份居 ./agora-plugin/core/，opencode 接线层 index.ts 留顶层；dsh/pi shim 源级 import ../agora-plugin/core/*，禁拷贝
- **Alternatives:** 每 shim 拷一份核心；核心直接出多运行时发行
- **Reason:** F176 裁定：「core/ 内禁依赖 opencode 类型/API（只许纯 TS＋node 内建＋全局 fetch）——跨 harness 复用前提」
- 机械判据（弧线断言惯例）: `grep -rlE '@opencode' ./agora-plugin/core/` 零输出（F176 A5/F182 A5/F189 D5）＋shim 目录零核心源码拷贝（import 指向 ../agora-plugin/core/*，F182 A4/F189 D4）
- 接口不够用→post(kind=question) 上报分叉，禁 shim 自改核心（弧线逐单重申的边界）
- **Tradeoff:** core 的 Bun 运行时惯性（无扩展名相对导入＋import.meta.dir/Bun.spawn）须靠装载桥＋polyfill 绕（见双桥先例）；F194（在飞）净化后桥退役

### 双桥先例：dsh 装载桥＋pi 逃逸桥（2026-11-29）

- **Id:** multi-harness/dual-loading-bridges
- **Source:** ./docs/reqs/entries/F182.md、F189.md
- **Chosen:** 共享核心为 Bun 目标，node 系宿主（dsh＝node24、pi＝jiti）不可直载——双桥殊途同归「不改 core 源码零污染」
- dsh 桥（F182 裁定）：「装载桥（boot.ts＋ts-hooks.mjs：node module register 钩子——resolve 失败补 .ts、load 对 /agora-plugin/ 的 module-typescript 源做 import.meta.dir→dirname 改写，不改 core 源码零污染）」
- pi 桥（F189 裁定）：「逃逸桥（pi-shim-bridge.mjs：require(esm) 装载的 ESM 文件内 import() 走原生 ESM 装载器——jiti(CJS)→require("node:module") 真 builtin→createRequire→require(bridge)→bridge.load()＝原生 import＋register 钩子的两跳逃逸；register 幂等守卫防 /reload 叠加钩子层）」；ts-hooks.mjs 系「F182 桥形态移植……装载基础设施非判定核心，逻辑同源零改」
- 时序铁律（F182 裁定）：「Bun 全局 polyfill（spawn 签名适配＋sleep）在 boot 动态 import 前注入——静态 import 先于任何代码求值，故桥必须在动态 import 前就位」
- **When to reuse:** 任何「Bun 目标 TS 核心＋node/jiti 系宿主」组合；F194 core 出 Bun 惯性后双桥退役，本条目即退役后的先例档案

### marks 轻量面：观测面与账本规模脱钩（2026-11-29）

- **Id:** multi-harness/marks-surface
- **Source:** ./docs/reqs/entries/F190.md＋plaza:wiki/orch/tmux-a-marker-fix-20261128.md
- **Chosen:** 轻消费方（tmux A 标）走 POST /marks——仅非终态任务两字段投影 {state, dispatcher_sid}，内存态过滤、零 events/messages 读
- **Alternatives:** 优化 /board view:full 全量视图；插件侧加大超时
- **Reason:** orch 编排单：「A 标（idle 会话有在飞派发的 tmux 覆盖标）因插件轮询 POST /board view:full（1389 任务/1.1MB/1.61s）超其 1s 超时全数失败而无声失效——fail-safe 清标回退纯 I。数据与判定逻辑均正常，病灶＝响应规模与账本线性耦合。正解＝agorad 轻量 marks 面（响应与账本规模脱钩）＋插件换用」
- **Tradeoff:** 新端点双代维护（v2/v3＋工具面三锚同扩）；响应形状与 view:full 的 tasks 行同形＝消费方 classifyAgora 零改动直吃
- **When to reuse:** 消费方只要小投影时按其真实字段集供面，勿复用全量渲染视图

## Strategies

### 容器配方要点（2026-11-29）

- **Id:** multi-harness/container-recipe
- **Source:** ./docs/reqs/entries/F182.md、F187.md、F189.md、F191.md
- **Problem:** 容器化 worker 同时满足网络、宿主权限、凭据零落盘、写域约束、git 面可达五约束
- **Approach:**
  - 镜像：node:24-slim＋python3（跑 ./agora_mcp.py）＋git（F187 并入 apt 行）＋bwrap（dsh 沙箱档位）/ripgrep（pi grep 后端）＋procps
  - 运行：--network=host（GLM 代理与 agorad 均 127.0.0.1）；-u 宿主 UID（git 无 dubious-ownership）；--init（tini 转发 SIGTERM 防孤儿容器，F189 B 册教训）
  - worker home 每任务独立落 env 内（.dsh-worker-home/.pi-worker-home 随 env 回收）
  - 凭据零落盘（pi 探针意外发现⑥）：「凭据注入路径：apiKey 解析序 runtime --api-key > auth.json > models.json(env 插值) > provider env——「models.json 固定引 ${GLM_API_KEY}＋进程 env 注入」可零落盘」；GLM key 只经 docker -e 进程 env＋收尾 grep 守卫
  - 挂载：仓只读 /work/repo；AGORA_HOME 只读（信任锚保护）；任务 worktree＝/work/task-env（cwd＝写闸判定根）；主仓 .git 同绝对路径 rw 挂载（_gitdir_mount 防投毒校验 fail-closed）——生产 done 路径（容器内自主 commit→锚→done）
  - pi-home 穿透防护（F191 W-1 关键补丁）：「pi-home 落 env 内即经 /work/task-env 路径可写（与 /work/pi-home ro 挂载同 inode，ro 钉死被穿透），逐次重播种使毒 models.json 不跨 spawn 存活（新 spawn 前必被覆写）」＋四件 ro 钉死（models.json/settings.json/mcp.json/extensions/）
  - e2e 仓根避开 /tmp——shim B3 TMP_ROOT 豁免面会让写闸判定失真；生产 env 在 repo 同级天然满足
- **When to reuse:** 任何 LLM agent 容器化 worker 形态（dsh/pi 双实证可抄）

### RPC 指挥纪律（stdio JSONL，dsh/pi 同面）（2026-11-29）

- **Id:** multi-harness/rpc-discipline
- **Source:** plaza:wiki/probe/pi-runtime-probe.md＋./docs/reqs/entries/F191.md
- 切帧（pi 探针意外发现⑤）：「RPC 帧严格 LF JSONL；Node readline 会在 U+2028/U+2029 误分帧（JSON 字符串合法字符）——agorad access/pi.py 必须按字节 LF 切帧」；F191 坑位补：「pi RPC 帧读取禁用 read(n)——BufferedReader 攒满才返回，交互式 RPC 卡帧」
- 半可信应答定式（dsh W2＝pi B 册同款）：命令携自增 int id 按 response.id 配对；非整型/bool id 忽略；success data 非 dict 归 None；单帧异常只丢帧不杀读线程
- busy 期注入：pi 1.7.0 流式期 prompt 直拒——按 get_state.isStreaming 分流 steer；idle 唤醒＝prompt（P5 实证）
- inject_silent 无免唤醒面（双侧 SDK 同）：低频 note digest 以一次 turn 代价落上下文（F184/F191 有据偏离注记），根治待上游开面

### pi 工具面显式定形（codemode 嵌套规避）（2026-11-29）

- **Id:** multi-harness/pi-tool-exposure
- **Source:** plaza:wiki/probe/pi-runtime-probe.md 意外发现①
- pi 探针：「pi 1.7.0 默认 MCP 工具不进模型工具表；挂 MCP server 自动启用 codemode（JS 编排工具），模型以 tools.mcp__echo__echo(...) 嵌套调用；嵌套调用仍以真实工具名触发 tool_call 钩子（toolCallId /1 后缀＋parentToolCallId）——附牌机制覆盖嵌套（好消息）；要求直调需 --tools mcp__echo__echo 或 mcp.json toolExposure——适配须显式定工具面形状」
- F189 落地：toolExposure {"*":"direct"}（V5 实证模型直调）＋附牌过滤三层（前缀快筛＋归属精确回查＋project_trust 恒拒）
- 同坑他面：钩子对 codemode 外层调用也触发——附牌过滤须按 toolName 精确匹配，防编排壳多计一次

## Bug Experience

### out_of_band 报告 wiki 路径双写（2026-11-28）

- **Id:** multi-harness/out-of-band-wiki-path
- **Source:** plaza:wiki/tasks/ag-46c573.md、ag-d585bf.md＋plaza:wiki/reported.md 2026-11-26 事故行
- **Symptom:** F181 报告页落 plaza:wiki/wiki/probe/dsh-runtime-probe.md（叠两层）；同根因早前把 reported.md 账面 25 行压成 2 行
- **Root cause:** 「wiki_write 的 path 以 wiki 根为基，传 wiki/… 会叠两层」（reported.md 事故行）——F181 任务页按直觉传了 wiki/ 前缀
- **Fix:** 后续单纠正——「path 参数直接传 probe/pi-runtime-probe.md（勿带 wiki/ 前缀，F181 曾路径双写）」（F185 任务页）
- **Prevention:** out_of_band 交付的 wiki_write path 与 done body 一律传相对 wiki 根的裸路径（不带 wiki/ 前缀）

### A 标饿死＝观测面选错（2026-11-28）

- **Id:** multi-harness/marker-starvation
- **Source:** plaza:wiki/orch/tmux-a-marker-fix-20261128.md＋./docs/reqs/entries/F190.md
- **Symptom:** tmux A 标无声失效（fail-safe 清标回退纯 I）——数据与判定逻辑均正常
- **Root cause:** 消费方只要两字段却消费全量渲染视图——响应规模与账本线性耦合（1389 任务/1.1MB/1.61s 超插件 1s 超时）
- **Fix:** F190 marks 面＋ag-097794 插件换用（pollAgora 换端点、语义面零改动）两单收口
- **Prevention:** 观测面按消费方最小字段集设计；fail-safe 静默回退是无声失效温床——降级路径须带可观测信号

### docs/reqs 尾追加竞速（F193 结构解）（2026-11-29）

- **Id:** multi-harness/reqs-tail-append-race
- **Source:** ./docs/reqs/entries/F193.md
- **Symptom:** F176/F187 两单各在 opencode-agora.md 文件尾追加条目，合并即冲突（三役两撞）
- **Root cause:** 单文件尾追加＝同仓并行任务必然对撞点
- **Fix:** 条目一文件一号（./docs/reqs/entries/F<n>.md，文件名承载号）＋机器生成索引（python3 reqs_index.py regen）——并行追加按文件三分不再竞速
- **Prevention:** 派发纪律（plaza:wiki/orch/backlog-batch-1-20261129.md）：「纪律：同仓提交型任务严格串行（docs/reqs 尾追加竞速三役两撞教训）；out_of_band 零提交分析单可并行（F181/F185 先例）」

### residue 确认门（worker 经 shell 写 reqs）（2026-11-29）

- **Id:** multi-harness/reqs-residue-gate
- **Source:** ./docs/reqs/entries/F193.md
- 事实（F193 裁定⑤）：「worker 写 reqs 走 shell 面的 residue 确认门流程不变（req-gate 门与 .omo 记录面零涉）」
- 语义：评审环把未经会话 edit/write 观察到的改动（含 shell 途径）归 residue(report-only)——只记录上报、确认归属后才可处理（跨仓定式，详见 ~/.dotfiles/docs/agents/knowledge/modules/review-loop.md）
- **Prevention:** worker 经 shell/heredoc 落 reqs 条目后，评审环按 residue 确认门收口，勿绕、勿自动修复

### dsh 本机无 sandbox 后端（探针风险面）（2026-11-28）

- **Id:** multi-harness/dsh-no-sandbox
- **Source:** plaza:wiki/wiki/probe/dsh-runtime-probe.md 意外发现1
- dsh 探针：「**本机无 sandbox 后端**（bwrap/Landlock 均缺）：confined bash 直接拒跑（fail-closed），升档需审批通道。DSH worker 落本机需装 bwrap 或钉 danger-full-access+never。」
- **Fix:** 容器配方把 bwrap 装进镜像（容器内 root 免宿主 sudo）
- **Prevention:** 宿主直跑 dsh worker 前先核 bwrap 在位；缺则钉 danger-full-access+never

### 附牌前缀抢注（F189 W-1 三层修复）（2026-11-28）

- **Id:** multi-harness/prefix-hijack
- **Source:** ./docs/reqs/entries/F189.md
- **Symptom:** 纯前缀过滤可被抢注服务器命中（工具名形如 mcp__agora__x__<tool>，C 册实证）
- **Root cause:** worker 可写面 mcp.json/extensions/ 可注册 mcp__agora 前缀同名面
- **Fix:** 三层——pi-home 四件 ro 钉死（物理封死）＋归属精确回查（工具定义 namespace 恰＝mcp__agora，未达注册面＝不附 fail-closed）＋project_trust 恒拒（任务 env 的 .pi 动态配置永不装载）
- **Prevention:** 前缀匹配后必须回查真实归属；worker 可写面上的配置文件一律不可信

### 宿主 ~/.agora-home 指针污染（冒烟坑位）（2026-11-28）

- **Id:** multi-harness/agora-home-pointer
- **Source:** ./docs/reqs/entries/F189.md 验收注记
- F189 坑位实录：「agora_mcp.py 启动桥（gt-32c051）会把解析出的 AGORA_HOME 写宿主 ~/.agora-home 指针——宿主直跑冒烟即污染该指针（清 env 的 env_config 回落读指针，tests/test_main.py test_home_defaults_to_plaza 随之假红，本任务实证：冒烟后 1 failed、指针还原真值后 32 passed）」
- **Prevention:** 宿主直跑冒烟收尾核对还原 ~/.agora-home；容器面天然免疫（HOME 落挂载内随回合回收）

### 注册区伪造残留（F187 已知限制，F196 裁定接受）（2026-11-29）

- **Id:** multi-harness/registry-forgery-residual
- **Source:** ./docs/reqs/entries/F187.md＋plaza:wiki/probe/f187-residual-adjudication.md
- F187 已知限制：「同级他仓注册区伪造（需攻击者另持同父目录他任务仓 .git 写权＋知目标 env 路径）——根治＝dispatch 链路下传 project_dir 校验」
- F196 裁定（ag-d1ba2c out_of_band）：接受归 known-limitation——单用户信任模型无信任边界跨越（伪造自环 8 例实证）；条件触发＝出现多用户/跨仓互信/worker 隔离需求时立项 project_dir 精确绑定
- 防线基线：./tests/test_dsh_adapter.py 六形防投毒锚（同 inode 有界读/指针形校验/.git 命名祖先/落域拒/同级闸/注册区回指绑定，全程 fail-closed）

## Failed Approaches

- 弧线无整单级失败（十单均一次或经评审环内修复后 merged）；F179 前单（worker 僵死取消、F180 重立）属 wiki CAS 线非本弧，不录

## Open Questions

- F194（在飞）：core 跨运行时净化＋双桥退役——完成后「双桥先例」转过渡态档案，纯净判据有望从 grep 锚升级为运行时直载
- inject_silent 免唤醒面：待上游 SDK 开面（dsh agent.inject 封闭、pi RPC 无免唤醒输入面）
- F196 残留条件触发立项（见注册区伪造残留条）
