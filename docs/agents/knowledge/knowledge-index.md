# opencode-agora 项目知识索引

> 2026-10-27 首次归档（三天全弧：需求→设计→三计划→实装→狗粮）

## 架构决策

- **甲案跨仓**：耦合仓顺序编排（B7 after:），后仓经 ../ 见前仓已合并形态——无复合环境
- **verify 双路**：预登记（快速路）＋ worker 回填（探索路）并存
- **verify 双顶**（F36）：软顶=AGORA_VERIFY_TIMEOUT 提醒不杀；硬顶=AGORA_VERIFY_CEILING（缺省 4×软顶）杀全组 rc=124；超顶路由派发方（不 transition/不弹 worker/不计连败，任务驻留 done）
- **verify 任务级预算**（F51）：timeout 随 verify 字典（正整数秒可缺省），写权限与 verify_cmd 完全同权（worker 拒）；子任务随字典继承；gate 两级取值——任务 timeout→服务缺省，任务级硬顶固定 4×生效值（服务级 F36 旋钮不动）；软顶/超顶文案附生效预算；gate→runner 传 (timeout, ceiling) kwargs 即注入观察缝
- **stalled 拍人摘要**（F52）：边沿 escalate 并入末条消息摘要（oc.last_message＝GET /session/{sid}/message 尾条，2.2.2 记录 role 落 type 字段、assistant.content 内 tool part 带 name＋state.title）；获取失败（异常/空）吞掉照常拍人（同 email 尽力而为）；摘要要素系会话侧供给文本——并权威正文前同 raw 口径拍平（防伪造服务行），缺 time.created 降级省略年龄段；判据（busy/stale_candidates）零改动
- **僵态自检提示**（F70）：新进候选集拍人后向 worker prompt 注入一次自检（不强制打断/取消/重派；注入 False/异常同轮不重试、不阻断拍人）；离开候选集复位＋ag-0f537d 退避窗外再随升级提示；主会话免通知通道/邮件与其余失控 kind 零变化
- **board 手动 worker 提示**（F73）：board 任务行 `p` 直发 F70 同源自检、`P` 单行自定义（Esc 取消/空文本缺省）；任意选中任务可触发，不限制僵态；`/task_nudge` 是 board 内部端点不进 MCP 面——root 任意任务、router 血统派发方限己任务；无 worker 零注入零审计，实际注入尝试落 worker_nudge 审计（不落自定义正文）
- **驻留 done 取消结算不变量**（F36）：cancel 按 in_gate 分流——门内排队（gate_tail 消费）、驻留（in_gate=False）直结（State.settle_parked_cancel）；否则 pending 悬挂至重启；新增「驻留 done」类出口须同步核查取消结算面
- **三访问层**：agorad 内域核心＋oc（opencode API）＋store（账本）＋gitx（worktree）
- **12+1 工具面**：12 服务端端点（httpd._TOOLS）＋壳层 wait＝MCP 面 13 工具（agora_mcp._TOOLS）
- **会话牌认证**：root/dispatcher/worker 角色矩阵＋附牌链
- **验收授权全局角色判定**（F37，2026-11-01）：worker 保留嵌套建单/派发，但 verify_cmd 写面（task_create 携带＋task_update 登记）一律按 token 全局 role 拒——子任务局部 dispatcher 归属不构成授权；建单 project_dir/target_branch 强制继承现役父任务，verify_pending 自旗拒且豁免旗不随父，verify 字典缺省随父——未获配置 dispatch 硬闸拒
- **门记录豁免作用域约束**（F38，2026-11-01）：basename 级豁免（.omo/.req-gate/.review-loop）须配作用域腿——写目标 ∈ 当前 env（cred.envDir）或当前仓根才豁免，跨 env/跨仓一律拒；「路径含字样即放行」类豁免是投毒面，放宽只认工作区＋精确路径授权
- **quick 微任务车道**（F65/F67）：task_create(quick=true) 建单原子登记——验收按账本历史动态判定（同仓 merged 非 quick 的 verify.cmd 唯一最高频且 ≥2 次；证据不足即拒并报候选，quick 行不计证据；自带 verify_cmd 即拒）；合并门前量 merge-base 累计 diff，超 AGORA_QUICK_MAX_FILES/LINES（缺省 3/30）按 verify 红既有路径退回（复用 verify-failed＋3-strike 零新状态）；BOOT 减配砍嵌套/协作/沉淀三行；非 quick 任务零变化
- **零提交 done 拒收**（F69；ag-1ae0f1 空集放行）：done 受理点校验 merge-base --is-ancestor 目标基线（含 origin，ag-49312d 口径）——空集不再自动拒收：env HEAD 相对起点 base 有前进（dispatch 落账 env_base）或前次受理 commit 在目标支可达即放行；真零提交按锚拒收同款弹回 worker；no-op 出口＝worker post(kind=question) 申报＋派发方 cancel 归档（F78/F81 对齐）；不新增「驻留 done」出口（F36 护栏）
- **CLI 派发错址自愈**（F75）：无头派发以 root_sid 记真建单人；health 启动/tick 修 active 顶层错址；to=root 积压 replay_of 幂等补交；真 headless/嵌套/终态不动
- **写闸双路径不变量**（F84）：worker 原生 edit/write 放行须 cwd 与写入目标同在任务 env；仅 cwd 合法而 target 越界必拒，拒因点名 target
- **凭据与消息并发不变量**（F85-F87）：task_dispatch 公共响应不带 token；Auth 修改＋ephemeral 落盘同临界区；在线注入用 inflight 持交付权，check_mail 游标受本收件最老 inflight ts 下界约束
- **账本热读缓存**（F92）：消息/事件惰性缓存，append 写盘成功后同锁发布；消息按 id 保序，读取一层 dict 拷贝隔离调用方；热读零触盘但仍非索引查询
- **根级未跟踪隐藏目录自动豁免**（F97）：ensure_clean 脏面全为根级未跟踪隐藏整目录（`?? .dir/`）→追加中央 ignore.roster→重写 info/exclude→同轮重试继续合并；混合脏面零部分豁免照旧弹回；首检/终检入册都并入 F35 闸体检测面，merged 通知带清单＋auto_ignore 审计；控制字符目录名不自动豁免（名册一行一条）
- **verify 命令卫生闸**（F99，2026-11-12，ag-df192c 假红）：verify 命令在登记面（task_create/update_verify）过纯静态检查（shlex 词法＋realpath 归一，不执行）——ABSOLUTE_CD 与主仓内绝对路径（PROJECT_PATH）阻断、HOME 全局状态目录（GLOBAL_STATE）仅告警；引号字面量放行（grep 模式不误杀）、shlex 无法解析静默放行（fail-open）；venv/.venv/node_modules/site-packages 按路径段豁免（env 内自带副本）；quick 历史候选先滤 blocking 再计票；doctor verify_hygiene_findings 只读审计非终态任务（存量命令照跑，靠审计可见）；检查器经 main.assemble 构造注入（core 禁兄弟 import）
- **交付权威分治**（F100/F101/F102→F108 修订，2026-11-16；F109 零网络，2026-11-17；F110 交付终局三修，2026-11-17）：external_branch＝外部派发方权威（agora 只 handoff 不推不合，外部 ff-only 推交付分支、diverged 人工门）；managed＝一律本地权威（F108 废除 F98 远端优先——origin 在位零 fetch 零 push、不改变定基/交付面：本地钉死支定基→ff/rebase≤3 总尝试→集成 verify→advance 本地 CAS ff-only 推进，被检出＝检出内 merge --ff-only，脏/占用目标＝终局 local_target_dirty/busy 绝不伪装 pending；origin 由派发方自推）；建单不点名 target_branch 缺省＝主检出当前分支（detached/解析失败回退仓默认支＋审计）。F109 起全栈零网络——baseline/contains 恒本地支 ref（不 fetch 不以 origin 作基）、legacy 门尾 origin 推送与远端任务支清理移除（归派发方）、recover_managed 探针恒本地、gitx 远端原语（push/push_commit/delete_branch/fetch_origin_branch/remote_contains/sync_local_target/has_origin/strictly_behind/_net）整体删除；「人工上游合入」识别点后移至集成段幻影守卫兜底。F110 补三缺口：non_ff 换基重排废除（task_deliver 确认点 is_ancestor 预判——非 handoff 祖先直接 diverged 不烧集成 verify，已是祖先协议矛盾拒，base 不可解析 external_base）；managed delivered_at＋publication ahead>0 超龄升级 unpublished（merged 通知附 origin 自推提醒）；external handoff_at 驻留超龄升级 external-stale（health 通知通道＋邮件，退避，与 worker 活性无关）。多实例同仓安全＝F96 实例属主 env 命名＋仓级交付锁串行终推＋精确路径 worktree 注销（禁 F96 前后新旧实例混写同仓）；端到端证明＝tests/e2e/multi_instance_delivery.py（双真实实例九场景：锁串行线性/同源双克隆本地各推/远端漂移无感/冲突终局/origin 在位本地推进/CAS 与脏目标/external 全链/换基过期拒/实例属主清理）
- **CLI cancel root 通道**（F104，2026-11-13，ag-4e614d）：`agora cancel <tid> [--force]`＝操作者侧取消通道（discover 同形薄代理 /task_cancel，服务端归属细判/F28/依赖确认零改动）——MCP dispatcher 牌取消他池任务必被归属细判拒（安全不变量非 bug），孤儿任务收尾走 root CLI；退出码 0＝cancelled>=1 或 dependency_skip_confirmed、1＝已终态 noop 或 worker_busy（--force 透传）、2＝异常；CLI 自此 dispatch/cancel 双写面（「dispatch 为唯一写面」口径废止）
- **GitStore 垂直切片＋主集线**（F147/F148，2026-11-21）：Git 记账后备＝裸仓 state/journal.git（HEAD 符号→refs/agora/journal，六键 fsync 配置；外来账本 agora.db/tasks.jsonl 在而 journal 缺席构造即拒防 split-brain）；UoW overlay（读己之写）＋临时 index read-tree→write-tree→commit-tree(-p HEAD)→update-ref CAS（空历史首笔也 CAS）＝每笔 UoW 恰一 tx＋全部变更对象版本合成单 commit；canonical objects/<族>/<bucket>/…（bucket＝sha256(id/seq) 前 2+2 hex 拆目录；credentials/events 按 F147 裁定同款扩族）＋tx/<bucket>/<seq>.json，相邻提交 diff 只增（不可变）；标识符（消息 id/事件 seq/tx seq/对象版本）高水位分配弃单不复用；启动重放 fail-closed（对象头/路径/bucket/tx 闭合/meta↔body 配对全校验，坏件专用错不外逃裸异常）；git 谓词白名单精确 13 plumbing 动词圈禁 gitstore 模块（journal.git 字样全 agorad 唯一落点，UoW 守卫禁网络/业务子进程——自有 git 经 import 时捕获的真 Popen 旁路）；SQLite Storage 行为零改动、不接 compose。F148＝main 三补丁 chronological cherry-pick 线性入 feat/gitstore-v1（零 merge commit、cherry 全 patch-equivalent、冲突保留双方语义——worktree 落位闸/audit 管道与 GitStore 并存）。已知有意差异仅三处（None vs "" 读回：credential.task_id/event.task；嵌套 UoW 文案）——F149 差分 allowlist 钉死
- **缺省 deliverable 派生归服务层单点**（F222，2026-11-29，ag-211e5c）：contracts.validate_task_create 不派生业务缺省——缺席 deliverable＝None 直落服务层（tasksvc None→managed 初始行，F94 口径），out_of_band/external_branch 仅显式声明；/v3 与 legacy 两面经规范形逐键合流，adapter 的 v2 缺席补偿补丁（强制后改回 None）随之删除——它是分叉表征而非语义。两教训：①「v2 语义」注释与 v2 实行为相反会静默吞交付（/v3 缺省单被路由 review-only 零合入、交付物滞留对象库，ag-75f78a/F220）；②边缘强制缺省会误触下游显式判定（worker 经 /v3 建子单被 _worker_matrix「is not None」误判显式 deliverable 恒 403）。跨版本边界：改动前持久化的 /v3 行 deliverable=out_of_band 与新建同 client_key 载荷（None）比对会 409——设计内冲突响应非幂等命中
- **危险工具审批闸（协议式写闸姊妹腿）**（F225，2026-11-29，ag-57bef7）：危险类工具调用（git push 全形态/rm/git clean/git reset --hard/git branch -D＋名册 .agora/dangerous-tools 子串增补）必须携经服务核验的批准引用——approved∧spec hash 匹配才放行（/approval_check 无鉴权信息面＝cred_for_sid 同判例；引用通道 input._approval（MCP）或 AGORA_APPROVAL= 前缀（bash））。三不变量：①spec 绑定单源在服务侧（worker 登记原文 {tool,input} 照录——LLM 不自算 hash；_norm_spec 剥 _-键/引用前缀后字面精确比对，无空白折叠——引号内空白差异即不匹配）；②无本地缓存（每调用现查服务——状态翻转即时生效）；③身份未知 fail-closed（not_worker＝主会话＝批准方放行）。已知接受面：approved 引用＝同 spec 永久能力令牌（无消费/时效）；嵌套解释器（sh -c 内嵌）与名册外非命令面不辖；同 approval_key 幂等返原行——终态后重登须换 key（拒因已载）。评审环教训：跨语言契约两侧各自 stub 自证＝双绿假象（信封漂移 blocker 三册齐报）——跨语言面须两侧测试形状互证或真服务端到端锁
- **MCP 壳冷启动自愈**（F230，2026-11-30，ag-f2146f）：v3 tools 面首败（连接拒/未发现＝OSError 非 HTTPError）自 lift 恰一次（detached spawn＋agorad flock 单实例保与插件并发无害；AGORAD_URL 显式面不越权代拉；OC 发现归 agorad 自解析壳零复制）＋3 次退避重试（0.5/1/2s、首试零退避、每试重读 service.json——lift 换口自愈），重试期间不抛错不退出（stdio 挂起等就绪＝正常冷启动语义），耗尽才 -32000 如实报因；HTTPError/ValueError＝服务已应答不重试；失败不 memo（后续调用重跑周期＝daemon 迟起自愈路径，代价＝宕机态每调用 +3.5s——恢复性优先于失败态延迟，与 lift.ts ensureOnce 失败 memo 的取舍相反属有意）
- **zombie 残值保底**（F239，2026-12-02，ag-1fdd9d）：僵死升级前探 env 未交付 commit（salvage_probe fail-open）→rescue_ref 锚主仓＋salvage_anchor 审计＋escalate note 残值行；与 F235 共用 refs/agora/rescue/<tid> 后写覆盖；锚分名空间见 F240；详见 modules/session-lifecycle.md §5
- **编排计划助手三面分治**（F242–F250，2026-12-05，ag-9f9642）：orch 族只碰编排单零写账本、apply 顶层唯一建单入口（client_key＝orch:<page>:<label> 幂等＋拓扑序建单＋after 回读核对——after 建后不可补且不在幂等九字段之列）、briefing 只读；关系三值以失败语义分界（依赖下发 after 级联／串行不下发无级联／独立并行）；输出预算 60 行 6000 字节；详见 modules/dispatcher-orch-cli.md

## 关键模式

- **BOOT 角色声明**：worker 出生即知工具面/等待策略/done 纪律——消除试错（狗粮实证零权限试错）
- **enforce 部署缝隙**：源码改动须重跑 install.sh（拷贝非引用）——改 BOOT/代码后忘重跑是最常见部署坑
- **评审环锚绑定**：done 前提＝.review-loop/.last-reviewed == HEAD（代码被审过且绿）
- **摩擦驱动迭代**：狗粮两口实证——第一口 2 次被拒 9 事件；第二口零被拒 7 事件
- **AGORA_HOME 指针与读守卫**（gt-32c051/gt-54f874）：MCP 壳/install 写 ~/.agora-home 单行指针，组件 env>指针>缺省 发现；插件判定链不跟随（被辖方可写文件不作信任锚）；指针读在 discover 出口形状校验收口——半写件抛 TypeError/InvalidURL 不在 (OSError,ValueError,KeyError) 元组内，守卫补 TypeError；控制符牌一律拒读（obs-fold 折行合法，只拒换行不够）
- **TUI 行号与桶行固顶**（gt-c3c74f/gt-8d5761/gt-cb1075）：curses 行算术防 h 过小出负（max(0,·)）；远端 JSON 定深的遍历禁递归用显式栈；键位辅助空滑回退须用按键前行 origin（回退到进辅助时桶行＝光标隐身）；桶行固顶画滚动窗外，clamp_view 加 nb 参钳 [nb, len-visible]，矮屏任务区允许 0
- **install 生命周期与 setsid**（gt-71b6af）：install 只停自拉实例，装后服务由插件 lift 拉起（MCP 壳仅消费）；setsid 脚本上下文原位 exec 不 fork（$! 即 daemon pid）；验脱会话须装后以同启动行自拉安装位载荷——装中观察有竞态窗不可靠
- **内存态心跳禁走落盘字段路径**（gt-a18ef6 事故实证）：health.touch→set_fields(last_seen) 每调用触发全量快照追加，O(调用数) 撑爆 tasks.jsonl（4.4GB 实证）；「崩溃回退接受」的内存态字段（last_seen/mail_read）一律走专用内存方法，set_fields 只收实质变更；重启回退由 F15 env 活性＋busy 免判兜底
- **账本尾读＋有界瘦身**（gt-a02ab1）：load_state 只 seek 末 1MB 解析完整行——启动耗时与账本大小解耦；追加超 500 行即原子重写仅留末完整行（flock 单写者安全，禁每次追加全文件重扫），重写时机避开启动路径
- **运行时管道显式解码**（ag-fa17e4→ag-e96140 实证）：subprocess 管道/文件读一律显式 encoding="utf-8", errors="replace"——text=True 严格解码遇非 UTF-8 崩在 communicate()；git log 坏字节自重编码到不了本侧，git diff 内容行是原样字节流（U+FFFD 断言只落 diff 路径）；有 try 的静态配置读保持严格
- **任务 id 前缀契约词散布面**（gt-99ae7b）：交替正则写 (?:gt|task)- 丢字面 task- 使 verify grep 失配（须 (gt-\S+|task-\S+)）；e2e 有 startswith("gt-") 硬编码单测盖不到——改前缀先 grep 全仓含测试/文档断言面
- **worker 原生写被自家闸拦的通道**（gt-99ae7b）：凭据缓存空时 edit/write 全拦、req-gate 拦首写——原生 write 落 /tmp/opencode 补丁文件＋git apply --unidiff-zero stdin 打零上下文补丁；hunk 行数计数必须准确，少一行 git 静默截尾（EOF 语法错才暴露）
- **合成消息不触发 prompt hook**（task-fb8b01，F25 根因）：v2.2.0 契约明示 synthetic 控制不走 prompt admission hook——inject_silent 对插件 onInject 永不可达；自愈＝对 /api/session/{sid}/prompt 以真实 prompt 重注 BOOT+credential 两消息（配方随 F26 落任务页）；诊断教训：黑盒排障逐项核前提，勿信「凭据清零」惯性叙事
- **mcp_shell 白名单封死执行向量**（task-fb8b01）：ALLOW_COMMANDS 外全拒，并封 git -c、git config、find -exec、awk system() 旁路；worker 跑 verify 合法通道＝一次性 opencode API 会话（POST→move→prompt→GET→DELETE）或交服务侧 merge 门自跑
- **计数声明须分面**（ocr 实证）：同一「工具数」三面异值——MCP tools/list=13（含 wait）、HTTP 端点=12（wait 壳层拦截不转发）、旧注释 12——blanket 替换改错事实；改计数先 grep 各消费面逐面改
- **Python 地板=3.10**（PEP 604 实证）：str | None 运行时注解且无 __future__ import（access/oc.py、access/store.py）——3.8/3.9 导入即 TypeError；README/CI 以 3.10/3.12 为地板，勿回写 ≥3.8
- **并发附牌单飞**（ag-6099ba）：Promise.all 并发 agora MCP 调用须共享 per-sid 在途 cred 拉取——否则次调落 30s 节流空窗（lastVerdict 尚空）回放 throttled→零牌即时拒，Promise.all 首拒取消在途首拉兄弟调用＝静默丢投（模型据单一 wiki 错误误读「已发成功」）；cred_pull 审计行有无＝拉取分支判决性探针；拒因文案须写明「未送达（非服务拒）」防误读
- **Bun.spawn detached 等价 setsid**（F27 实证）：detached:true 子进程 sess≠父（POSIX 新会话/Windows 新进程组），插件拉起不依赖 setsid 包装；install.sh macOS 缺 setsid 走 nohup 兜底（击杀语义不变）
- **维护者自编辑通道**（F27/task-305aff）：enforce ON 下 root 亦被拦（零信任）——维护者直改主检出＝root 拨 enforce off→编辑→on（MCP enforce 工具，审计留痕）；check_mail 附牌回落只回填 MCP 面、不回填 hook 面缓存（两缓存分离）
- **wheel 数据面两坑＋argv 假象**（F31，53fb8ec）：importlib RECORD 是安装态，locate_file 以 site-packages 为基——兜底 Path(sys.prefix)/rel 双态通吃；data-files 目的地键须保源目录名（与 install.sh 布局名实冲突即 cp 落空）；python3 -c 的 argv[0] 是字面 -c，首参自 argv[1] 起
- **O_CREAT mode 仅建时生效**（ag-20898a）：os.open(0o600) 对已存在件不收紧、O_TRUNC 只清内容——崩溃残留 0644 中转件被复用即「重写自愈」静默失效；权限敏感中转件建后必补 os.fchmod(fd, mode)，测试预置遗留终件＋遗留中转件两路断言
- **rebase 冲突态检测须双 backend 目录**（F32/ag-4b300d）：sequencer 目录随 backend 分叉——merge 停 rebase-merge、apply 停 rebase-apply，单查其一即把真冲突误判环境病；定式＝rev-parse --git-path 两目录逐一探测，任一在位→abort→冲突，皆缺才按环境病上抛（分类先于动作）
- **递归引用图遍历必带 visited＋显式栈**（F38 W-2）：after 环无校验→stop_after_failed 下钻 RecursionError（落假 reclaim_failed 审计）；定式＝起点自身入 seen、已访问不下钻、dispatch 沿 after 链查自引用/成环拒派报因含路径；visited 只消环不消链深，递归版长链仍引爆
- **网络子进程超时杀按进程组**（F-1）：git push 类派生 ssh 孙进程——start_new_session＋TimeoutExpired 时 os.killpg(SIGKILL)＋宽限收尸（逃逸后代持管道弃读防挂死）；只杀直接子＝孤儿累积（gate runner 同款对齐）
- **BOOT 钉死命令双判据**（ag-345dcb，ag-aa8798 后续）：往 BOOT/行为指令文本里钉自查命令示例时必须核两面——①通道可用性（示例命令是否在 worker 实际执行通道可跑：pgrep/docker 不在 mcp-shell 白名单，须同步指路原生 shell，否则纪律 100% 摩擦）；②所有权视角一致性（pgrep/docker ps 是宿主全局视角而纪律所有权是 env 局部——同机多 worktree 常态下他任务/gate 构建恒命中，须限定「只认 cmdline 命中本 env 路径的进程行，他人任务的不算」，否则退化为等他任务的永等死锁）；reinject 短 boot（recover.py::_boot）不携本纪律属已知覆盖缺口（任务规格明禁改加载逻辑，待后续任务）
- **e2e 裸拉 MCP 必沙箱 HOME**（20261112-081929-95c0）：直拉 agora_mcp.py 只覆写 AGORA_HOME 不够——write_pointer 仍写宿主 ~/.agora-home；子进程 env 必同时覆写 HOME，红跑后核对/恢复宿主指针
- **AGORAD_SCRIPT 毒丸逐字契约**（F230 ocr 环实证，2026-11-30）：env 脚本值须逐字生效——/dev/null＝dsh/pi worker 隔离面防拉真 agorad 毒丸（F182，dsh-shim/run-worker.sh:46、pi-shim/run-pi-worker.sh:73）、不存在路径＝e2e 拒拉（t2/t3）；解析序对 env 候选加 is_file 类存在性过滤会击穿毒丸（/dev/null 非 regular file 被弃→回退真脚本）；lift 失败须 stderr 留诊断防最终报因只含连接层而丢 lift 因
- **聚合计数与逐条过滤必须同源单点**（ag-419ad3，2026-11-30）：board_tui 计数行取服务端 buckets、桶视图过滤走本地 _bucket，两套口径漂移——服务端"失败"＝blocked＋delivery.status=failed（adapter.buckets），本地把 blocked 无条件归"阻塞"，实测 Failed=1 无条目（错显 Blocked 桶，按 3 键空）；修＝_bucket/_domain 改收 task dict 逐支镜像 adapter.buckets（失败沿用 blocked 色）；定式＝凡"计数取 A 面、过滤取 B 面"双路径，改口径必两侧同 diff，行为探针须 base 红（旧签名对 dict 返"在飞"）才有判别力

## 已知接受面

- bash 直写绕闸（审计兜底）
- 偷牌（同机同用户信任模型）
- 评审锚自写（服务只读不证真）
- root 回落权限面（B1：缺 cred 会话暂获 root 工具面）

## 模块列表

| Module | Description | Summary Path | Detail Directory |
|--------|-------------|--------------|------------------|
| multi-harness | 多 harness worker（opencode/dsh/pi）全弧知识：三段式落地法、共享核心契约、双桥先例、容器配方、坑位八条（Req: F195） | ./docs/agents/knowledge/modules/multi-harness.md | ./docs/agents/knowledge/modules/ |
| session-lifecycle | 会话生命周期弧线（2026-11-29/30 实战）：判僵三级分诊、世代追踪零误判证据、陈旧 env 反噬族四杀弹道、八误报三查取证法、40min 慢恢复时序、服务重启预案清单（Req: F233） | ./docs/agents/knowledge/modules/session-lifecycle.md | ./docs/agents/knowledge/modules/ |
| installer | install.sh 装机模型（ag-3ee03d 沉淀）：agorad 生命周期 v2（service 不入自启＋path 监听 service.json 拉起）、守卫三则幂等、bash 线性套件 grep 结构锚判别力、F218 legacy 分支保留裁定 | ./docs/agents/knowledge/modules/installer.md | ./docs/agents/knowledge/modules/ |
| dispatcher-orch-cli | 编排计划助手全弧知识（F242–F250）：orch 族零写账本／apply 唯一建单入口／briefing 只读三面分治、关系三值失败语义、幂等键＋after 建后不可补、输出预算、失败经验六条（F249/F250/F248/F111 出处）、运维要点（Req: F251） | ./docs/agents/knowledge/modules/dispatcher-orch-cli.md | ./docs/agents/knowledge/modules/ |
