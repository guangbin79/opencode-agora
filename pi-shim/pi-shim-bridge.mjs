// pi shim 装载桥（Req: F189）——唯一使命＝提供一次原生动态 import()。
// 实证背景：pi 扩展经 jiti 转译为 CJS 求值，其语境内 import() 无 VM 动态导入
// 回波（ERR_VM_DYNAMIC_IMPORT_CALLBACK_MISSING，探针实证）；而 require(esm)
// 装载的本 ESM 文件内的 import() 走原生 ESM 装载器（含 module.register 钩子）
// ——入口经 createRequire require 本文件后调 load()，核心 .ts 图谱即整体送进
// node 原生装载（extensionless 补 .ts＋import.meta.dir 改写，见 ts-hooks.mjs）。
export async function load(u) {
  return import(u)
}
