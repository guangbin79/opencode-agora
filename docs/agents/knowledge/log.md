# Knowledge Log

## [2026-11-10] ingest | knowledge-index
- Added F70 stalled worker self-check prompt to architecture decisions.
## [2026-11-11] ingest | knowledge-index
- Added F73 board manual worker prompt to architecture decisions.
## [2026-11-11] ingest | agora-dispatch-routing
- 记录 F75 CLI 派发错址修复与补交语义
- Types: Decision/Bug
## [2026-11-12] ingest | stability-performance
- 记录 F84-F93 写闸双路径、凭据/消息并发、账本热读缓存与 e2e 裸拉 MCP 的 HOME 沙箱坑位
- Types: Decision/Bug/Strategy
## [2026-11-12] ingest | knowledge-index
- 记录 F97 根级未跟踪隐藏目录自动豁免边界与名册/clean-ignore 通道分工
- Types: Decision
## [2026-11-12] ingest | knowledge-index
- Added F99 verify command hygiene gate to architecture decisions.
- Types: Decision
## [2026-11-13] ingest | knowledge-index
- Added delivery-authority split (F98/F100/F101/F102): remote authority with origin, local CAS authority without origin, external dispatcher authority for external_branch, instance-owned cleanup; e2e proof at tests/e2e/multi_instance_delivery.py.
- Types: Decision
## [2026-11-13] ingest | knowledge-index
- Added F104 CLI cancel root channel: dispatcher-card cross-pool cancel denied by design (ownership invariant); operator channel is agora cancel <tid> [--force] with exit 0/1/2 contract; CLI becomes dispatch/cancel dual write surface.
- Types: Decision
## [2026-11-21] ingest | knowledge-index
- Added F147 GitStore vertical slice (bare journal, UoW overlay+CAS single commit, canonical immutable objects, fail-closed replay, verb allowlist confinement) and F148 main cherry-pick linear integration to architecture decisions.
- Types: Decision
## [2026-11-23] ingest | knowledge-index
- Added BOOT pinned-command dual criteria (ag-345dcb): channel availability (mcp-shell whitelist vs native shell) and ownership-scope consistency (host-global pgrep vs env-local ownership) for self-check command examples in BOOT discipline text; reinject short-boot coverage gap noted.
- Types: Strategy/Bug
## [2026-11-29] ingest | multi-harness
- 全弧归档 F176-F191 十单（ag-c224b0，Req: F195）：modules/multi-harness.md 新页（三段式落地法/共享核心契约/双桥先例/容器配方/坑位八条）＋index 模块列表登记——素材逐字引用 19 处
- Types: Decision/Strategy/Bug/Module Info
## [2026-11-29] ingest | knowledge-index
- Added F222 default deliverable single-point service derivation: contracts drops edge default (absent=None→managed at tasksvc, F94), two faces converge, adapter compensation hack removed; lessons: wrong "v2 语义" comment silently swallows delivery (ag-75f78a/F220), edge-forced default false-trips worker matrix (403); client_key cross-version 409 note.
- Types: Decision/Bug
## [2026-11-30] ingest | session-lifecycle
- 会话生命周期弧线归档（Req: F233，ag-510835）：modules/session-lifecycle.md 新页——三段式（机制层判据直可复用/判例逐字引 20 处/复用点），覆盖四杀弹道、八误报三查取证法、40min 慢恢复时序图、F232 自被误报闭环例；index 模块列表登记
- Types: Decision/Strategy/Bug/Module Info

## [2026-11-30] ingest | ag-419ad3
- 关键模式新增「聚合计数与逐条过滤必须同源单点」：board_tui 失败桶口径漂移修复（272cdb9）提炼——计数/过滤双路径改口径必两侧同 diff，探针须 base 红判别
- Types: Bug/Strategy

## [2026-12-01] ingest | installer
- installer 知识页新建（ag-3ee03d 沉淀，18e7e63）：agorad 生命周期 v2（service 不入自启＋path 监听 service.json 拉起）、守卫三则（service 不覆盖/agorad.env 旋钮模板不覆盖〔承袭 a0a8133〕/二装幂等）、bash 套件复合断言 grep 结构锚判别力、F218 legacy 分支保留裁定；index 模块行登记＋session-lifecycle See also
- Types: Decision/Strategy

## [2026-12-02] ingest | session-lifecycle
- F239 zombie 残值保底（probe→anchor→note）＋门端环境不对称教训（AGORA_MAIL_TERMINAL 泄漏→测试气密钉）落 session-lifecycle §5；索引架构决策补一行
- Types: Decision/Bug Experience

## [2026-12-05] ingest | dispatcher-orch-cli
- 编排计划助手九单归档（Req: F251，ag-9f9642）：modules/dispatcher-orch-cli.md 新页——机制（orch 族零写账本／apply 顶层唯一建单入口＋after 回读核对／briefing 只读／关系三值失败语义／幂等键＋after 建后不可补／输出预算 60 行 6000 字节）、架构决策（路线 A＋设计 §10＋实现后修订）、失败经验六条（F249/F250/F248/F111 出处）、运维要点（部署重跑 install.sh／apply 仓解析／模型提醒依据 doctor.models）；index 架构决策登记一行；设计文档同步实现后对齐（状态行＋§5.2/5.3/5.5/5.6/5.7/5.9/5.13 标注＋文末「实现后修订（F249–F250）」小节）
- Types: Decision/Bug/Module Info
