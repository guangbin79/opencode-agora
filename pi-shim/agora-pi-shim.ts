/**
 * pi worker shim 装载入口（Req: F189）——pi 经 jiti 装载本文件（pi -e 直载）。
 * F194 桥退役后的直载形态：共享核心经跨运行时净化（显式 .ts 相对导入＋零 Bun
 * 专属 API），jiti 转译装载整链成立（探针实证：显式扩展名解析/import.meta.url/
 * default interop 全通），原两桥均无存在必要——
 *   ① ts-hooks.mjs（node resolve 扩展名补全＋meta.dir 改写）：core 显式 .ts＋
 *      node 标准等价后两腿皆空；
 *   ② pi-shim-bridge.mjs（jiti CJS 语境缺 VM 动态导入回波的 require(esm)
 *      逃逸）：静态 import 由 jiti 转译为 require 直载，不走 import() 路径。
 * 判定接线本体在 pi-shim-core.ts（源级 import ../agora-plugin/core/*，禁拷贝）。
 */
export { default } from "./pi-shim-core.ts"
