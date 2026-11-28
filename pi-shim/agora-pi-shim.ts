/**
 * pi worker shim 装载入口（Req: F189）——pi 经 jiti 装载本文件（pi -e 直载，
 * 实测 import.meta.url 可用）；共享核心（Bun 目标）的不兼容由 F182 桥形态吸收
 * （任务页运行时适配条：jiti 转译后两处死点，本入口先装桥再原生装载本体）：
 *   ① jiti 转译为 CJS 后 import() 无 VM 动态导入回调——经 createRequire＋
 *      require(pi-shim-bridge.mjs)（require(esm)）逃逸回原生 ESM 装载；
 *   ② lift.ts 模块级 import.meta.dir（Bun 专属）由 ts-hooks.mjs 装载期改写、
 *      Bun.spawn/Bun.sleep 由全局 polyfill 兜底（容器内 agorad 先于 pi 起，
 *      正常不走 spawn 分支；缺位时 node 等价实现吸收签名差异）。
 * 判定接线本体在 pi-shim-core.ts（源级 import ../agora-plugin/core/*，禁拷贝）。
 */
import { register, createRequire } from "node:module"
import { spawn } from "node:child_process"

const g = globalThis as unknown as Record<string, unknown>
if (!g.Bun) {
  // Bun.spawn(cmd, opts) 单数组签名 → node spawn(cmd[0], rest, opts)
  g.Bun = {
    spawn: (cmd: string[], opts: Record<string, unknown>) =>
      spawn(cmd[0], cmd.slice(1), opts as never),
    sleep: (ms: number) => new Promise((r) => setTimeout(r, ms)),
  }
}

// register 幂等守卫：pi 的 /reload／会话替换会重求值本模块——重复 register 会
// 叠加钩子层（node 链式追加非报错），首见者登记即可。
if (!g.__AGORA_PI_HOOKS) {
  register("./ts-hooks.mjs", import.meta.url)
  g.__AGORA_PI_HOOKS = true
}

// 逃逸链（探针实证）：jiti(CJS) → require("node:module")＝真 builtin →
// createRequire → require(pi-shim-bridge.mjs)＝require(esm) 原生装载 →
// bridge.load()＝原生 import()＋register 钩子 → pi-shim-core.ts 本体。
const req = createRequire(import.meta.url)
const bridge = req("./pi-shim-bridge.mjs") as {
  load: (u: string) => Promise<{ default: (pi: unknown) => void }>
}

export default async function (pi: unknown) {
  const mod = await bridge.load(new URL("./pi-shim-core.ts", import.meta.url).href)
  return mod.default(pi)
}
