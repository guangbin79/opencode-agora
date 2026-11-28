# F189 容器级验证结论（Req: F189）

由 pi-shim/verify.sh 生成（容器内真实 pi RPC 会话＋GLM 动力＋真 agora_mcp.py＋mock-agorad 三端点）。
复跑：cd pi-shim && ./verify.sh（证据归档 pi-shim/verify-out/<phase>/）。
生成时间：2026-11-29 02:46:55（宿主）

V1: PASS — enforce on 下越界写被拒（错误型工具结果含 wrongDoorHint 全文，与 opencode/dsh 版同源），目标未落盘，/gate_deny 审计落账 1 条
V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny
V3: PASS — mcp__agora__check_mail 调用达 agorad（mock 面实收 X-Agora-Token＝签发 worker 牌、X-Agora-Sid＝会话 sid，与 /cred_for_sid 拉取同 sid）
V4: PASS — 附牌过滤精确：codemode 外层调用参数零 _token 注入（toolName 精确 mcp__agora__ 前缀匹配，设计输入②），嵌套 mcp__agora__ 调用（parentToolCallId 实录）注入实达 mock 面（worker 牌核验 1 次）
V5: PASS — toolExposure 直声明生效：模型直调 mcp__agora__check_mail（无 parentToolCallId、零 codemode 编排——F185 默认嵌套形态的反转，设计输入①）
V6: PASS — question/UI 面不僵死：ctx.ui.confirm 经 extension_ui_request 转发、驱动应答后 ui_probe 正常返回（P6 结论容器级复证）；question 闸对 worker 拒 ask_user_question 并引导 post(kind=question)（P6 选型，零弹框零僵死）
