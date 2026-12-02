# Session lifecycle（会话生命周期：判僵三级分诊＋世代追踪＋陈旧 env 反噬族）

> Last updated: 2026-12-02
> 弧线归档（Req: F233，ag-510835）：2026-11-29/30 两天实战——从一次 opencode 服务重启长出的完整能力弧，F223/F230/F231/F232 四单全 merged。素材真源＝plaza `wiki/orch/dogfood-v3git-2026-11-29.md`（下称「狗粮页」）＋`./docs/reqs/entries/{F223,F230,F231,F232}.md`＋四张任务页（plaza view/tasks/{ag-863f85,ag-f2146f,ag-7ecd68,ag-ba7c22}）＋plaza state/messages。「」内文字为素材逐字引用，引文后括注来源；历史叙述照抄不演绎。实现层坑位（oc 适配器世代误杀闸/GAP0 覆盖论证/容器名探针）见 [multi-harness](multi-harness.md)，本页只管生命周期弧线机制。装机/启动模型侧（agorad systemd 双单元/守卫幂等）见 [installer](installer.md)。

## 一、机制层（判据直可复用）

### 1. 判僵三级分诊

worker 无响应时按三级分诊，各级判据、通道与归宿：

| 级 | 判据 | 通道 | 落地 |
|---|------|------|------|
| ①结构死 | 宿主级证据：oc 服务世代变更（service.json 身份对 `<id>/<pid>` 任一变）／dsh·pi 容器 exited | 秒级唤醒：tick 快道直落死会话处理＋dispatch 旁路放行重派 | F231 |
| ②结构活 | env 工作区 mtime（含目录）∪ oc 会话尾条 time.created，任一在 stale 窗内 | 不扰：不入僵态候选 | F232 |
| ③静默 | 同世代两信号俱老 | 既有梯子（F160）：20min 边→nudge→退避→重派 | 不动（深潜保护） |

- 用户策略原文（F231 entries 背景段）：「①结构死＝宿主级证据（服务世代变更/容器 exited）→秒级唤醒；②静默（同世代没动静）→现有梯子不动（深潜保护，F15 教训）；③探测不可达→免判不动。」
- 次序不可倒（F232 entries 裁定原文）：「它治「死了不知道」本条治「活着被冤枉」——同枚硬币两面：确认死快道在前、结构活门在后，互不短路」
- 懒加载记录不算活（F231 entries）：「oc 探活把「会话记录存在」当活（记录在新服务进程里被懒加载，v2.4.3 实证 service.json 无 started 键、有 id/pid 身份对）」

### 2. 世代追踪（判死零误判证据）

- Task 行记 `worker_gen`（dispatch/reinject 记账，create 后读），tick 比对当前世代，失配＝确认死
- 零误判证据（F231 任务页 goal 逐字）：「tick 比对当前世代，失配＝确认死（零误判：重启前会话物理不可能存活）」——会话物理不可存活是结构性事实，不依赖任何「看起来没动静」的启发式
- 维护约束（实现细则见 multi-harness 页）：改写 worker_sid 的写者连带维护 worker_gen；读取与绑定点核验防误杀

### 3. env＞指针＞缺省发现链与陈旧 env 反噬族（四杀同根）

- 发现链（改名计划页 §1 逐字）：「agora-plugin/core/ 发现链缺省（lift/cred：env＞指针＞缺省第三级）」——env 最高优先是把双刃剑：配置灵活，但**长寿命进程烙旧 env 时一切组件跟着错**
- 迁移期铁律（改名计划页 runbook ⑥ 逐字）：「environment.AGORA_HOME → /home/guangbin/.agents-agora-plaza    # ⚠ env 优先级高于指针——必与 mv 同窗改」；风险表同根：「live 配置 AGORA_HOME env 高于指针（漏改＝MCP 断连指向旧路径）」
- 四杀同根＝会话 shell 环境的陈旧 AGORA_HOME（进程活得比配置迁移久），弹道见判例 §四杀弹道
- 根治口径（狗粮页逐字）：「陈旧 env 族四杀的根治仍＝会话重启（新进程新配置 env）」——不是修链接、不是删空壳，是新进程

### 4. 判僵时钟选源教训（服务调用时刻≠工作时刻）

- 病根（狗粮页 Day 1 补逐字）：「v3 判僵只看 last_seen（worker 调服务时刻），埋头干活中段时钟停走必然误触；v2 F15「env 文件活性＝活」补丁在 F144 平移时遗漏。」
- 正确时钟：worker 的**工作面**时间——env 文件 mtime（干活必写盘）与 oc 会话尾条（换消息必留痕）；last_seen 只是服务调用面，两者可以长时间不相交（长测试/评审环期间）
- 平移漏网为什么发生（狗粮页补丁审计逐字）：「127 件 v2 补丁抽核——漏网 2 件均属「健康时序/升级内容」盲区族（差分器 7 场景不覆盖）：F15（F232 在途）＋F52（拍人摘要带 oc.last_message——今天 6 例误报的全靠手动取证才敢判放任）。裁定：F52 并入 F232（同文件同族……）」——大迁移的差分器场景没覆盖「健康时序」族，补丁审计要按族清点不是按件
- F52 拍人富化的价值：失控正文带末次活动证据（尾条 type＋工具名＋距今秒＋env 最近写入读数），「升级消息自带 worker 在干嘛的证据，派发方一眼判放任」（F232 entries）

## 二、判例（逐字引证据）

### 1. 四杀弹道（陈旧 env 因果链）

族谱终账原文（狗粮页终章）：「四杀（env 反噬分脑/CLI 双杀/MCP 牌窗/链接复活）＋八误报（全手动取证）＋40min 慢恢复——三张单（F223 收割/F231 判死快道/F232 判活融合）＋F230 壳容错全数落地。此后：服务重启杀 worker＝秒级自愈；深潜干活＝不再误报；误报若现＝自带证据一眼判。」

| 杀 | 弹道（照抄） | 处置 |
|---|---|---|
| install 分脑（env 反噬分脑） | 「本会话 shell 环境带陈旧 AGORA_HOME env，install 期间在旧路径引导出 1.1M 空壳 plaza（分脑窗口）」（狗粮页踩坑⑥） | 「删空壳＋建过渡符号链接（旧名→新名，本会话等陈旧 env 进程经链接解析真身）＋env -u 重装」 |
| CLI 双杀 | 仅见于终账枚举，独立弹道叙述未录于狗粮页正文——机制同根（陈旧 env 解析旧路径），照抄不演绎 | 同族同根处置 |
| MCP 牌窗 | 「MCP 壳在空壳窗口期一次 401——重试即愈（per-call 牌读取，无持久污染）」（狗粮页踩坑⑦） | per-call 牌读取天然自愈，无持久污染 |
| 链接复活 | 「遗留三件：……②过渡符号链接在会话重启后移除」（狗粮页迁移实录）＋「旧路径链接未复活（F228 收口后核验）」（狗粮页终章）；兼容 symlink 系「ag-4d1cf9 会话为解写闸死锁」所建，「根修复＝opencode service restart；重启后应移除该 symlink……重启前任何 worker 会话的 MCP 附牌面仍依赖此 symlink」（跨会话记忆，tmux-opencode-sessions 项目 2026-11-29） | 重启后移除；重启前勿拆（worker 附牌面仍依赖） |

同根判据：四杀全部源于**进程寿命＞配置迁移窗**——shell/serve 进程 env 烙旧路径，任凭指针/配置/仓全部迁新，它们仍解析旧路径。分脑、401、symlink 都是同一根的表征。

### 2. 八误报的取证法（误报判据，F232 落地前的手动三查）

误报清单口径（F232 任务页 goal 逐字）：「今天 6 例误报（F205/F206/F213/F225/F226/F231——取证时全部有 env 文件活性或活进程）」＋F227 启动窗 1 例＋F232 自身 1 例＝族谱终账「八误报（全手动取证）」。

F232 落地前判放任的三查（每查都有判例在案）：

1. **查进程**：「F227 查僵第 1 次升级＝启动窗误报（worker 开工 note 迟于 20min 阈值；核实时 last_seen 19s/running/pytest 在跑）——放任自解。」（狗粮页）
2. **查 env 活性**：「取证时全部有 env 文件活性或活进程」（F232 任务页 goal）；「v2 F15「env 文件活性＝活」补丁在 F144 平移时遗漏」（狗粮页）
3. **查信箱**：nudge 自检回信判在轨（F70 面）——见下例

### 3. 40min 慢恢复时序图（F231 的立项现场）

事故⑥原文（狗粮页 Day 1 逐字）：「opencode serve 重启 → 全部会话死（架构必然）→ F230 worker 走了 40min 慢恢复（静默边→死投 nudge→退避→梯子终自重派收编 ce7fa4e）＋health tick reinject 未触发（探活把「记录存在」当活）＋手动重派被 F28 busy 闸拒（state 判定不看死活）——三重发现。」

```
T+0       opencode serve 重启 → 全部会话死（架构必然）
T+~20min  静默边到，health tick 入候选
          ├ nudge 死投（会话已死，自检永无回应）
          ├ health tick reinject 未触发（探活把「记录存在」当活——懒加载记录）
          └ 手动重派被 F28 busy 闸拒（state 判定不看死活）
T+~40min  F160 梯子退避耗尽 → 终自重派收编（ce7fa4e）
```

三重发现＝三条救援通道全部失效（reinject 误判活/手动重派被闸/只剩梯子慢通道），F231 逐面修复：判死探针修 reinject、dispatch 旁路修 F28 闸、tick 快道免梯子。慢通道根因（F231 任务页 goal 逐字）：「因为系统区分不了「深潜安静」和「结构死」，统一走保守慢通道。」

### 4. F232 自被误报的闭环讽刺例

判僵治误报的单自身被误报——升级与自检回信两段照抄：

- 升级（plaza state/messages/00000209.md）：「失控[stalled] 任务ag-ba7c22：在飞超 20min 无活动（僵态候选），请人工关注；状态 dispatched，worker=ses_dd5c243c9ffeHRD24tEhh2hPme，dispatcher=ses_ddd31091effes5djhpRGHarpvj，连败 0，第 1 次升级」
- 自检回信（plaza state/messages/00000210.md）：「注：本 nudge 即本任务病灶现场——worker 埋头跑长测试/评审期间不碰服务、last_seen 停走，而 env 文件活性充足（多轮编辑在案）；F232 落地后此型误报不再触发。」

判读：worker 正在跑「等终版全量回归（/tmp/opencode/f232-final.log）＋终闸三分册 A/B/C 评审回流」（同消息前文）——恰是判僵时钟选源教训的活标本；此例同时验证了三查之信箱查（nudge 回信即判放任）。

### 5. 配套单判例

- F223 收割（三事故同根）：「task_dispatch 重派与 cancel 只作废旧凭据（delete_credential＋secret 双删），**不终止旧 worker 会话进程**——旧会话继续写 env 工作区。」三实证（F223 entries 逐字）：「F211 交付物被旧会话抢救性续写、F217 收敛双写、F213 楔死提交（旧会话 vi/git 事务与回收对撞）。」——收割面是服务重启预案的前置依赖
- F230 壳冷启动（时序竞态）：「实证 2026-11-30 06:13 本机 opencode.log「failed to list MCP tools server=agora 服务不可达（v3 tools）: Connection refused」，数秒后 daemon 健康在服但壳已放弃。」（F230 entries）——「数秒后……但壳已放弃」＝一次性快速失败吞掉整个自愈窗；修法＝自 lift 恰一次＋3 次退避重试＋重试期间不抛错不退出

## 三、复用点

### 1. 下次「服务重启/升级」预案清单

- 重启前看板清零（改名计划页 §3 逐字）：「前置自检：board 在飞=0」——worker 会全灭；在飞任务归宿＝下条判据（判死面在位＝秒级自愈，缺位＝慢恢复或人工收尸——F231 前旧口径）
- 先确认收割面/判死面已部署：F223 收割（重派/取消杀旧进程）与 F231 判死快道（世代失配秒救）在位，重启才等于「秒级自愈」而非「40min×N 慢恢复」
- install 换血口诀（狗粮页事故⑤逐字）：「install.sh「只停自拉实例」语义下，**插件拉起的 daemon 会活过 install**……须手动 kill（service.json 取 pid 勿 pgrep——命令行自匹配坑）＋MCP 调用触发 lift 才换血」
- 升级后以一个真实任务走全链实证新载荷（服务自证）——「重启后以一个真实任务的 gate 轮做实证（零外助物化＝新代码生效）」（跨会话经验·HXNativeApp 部署序，2026-11-01）
- serve 无 systemd 单元（agorad 有）——服务重启目前是人工动作，重启即演习本页预案

### 2. 下次误报的 30 秒判法

- F232 已部署（2026-11-30 起）：升级正文自带末次活动证据——「派发方一眼判放任」（F232 entries），先读失控正文里的「尾条 type＋工具名＋距今秒＋env 最近写入读数」再决定取证
- 证据不足或信号缺席（探面降级省略）：回落三查——进程（oc 会话状态面 running/last_seen——F227 判例取证面；勿 pgrep：argv 不含 env 路径恒空手，进程识别唯一可靠面＝/proc environ 按 worker_sid 精确匹配〔F223 裁定②〕）/env 活性（env 目录树最新 mtime）/信箱（nudge 回信）；三查任一命中即放任
- 误报不放任的对称风险：确认死走 F231 快道秒重派，勿等梯子

### 3. 判僵改动须带防退化锚（深潜保护）

- 任何判僵改动必须保②静默梯子原语义——F231 任务页 goal 验收锚原文：「负路径（同世代静默→梯子不变防退化锚；深潜 worker 拒派保护不变）」
- F232 边界自持（entries 逐字）：「不改 20min 阈值；不改 F160 梯子语义；不改 F231 判死语义」——三单互为边界，动一个先核另外两个
- 新增任何「会落会话消息」的活性信号前，先重证退避首档覆盖论证（multi-harness 页 structural-alive-gate 坑位②）——防自 nudge 致聋梯子

## See also

- [multi-harness](multi-harness.md)——判死探针路由/结构活门的实现层坑位（oc 世代误杀闸、GAP0 覆盖论证、容器确定性名）
- 狗粮页（plaza wiki/orch/dogfood-v3git-2026-11-29.md）——本页素材真源
- F223/F230/F231/F232 entries——四单裁定全文

### 5. zombie 梯子到顶残值保底（F239，2026-12-02）

- **Id:** session-lifecycle/f239-zombie-salvage-anchor
- **Source:** 612b607（ag-1fdd9d）＋./docs/reqs/entries/F239.md
- 缺口：F235 取消保底只锚 done commit——worker 干完未发 done（task.commit 缺席）时僵死弃单，人事后 cancel→env 回收级联删分支→残值悬空丢失（ag-f9fa17 同款）；2026-12-01 三单（F219/220/236）靠人工记忆 cherry-pick 抢救
- 机制：_zombie_scan 达限升级位升级前 salvage_probe（git log base..HEAD，fail-open F54）→count>0 复用 rescue_ref 锚主仓＋salvage_anchor 审计＋escalate note 残值行（count/ref/head7/subjects≤3）
- 边界：锚定败不附行（不虚报已锚定）；subject 按不可信拍平（含全角分号 scrub 防拆行注入）；note 位于 raw 前服务权威位
- 已知有意限制（B 册候选）：zombie 锚与 F235 cancel 锚共用 refs/agora/rescue/<tid>，后写覆盖先写——恢复语义时先查审计行 salvage_anchor 与 cancel rescue_ref 时间序
- 配套教训（门端环境不对称）：AGORA_MAIL_TERMINAL＝F237 旋钮烙在 agorad 服务 env，门端 verify 继承而 worker 本地 env 看不见——「本地绿门端红」类失败先查服务端 agorad.env 环境变量泄漏；修法＝测试类 setUp 钉缺省（mock.patch.dict，同 test_v3_mail :629/:639 惯例），不改产品迁就环境
