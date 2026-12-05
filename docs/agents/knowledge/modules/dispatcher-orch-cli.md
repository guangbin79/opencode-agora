# dispatcher-orch-cli（编排计划助手：orch 族／apply／briefing 全弧知识）

> Last updated: 2026-12-05
> 归档（Req: F251，ag-9f9642）：F242–F250 九单（2026-12-04/05）——编排单数据面与 lint（F242）、CAS 写入（F243）、plan 推演（F244）、apply 落账（F245）、briefing（F246）、status --why 与 review（F247）、计时测试加固（F248）、真实账本实测缺陷修复（F249）、残留收口（F250）。素材真源＝设计文档 `docs/superpowers/specs/2026-12-04-dispatcher-orch-cli-design.md`（文末「实现后修订」小节即本次对齐）、需求条目 `docs/reqs/entries/F242–F250.md`、`./agora`（单文件约 2500 行）、`./tests/test_agora_orch.py`。
- Key files: ./agora、./tests/test_agora_orch.py、./docs/superpowers/specs/2026-12-04-dispatcher-orch-cli-design.md
- See also: [installer](installer.md)（部署＝重跑 install.sh 的机制面）

## 机制

- **orch 族只碰编排单，不写账本**：`new/relate/lint/plan/review/bind/note` 全族不向 `/v3/task_*` 发请求，测试守住（`tests/test_agora_orch.py` never-writes 用例，Req: F243/F247）。读页可直读 `$AGORA_HOME/wiki`；写必经服务端 CAS（F243），不直写 wiki 文件。
- **apply 是唯一建单入口**：放顶层不进 orch 族，保住「orch 族不碰账本」可测试（设计 §5.11）；`client_key＝orch:<page>:<label>`（F95 服务端幂等键，重跑不出重复任务）；缺省 dry-run，`--apply` 按依赖∪串行拓扑序逐行建单、每行建后回读 `/v3/board` 核对 `after`；失败即停，退出码 3＝已写入未干净完成（F245）。
- **briefing 只读**：只读联网（board／doctor）＋view／wiki 本地面，不写任何东西（F246）。
- **关系三种取值的语义与失败语义**：依赖＝b 排在 a 后，恰一个前驱时下发服务端 `after`，前驱 blocked／三连败时服务自动级联取消后继链（`dependency_failed`）；串行＝只排在单上、不下发 `after`，无级联；独立＝可同波并行。依赖与串行的分界就是失败语义，不是先后（设计 §5.2）。
- **幂等键与「after 建后不可补」**：`task_update` 只收 `verify_cmd`／`timeout`——`after` 建单后服务端无法补写；且同 `client_key` 幂等只比九个字段，`after` 与 `verify_pending` 不在比较之列。故 apply 按拓扑序建单（前驱先建）、建后回读核对 `after` 兜底「幂等命中但单后来改过关系」（设计 §5.6、F245）。
- **输出预算**：briefing 默认硬顶 60 行／6000 字节——先逐行截 240 字节再触顶折叠、在飞细列最多 10 行、尾部提示 `--full`（`--full` 不设顶）；plan 不设行数硬顶，靠分组聚合控制体积（F246/F249）。

## 架构决策

- **路线 A 轻装 CLI**（设计 §4）：零服务端改动，全部代码落 `./agora` 单文件（stdlib＋既有 `agorad.cutover` 延迟导入），跨 harness 纯 CLI；lint／plan 的服务端规则是客户端近似（容量、放行态字面锚＋漂移守卫测试），真闸在服务端。
- **设计 §10 裁定记录**（历史，勿改写）：v2 九条——apply 放顶层不叫 `orch exec`、关系只在关系表声明（删 after/grp 列）、删 E5、串行不下发 `after`、异仓对默认独立但进评审材料、多前驱不下发 `after`、`client_key＝orch:<page>:<label>`、评审不自动启动、依赖与串行方向由 agent 定；另有第三／四／五轮实现裁定（拓扑序建单、退出码 3 语义、子波拆分确定性规则、四件只做任务管理层面等）。
- **实现后修订**（设计文末小节，F251 补记）：复盘历时起点、最近合并交付倒序、围栏跳过、升级事件终态／视角过滤、机读单绑定权威、链上传导已判、tid 正则收紧、apply 仓解析——以需求条目 F245/F248–F250 为准。

## 失败经验

共同教训：**设计文档与实现的漂移要靠真实账本复测暴露**（F249/F250 都是只读实测发现），修完要回写设计文档（本页与设计文末「实现后修订」即回写）。

1. **复盘历时最初从创建时刻起算、总历时求和**：六单同刻创建、陆续派发的真实账本上求和报 42h48m，墙钟仅约 12.5h——创建时刻含排队等待，不代表执行历时；总历时应是墙钟跨度（最晚终点−最早起点）。（F249 必修1）
2. **最近合并按任务号排序**（取桶尾＝任务号序，不是交付最近）；**围栏代码块里的示例被当成编排单**（设计文档自己的示例块被 `parse_sheet` 认成三个「未建」任务的机读单）；**升级事件未按视角过滤**（实测五行全是其他会话的任务）。（F249 必修2/3/4）
3. **留痕里的任务号被当成该单任务**（简报「在飞 1」与在飞行「无编排单」对不上）；**占位符 `ag-xxxxxx` 被当成任务号**（设计文档示例被显示成一张散文单）——真实账本 view 件名全为小写十六进制，tid 正则收紧为 `ag-[0-9a-f]{6}`。（F250 必修2/3）
4. **计时测试把门体真实耗时当成环境前提**：测试依赖「真实门体在 0.5s 内跑完」，同机另有全量测试在跑时负载一高、看门狗正当触发，误报——修法＝门体桩立返＋性质直接用 `time.monotonic` 表达，去掉裸 sleep 猜时长。（F248）
5. **worker 报 done 后继续改代码，评审锚落后，被门打回**：锚门双件（`.review-loop/.last-reviewed`==HEAD＋`.review-base` 链根）在 done 受理与合并前重验两处无条件校验，锚缺失／落后／偷提交即拒（`done_rejected`／reopened 计连败）——报 done 之后不要再改；改了就重跑评审环再报一次。（F111，`docs/review-loop.md` §1）
6. **终审并行跑全量套件挤占资源，导致验收误报**：验收门的 verify 与其他全量测试同机并行时计时类断言先红——排查误报先看同机负载；计时测试不应依赖墙钟内的真实耗时。（F248 背景）

## 运维要点

- **部署＝重跑 install.sh**：`agora` 与 skills 是快照拷贝（`cp -f` 到 `~/.local/bin/agora`），改后不重跑不生效（设计 §3；索引「enforce 部署缝隙」同源）。
- **apply 的仓解析规则**（F245 `resolve_repo`）：绝对路径直接用（须存在）；相对名（basename）依次试「当前目录/<repo>」「当前目录的父目录/<repo>」（同级仓拓扑），都不存在报错并提示写绝对路径——dispatcher 工作目录不在目标仓同级时必须写绝对路径。
- **派发模型提醒的依据**：plan 提醒行文案「model 不在已绑定模型清单（doctor.models），派发前自行确认可用」（F249 可选6）——doctor.models 只是配置里绑定过的模型清单，不是供应商目录全集；判定＝单上 model 列与 doctor.models 的差集，不做可用性探测。
