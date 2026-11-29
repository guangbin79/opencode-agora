# issue-agent 对接配方——external_branch 派发流

读者：issue-agent（或任何外部适配器/外部派发方）——它自己管理一套 issue 工作流协议
（提交只落 `issue/<iid>-fix` 分支、禁动 `master`），但其管理的仓**仍然使用 agora**，
且要求 agora 的机制与该协议兼容。本页给出落地配方。

机制权威（本文不发明字段，冲突时以下列为准）：
`README.md`／`README.zh-CN.md`「Delivery Semantics／交付语义」节、
`docs/reqs/entries/F101.md`／`F102.md`／`F110.md`、`agorad/contracts.py`。

背景（2026-11 事故，本配方即其根治）：issue-agent 通道曾出两冲突——
①其会话无牌直写受管仓，被 enforce 写闸 fail-closed 拒绝；
②agora 缺省 managed 交付路径 ff-only 并 `master`，与「只落 `issue/<iid>-fix`」相悖
（该次以 bash 绕行收场，未根治）。两个冲突的正解分别是 §1 的 external_branch
派发流与 §2 的持牌写。

## §1 external_branch 派发全流程

外部派发方权威模式：agora 不推 `origin`、不合默认支——门在钉死支上私有验证后驻留
`awaiting_external`，交付确认权在 issue-agent（`task_deliver`）。

**前置：分支先行。** `issue/<iid>-fix` 必须先在受管仓的本地引用中存在（由
issue-agent 准备）。dispatch 按钉死支的本地 tip（`local_branch_sha`）建 env；
缺钉死支＝拒派（`local_base` 错误点名该支），**绝不回退仓默认支**；`origin` 在位
也不 fetch 不 push（远端权在外部派发方，定基面不因 origin 改变）。

流程五步：

1. **建单**——`task_create` 用 v3 契约分组形态（顶层 `goal`／`title`，三组
   `execution`／`verify`／`delivery`）：

   ```python
   task_create({
       "goal": "<issue 内容与验收摘要>",
       "title": "issue#<iid> fix",
       "execution": {"project_dir": "<受管仓绝对路径>"},
       "verify": {"cmd": "pytest -q"},
       "delivery": {"deliverable": "external_branch",
                    "target_branch": "issue/<iid>-fix"},
   })
   ```

   组内字段面以 `contracts.py TASK_CREATE_GROUPS` 为准：
   `execution`＝`model/after/req_id/project_dir/client_key/quick/harness`；
   `verify`＝`cmd/review_cmd/verify_pending/verify_base_exempt/timeout`；
   `delivery`＝`deliverable`（枚举 `out_of_band`｜`external_branch`）＋
   `target_branch`。

2. **派发**——`task_dispatch({task})`：签 worker 牌＋建 env（external_branch 行
   以钉死支 tip 定基，`env_base` 记录）。

3. **worker 持牌写**——env 内的 worker 会话带任务凭据，插件写闸放行；改动全部
   落在任务专属 worktree（见 §2），不碰主检出。

4. **门在钉死支私有验证**——普通质量门全保留（base-red 探针／verify／评审锚／
   集成 verify 双绿）；env 可 ff 直通，否则门内 detached rebase 重放并重跑集成
   verify。rebase 内容冲突＝交付终局 `failed`（`error=rebase_conflict`，转
   blocked、不弹回 worker、不计连败——交付失败不是质量结论）。

5. **绿即驻留 `awaiting_external`**——`delivery={status: awaiting_external,
   commit: 交付 sha, base: 基线, attempt, local_status: not_required}`，任务驻留
   `done`、`in_gate` 清、**env 与凭据保留**；不合目标支、不推 origin、不 sync
   本地。通知面带 commit／target branch／base／attempt 四要素。驻留超龄（缺省
   30min）health 升级 `external-stale` 拍派发方——issue-agent 收到即该来确认了。

**issue-agent 确认——`task_deliver(task, outcome, commit, base?, reason?)`**
（HTTP＋MCP；dispatcher 归属或 root，worker/他 dispatcher 拒）。
`commit` 恒必填且须等于在案 `awaiting_external` 的 `delivery.commit`——
携带过期 handoff commit 的确认一律拒绝且零状态改写。三 outcome 逐条：

- **`delivered`**——外部权威确认已收：任务收口 `closed` 全链，env/凭据回收，
  `reason` 落 `merged` 事件 note（`external_delivered；reason=…`——delivery
  投影无 reason 字段）。issue-agent 把 handoff commit 并进自己的工作流
  （合入 `issue/<iid>-fix` 远端、开 PR 等——agora 侧到此为止）。
- **`non_ff`**——外部 tip 已前进：必携 40-hex `base`（外部 fetch 实际 tip）。
  确认点先做本地祖先预判（F110，换基重排旧路径已废除）：`base` 非 handoff
  祖先＝立即 `failed/diverged` 终局（不进门队列、不烧集成 verify）；已是祖先＝
  协议自相矛盾（推送本应 ff）拒收零改写；`base` 本地不可解析＝`external_base`
  终局。真分叉的处置＝按新 tip 重派 env 或人工调和——确认点无 attempt
  轮转（`retry_exhausted` 是 managed 门内循环的口径，不属外部确认面）。
- **`failed`**——外部侧判定失败：`error` 取 `reason`（空映射
  `external_delivery_failed`），转 blocked 失败桶语义（不 reopen 不自动重派，
  env 留现场）。

**为何缺省 managed 模式不适用**：不指定 `delivery.deliverable` 时走本地权威族
（managed 缺省＝门绿后在仓级交付锁下 CAS ff-only 推进目标支）——issue-agent 不
另指定 `target_branch` 时目标支就是仓默认支 `master`，agora 会把交付 ff-only 并进
`master`，直接违反「只落 `issue/<iid>-fix`、禁动 `master`」。`external_branch`
才把交付权威让渡给外部派发方：agora 永不碰默认支、永不推 `origin`，交付收口由
`task_deliver` 说了算。

## §2 enforce 写闸语义

- **机制**：插件级闸拦截无任务凭据的 git 仓写入——受管仓里的写操作必须来自持
  任务牌的会话（每次 agent 编辑被强制落进任务专属 worktree；主检出永不被碰）。
- **事故形态＝设计行为**：issue-agent 自己的会话无牌直写受管仓，写闸 fail-closed
  拒绝。这不是故障——闸的目的就是让「谁在写仓」可问责、一切改动过验证门后才
  成为交付。绕闸（bash 直改、关闸、放宽 enforce）都是错的方向。
- **正解**：走 §1 派发流。`task_dispatch` 签出的 worker 会话持牌，写闸放行；
  worker 改动全程在任务 env 内，门验证绿后以 `awaiting_external` 交接给
  issue-agent。
- **反解警示**：不要把仓写进 `$AGORA_HOME/.agora/inactive-repos`
  （一行一路径的休眠名册）来「解决」写闸拒绝——该名册的语义是**整个仓完全退出
  agora 管控**（agora fully dormant），与「该仓仍然使用 agora」的意图正相反；
  那是放弃治理，不是对接。

## §3 AGORA_HOME 世代切换一次性事项

v2→v3 升级＝**全新 `AGORA_HOME` 从头开始**（有意不做数据迁移，仓史 `v2-final`
tag 保留旧差分基线）。切换后的一次性事项：

- **root.token 重签**：新 home 重新签发 `$AGORA_HOME/.agora/root.token`
  （0600）。旧 root 牌对新实例无效。
- **端口变更**：新实例监听新端口，客户端（MCP 壳/插件）按新端口重连。
- **缓存牌失效**：旧 home 签发的会话牌／worker 牌全部作废——旧 env 无法凭旧
  凭据续跑；在飞任务须在新实例重派。

发现链**不变**：`AGORA_HOME` env ＞ `~/.agora-home` 指针 ＞ 缺省
`~/.opencode-agora-plaza`（`agorad/main.py` 同序）。世代切换后把指针或 env 指向
新 home 即可，客户端零额外适配。

v2 时代档案：`~/.opencode-agora-plaza.v2-final` 目录可直接查档；需要旧代码对照
时 `git worktree add ../agora__wt-diff v2-final` 即可复活（用毕按 worktree 铁律
清理）。
