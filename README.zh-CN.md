# agents-agora

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)](https://www.python.org)

[English](README.md) | [简体中文](README.zh-CN.md)

面向 coding agents 的多 agent 委托协作层。装上即把你的主会话升级为**编排 agent**——**LLM 规划，机器验证**。每任务独立 git worktree，只有验证过的代码才会被合并。worker 就是普通的 coding-agent 会话——AGENTS.md 等仓内约定在 worker 里照常生效。

一个控制面，三种 harness：

| Harness | 角色 | worker 形态 |
|---|---|---|
| [opencode](https://opencode.ai) v2 | 原生调度面 | 本机会话 |
| dsh | 容器化 worker | docker，全链：BOOT → 凭据 → 受闸作业 → 容器内提交 → done |
| pi | 容器化 worker | docker，同款全链 |

```text
你：  "修一下 repoB 的登录 bug，跑 pytest -q，绿了就合并"
agora：  └─ 在隔离的 git worktree 里派一个 worker
           worker 修复 → 服务亲自跑 pytest → 评审绿 → ff-only 合并
你：  "进展如何？"   →   看板：✅ 已合并
```

一句话说清差异：**LLM 握方向盘，机器握刹车。** 编排权——跑什么、什么顺序、何时重排——留在对话里，运行中浮现的意图（*"把同样的修复再应用到 repoB 和 repoC"*）当场变成新调度。而这里 agent 不能给自己的作业打分：verify 命令在服务侧执行而非 worker 侧——绿＝测试真的在要合并的那个提交上跑过。

> **Super Agent 三支柱**：本仓为「调度」支柱（Router）。另两根：[silicon-memory](https://github.com/guangbin79/silicon-memory)（存算分离：记忆/状态层）· [coding-gates](https://github.com/guangbin79/coding-gates)（质量监督门）。三仓协同构成 super agent 实现。

## 快速开始

前置：[opencode](https://opencode.ai) v2（`curl -fsSL https://opencode.ai/v2/install | bash`）、[bun](https://bun.sh)（`curl -fsSL https://bun.sh/install | bash`）、`git`、`python3` ≥ 3.10（仅标准库，零 pip 依赖）。派发 dsh/pi harness 任务另需 docker 与对应 worker 镜像（`dsh-shim/`／`pi-shim/` 自建）。

```bash
git clone https://github.com/guangbin79/agents-agora.git
cd agents-agora && ./install.sh
```

PyPI 安装路——与上等价，无需 clone（上方 git 路保留为源码形态）：

```bash
pipx install agents-agora
agora-install
```

装完即用。安装脚本幂等（可重复跑）；注册 MCP、复制插件与 skills，root 凭据落在 `$AGORA_HOME/.agora/root.token`（0600）。

之后正常和 opencode 会话对话即可：

| 你说 | 发生什么 |
|---|---|
| *"让 agent 修 repoY 的 X，用 `pytest -q` 验证"* | 建任务，worker 派发进独立 worktree |
| *"进展如何？"* | 实时看板：五桶、依赖链、失控告警流 |
| *"停掉那个任务"* | 级联取消（带确认） |
| *"repoA 升级依赖，然后把同样的修复应用到 repoB 和 repoC"* | `after:` 依赖链——B、C 等 A；无关仓并行 |

独立仪表盘：`agora-board`（vi 键位 TUI）。更新：`git pull && ./install.sh`。

## 定位

| | LLM 主导编排 | 机器执行质量门 |
|---|:---:|:---:|
| 任务图编排器（一次规划、执行静态图） | ✗ | ✓ |
| Agent 集群框架 | ✓ | ✗（agent 自报） |
| **agents-agora** | ✓ | ✓ |

编排需要模型的灵活性——真实意图在对话中浮现，不在预先的计划里；合并质量不能信任 agent——必须在 agent 伪造不了的地方执行。多数项目只占一边；agora 押注你两者都要。

把会话变成编排器并非独此一家——子代理树也能做。开源且模型中立的栈上独有的，是**让编排者保持诚实的控制面**：verify 门、角色分权凭据、只追加审计，作为 agent 改写不了的独立服务运行。原生工具明天可能收编这些；今天这个缝是真实的。

这套控制面实际买到两件事：

- **单仓：强制 worktree 写入。** 插件闸＋会话牌把 agent 的每次编辑都钉进任务自己的 worktree——主检出永不被碰。约定升级为机制。
- **多仓：一个根 agent，兄弟仓协同。** 挂在父目录的单会话用 `after:` 编排跨仓链——下游任务经 `../` 兄弟目录布局看到上游仓的合并形态，无关仓并行。

**诚实的代价**（同样是你可能不选它的理由）：

- 建单时 `verify_cmd` 写错会卡死任务——安全方向失败：worker 改不了 verify，最坏是卡任务、绝不是脏合并
- 主会话上下文是编排瓶颈——所以才有 `agora-board`：五桶状态一眼尽收，不烧对话窗口
- 每个调度决策都是一次模型调用——任务能预先分解成干净静态图的场景，零 token 编排器更便宜也更可复现
- 多 harness 容器 worker（dsh/pi）带生命周期负担：env 内每任务 worker home（`.dsh-worker-home`／`.pi-worker-home`）、需自建并保持 git 面新鲜的 docker 镜像、agorad 进程 env 携模型 API key（`GLM_API_KEY`）

## 工作原理

```text
人 ──▶ 主会话（skills: agora-dispatch / agora-dispatch-gate / agora-ops）
           │  MCP（24 工具）
           ▼
      agorad — localhost 上的 Python stdlib 服务
      状态权威（git journal） · verify 门 · 自动合并 · 消息路由 · 崩溃恢复 · 审计
           │
      各任务 git worktree（强制隔离；worker＝opencode 本机会话或 dsh/pi 容器）
```

任务生命周期：`创建 → 派发 → worker 干活 → verify（服务真跑）→ 自动合并（ff-only）→ 关闭`

账本栈：agorad 恒跑 v3+git 唯一后端——只追加的 git journal（`state/journal.git`）是唯一权威，派生平铺视图（`$AGORA_HOME/view/`）供人/脚本直读；无 JSONL、无 SQLite 账本。从 v2 时代升级＝全新 `AGORA_HOME` 从头开始（有意不做数据迁移——仓史的 `v2-final` tag 保留旧差分基线）。

装好后，你的会话获得三个 skill（agora-dispatch / agora-dispatch-gate / agora-ops）与 24 个 MCP 工具。没有后台规划器：与你对话的模型**就是**编排者——建单、`after:` 链、取消、失控应答，全部是模型基于对话上下文的实时决策。agorad 只做状态权威：verify 执行者、合并门、消息路由、审计账本。

`$AGORA_HOME/wiki/` 下的 wiki 页（`tasks/` 服务独占前缀之外）经 `wiki_write`/`wiki_read` 开放。缺省写＝整页覆写；`mode:"append"`＝服务端原子追加（存储写锁内读-拼-写，原文无尾换行先补 `\n`）；`wiki_read` 返回页文本与 `hash`（sha256）——作 `expected_hash` 回传即得 CAS 防覆写：不匹配 409 拒写并回实况哈希，页面零改动（F180）。客户端「整页读→拼→写回」竞态（F106 事故形态）由服务端收口。wiki_write 的 path 以 wiki 根为基——勿带 `wiki/` 前缀（此类写被服务端拒收；带前缀会双层嵌套落 `wiki/wiki/`，F219）。

## 两道质量闸

**verify 门**——不可协商的那道。验收命令在建单时登记（`task_create(verify_cmd="pytest -q")`，或 `verify_pending: true` 延后登记）。worker 上行 verify 提案在落库前先过机械预检（F175）——F99 卫生规则（静态检查＋/bin/sh -n 语法）在传输侧拦截，脏提案直接弹回 worker、绝不送达派发方。**服务先在任务 worktree 真跑**，再在 detached 集成 worktree 中试合并并复跑（集成复跑注入 `AGORA_INTEGRATION_BASE`＝本轮集成基线——managed 本地 tip／external 外部 base／legacy 基线头，export 前缀对整条命令链生效，基线同时记入 artifact meta 的 `extra.integration_base`；任务 env 运行与 base 探针不注入，F123）；两次全绿才推进目标分支，集成失败和测试副作用都不会碰主检出。任务 env 运行前先过 base-red 探针（F107）：同一命令在任务起点 base 的 detached worktree 上先跑一次——红＝命令能区分任务前后（FAIL_TO_PASS 纪律）；绿且无豁免＝硬拒弹回 worker——换有判别力的验收命令，或建单时由派发方豁免（`verify_base_exempt: true`；quick 任务自动豁免；worker 自己无豁免权）。探针每任务只跑一次：结果缓存于任务行（命令＋base 双键），reopen 不重跑；探针命令死在 base 上＝判别红放行（缺文件形态：任务自建测试脚本在起点不存在——真死命令由 env 阶段命令死分类兜底）；探针超硬顶＝任务驻留 done 分类路由派发方——不弹 worker、不计连败。全新检出自动预置依赖物：目标提交记录的 gitlink 从本地主检出填充——零网络零凭据；参考源缺 pin 则跳过并留痕，绝不联网拉取。git-lfs 跟踪的文件同样从共享本地 LFS 对象库物化（文件只剩指针＝本地缺对象的症状，如实报告、绝不联网 fetch）。合并落账即本地权威交付，服务侧不推 `origin`、不删远端任务支——origin 同步与远端分支清理由派发方自理（F109 零网络）。一条硬性要求：最终推进前主检出必须干净（无未提交/未跟踪改动），否则任务重开并附清理提示。门先把 `$AGORA_HOME/.agora/ignore.roster` 名册（一行一个 gitignore 模式）幂等写入仓 `.git/info/exclude`，名册路径不计入未跟踪脏。根级未跟踪隐藏目录自动豁免：脏面全为仓根下未跟踪的点开头整目录（`?? .dir/`）时，门把这些目录追加入名册、重写 exclude、同一轮重试干净检查，并在 merged 通知里列出清单；混有跟踪改动/非隐藏路径/嵌套新文件的脏面照旧重开不豁免。数据层心跳另有豁免面（clean-ignore）：在仓根 `.agora/clean-ignore`（一行一条 gitignore 风格条目）和/或部署 env `AGORA_CLEAN_IGNORE`（逗号分隔）声明路径，按仓根锚定的目录前缀语义匹配，声明路径上的改动（无论跟踪与否）不再拦门。与名册分工：名册经 `info/exclude` 让未跟踪路径在 `git status` 隐身，clean-ignore 则在干净检查本身豁免声明路径（含跟踪改动）——任务交付物勿放声明路径，改了门看不见。每次运行有双顶：软顶（缺省 300 秒）到点只提醒派发方一次——仍在跑、无需操作；硬顶（缺省 4× 软顶）到点终止进程组。硬顶击穿（rc=124）附输出尾路由派发方：不弹 worker、不计连败、任务驻留 done。红＝worker 收到输出重试；三连败＝blocked＋失控告警。worker 无法跳过、伪造或自报结果。门按仓分池（F112）：同仓任务串行过门（仓级交付锁本就同仓互斥），跨仓任务并行——单仓长 verify 不再堵死全部门流量。车道之上，每次门运行再持跨进程资源闸（F116）：仓级锁落仓的 git common dir（多 agorad 实例/同机其他认 flock 的 gate/checker 进程同仓互斥；持有者崩溃由内核自动释放）＋`$AGORA_HOME` 下全仓共享的全局槽闸，限制同时过门的异仓数（`AGORA_GATE_MAX_CONCURRENT` 正整数、缺省 1、坏值启动即拒；同仓并发恒 1 不可配——旋钮只放宽异仓并行）。排队任务保持 done 态、任务行与看板 full view 呈现 `gate_resource.waiting`、落 `gate_resource_wait/acquire/release` 三类事件；排队时间不计 verify 预算与门看门狗——预算自获锁后起算。可选门审（F114）：`task_create(review_cmd=...)` 登记评审命令（仅派发方/root，与 verify_cmd 同卫生闸），verify 绿后服务亲自在 env 执行（注入 `AGORA_REVIEW_BASE`＝任务起点，export 前缀对整条命令链生效——F123；`VAR=x cmd` 前缀赋值对 `cd x && pytest` 只作用于 cd）——rc≠0 弹回 worker（独立连败 `review_fail_streak`，3 次分歧转 blocked 人工判读代码 vs 评审器）；在案时 worker 锚申报面全免，评审「绿灯」从工人申报变服务记录。命令卫生在登记时静态检查（F99）：只做文本词法分析、不执行——绝对 `cd`/`pushd`，或落主仓内且非依赖目录（`venv/`、`node_modules/` 等）的绝对路径（含 `$HOME`/`~` 展开；裸 token 与 `VAR=` 赋值形态）即拒并附修复指引；`--flag=<绝对路径>` 选项值形态不查——选项值同样写相对路径；`~/.config` 等全局状态目录仅告警。相对路径、主仓外绝对工具链、跨仓引用、依赖目录放行。闸前已登记的存量命令照常执行——`doctor` 只读审计（`verify_hygiene_findings`）不重写，quick 车道历史计票先滤掉逃逸命令。登记前还做 shell 语法预检（F123）：命令文本经 `/bin/sh -n -c` 只解析不执行——与生产 runner（shell=True）同方言，也是语法判定的唯一权威：合法 `&&`/`||`/`|`/`;`、相对 `cd`、多行命令放行；未闭合 quote、`if/then/fi` 结构错误在写入前拒绝（任务行零改写、不计连败）；EOF 隐式终止的 heredoc 照生产语义放行；预检器自身不可用（/bin/sh 缺失/超时）＝fail-closed 拒登记、不静默放行。quick 车道历史计票同样滤掉语法坏命令。每次门执行（base 探针/verify/门审/集成 verify）都把完整不截断输出与元数据作为执行产物落盘到 `$AGORA_HOME/state/gate-artifacts/<任务>/<时间戳>-<阶段>-<序号>/`（F122）：`output.log` 存完整 combined stdout+stderr，`meta.json` 存阶段、命令、rc、时长、字节数与失败分型；任务行携带最新产物投影 `gate_artifact`，每次落盘发 `gate_artifact_written` 事件，失败通知附一行 `artifact=<路径>` 指向证据。产物按任务保留最新 `AGORA_GATE_ARTIFACT_KEEP` 个（正整数、缺省 50、坏值启动即拒），目录 0700/文件 0600。失败机械分型：`content_failed`（真红——质量连败语义不变）；`overrun`（rc=124 硬顶击穿）与 `command_dead`（exit 126/127，或 exit 2 带缺文件文案）维持既有驻留 done、路由派发方、不计连败语义；**signal** 类死亡（subprocess 负值 rc，或 rc 129–165——SIGKILL/SIGSEGV/SIGABRT，并发 oomd 形态）属机械/基础设施疑点、非质量败：任务驻留 done、连败不动、经 `verify-infra` 升级通道唤醒派发方、worker 只收等待说明。signal 驻留自带宽限计时（`AGORA_VERIFY_INFRA_GRACE` 缺省 1800 秒、坏值启动即拒）：到点派发方仍零动作（无 reverify/dispatch/cancel、无 worker 心跳、未转门内）＝服务自动重排恰一次（审计 `verify_infra_backstop`/actor=health；`awaiting_external` 永不触发），兜底重排后再败 signal 即终局 blocked（`blocked_reason=verify_infra_backstop_exhausted`）；宽限窗内 owner 任何动作即撤销计时。`runner_exception`（执行器自身抛异常）留痕产物后沿既有门内异常路径——绝不伪装 content failed。通知按可截断设计（F125）：长正文或带失败标记的注入文本在 `[agora]` 头之后、正文之前先给稳定引用行——`home=`／`msg=state/messages/<id>.md`／`page=wiki/tasks/<tid>.md`／`artifact=`（在案才有）——外层显示层截掉尾部也不丢全文指针；过程消息 digest 头部先给 `home`/`msgs_dir`/`ids`，再给 `#<id>` 前缀的 120 字符摘要；消息库 body 与 `check_mail` 返回逐字节不变，短 ack 零引用噪音。任务页带状态投影段（`gate_resource`／`gate_artifact`，`path=`/`output=` 相对 `$AGORA_HOME`），看板根列表 note 列显示 `art:<阶段>:<rc>`（escalate > 等待 > 产物优先）。

**评审门**——开放标准，评审器自带。契约只有一个锚文件：

- `done` 受理即检查锚（缺失/落后/未绿 → 拒收退回 worker；F111 起另校验链根 `.review-base`＝任务起点，漂移即拒），**合并前重验**（堵住"评审过又偷提交"的窗口；重验失败自动 reopened 回 worker 自愈，不再驻留）。零新增提交的 done 一并拒收——除非属已在目标支落库的有效交付（env HEAD 相对任务起点 base 有前进，或前次受理的 commit 已在目标支可达）；真零提交（HEAD 仍在起点 base）照拒——worker 以 post(kind=question) 首行 no-op: 申报，服务自动归档（零提交判定＋前缀判定→程序化 cancel，申报留案可翻案，F174）。
- 锚绿＋verify 绿 = 自动 ff-only 合并——任务支落后（non-ff）时门内自动 rebase 干净同步自愈，同步冲突才重开。
- 幻影合并双守卫——目标支真含交付 commit 才落 merged：空集 rebase（env boot 分支无新增提交）与幂等 ff 假成功一律弹回重报，不再账面 merged 而交付静默丢失。
- 没有 `.review-loop/` 目录？`done` 会被拒收并附补建指引——自动合并必须两道闸齐全。自治是挣来的，不是默认送的。

任何评审器都行——OpenCodeReview、CodeRabbit、人工清单——agora 只认锚。最小评审器约 10 行：

```bash
#!/usr/bin/env bash
# review-loop.sh <worktree> <target_branch> —— 每次提交后运行；未绿退出非 0
set -euo pipefail
cd "$1"
base=$(git merge-base HEAD "${2:?}"); sha=$(git rev-parse HEAD)
findings=$(your_reviewer "$(git diff "$base"..HEAD)")   # OCR / CodeRabbit / 人工清单
printf '%s\n' "$findings" | grep -qiE 'blocker|high' && { printf '%s\n' "$findings"; exit 1; }
mkdir -p .review-loop && printf '%s\n' "$sha" > .review-loop/.last-reviewed
[ -s .review-loop/.review-base ] || printf '%s\n' "$base" > .review-loop/.review-base  # F111：链根（首轮起点，续轮沿旧）
```

完整规范——契约细节、worker 协议、威胁模型、idle 自触发设计笔记：[docs/review-loop.md](docs/review-loop.md)。

## 交付语义

提交落到哪里取决于交付模式与权威所在。每个任务行带机器可读 `delivery` 投影（`mode/status/commit/base/attempt/local_status/error`）。

- **managed 任务（缺省）——一律本地权威、CAS ff-only（F108；F109 零网络）。** 钉死本地支 tip 即权威：env 以本地 tip 定基（origin 在位不 fetch）；门体在本地 tip 上集成，非 ff 则门内 detached rebase 重放、重跑集成 verify，再在仓级交付锁下经 compare-and-swap ff-only 推进本地支——绝不 push origin、不删远端任务支，origin 同步由派发方自推。干净 non-ff（他写者已推进本地支）或等锁超时消耗一次尝试，**至多三次总尝试**，耗尽即交付失败（`retry_exhausted`）；rebase 内容冲突与脏/占用目标同样是交付终局失败（`local_target_dirty`/`local_target_busy`）：任务转 `blocked`、`delivery.status=failed` 带机器可读 error，权威目标不动、不弹回 worker、不计连败——交付失败不是质量结论。启动恢复面收敛崩溃残留（探针恒本地支，零网络）；交付 failed 绝不自动重试（重派才重置投影）。
- **`external_branch` 任务——外部派发方权威。** 外部管理的开发分支：agora 不推 `origin`、不合默认支——门体在钉死支上私有验证后驻留 `done`＋`awaiting_external`（commit/base/attempt 落账，env 与凭据保留）。外部派发方经 `task_deliver` 确认：`delivered` 收口 closed；`non_ff` 携外部新 tip 先做一次本地祖先预判（F110 换基重排废除）：非 handoff 祖先＝直接 `failed/diverged` 终局（不进门队列、不烧集成 verify；已是祖先＝协议自相矛盾拒收零改写；base 不可解析＝`external_base`）——外部真分叉处置＝重派 env 按新 tip 重建或人工调和；`failed` 带 machine-readable error 转 blocked。携带过期 handoff commit 的确认一律拒绝、零状态改写。
- **交付终局观测（F110）。** external handoff 落账 `handoff_at`：驻留 `awaiting_external` 超龄（缺省 30min）经 health 升级派发方（通知通道＋可选邮件，退避重复拍）；managed delivered 落账 `delivered_at`：merged 通知在 `ahead>0` 时附「origin 未同步，请自推」，且超龄（缺省 1h）未出版经 health 再次提醒——merged≠已推送 origin，自推由派发方负责。补丁等价两层判定（F121）：交付 commit 完整 patch-id 命中 origin 窗口即视为已出版，未命中退 hunk 级——交付补丁全部 hunk 均在场（可拆散于窗口多个 commit 出版）亦视为已出版；hunk 集只取窗口内提交、须全覆盖、文件路径入哈希（无关文件同内容不互配）。
- **多实例安全。** 多个 agora 实例可操作同一仓：各实例属主自己的任务 worktree（实例成分命名；清理按精确路径注销、绝不摘他实例在册 worktree），仓级交付锁串行化最终推进，并发交付产出线性 first-parent 历史。端到端证明：`python3 tests/e2e/multi_instance_delivery.py`（两个真实服务实例、九场景）。**禁止新旧（F96 前后）agora 实例混写同一仓**——同仓全部写者必须升级到锁/实例协议。

外部派发方管理的仓（issue-agent／适配器协议：只落 `issue/<iid>-fix`、禁动 `master`）仍用 agora 的对接配方：见 [docs/issue-agent-integration.md](docs/issue-agent-integration.md)。

部署注意：插件与服务载荷是拷贝不是引用——升级 agora 仓后必须重跑 `./install.sh` **并重启服务**，否则运行中的 daemon 仍是旧交付代码。

## 核心能力

- **验证过的自治**——服务真跑测试＋评审锚绿才自动合并，且合并前重验锚
- **强制隔离**——插件级闸拦截无任务凭据的 git 仓写入；worker 碰不到你的主检出。
- **跨仓与嵌套编排**——`after:` 依赖链；worker 可创建并管理自己的子任务，结果回传后才允许父任务完成；链深（3）与并发（6）硬上限，叶子层 worker 无嵌套派发权（F41）
- **运行中任务受控等待**——与 `after:` 分工：after＝建单前依赖（阻塞派发），`task_wait(task, wait_on)`＝运行中任务才出现的依赖登记（F124）。任务保持 `running`、行加 `waiting_on` 字段——不新建生命周期状态；仅派发方/root 可调（worker 需等待经 `post(kind=question)` 请派发方）；依赖须存在、非自身、不得与既有 after/waiting_on 组合成环；依赖已终态时登记立即 resolved。等待期间 health stalled 免判（不拍僵、不注自检、不进 stale/doctor 候选——等待时长不伪造 last_seen）；依赖进 merged/closed/cancelled/blocked 后 health tick 自动清等待、审计 `wait_resolved`，并通知双方（成功＝可继续；cancelled/blocked＝需处置）；`task_wait(wait_on=null)` 人工清除恢复
- **角色分权**——root / dispatcher / worker 会话牌；worker 只能取消或登记自己子任务的 verify，不能管理父任务／他人任务或看板
- **root 牌只属 daemon 身份**——签发目标恒为常量 `sid="root"`，永不落到客户端会话 sid；root 牌携 `X-Agora-Sid` 的调用零改绑：活会话只更新 `main_sid`，任务归属改记真实调用会话 sid（链边按记录值判定）。存量「root 牌落会话 sid」的账本条目由启动维护一次性归位 `sid="root"`（旧 sid 入血统留痕，幂等，worker 在飞牌不动）；启动审计保留作残留看门——只计数不撤销（root 牌常是唯一治理凭据）
- **崩溃恢复**——任意时刻 `kill -9`；只追加状态＋worker 重启后凭原凭据重注入续跑
- **实时问责**——失控实时拍主会话；每次状态变更落只追加 git journal 审计；健康巡检兜底 dispatcher 死亡
- **同仓 peer 协同**——repo_board：同仓在飞任务摘要＋类型化留言（认领/此路不通/确认）＋认领撞车回执——同仓并行 worker 经账本协同、不互读上下文（F172/F173）
- **兼容 PR 工作流**——`task_create(target_branch="feature/x")` 合并进特性分支而非 main
- **req 编号服务端发放**——`task_create(req_id="F34")` 登记发放并查重（种子扫 `docs/reqs/`，重复发放拒绝）。服务端分配＝权威号源，worker 从任务页取号；不阻止绕过（先例约束，非闸）。生成索引（`docs/reqs/opencode-agora.md` 生成段）由验证门服务端 regen（F224）——worker 只落 `entries/F###.md`、勿碰索引；门按 regen 并集解索引冲突、交付前终态归一
- **quick 微任务**——单仓小改轻车道：`task_create(quick=true)` 免 verify_cmd，验收按账本历史动态判定（同仓 merged 非 quick 任务中唯一最高频命令且 ≥2 次；证据不足即拒并报候选——被拒直接转正规派发，无人工补表路径）；超包络（文件数/行数旋钮）在验证门被机械量出、按 verify 红退回；BOOT 减配三行信息行
- **轻量**——Python stdlib 服务，零 pip 依赖，只绑 localhost，无遥测

## 对比

| | 手动多会话 | Swarm 框架 | agents-agora |
|---|---|---|---|
| 每任务隔离 | 自己管 worktree | 视实现 | 强制（插件闸＋每任务 worktree） |
| "测试过了"的含义 | agent 自己说 | agent 自己说 | 服务亲自跑过命令 |
| 跨仓依赖 | 手动排序 | 有 | `after:` 链，无关仓并行 |
| 合并 | 手动 | 视实现 | 双闸绿才自动 |
| 审计链 | 无 | 部分 | 只追加 git journal，每次状态变更 |
| 安装足迹 | — | 重运行时 | python3 stdlib＋git＋bun |

## 配置

| 选项 | 缺省 | 说明 |
|------|------|------|
| `AGORA_HOME` | `~/.agents-agora-plaza` | 账本根目录（状态、消息、审计、wiki） |
| `$AGORA_HOME/.agora/inactive-repos` | 空 | agora 完全休眠的仓（一行一个路径） |
| `AGORA_BOARD_INTERVAL` | `5` | 仪表盘轮询间隔（秒） |
| `AGORA_HEALTH_INTERVAL` | `300` | dispatcher 健康巡检（秒） |
| `AGORA_VERIFY_TIMEOUT` | `300` | 单次任务／集成 verify 软顶（秒）：到点提醒派发方、不杀 |
| `AGORA_VERIFY_CEILING` | `4× 软顶` | 硬顶（秒）：到点终止验证进程组；超顶路由派发方（不弹 worker、任务驻留 done） |
| `AGORA_QUICK_MAX_FILES` | `3` | quick 任务包络：累计改动文件数上限，verify 前机械量出、超限按 verify 红退回 |
| `AGORA_QUICK_MAX_LINES` | `30` | quick 任务包络：累计增删行数上限，超限按 verify 红退回 worker |
| `AGORA_GATE_ARTIFACT_KEEP` | `50` | 每任务保留的 gate 执行产物目录数（`$AGORA_HOME/state/gate-artifacts/<任务>/` 下最新 N 个）；正整数，坏值启动即拒 |
| `AGORA_GATE_MAX_CONCURRENT` | `1` | 门并行旋钮（F112/F116）：可同时过门的异仓任务数上限——正整数，坏值启动即拒；同仓恒串行不可配，旋钮只放宽异仓并行 |
| `AGORA_VERIFY_INFRA_GRACE` | `1800` | signal 类失败驻留 `done` 的宽限窗口秒数（F130）：到点派发方仍零动作，服务自动重排恰一次；兜底重排后再败 signal 即转 blocked。正数，坏值启动即拒 |
| `$AGORA_HOME/.agora/agorad.env` | — | 旋钮缺省文件（`KEY=VALUE` 逐行、`#` 注释）；显式 env 优先，daemon 重启不丢 |
| `$AGORA_HOME/.agora/verify-profiles.json` | 空 | 项目级 verify 预算画像（F126）：`{"<项目仓根绝对路径>": {"timeout": 秒, "note": "可选 ≤200 字"}}`；优先级 task_create 显式 timeout > profile > `AGORA_VERIFY_TIMEOUT`；JSON/schema 非法启动即拒（报因含路径/key/字段）；重启生效 |
| `enforce` | on | 强制闸总开关（仅 root，开关留审计） |
| `$AGORA_HOME/.agora/email.json` | 关 | 僵态任务邮件提醒（`{"to","command"}`） |

注：install.sh 在 `$AGORA_HOME/.agora/agorad.env` 种 `AGORA_VERIFY_TIMEOUT=3600`——代码/README 缺省 300（软顶仅提醒不杀）；安装面放宽，长构建仓实测 300s 不够。

注（1.0 更名）：包名已是 `agents-agora`，缺省 `AGORA_HOME` 为 `~/.agents-agora-plaza`。更名前的安装零迁移——发现序为 env ＞ `~/.agora-home` 指针（安装器写入）＞ 缺省，既有指针持续生效；想搬到新缺省路径的可选迁移见 `docs/release-1.0.md`。

### 项目级 verify 预算画像（F126）

服务级 `AGORA_VERIFY_TIMEOUT` 是全局缺省，表达不了「HXNativeApp check ASAN 冷构建 35-60 分钟 vs 轻量仓 pytest 数秒」的差异。画像让每个项目仓有自己的默认预算，dispatcher 忘传 `task_create.timeout` 时长检查任务不再沿用全局预算：

```json
{
  "/home/guangbin/Documents/HXAppPlatform/HXNativeApp": {
    "timeout": 5400,
    "note": "check ASAN --with-tests cold build 35-60min"
  }
}
```

- 优先级：任务显式 `timeout` > 项目 profile > `AGORA_VERIFY_TIMEOUT` 全局缺省；生效预算与来源（task/profile/default）入账，task page/detail/board full_view/doctor 可观测；Gate 硬顶＝4× 生效预算（F51 语义不动）
- 画像是**服务侧配置**：worker 与仓库内配置不影响验收预算；只影响新建任务，已建任务不因 profile 后改而重写
- key＝项目仓根绝对路径（realpath 归一，symlink/尾斜杠等价）；重复归一后冲突、非正整数 timeout、note >200 字符、额外字段——启动 fail-fast
- 校准流程（人工，基于 F122 gate artifacts）：①查最近任务 artifacts 的 `duration_s`；②profile timeout 取稳定冷构建/验证时长的 1.5-2 倍；③改 `verify-profiles.json` 后重启 agorad 生效

## 安全模型

如实披露——哪些是机器检查，哪些是信任：

**强制**（无法绕过）：
- git 仓写入仅限任务 worktree 内（插件闸＋会话牌）
- verify 必须真跑且通过，由服务执行
- 角色矩阵：worker 不能取消、改 verify、拨 enforce
- 每次状态变更落只追加审计账本

**接受面**（单机信任模型）：
- worker 用裸 `bash` 可绕写闸（审计兜底）
- 同用户下偷牌
- 评审锚是流程协议不是反作弊：worker 写、服务读。真正的质量底线是 verify 门；评审加的是纪律，不是安全

## FAQ

**怎么更新？** `git pull && ./install.sh`——插件与服务载荷是拷贝不是引用，拉新后必须重跑安装脚本。

**怎么卸载？**

PyPI 路线先 `pipx uninstall agents-agora`；下面的残留清理对两条安装路线通用。

```bash
rm -rf ~/.config/opencode/plugins/agora ~/.config/opencode/skills/agora-dispatch \
       ~/.config/opencode/skills/agora-dispatch-gate \
       ~/.config/opencode/skills/agora-ops ~/.local/bin/agora ~/.local/bin/agora-board \
       ~/.agents-agora-plaza ~/.agora-home
# 再把 ~/.config/opencode/opencode.json 里 mcp 段的 "agora" 条目删掉
```

（`~/.agents-agora-plaza` 是缺省 `AGORA_HOME`——若你配置了自定义路径，请删那个目录而非 `~/.agents-agora-plaza`。）

**没有 review-loop 能用吗？** verify 照跑照拦，但 `done` 需要锚：没有就拒收退回 worker 并附补建指引。实现[开放标准](docs/review-loop.md)即解锁自动合并。

**我的代码会被传到哪？** 哪都不去。agorad 只绑 localhost，worker 是三种 harness 之一——opencode 原生调度面的本机会话，或 dsh/pi 容器化全链 worker（BOOT→凭据→受闸作业→容器内提交→done，见顶部 harness 表），无遥测、无云端、无需给 agora 任何 API key。各 harness 配什么模型，agora 就编排什么模型。

**平台支持？** Linux（已验证）。macOS：代码路径就绪（无 `setsid` 时安装脚本回落 nohup），尚未真机验证。Windows：请在 WSL 内使用。

## License

MIT
