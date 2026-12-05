# opencode-agora 需求

- 日期：2026-10-26　状态：已批准（用户 2026-10-26）
- 前身：`docs/reqs/agora-v2.md`（v1 概念基底稿）已废弃删除——本稿为 greenfield 重写
- 约定：实现与测试携带 `Req: F<n>` 锚；验收标准均为可执行判据

## 1. 问题定义

一个开发者 + 多个 AI agent，单机并行开发多个 git 项目。四个痛点：

1. agent 直接改主检出——工作区污染、改动无隔离
2. 跨项目任务没有编排——谁在干什么、干到哪了，说不清
3. 派出去的 agent 是黑盒——失联、卡死、跑飞，靠人肉发现
4. 人↔agent、agent↔agent 没有实时沟通通道

**opencode-agora = opencode v2 上的多 agent 委托协作层**：强制隔离、全程留痕、双向实时、自愈。

## 2. 用户与角色

单机、单人类用户。

| 角色 | 定义 |
|---|---|
| 人 | 唯一决策者，经 opencode 主会话驱动一切 |
| dispatcher | 主会话（或其派生会话）作为执行臂，可派发任务 |
| worker | 被派发的会话，只在专属隔离环境中干活 |

**自主度（用户 2026-10-26 裁定）：全自主委托**——人只说目标、过程不介入、回头只看结果。推论：派发无确认门；**verify 绿即自动合并**（不等人点头）。**失败分两层（2026-10-26 顶层确认）**：自愈层（链自己救回来的）静默、仅在汇总呈现；失控层（blocked 及一切升级性事件）**当时实时拍人**，且照样进汇总——通知是失控子集的实时副本，汇总是全集。

**人中止权（2026-10-26 顶层确认）**：人可随时中止任一在飞派发链（级联其下级）；中止属决策级动作，不构成过程介入。

已知的风险转移（用户知情接受）：无人把关后，**verify 命令是唯一质量闸**；兜底 = F7 原子回滚 + F8 完整审计。

## 3. 核心场景（验收以此为纲）

| 场景 | 一句话 |
|---|---|
| S1 单仓委托 | "修 X" → 建任务+隔离环境+派发 → 干活 → verify → 自动合并 |
| S2 跨仓委托 | 任务跨两仓 → 按依赖顺序各自派发（前仓合并后后仓再跑），链上可见 |
| S3 过程沟通 | worker 发现歧义 → 实时问 → 实时答 → 继续，不挂起 |
| S4 失联自愈 | worker 卡死 / 任一服务重启 → 链上自动发现、恢复或上报 |
| S5 强制兜底 | 任何会话绕过直改仓库 → 拦下并引导正道 |
| S6 回看结果 | 人回来一句"进展如何" → 已合并/在飞/失败/阻塞/已取消 一目了然 |

## 4. 功能需求

（本段条目已迁 entries/——指针见文末生成段）

## 5. 非功能需求

- 单机、零第三方依赖（服务与 MCP：Python 3 stdlib；插件：TS on Bun）
- opencode 服务 / agorad 任意重启不丢链；两进程互为看护互不纠缠
- 工具钩子拦截开销 <100ms
- 权威状态文件人类可读（JSON）
- 护栏硬边界：链深、并发配额、（builder 定）单委托预算

## 6. 非目标与反需求

非目标：多机同步、多用户、Web 管理界面、通用消息中间件、opencode 之外运行时、人动手逃生门、会话外通知通道（v2 注入主会话即视为拍到，待摩擦实证再议）。

反需求（出现即失败）：状态靠事件重放推导；cron/全局看门狗巡检；可绕过的强制；ack 类传输层协议；删除任务记录（只许 cancel/closed）；stalled 自动处置（"僵"由人或上级判断）。

> **决策记录**：会话外通知通道开僵态邮件例外（2026-10-28 用户裁定，opt-in 配置，未配置零行为变化）。

## 7. 退役（无迁移）

v2 全新开发，无数据迁移：任务状态从零开始。`~/plaza` wiki 知识层保留沿用；v1 的 `log/`、`board/` 原地归档不再增长。v1 的 22 个 bash 脚本、notify 桥、HTTP 只读窗口（由服务 `/view` 承接其职责）、4321 行旧 smoke 套件全部退役。

（本段条目已迁 entries/——指针见文末生成段）

<!-- reqs-entries-index begin（生成段：python3 reqs_index.py regen 维护，勿手改；条目真源＝docs/reqs/entries/） -->
- F1 强制隔离执行（S5） → entries/F1.md
- F2 任务登记（S6） → entries/F2.md
- F3 派发与链（缺省链深 5 与嵌套边界被 F41 替代；并发配额全局口径被 F45 替代） → entries/F3.md
- F4 双向实时消息（S3） → entries/F4.md
- F5 自上而下健康检查（S4） → entries/F5.md
- F6 崩溃恢复（S4） → entries/F6.md
- F7 验证门与自动合并（S1） → entries/F7.md
- F8 审计留痕 → entries/F8.md
- F10 结果报告（S6） → entries/F10.md
- F11 中止派发链（承接 §2 人中止权） → entries/F11.md
- F12 启用域（2026-10-27 用户裁定） → entries/F12.md
- F13 参数契约硬化（2026-10-28） → entries/F13.md
- F14 agora wait 阻塞谓词（2026-10-28；缺省超时 1800 被 F61 替代） → entries/F14.md
- F15 env 活性进观测与僵态判据（2026-10-28） → entries/F15.md
- F16 sid 血统——dispatcher 换号链边连续（2026-10-28） → entries/F16.md
- F17 hook 无凭据拒因指路 check_mail（2026-10-28；文案形态被 F26 替代） → entries/F17.md
- F18 插件侧 worker PATH 注入（2026-10-28，gt-26c027） → entries/F18.md
- F19 worker 牌换号自愈——活动任务漂移即改绑（2026-10-28） → entries/F19.md
- F20 账本尾读＋有界瘦身（2026-10-28，gt-a02ab1） → entries/F20.md
- F21 dispatcher 侧换号改绑——post 非链边死号自愈（2026-10-28，gt-31ecee） → entries/F21.md
- F22 同仓协作面——repo_board＋peer 留言（2026-10-28，gt-5ba70a 用户裁定） → entries/F22.md
- F23 verify 流程加固——建单原子登记＋派发硬闸（2026-10-28，gt-54d5fc；correct 剧本产物） → entries/F23.md
- F24 任务 id 前缀 task-＋历史 gt- 终身双兼容（2026-10-29，gt-99ae7b 用户裁定） → entries/F24.md
- F24 worktree 环境名去重 task 字面量（2026-10-29，task-5c520c） → entries/F24-2.md
- F25 worker 凭据周期重注入自愈（2026-10-29，task-4d9fff） → entries/F25.md
- F26 hook 拒因分流＋wrong-door 副本换算＋BOOT 副本行（2026-10-29，task-fb8b01） → entries/F26.md
- F27 macOS 兼容——setsid 去硬依赖＋lift detached 拉起＋平台口径如实（2026-10-29，用户裁定"做"） → entries/F27.md
- F27 拉取闭合加固：attach 分流＋readish 拉取＋拒因枚举＋等价性结论（2026-10-29，task-f151ab） → entries/F27-2.md
- F27 写面 not_worker 路由：root 死条文收殓（2026-10-29，task-305aff） → entries/F27-3.md
- F28 cancel 忙碌闸＋agora status 三态判读（2026-10-29，task-7f4cfe） → entries/F28.md
- F29 任务 id 生成前缀 ag-——task 字面量退役（2026-10-29，task-de9871 用户裁定） → entries/F29.md
- F30 嵌套派发完整闭环＋after 失败／主动取消分义（2026-10-29，用户裁定） → entries/F30.md
- F31 PyPI 分发——pipx 一条链完整安装（2026-10-30，用户裁定"打进去"） → entries/F31.md
- F32 门环境消毒＋凭据半条缓存拉取放宽（2026-10-30，用户裁定"都修"） → entries/F32.md
- F32 门内自动 rebase——同仓并行 non-ff 干净同步（2026-10-30，用户裁定） → entries/F32-2.md
- F32 令牌/易失件落盘权限——write_ephemeral 建 tmp 即 0600（2026-10-30，安全评审收尾，裁定记录 ag-20898a 消息 649） → entries/F32-3.md
- F33 agora 闸豁免面收编 req-gate 门记录目录（2026-10-30，ag-deef8f） → entries/F33.md
- F34 req 编号服务端发放——并行撞号根治（2026-10-30，ag-76ad62） → entries/F34.md
- F35 门干净检查未跟踪名册——.git/info/exclude 机制化（2026-11-01，用户裁定） → entries/F35.md
- F36 verify 超时软硬双顶——软顶拍不杀、硬顶杀＋超时路由派发方（2026-11-01，用户裁定） → entries/F36.md
- F37 收回 worker 验收授权——全局角色判定＋子任务继承（2026-11-01，用户裁定；W-3，review-loop R1 证据 20261101-1716-e69a8bb7 C 册） → entries/F37.md
- F38 R1 修复批次二——门记录豁免位置约束＋after 环治理＋push 进程组杀（2026-11-01，ag-84946d；review-loop R1 证据 20261101-1716-e69a8bb7 裁决 W-1/W-2/F-1 修＋F-PROC-1 测试补齐） → entries/F38.md
- F39 ag-0d2daa 检出供给与服务侧 push 行为族（收编，2026-11-01，R1 评审 S1） → entries/F39.md
- F40 backlog triage 系列（收编，2026-11-01，R1 评审 S2） → entries/F40.md
- F41 派发保险丝校准——链深 3、配额 6、叶子层收回嵌套派发权（2026-11-02，用户裁定） → entries/F41.md
- F42 消息分级批量注入——note 聚合 digest 免通知投递（收编，2026-11-03，主树累计评审 H-3，de528b7） → entries/F42.md
- F43 凭据不进上下文——worker 牌落盘＋指针注入（2026-11-02，用户裁定） → entries/F43.md
- F44 任务页「关联」段——父/子/after 链与近 8 事件摘要（收编，2026-11-03，主树累计评审 H-4，bba9720） → entries/F44.md
- F45 广度按主会话分池——配额池从全局改按血统（2026-11-02，用户裁定） → entries/F45.md
- F48 board 数据面 N+1 根治——full view 单调用＋懒 detail（2026-11-03，ag-87612e 实测） → entries/F48.md
- F50 跨仓交付编排纪律——不改 gate，纯文档（2026-11-04，用户裁定；来源 wiki/orch/agorad-improvement-20261104.md 改进 1；实证 ag-f9137c 三连 reopen） → entries/F50.md
- F51 verify 任务级预算——timeout 随 verify 字典（2026-11-04，用户裁定；来源 wiki/orch/agorad-improvement-20261104.md 改进 2；超时双顶语义沿用 F36） → entries/F51.md
- F52 stalled 拍人附末次活动摘要（2026-11-04，用户裁定；来源 wiki/orch/agorad-improvement-20261104.md 改进 3） → entries/F52.md
- F53 派发上下文留痕——wiki/why/<tid>.md 按需锚定（2026-11-04，用户裁定；主会话追溯/复用两场景讨论） → entries/F53.md
- F54 验证中间态两边会话可见——门启动拍＋board 投影（2026-11-05，用户裁定「验证中间态两边会话可见」） → entries/F54.md
- F55 任务级 worker 模型字段——model 逐回合携带（2026-11-06，用户裁定「Router 轻 Worker 按任务复杂度分档」；分拣口径被 F74 替代） → entries/F55.md
- F56 doctor 挂待选模型清单——models() 归一（2026-11-06，用户裁定「派发方需知候选模型」） → entries/F56.md
- F57 任务经济性采集——done 附 usage＋board 按 model 分桶（2026-11-07，用户裁定「F55 分拣需数据校准面」） → entries/F57.md
- F59 卡住证据包——stalled 拍人附证据＋需求草稿页（2026-11-07，用户裁定「派发方判死因缺证据」） → entries/F59.md
- F60 merged 沉淀提示＋worker 经验记稿合同——结论沉淀断链接通（2026-11-07，用户裁定「worker 稿只走 note 归集，公共记忆面不直写」） → entries/F60.md
- F61 agora wait 超时可外部定义＋缺省抬至 1 小时（2026-11-07，dispatcher 裁定；承接 ag-649620 评审②） → entries/F61.md
- F64 接口正交化收官：CLI dispatch/watch 一体化＋MCP sleep 改名＋board 判读字段（2026-11-07，dispatcher 裁定；承接 ag-649620 detached spawn 无唤醒裁定＋F61 超时定义） → entries/F64.md
- F70 stalled 自检提示——自动纠偏但不处置（2026-11-10，用户裁定「僵态自检提示有时能救回仍在生成的 worker」） → entries/F70.md
- F71 重派 env 不在盘自愈重建（2026-11-11，dispatcher 裁定；触发事故 ag-724152） → entries/F71.md
- F72 env 丢失任务一次性 env-gone 升级（2026-11-11，dispatcher 裁定；触发事故 ag-724152） → entries/F72.md
- F73 board 手动 worker 提示——p 内置自检＋P 自定义（2026-11-11，用户裁定「任意选中任务可手动提示」） → entries/F73.md
- F74 F55 分拣口径修正——机械档显式传 glm-5.3-flash（2026-11-11，用户裁定「opencode 默认会改变，写清楚用 glm-5.3-flash」） → entries/F74.md
- F75 CLI 派发错址自动修复与积压消息补交（2026-11-11，dispatcher 裁定；触发事故 ag-7a0f5a/ag-40a1fa） → entries/F75.md
- F76 stalled/env-gone 升级恢复消息通知（2026-11-11，gt-5bc312 勘误；触发事故 ag-acc22e 死锁） → entries/F76.md
- F77 board 手动立即拍僵——! 键 root 戳链（2026-11-11，用户裁定「不想等 20min 或未达阈值但看出该有人动」） → entries/F77.md
- F78 BOOT kind 纪律禁令化＋no-op 申报改走 question（2026-11-11，用户裁定；触发事故 ag-c25768） → entries/F78.md
- F79 原生 question 三分支——worker 拒＋主会话邮件联动＋BOOT 纪律行（2026-11-11，dispatcher 派发；触发事故 ag-f51f40） → entries/F79.md
- F80 派发方侧 no-op 申报文案统一 F78 口径（2026-11-11，用户裁定；停止条件裁定 ag-f951bd） → entries/F80.md
- F81 verify 命令死分类——命令死≠活差，死类唤醒派发方不弹 worker（2026-11-11，用户裁定；触发事故 ag-c49b21） → entries/F81.md
- F82 verify 死分类补 rc=2＋ENOENT 形态——覆盖 ag-c49b21 原始形态（2026-11-11，用户裁定「补」） → entries/F82.md
- F83 撞号改号双查缺口——repo_board 投影 req_id＋BOOT 纪律行（2026-11-11，用户裁定「修」；触发事故 ag-3136b4/ag-a8531f 同根因两起） → entries/F83.md
- F84 写闸目标越界——worker cwd 与 target 同在 env 才放行（2026-11-12，用户目标「稳定性、性能」） → entries/F84.md
- F85 task_dispatch 公共响应去密——不回传 worker token（2026-11-12，用户目标「稳定性、性能」） → entries/F85.md
- F86 凭据并发串行化——Auth 修改与 ephemeral 原子落盘（2026-11-12，用户目标「稳定性、性能」） → entries/F86.md
- F87 消息交付 inflight 语义——在线注入与 check_mail 不重复不丢失（2026-11-12，用户目标「稳定性、性能」） → entries/F87.md
- F88 满池重派不计自身——blocked/stalled 恢复不被配额锁死（2026-11-12，用户目标「稳定性、性能」） → entries/F88.md
- F89 接口字符串契约单点化——MCP deliverable＋HTTP 坏类型 400（2026-11-12，用户目标「稳定性、性能」） → entries/F89.md
- F90 仓库身份 realpath 归一——路径别名不裂仓（2026-11-12，用户目标「稳定性、性能」） → entries/F90.md
- F91 快照入口规范化——版本/坏行 fail-fast＋旧行补缺省（2026-11-12，用户目标「稳定性、性能」） → entries/F91.md
- F92 Store 消息/事件读缓存——热读零触盘（2026-11-12，用户目标「稳定性、性能」） → entries/F92.md
- F93 退役插件接口清理与全量收尾（2026-11-12，用户目标「稳定性、性能」） → entries/F93.md
- F94 建单钉死目标分支与 delivery 投影——交付目标不随主检出换支漂移（2026-11-12） → entries/F94.md
- F95 client_key 幂等建单——网络重试不重复建 worker（2026-11-12） → entries/F95.md
- F96 实例隔离与仓级交付锁——多实例同仓不互删、最终推进不竞速（2026-11-12） → entries/F96.md
- F97 根级未跟踪隐藏目录自动入名册——门干净检查同轮自愈（2026-11-12，用户裁定） → entries/F97.md
- F98 managed 远端优先交付——远端权威定基/锁内 ff 发布/交付终局契约（2026-11-12；已被 F108 取代——managed 一律本地权威，原文留档禁删） → entries/F98.md
- F99 verify 命令卫生——登记面静态闸＋quick 历史过滤＋doctor 审计（2026-11-12，ag-df192c 假红根治） → entries/F99.md
- F100 无origin本地权威交付与恢复——钉死本地定基/CAS ff-only 推进/崩溃收敛（2026-11-12） → entries/F100.md
- F101 external_branch 外部交付确认——handoff 驻留与 task_deliver 协议（2026-11-13） → entries/F101.md
- F102 多实例交付端到端证明与公共文档收尾（2026-11-13） → entries/F102.md
- F103 push_unconfirmed 终局分类——push 成功后复核探针不可得≠远端确认不含（2026-11-13） → entries/F103.md
- F104 agora CLI cancel 子命令——他池任务取消的 root 通道（2026-11-13） → entries/F104.md
- F105 external 交付假冲突自愈一次＋终局冲突清单——过期基点重读/重 fetch（2026-11-14） → entries/F105.md
- F106 已告知留痕——wiki/reported.md append-only 汇报账（2026-11-15，用户裁定；来源：Anthropic「Building always-on agents」对照——四类记忆第四类「已告知内容」无 durable 载体） → entries/F106.md
- F107 verify 门 base-red 探针（2026-11-15，已实施；三裁决＝用户 2026-11-15 裁定；探针死分类经 ag-d68faf 修订为 base 阶段判别红） → entries/F107.md
- F108 managed 一律本地权威——废除远端优先＋建单缺省父支取主检出当前分支（2026-11-16，用户裁定） → entries/F108.md
- F109 零网络交付栈——baseline/contains 恒本地＋legacy origin 推送面与 F98 远端原语整体移除（2026-11-17） → entries/F109.md
- F110 交付终局三修——non_ff 确认点 diverged 预判＋origin 未出版对账＋awaiting_external 超龄升级（2026-11-17） → entries/F110.md
- F111 评审锚绑定任务起点——`.review-base` 链根双件锚（2026-11-17） → entries/F111.md
- F112 门按仓分池——同仓串行、跨仓并行（2026-11-18） → entries/F112.md
- F113 版本指纹自检——载荷漂移告警（2026-11-18） → entries/F113.md
- F114 门审 review_cmd——评审执行权收归服务（2026-11-18） → entries/F114.md
- F115 看板派发会话分组层——board_tui 根层按会话分组（2026-11-18） → entries/F115.md
- F116 跨进程 gate 资源闸——repo 锁＋可配置全局并行数（2026-11-19） → entries/F116.md
- F121 unpublished 对账支持拆分/混合出版——hunk 级 patch-id 全覆盖（2026-11-19） → entries/F121.md
- F122 gate 全量执行产物与机械失败分型——artifact store＋failure taxonomy（2026-11-20） → entries/F122.md
- F123 verify/review 登记语法预检＋集成基座注入（2026-11-20） → entries/F123.md
- F124 task_wait 受控等待登记——运行中任务的 waiting_on 依赖（2026-11-20） → entries/F124.md
- F125 诊断通知引用优先与产物观测（2026-11-20） → entries/F125.md
- F126 项目级 verify 预算画像——verify-profiles.json 服务侧配置（2026-11-20） → entries/F126.md
- F127 board TUI 明细页状态僵死——明细永久缓存退役，三路取新（2026-11-20） → entries/F127.md
- F128 v2 契约表征基线——v3 重写 P0-T1 golden 与信封 fixture（2026-11-20） → entries/F128.md
- F129 worktree 落位校验——创建拦截＋存量巡检（2026-11-21，ag-cdc785） → entries/F129.md
- F130 verify_infra 宽限兜底——dispatcher 失效自动重排恰一次、再败 blocked（2026-11-23，ag-8c583e） → entries/F130.md
- F131 board TUI 两处交互缺口——L tail 持续跟随＋z/Z 会话块折叠（2026-11-23） → entries/F131.md
- F132 board TUI 键位调整——l 改 tail、Enter 专明细（2026-11-23，用户裁定） → entries/F132.md
- F133 board TUI L 键退役——l 专 tail（2026-11-23，用户裁定；取代 F132② 的「L 保留同义」） → entries/F133.md
- F134 v3 message/outbox 应用服务——P2-T7 receipt/cursor/lease（2026-11-20） → entries/F134.md
- F135 v3 task 应用服务——P3-T8 生命周期平移（2026-11-20） → entries/F135.md
- F136 v3 verify/review 门执行体——P3-T9a：探针/分类/双顶/门审/集成复跑/artifact/崩溃窗（2026-11-20） → entries/F136.md
- F137 v3 交付执行体——P3-T9b：ff-only/managed CAS/external/out_of_band/幻影守卫（2026-11-20） → entries/F137.md
- F138 v3 health/auth 应用服务——P3-T10：牌面/血统/换号绑定/判僵/升级拍人（2026-11-21） → entries/F138.md
- F139 v3 legacy 迁移器——P4-T11：快照/消息/事件/凭据/游标/配置（2026-11-21） → entries/F139.md
- F140 v3 切换/导出/备份 CLI——P4-T12：export/backup/migrate/switch/rollback（2026-11-21） → entries/F140.md
- F141 v3 v2 适配层——P1-T5：扁平↔nested/正名/响应形状/错误/时间五向翻译（2026-11-21） → entries/F141.md
- F142 v3 服务器组装与传输——P4-T13a：compose 装配＋/v3＋legacy 路由＋MCP 壳＋service.json（2026-11-21） → entries/F142.md
- F143 v2/v3 stub 等价 e2e 差分器——P4-T13b：同序列差分＋差异分类＋崩溃恢复＋信封三形态（2026-11-21） → entries/F143.md
- F144 v3 等价对齐修复——P4-T13c：board 明细全形状/worker reinject 重建/门车道审计/通知覆盖缺口（2026-11-21） → entries/F144.md
- F145 v3 timer 服务——P5-T14：契约/权限/寻址/扫描/触发事务/竞态/端点/观测（2026-11-21） → entries/F145.md
- F147 v3 GitStore Phase 0/1——Git 记账垂直切片：bare journal/UoW overlay＋CAS/幂等/重放校验/谓词白名单（2026-11-21） → entries/F147.md
- F149 GitStore Phase 1 后端差分——backend-neutral 测试基底＋SQLite-v3↔GitStore 严格差分（2026-11-21，ag-6aba70） → entries/F149.md
- F150 GitStore Phase 2 timer 仓库面——objects/timers 版本族＋九仓库方法＋TimerService Git 后端移植（2026-11-21，ag-e657e8） → entries/F150.md
- F151 GitStore Phase 2 凭据生命周期——secret 外置＋tombstone＋AuthService Git 后端移植（2026-11-21，ag-81636e） → entries/F151.md
- F155 GitStore Phase 3 V3Stack 后端选择与 Git 全栈生命周期（2026-11-21，ag-da5bd5） → entries/F155.md
- F156 GitStore Phase 3 legacy 迁移——v2 home 导入 Git 目标（2026-11-21，ag-76a7cf） → entries/F156.md
- F159 107 部署验证观察项修复——插件两形读牌＋缺 project_dir 跳钉支（2026-11-22，ag-f7e366） → entries/F159.md
- F160 僵死恢复梯子补全——自检产出锚＋nudge 后零产出自动重派兜底（2026-11-22，ag-3c4a56） → entries/F160.md
- F161 agora CLI 两形读牌残差收口——JSON 形非串/空 token 值带因拒（2026-11-23，ag-7dcc15） → entries/F161.md
- F162 v3 故障注入与差分设施——P0-T2 测试支撑库（2026-11-20） → entries/F162.md
- F163 v3 Contract Catalog——单源工具目录/DTO 校验/错误模型（2026-11-20） → entries/F163.md
- F164 v3 domain 层——实体、状态机与 DeliveryPolicy（2026-11-20） → entries/F164.md
- F165 v3 测试设施缺陷修复——T2b：tid 传导/GATE_HEALTH_KEYS 补全/usage 全键（2026-11-20） → entries/F165.md
- F166 v3 SQLite 存储 core——P2-T6 schema/UoW/仓库（2026-11-20） → entries/F166.md
- F167 v3 message_post 链边授权恢复——非 done/peer kind 跨链 400（2026-11-24，ag-1b9ba3） → entries/F167.md
- F168 board_tui 轮询自愈——daemon 重启换端口不僵死（2026-11-24，ag-73b881） → entries/F168.md
- F170 board_tui tail 取数面重做——session_part 主读＋内联兜底＋时间前缀（2026-11-24，用户裁定） → entries/F170.md
- F171 终态邮件人话化——邮件面单飞渲染（2026-11-24，ag-00d26c） → entries/F171.md
- F172 BOOT peer 写法引导＋dispatcher 账本检索纪律（2026-11-26，用户裁定） → entries/F172.md
- F173 peer 留言类型化＋认领撞车回执（2026-11-27，ag-7fb3af A 面） → entries/F173.md
- F173 peer 留言板类型化＋认领撞车回执（2026-11-27，用户裁定） → entries/F173-2.md
- F174 no-op 申报自动归档（2026-11-27，用户裁定） → entries/F174.md
- F175 verify 提案机械预检（2026-11-27，用户裁定） → entries/F175.md
- F176 插件判定核心显式化＋拒绝审计上报（2026-11-27，用户裁定） → entries/F176.md
- F177 board_tui 矮窗守卫——终端高度 ≤2 不再 addnwstr ERR 崩溃（2026-11-27，ag-6365e2） → entries/F177.md
- F178 board_tui 全屏页拍平——tail 页内嵌换行不再 addnwstr ERR 崩溃（2026-11-27，ag-68cb5c） → entries/F178.md
- F180 wiki_write 追加面＋CAS——服务端原子 append 与实况哈希（2026-11-28，ag-22567b） → entries/F180.md
- F182 dsh worker shim 产品化＋容器配方（2026-11-28，ag-2e75a4） → entries/F182.md
- F184 dsh 服务侧集成——access/dsh.py 适配器＋dispatch 分流＋全链 e2e（2026-11-28，ag-c38a4e） → entries/F184.md
- F187 dsh worker git 面收口——gitdir 同路径 rw 挂载＋镜像补 git＋生产真形态 e2e（2026-11-28，ag-710e8a） → entries/F187.md
- F188 board_tui 单列窗守卫——宽度 1 不再 addnwstr ERR 崩溃（2026-11-28，ag-55a72d） → entries/F188.md
- F189 pi worker shim 产品化＋容器配方（2026-11-28，ag-f09d58） → entries/F189.md
- F190 agorad 轻量 marks 面——与账本规模脱钩的非终态两字段投影（2026-11-28，ag-84eecd） → entries/F190.md
- F191 pi 服务侧集成——access/pi.py 适配器＋harness=pi 双代接线＋dockerized 全链 e2e（2026-11-28，ag-ee680c） → entries/F191.md
- F192 agents-agora 1.0 更名＋README 重定位（2026-11-29，ag-546e6a） → entries/F192.md
- F193 docs/reqs 合并友好形态——每条目一文件＋机器生成索引（2026-11-29，ag-63b019） → entries/F193.md
- F194 core 跨运行时净化＋dsh/pi 双装载桥退役（2026-11-29，ag-9df316） → entries/F194.md
- F204 v3 切换测试覆盖矩阵与 v2 行为锚分类（2026-11-29，ag-8c6aa9） → entries/F204.md
- F205 v3 切换 1.1：F160 僵死梯子后半段＋F130 verify_infra 宽限兜底平移 v3（2026-11-29，ag-255885） → entries/F205.md
- F206 v3 门并行与门看门狗平移——F112/F116 车道池＋跨进程资源闸＋P0-1 看门狗（2026-11-29，ag-36275e） → entries/F206.md
- F207 邮件三件＋F125 通知引用平移到 v3（2026-11-29，ag-aca28e） → entries/F207.md
- F210 v3 T16 approvals 服务本体＋git 对象族＋端点接线（2026-11-29，ag-724763） → entries/F210.md
- F211 v3 切换 1.4：F57 usage 经济投影平移（2026-11-29，ag-85489f） → entries/F211.md
- F212 v3 切换 1.5：小项收口＋F99/F123 卫生搬家（2026-11-29，ag-63bb85） → entries/F212.md
- F213 v3 切换 Phase 3：差分收官硬门（2026-11-29，ag-bc1f05） → entries/F213.md
- F215 v3 切换附加：派生平铺视图 view/（增量毫秒级，2026-11-29，ag-9410f3） → entries/F215.md
- F216 v3 切换附加：文档/提示面终态对齐（2026-11-29，ag-7a1644） → entries/F216.md
- F217 dsh/pi 记忆拦截位探针（2026-11-29，ag-bfa9a0） → entries/F217.md
- F218 v3 切换 Phase 4：删除 v2/SQLite＋缺省写死 v3+git（2026-11-29，ag-60f25c） → entries/F218.md
- F219 wiki_write path 口径：wiki 根相对、勿带 wiki/ 前缀＋词法前缀守卫（2026-11-29，ag-8cf539） → entries/F219.md
- F220 issue-agent 对接配方文档——external_branch 派发流、写闸正解与世代切换（2026-11-29，ag-75f78a） → entries/F220.md
- F222 /v3 缺省 deliverable 强制 out_of_band 分叉根除——两调用面合流 managed（2026-11-29，ag-211e5c） → entries/F222.md
- F223 重派/取消旧 worker 收割＋version 常量对齐（2026-11-29，ag-863f85） → entries/F223.md
- F224 索引 regen 服务端化——门集成冲突按 regen 并集解＋交付前终态归一（2026-11-29，ag-84c677） → entries/F224.md
- F225 危险工具审批闸（协议式）——写闸姊妹腿＋服务查询腿＋BOOT 协议（2026-11-29，ag-57bef7） → entries/F225.md
- F226 缺省 AGORA_HOME 字面量改名——.opencode-agora-plaza→.agents-agora-plaza（2026-11-29，ag-ccc564） → entries/F226.md
- F227 agora ledger 时序面子命令＋skill 配方（2026-11-29，ag-74da4f） → entries/F227.md
- F228 pyproject share 数据面键更名——share/opencode-agora→share/agents-agora（2026-11-29，ag-2de624） → entries/F228.md
- F230 MCP 壳冷启动竞态容错——tools/list 退避重试＋自 lift（2026-11-30，ag-f2146f） → entries/F230.md
- F231 确认死立即唤醒——判死探针 harness 路由＋tick 快道＋dispatch 旁路（2026-11-30，ag-7ecd68） → entries/F231.md
- F232 判僵「结构活」信号——F15 env 活性平移＋oc 会话尾条活性＋F52 拍人摘要（2026-11-30，ag-ba7c22） → entries/F232.md
- F233 知识 ingest：会话生命周期弧线归档（2026-11-30，ag-510835） → entries/F233.md
- F234 boot done 协议前置——交付协议行随 boot 下发（2026-12-01，ag-4831b1） → entries/F234.md
- F235 取消 rescue ref 保底——done commit 先锚定再回收 env（2026-12-01，ag-4831b1） → entries/F235.md
- F236 审批无人值守双修——untracked-rm 自动批准＋审批即时/过期邮件（2026-12-01，ag-7a44af）；即时邮件腿被 F241 替代 → entries/F236.md
- F237 终态邮件分级旋钮——AGORA_MAIL_TERMINAL＝abnormal 降噪（2026-12-01，ag-53b929） → entries/F237.md
- F238 失败诊断留痕——email_failed detail.error＋zero_commit_probe_failed note（2026-12-01，ag-53b929） → entries/F238.md
- F239 zombie 残值保底——升级前探 env 未交付 commit＋rescue 锚定＋通知留痕（2026-12-02） → entries/F239.md
- F240 rescue 锚分名空间——zombie 锚独立 refs/agora/rescue/zombie/<tid>（2026-12-02） → entries/F240.md
- F241 邮件面降噪三腿——审批未决拍人＋终态主会话判据＋escalate 白名单（2026-12-02，ag-a3037f） → entries/F241.md
- F242 编排单解析与 lint——agora orch lint（纯离线）（2026-12-04，ag-a4e394） → entries/F242.md
- F243 编排单写入——orch new／relate／bind／note（CAS 写入）（2026-12-04，ag-d7def5） → entries/F243.md
- F244 编排计划推演——orch plan（关系、并行、顺序、评审材料、影响面）（2026-12-04，ag-ed3a07） → entries/F244.md
- F245 照单落账——顶层 apply（建单、回填 tid、回读核对 after）（2026-12-04，ag-3878e5） → entries/F245.md
- F246 agora briefing——派发之后的进度与顺序（2026-12-04，ag-e459d9） → entries/F246.md
- F247 agora status --why 与 orch review——失败证据与收尾复盘（2026-12-04，ag-c30842） → entries/F247.md
- F248 加固门级看门狗预算计时测试——去对门体真实耗时的依赖（2026-12-04，ag-8728bd） → entries/F248.md
- F249 编排计划助手实测缺陷修复——复盘历时、最近合并排序、围栏示例、升级事件视角（2026-12-04，ag-f7f749） → entries/F249.md
- F250 编排计划助手残留收口——终态升级事件、留痕任务号、占位符、测试盲区、注释（2026-12-05，ag-2827ca） → entries/F250.md
- F251 dispatcher 编排计划助手知识归档＋设计文档实现后对齐（2026-12-05，ag-9f9642） → entries/F251.md
- F252 编排计划助手两处改进——apply 仓解析加账本兜底、orch new 不重复追加日期（2026-12-05，ag-d4a17b） → entries/F252.md
- F253 测试桩线程泄漏修复——WikiStub 先 shutdown 再关端口＋残留线程守卫（2026-12-05，ag-810fdf） → entries/F253.md
- ag-419ad3 board_tui 桶归属口径对齐服务端——失败桶漂移修复（2026-11-30） → entries/ag-419ad3.md
- ag-49312d 合并门基线语义——本地严格落后取 origin 基线＋push 直通（收编，2026-11-03，主树累计评审 H-5，8e41a21） → entries/ag-49312d.md
- ag-6099ba 并发附牌单飞——cred 拉取在途共享，灭空窗无牌拒（2026-11-05，ag-fc5db0 丢投实证根修） → entries/ag-6099ba.md
- ag-684ca9 board x cancel 直透 force＋回执带原因——在飞取消失效修复（2026-11-30） → entries/ag-684ca9.md
- ag-830b1b gate verify 输出管道解码加固——errors=replace（2026-11-02，ag-fa17e4 三轮门崩根因收编） → entries/ag-830b1b.md
- ag-e96140 gate 分支处理路径解码加固——gitx plumbing/外呼/页面读全量 errors=replace（2026-11-02，ag-fa17e4 第 8 轮门崩续修） → entries/ag-e96140.md
- ag-fc67bc agorad.env 旋钮缺省层——env>文件>代码默认（收编，2026-11-03，主树累计评审 S-3，a0a8133） → entries/ag-fc67bc.md
<!-- reqs-entries-index end -->
