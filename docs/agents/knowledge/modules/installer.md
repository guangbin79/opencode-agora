# installer

> Last updated: 2026-12-01

## Overview
- install.sh 装机模型与 agorad 启动语义：systemd 双单元、守卫幂等、verify 判别力、legacy 保留
- Key files: ./install.sh、./tests/test_install.sh、./tests/test_v3_deployed_entrypoint.py
- Dependencies: systemd user 单元（Linux）；无 systemd/总线不可用平台走 legacy 直 spawn
- See also: [session-lifecycle](session-lifecycle.md)（服务重启预案/install 换血口诀）、[multi-harness](multi-harness.md)

## Decisions

### agorad 生命周期 v2：service 不入自启＋path 监听触发（2026-12-01）
- **Id:** installer/lifecycle-v2-path-unit
- **Source:** 18e7e63（ag-3ee03d）
- **Chosen:** agorad.service 写入后 disable（不入开机自启）；agorad.path（PathExists+PathModified 监听 opencode serve 服务发现文件 service.json，兼既有文件首查）enable --now——serve 落文件→path 拉起 agorad；serve 不起则 agorad 不存在。install 末段对存活有界等待 5s 后照常接管冒烟
- **Alternatives:** service 入自启（开机即拉＝serve 未起也拉，开机竞态判例 108）；install 内直 spawn 常驻
- **Reason:** agorad 生命周期锚定 serve 的 service.json 而非开机时刻，消除开机竞态与孤儿 daemon
- **Tradeoff:** 拉起异步化（path 触发），install 复查须有界等待；元字符路径 fail-loud 拒入单元（sh -c 载荷不可安全内插）

### installer 守卫三则（2026-12-01）
- **Id:** installer/guards-idempotent-install
- **Source:** 18e7e63（ag-3ee03d）；守卫②承袭 a0a8133（ag-fc67bc）
- **Chosen:** ①agorad.service 已存在不覆盖（用户手改守卫，本 commit 引入）；②agorad.env 旋钮模板已有不覆盖（用户旋钮不可破坏，a0a8133 起既有——注意 .agora/env 落档文件仍无条件覆写，仅注释行无数据损失）；③二装幂等——path 同值覆写＋daemon-reload＋disable/enable 重放安全
- **Reason:** 安装器只初始化不殖民：重复安装不得抹用户配置；幂等使重装＝修复而非重置
- **Tradeoff:** service 语义升级不随重装生效，须用户手删旧单元

### F218 legacy 分支保留裁定（2026-12-01）
- **Id:** installer/legacy-branch-retention
- **Source:** 18e7e63（ag-3ee03d，派发方裁定 A）
- **Chosen:** 无 systemctl/总线不可用回落 legacy 直 spawn 原样保留；tests/test_v3_deployed_entrypoint.py 以恒失败 systemctl 桩声明 sandbox systemd 不可用走 legacy，F218 原断言零改动
- **Alternatives:** 让旧回归迁就新语义（改断言/删分支）
- **Reason:** macOS/无 systemd 是真实用户路径，不是测试遗留
- **Tradeoff:** 双启动路径长期并存，改动须两路各测

## Strategies

### bash 线性套件的 verify 判别力：grep 结构锚替代（2026-12-01）
- **Id:** installer/verify-discrimination-bash-suite
- **Source:** 18e7e63（ag-3ee03d）；./tests/test_install.sh
- **Problem:** bash 线性套件失败记数继续（断言全可达），但复合断言红时无法定位哪个条件挂——单条断言判别力不足，缺 -k 式逐项归因
- **Approach:** 断言改 grep 结构锚——单元关键字段逐条 grep -qx 独立可红；systemctl 调用序按 shim 日志行号序校验；fake systemctl shim（记录调用＋模拟 path 触发）＋sandbox HOME 零触真机
- **When to reuse:** 任何 bash 线性验证面：每断言独立成立，不依赖前序步骤存活
