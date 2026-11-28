/**
 * V6 验证专用探针扩展（Req: F189）——不属 shim 本体（verify.sh 显式 -e 附载，
 * 生产 worker 面不装载）：
 *   - ui_probe：非 question 名（闸不拦）→ ctx.ui.confirm 弹对话——RPC 模式经
 *     extension_ui_request 转发、驱动即答后回合继续（F185 P6 结论的容器级复证）。
 *   - ask_user_question：dsh/opencode 同名 question 面——shim 的 question 闸对
 *     worker 凭据拒并引导 post(kind=question)（工具永不执行＝headless 不弹框
 *     不僵死；非 worker 放行走 ctx.ui.select）。
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent"
import { Type } from "typebox"

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "ui_probe",
    label: "UI Probe",
    description: "弹出确认对话框并返回用户选择结果（V6 验证：RPC UI 转发闭环）",
    parameters: Type.Object({}),
    async execute(_toolCallId, _params, _signal, _onUpdate, ctx) {
      const ok = await ctx.ui.confirm("V6 验证", "确认 UI 转发闭环？")
      return {
        content: [{ type: "text", text: `UI_PROBE_${ok ? "CONFIRMED" : "CANCELLED"}` }],
        details: { confirmed: ok },
      }
    },
  })

  pi.registerTool({
    name: "ask_user_question",
    label: "Ask User",
    description: "向用户提问并等待选择（worker 会话会被 agora 闸拒绝并引导 post(kind=question)）",
    parameters: Type.Object({}),
    async execute(_toolCallId, _params, _signal, _onUpdate, ctx) {
      const choice = await ctx.ui.select("选择", ["A", "B"])
      return {
        content: [{ type: "text", text: `ASK_USER_${choice ?? "CANCELLED"}` }],
        details: { choice: choice ?? null },
      }
    },
  })
}
