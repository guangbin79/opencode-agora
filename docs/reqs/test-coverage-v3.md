# v3 切换测试覆盖矩阵与 v2 行为锚分类（Req: F204）

> 任务 ag-8c6aa9（v3+git 切换 Task 0，先行零行为改动）。基线 2bd50b4（2026-11-29）。
> 配套：切换计划 Task 0 节＋「测试总验收矩阵」全局节（~/.opencode/plan/2026-11-29-v3-git-cutover.md）；
> 编排单 wiki/orch/v3-git-cutover-2026-11-29.md；后续移植/删除任务 F196–F203。

## §0 口径

- 用例数＝文件内 `def test_` 计数（unittest 类方法同计；subTest 展开不计入）。
- **v2 面测试集**（§2 分类范围，共 43 件）＝满足下列任一：
  1. `grep -lE 'agorad\.(core|transport|migrator|access\.store)|tests\.test_transport_httpd' tests/test_*.py`（37 件；test_architecture.py 系 v2 分层锁条目文本命中，见该行注）；
  2. `grep -lE 'agorad\.(core|transport|migrator|access\.store)|from agorad\.main import assemble' tests/e2e/*.py`（4 件）；
  3. e2e 经安装态 agorad（当前缺省 v2 栈）驱动的脚本 t2_enforce.sh／t3_chain.sh（2 件）。
- 非用例件不计：tests/v3_harness.py、stub_opencode.py、bench_scale.py、fixtures/、e2e/oc_probe.ts（探针工具）。
- 证据行号以基线 2bd50b4 为准；`tests/` 相对路径省略前缀。

## §1 v3 既有测试盘点

### 1.1 单测（test_v3_*.py 20 件＋test_architecture.py）

| 文件 | 用例数 | 覆盖面 |
|---|---|---|
| test_v3_contracts.py | 30 | 契约目录/桥/校验器/错误模型/建单嵌套（含 approval_request/reply 目录，:24-25、:96） |
| test_v3_domain.py | 21 | 实体/任务状态机/时间规格/DeliveryPolicy/Timer+Approval 状态机（:214） |
| test_v3_storage.py | 27 | SQLite 后端 schema/UoW/仓库/唯一性/并发/写锁/BLOB（Phase 4 随 SQLite 栈处置） |
| test_v3_gitstore.py | 109 | Git 后端 init/外来账本/动词白名单/UoW/复合提交/不可变/单调/dedup/消息纵切等 |
| test_v3_outbox.py | 15 | outbox 写路/回执生命周期/补拉算法/血统回填/dedup/摘要/at-least-once 崩溃窗 |
| test_v3_timers.py | 54 | timer 契约校验/权限/寻址/扫描/发射事务/取消竞态/门终态自动取消/v3 端点/可观测 |
| test_v3_task_service.py | 54 | 建单形态/角色矩阵/verify 双路/client_key/派发/状态机/取消族/task_wait/reverify/原子消息 |
| test_v3_gate_port.py | 39 | accept_done 六拒/base 探针/verify 分型/双顶/评审/integration/artifact（断言1-7） |
| test_v3_gate_delivery.py | 70 | managed 绿/rebase 冲突/幻影守卫/external/out-of-band/快速信封（断言1-8） |
| test_v3_health_auth.py | 65 | auth 基础/血统/绑 worker/绑 dispatcher/角色矩阵/stale 扫描/wait 扫描/escalate/nudge/交付观察/last_seen/recover 钩（断言1-12） |
| test_v3_server.py | 69 | v3 装配/v3 路由/legacy 根路由/marks 面/doctor profiles/nudge 告警机械锚（含 approval 端点 501 断言，:452） |
| test_v3_v2_adapter.py | 40 | 请求方向/建单缺省/角色矩阵携带/board/doctor/check_mail 响应/错误与时间方向/别名等价/F144 行 |
| test_v3_fault_harness.py | 20 | FaultInjector/临时 home/legacy 夹具/GATE_HEALTH 写点 AST 锚/差分骨架/崩溃模拟 |
| test_v3_characterization.py | 17 | F128 v2 契约表征基线（golden＋envelope 夹具逐键断言）——§2 A 类真源 |
| test_v3_backend_diff.py | 23 | sqlite↔git 后端差分/只-git 不变式/knowledge ingest/timer 重放/凭据差分（Phase 4 删除留注） |
| test_v3_migration.py | 44 | v2→SQLite v3 离线迁移器 11 断言面（Phase 4 随 migrator 删除） |
| test_v3_git_migration.py | 24 | v2 home→git 导入（gitmigrate，F156）＋差分与安全面 |
| test_v3_git_cutover.py | 17 | gitcutover migrate/export/backup/switch+rollback |
| test_v3_cutover_cli.py | 20 | cutover.py CLI export/migrate/switch/rollback/安全/迷你 e2e（v2 迁移面，§2 B 类） |
| test_v3_deployed_entrypoint.py | 14 | agorad v3 入口/install git v3 部署/install 缺省 v2 不变 |
| test_architecture.py | 22 | 分层锁（v3 服务层/git 子进程圈禁；v2 条目半面随 Phase 4 删——Task 4 改单已列） |

### 1.2 e2e（tests/e2e/，pytest 不收集，独立运行）

| 文件 | 场景数 | 覆盖面 |
|---|---|---|
| dsh_worker_delivery.py | 3 | dsh worker 容器化全链（F184/F187：两镜像对照＋生产真形态 done→门绿→自动 merge） |
| pi_worker_delivery.py | 2 | pi 全链（F191：生产 git 面＋越界拒） |
| multi_instance_delivery.py | 9 | 多实例交付 a–i（F94-F101 全链；F108 本地权威；F110 non_ff 预判） |
| v3_equivalence.py | 7 | v2/v3 stub 差分器（F143：s1 managed/s2 out_of_band/s3 external_crash_b/s4 cancel_gate_tail/s5 task_wait/s6 worker_death_lineage/s7 crash_a）——Phase 3 差分收官载体，Phase 4 随 v2 删（留档） |
| t2_enforce.sh | 7 | 插件强制 e2e（F1，tmux 真 opencode＋隔离 agorad） |
| t3_chain.sh | 14 | 派发链 e2e（F3/F4/F6/F7/F11/F23，真 opencode＋真 agorad 全链） |
| oc_probe.ts | — | opencode 宿主探针工具（非用例） |

### 1.3 八项能力对照（已有锚／需补锚）

| 能力 | 已有锚（证据） | 需补锚（缺口） | 归属 |
|---|---|---|---|
| F160 僵死梯子后半段（自动重派/zombie 升级） | 前半梯齐：escalate 六类/×4 退避封顶 24h/env-gone 恰一次/nudge 自检注入恰一次（test_v3_health_auth.py:540-548、TestStaleScan:531/TestEscalate:708/TestNudge:757）；nudge 文案 F160 产出锚（agorad/healthsvc.py:70） | nudge 后零产出→`tasksvc.redispatch_stalled` 自动重派＋zombie 升级状态机（healthsvc/tasksvc 均 grep 零命中 redispatch/zombie） | F196 |
| F112/F116 门并行（仓级分池＋跨仓全局槽） | 单线程车道投影＋审计三行 wait/acquire/release（agorad/gateverify.py:256、:505-535；test_v3_gate_port.py:762 区） | 仓级车道池化、跨仓全局槽、AGORA_GATE_MAX_CONCURRENT 旋钮（坏值拒启动）、同仓恒串行、kill -9 内核回收——v2 锚源＝test_gate_resource.py（§2 A 类） | F197 |
| 邮件三件（email.json opt-in/F63 终态必达/F171 人话化） | emailer 注入缝＋escalate 静默类邮件＋失败不杀 tick（agorad/healthsvc.py:156、:455-457；test_v3_health_auth.py:628、:769） | email.json 读取与生产装配（compose.py:512 emailer 缺省 None）；F63 终态必达（v2 agorad/core/health.py:102 send_email）；F171 人话化渲染（v2 agorad/core/msg.py:43-48 _human_mail） | F198 |
| F57 usage 经济投影 | 无——adapter.py:117-118 shortcut 注释明示「v3 Task 无字段不投影」 | Task.usage 字段＋oc 用量采集落账＋board full_view 投影＋按 model 分桶 | F199 |
| F28 cancel busy 闸 | 无——tasksvc.py:19 注明「busy 闸归 T10」未实现；v2 锚＝agorad/core/task.py:32 EV_CANCEL_BUSY、:571-572 busy 拒取消 | cancel 增 worker_busy 闸（busy 拒＋force 强杀＋探测 fail-open 口径） | F200 |
| F172 BOOT peer 引导行 | BOOT 凭据指针键位已有（agorad/tasksvc.py:455、:1196） | boot prompt 协作引导行（v2 锚＝agorad/core/task.py:1146-1148 F173 类型化协作面引导文本） | F200 |
| cancel 通知（kind=cancel）＋_land worker milestone | merged 窗双通道 milestone→worker（agorad/gatedelivery.py:356-384、:701，Req: F144）＋门入口 milestone（test_v3_gate_port.py:395）；cancel 族正常路径（test_v3_task_service.py:521-549） | cancel 分支 worker 通知 kind=cancel（tasksvc grep 零命中）；_land legacy 行 worker milestone（gatedelivery.py:309 legacy 行走基类 _land 口径、无 milestone） | F200 |
| T16 approvals | 契约 spec（test_v3_contracts.py:24-25、:96）；域状态机（test_v3_domain.py:214）；501 占位形状锚（test_v3_server.py:452——端点接线后须翻转该断言） | approvalsvc 状态机本体、serverv3 两端点接线（agorad/serverv3.py:52-53 _NOT_IMPLEMENTED）、gitstore approvals 对象族＋重放闭合 | F201 |

## §2 v2 测试分类（A＝行为契约锚／B＝v2 实现细节）

> 每文件一行：路径｜类｜理由｜（A 类）移植目标面。集＝43 件（§0 口径命令可复算：37＋4＋2）。
> A＝删 v2 后仍须保护的行为（对外行为/事件形状/状态机迁移/审计行）；B＝随 v2 栈消亡的实现细节。

| 路径 | 类 | 理由 | （A 类）移植目标面 |
|---|---|---|---|
| tests/test_core_health.py | A | 探死/边沿判僵/升级五类达主会话/正文合成＋不可信段/touch——对外行为与审计事件 | test_v3_health_auth.py（断言6-12 在位；僵死梯后半差分归 F196） |
| tests/test_core_gate.py | A | done 前置六拒/verify 门/隔离集成/崩溃恢复/升级调用点 | test_v3_gate_port.py＋test_v3_gate_delivery.py（断言1-8；六拒/崩溃窗逐项差分归 F202 清单） |
| tests/test_core_task.py | A | 保险丝/级联中止/verify 登记/重派/任务页 | test_v3_task_service.py（断言1-10；级联/保险丝差分核对） |
| tests/test_core_msg.py | A | 链边寻址/落库先行/幂等补拉 | test_v3_outbox.py＋test_v3_gitstore.py（TestMessagingVertical；补拉窗差分核对） |
| tests/test_core_state.py | A | 状态迁移矩阵/fail_streak/审计事件 | test_v3_domain.py（TestTaskStateMachine）＋test_v3_task_service.py:482 |
| tests/test_core_auth.py | A | 会话牌生命周期/enforce 角色矩阵/真盘恢复 | test_v3_health_auth.py（断言1-5；enforce 已 v3 接线 serverv3.py:434——差分核对） |
| tests/test_core_recover.py | A | 启动复查重注入/终态不注入/凭据不动/失败不半写 | test_v3_health_auth.py（TestRecoverHook 断言12 在位） |
| tests/test_core_report.py | A | 五桶/链视图/明细/doctor 视图（HTML 导出面 v3 无对应——有意差异须核对） | test_v3_v2_adapter.py＋test_v3_server.py（board/doctor 路由在位；HTML 面缺口见 §3.2） |
| tests/test_transport_httpd.py | A | 对外 HTTP 契约面：真全链/鉴权/错误档/后台门装配/携带补齐（httpd 单线程内部＝B 半面） | test_v3_server.py（TestLegacyRoutes/TestMarksSurface/TestNudgeAlarm 在位）＋v3_equivalence 场景 |
| tests/test_access_store.py | B | v2 JSONL 账本四原语＋flock 文件形状——纯实现细节，对外行为经 httpd/CLI 面另有锚 | — |
| tests/test_agora_wait.py | A | agora CLI dispatch/watch/cancel 等待谓词＝对外行为（CLI 存续）；现经 v2 stub 栈驱动 | v3 栈同款（计划外缺口，建议 F202 e2e 或 F200——见 §3.2） |
| tests/test_architecture.py | B | 匹配因 v2 分层锁条目文本（core/transport 锁）；锁本体＝v3 面存续，v2 条目随 Task 4 删（改单已列） | — |
| tests/test_done_reject_visibility.py | A | done 拒收可见化两硬性质（锚校验同步报错＋拒因落消息面） | test_v3_gate_port.py（TestAcceptDone 在位；拒因消息面可见性差分核对） |
| tests/test_dsh_adapter.py | A | dsh 适配器契约＋harness 分流（适配器存续）；v2 真栈段（:530 起 assemble＋httpd）随 v2 消亡 | 适配器纯桩段本文件存续；真栈段→v3 e2e（F202） |
| tests/test_pi_adapter.py | A | 同 test_dsh_adapter（pi 面，F191） | 同上（F202） |
| tests/test_env_recycle_scope.py | A | env 回收三点精确＋env_removed 审计（ag-0e6ca3） | test_v3_task_service.py（tasksvc.py:1250 _reclaim_env 定义＋:423-:503 调用点已镜像——差分核对） |
| tests/test_gate_artifacts.py | A | F122 产物落盘/清理/权限/防逃逸＋机械失败分型 | test_v3_gate_port.py（TestArtifact 断言7 在位；四类 phase 全量差分核对） |
| tests/test_gate_resource.py | A | F116 跨进程资源闸：repo 互斥/全局槽/可配并行/内核回收——F197 直接移植源 | test_v3_gate_port.py（F197 扩） |
| tests/test_gate_watchdog.py | A | 门看门狗＋孤儿进程组治理（pgid 登记簿/killpg 分域收杀）——v3 gateverify 未见等价（Runner 仅 timeout/ceiling/on_soft，agorad/gateverify.py:127-129） | gateverify 门执行面（计划外缺口——§3.2 待裁定） |
| tests/test_main.py | A | service.json 落点/env 缺省/root 牌 stdout 固定位（装配消费契约） | test_v3_deployed_entrypoint.py（v3 入口在位；v2 装配用例随 Task 4 删） |
| tests/test_mcp_shell.py | A | MCP 壳 stdio JSON-RPC 全链（壳存续，经 legacy 根路由对 v3 生效） | v3 栈同款差分核对（错误档映射；建议 F200/F202——§3.2） |
| tests/test_notification_refs.py | A | F125 诊断通知引用优先/产物观测/digest 头 | test_v3_health_auth.py（escalate 正文面）＋messaging 渲染差分（建议 F198——§3.2） |
| tests/test_p1_observability.py | A | stalled 分型（queued 不拍人/门内僵带阶段）＋门阶段审计 | test_v3_health_auth.py（TestStaleScan/TestWaitScan）＋门阶段审计差分（§3.2 待核对） |
| tests/test_p1_semantics.py | A | F107 base 探针 red-on-127＋reverify 动词/角色闸 | 已在位：test_v3_gate_port.py:327 TestBaseProbe＋test_v3_task_service.py:647——差分核对 |
| tests/test_task_waiting.py | A | F124 task_wait/waiting_on 契约 | test_v3_task_service.py:589 TestTaskWait 在位——差分核对 |
| tests/test_v3_characterization.py | A | F128 v2 契约表征基线（golden 冻结）——A 类行为真源 | tests/fixtures/v3_contract_golden.json＋test_v3_contracts.py（对照面在位；v2 live 对照半面随 v2 删） |
| tests/test_v3_fault_harness.py | A | F162/F165 设施＋v2 live 交叉锚（字段集对照/GATE_HEALTH AST 写点锚） | AST 写点锚与 fault 设施＝v3 面存续；v2 对照半面随 v2 删（golden 承接） |
| tests/test_v3_domain.py | B | 仅 `from agorad.core import state as v2state`（:14）交叉引用；域断言本体已在位 | 删交叉引用即可（Task 4 清单核对） |
| tests/test_v3_cutover_cli.py | B | cutover.py v2 迁移动词（migrate/switch/rollback）＝有意不做数据迁移；gitcutover 等价面已在 test_v3_git_cutover.py | — |
| tests/test_v3_git_cutover.py | B | gitcutover（存续）经 migrator 依赖 v2 源读取的半面；export/backup/rollback 保留 | v2 源依赖段随 Task 4 核对（gitcutover 改造前置） |
| tests/test_v3_git_migration.py | B | gitmigrate＝v2 home→git 导入（F156）——数据迁移面有意不做 | gitmigrate.py 去留未入计划删除清单——§3.2 待裁定 |
| tests/test_v3_migration.py | B | migrator.py（v2→SQLite v3）随 Task 4 删 | — |
| tests/test_verify_hygiene.py | A | F99 静态卫生检查器——v3 compose.py:48 仍 import core.verify_hygiene（删除残留风险） | find_verify_hygiene_issues 搬 v3 面（§3.2 搬家前置） |
| tests/test_verify_syntax.py | A | F123 登记命令语法预检（/bin/sh -n 方言一致）——实现恰在 core/verify_hygiene.py:42-45 | 随上行搬家（同源） |
| tests/test_verify_infra_backstop.py | A | F130 verify_infra 宽限兜底（health tick 重排恰一次→blocked） | v3 healthsvc 无等价（grep 零命中）——§3.2 待裁定 |
| tests/test_verify_profiles.py | A | F126 verify 预算画像 fail-fast＋Gate 生效预算 | test_v3_server.py:681 TestDoctorProfiles＋适配层白名单锚（test_v3_server.py:565-567）在位——差分核对 |
| tests/test_wiki_append_cas.py | B | wiki append/CAS 行为锚已同文件 v3 段在位（A2 并发锚仅测 v3）；v2 段＝httpd 单线程架构级互斥细节 | — |
| tests/e2e/dsh_worker_delivery.py | A | dsh worker 容器化全链 e2e（F184/F187，3 场景）——v2 栈驱动 | v3 真机 e2e（F202 v3_git_real_oc 场景吸收） |
| tests/e2e/pi_worker_delivery.py | A | pi 全链 2 场景（F191）——v2 栈驱动 | 同上（F202） |
| tests/e2e/multi_instance_delivery.py | A | 多实例交付 9 场景（F94-F110）——v2 栈驱动 | 同上（F202） |
| tests/e2e/v3_equivalence.py | A | v2/v3 差分器 7 场景（F143）——Phase 3 严格差分载体（场景清单须吸收 Phase 1/2 新能力） | F202 差分收官；Phase 4 随 v2 删（计划已列：留档） |
| tests/e2e/t2_enforce.sh | A | 插件强制 7 例（F1）——经安装态 agorad（当前缺省 v2） | Phase 4 缺省写死后自动对 v3 生效——狗粮期重跑核验 |
| tests/e2e/t3_chain.sh | A | 派发链 14 场景（F3/F4/F6/F7/F11/F23）——同上 | 同上 |

## §3 删除保护清单

### 3.1 A 类汇总（按移植任务映射）

| 任务 | A 类源（行为域） | v3 移植目标面 |
|---|---|---|
| F196 僵死梯子 | test_core_health.py（梯后半语义）＋test_verify_infra_backstop.py（建议归属，§3.2） | test_v3_health_auth.py |
| F197 门并行 | test_gate_resource.py（F116 资源闸）＋test_core_gate.py（门执行语义差分）＋test_gate_watchdog.py（建议归属，§3.2） | test_v3_gate_port.py |
| F198 邮件 | test_core_health.py（F63 opt-in/必达）＋test_core_msg.py（F171 人话化）＋test_notification_refs.py（建议归属，§3.2） | test_v3_health_auth.py＋新 test_v3_mail.py |
| F199 usage | test_core_report.py＋test_core_task.py（usage 投影/采集差分） | test_v3_task_service.py |
| F200 小项 | test_core_task.py（F28/F172/cancel 通知）＋test_gate_artifacts.py（milestone 差分） | test_v3_task_service.py＋test_v3_gate_delivery.py |
| F201 approvals | v2 无 approvals 面（T16 为新能力）——锚源＝契约 golden＋test_v3_domain.py 状态机，无 v2 A 类源 | 新 test_v3_approvals.py |
| F202 差分/e2e | test_transport_httpd.py＋四件 e2e（dsh/pi/multi_instance/v3_equivalence 场景清单）＋test_agora_wait.py/test_mcp_shell.py（建议归属，§3.2） | v3_equivalence 扩＋v3_git_real_oc |

### 3.2 计划外缺口（八项六桶之外，须派发方裁定归属，本单不擅自扩桶）

1. **F99/F123 verify 卫生与语法预检搬家**：v3 compose.py:48 仍 `from agorad.core.verify_hygiene import find_verify_hygiene_issues`——Task 4 删 agorad/core/ 前必须先搬家，否则 v3 栈断链（Review Focus #2 import 残留的实弹）。建议 F200 或 F203 删除前置。
2. **F130 verify_infra backstop**（test_verify_infra_backstop.py）：驻留 done 宽限计时→health tick 自动重排恰一次——v3 healthsvc 零等价。建议 F196 或 F200。
3. **门看门狗＋孤儿进程组治理**（test_gate_watchdog.py，ag-9c4cbb 事故锚）：v3 gateverify Runner 无 pgid 登记簿/分域收杀。建议 F197（同门执行面）。
4. **F125 通知引用优先**（test_notification_refs.py）：escalate/通知正文引用与 digest 头部锚——建议 F198。
5. **P1b 门阶段审计**（test_p1_observability.py）：门内僵以阶段审计为活性基线——v3 门阶段事件差分未核对。建议 F197/F200。
6. **F104 CLI wait 谓词**（test_agora_wait.py）与 **MCP 壳错误档映射**（test_mcp_shell.py）：CLI/壳存续但测试经 v2 栈驱动——建议 F202 e2e 吸收。
7. **HTML 报告导出面**（test_core_report.py 半面）：v3 board/doctor 无 HTML 导出——有意差异或缺口须派发方裁定。
8. **gitmigrate.py 去留**：不在计划 Task 4 删除清单，但仅服务 v2 home 导入（F156）——与「不做数据迁移」裁定相抵，须明确。

### 3.3 红线声明

- **后续删除任务（F203）只准删 B 类测试；A 类未全部移植清零（含 §3.2 计划外缺口逐项裁定并移植）则删除任务拒收。**
- A 类移植验收按切换计划全局「测试总验收矩阵」四象限（正常路径/权限负路径/崩溃恢复/幂等重试）逐项核销——高单测覆盖不替代真机 e2e。
- §3.2 各行未裁定前，对应 A 类源文件一律按 A 类保护（宁可多保护，不可漏移植）。
