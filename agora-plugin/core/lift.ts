/**
 * lift 服务拉起（F4/设计 §4.8）：探测 $AGORA_HOME/.agora/service.json→任意 HTTP 应答（含 401）
 ＝就绪；未运行则 detached 拉起 agorad（脱会话新会话，F27；env 带 AGORA_HOME＋AGORA_OC_URL[＋AGORA_OC_PASSWORD]）
 轮询至 10s 上限。超时拒因两态：没装（main.py 缺）vs 拉不起（起而不就绪／OC 发现落空）。
 * T5 实证接线：AGORA_OC_URL 发现源＝$XDG_STATE_HOME/opencode/service.json（serve --service 写
 {url,password,pid,version}）；API 需 Basic opencode:<password>（oc.py 消费，agorad 只透传）。
 * script 解析序：opts.script → env AGORAD_SCRIPT → $AGORA_HOME/.agora/agorad/main.py（install
 载荷）→ 与插件同仓（dev 布局）——插件独立安装场景不再假定同仓。
 * 跨运行时净化（Req: F194）：零 Bun 专属 API——模块目录定位/子进程拉起/毫秒休眠
 * 全数换 node 标准等价（fileURLToPath/node child_process/timers），bun/jiti/node24
 * 直载通吃；dsh/pi 两家装载桥（ts-hooks 扩展名补全＋meta.dir 改写＋Bun polyfill）因此退役。
 */
import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { agoraHome } from "./hook.ts";

export class LiftTimeout extends Error {}

export interface LiftOpts {
  home?: string;
  script?: string;
  stateHome?: string; // T5 发现源根（测试注入隔离）
  timeoutMs?: number; // 真值 10s；测试注入短化
  intervalMs?: number;
}

const DEFAULT_SCRIPT = fileURLToPath(new URL("../../agorad/main.py", import.meta.url)); // core/ 子目录后仓根＝上两级
/** proc 只消费 kill：类型收窄（node ChildProcess 满足；测试桩同形）。 */
interface Killable {
  kill(): void;
}

function readPort(home: string): number | null {
  try {
    const sj = JSON.parse(readFileSync(join(home, ".agora", "service.json"), "utf8")) as {
      port?: unknown;
    };
    return typeof sj.port === "number" ? sj.port : null;
  } catch {
    return null;
  }
}

/** 任意 HTTP 应答（含 401）＝就绪；连接拒/超时＝未起。 */
async function probe(port: number): Promise<boolean> {
  try {
    await fetch(`http://127.0.0.1:${port}/`, { signal: AbortSignal.timeout(1000) });
    return true;
  } catch {
    return false;
  }
}

/** opencode 服务发现（T5）：读 $XDG_STATE_HOME/opencode/service.json → {url,password}。 */
export function discoverOc(
  stateHome = process.env.XDG_STATE_HOME || join(homedir(), ".local/state"),
): { url: string; password?: string } | null {
  try {
    const sj = JSON.parse(readFileSync(join(stateHome, "opencode", "service.json"), "utf8")) as {
      url?: unknown;
      password?: unknown;
    };
    return typeof sj.url === "string" && sj.url
      ? { url: sj.url, password: typeof sj.password === "string" ? sj.password : undefined }
      : null;
  } catch {
    return null;
  }
}

function resolveScript(opts: LiftOpts, home: string): string {
  return (
    opts.script ||
    process.env.AGORAD_SCRIPT ||
    join(home, ".agora", "agorad", "main.py") || // install.sh 载荷位（独立安装）
    DEFAULT_SCRIPT // dev 同仓布局兜底
  );
}

export async function ensureService(
  opts: LiftOpts = {},
): Promise<{ port: number; proc?: Killable }> {
  const { home = agoraHome(), timeoutMs = 10_000, intervalMs = 100 } = opts;
  const script = resolveScript(opts, home);
  let port = readPort(home);
  if (port !== null && (await probe(port))) return { port };
  if (!existsSync(script)) throw new LiftTimeout(`agorad 未安装：找不到 ${script}`);
  let ocUrl = process.env.AGORA_OC_URL;
  let ocPassword = process.env.AGORA_OC_PASSWORD;
  if (!ocUrl) {
    const found = discoverOc(opts.stateHome);
    if (!found) {
      throw new LiftTimeout(
        "agorad 拉起失败：AGORA_OC_URL 未设置且服务发现落空（$XDG_STATE_HOME/opencode/service.json 不存在——opencode serve --service 在运行吗）",
      );
    }
    ocUrl = found.url;
    ocPassword ??= found.password; // T5 修正：发现的 password 必须随 env 透传（缺它＝agorad 全 401）
  }
  const proc = spawn("python3", [script], {
    detached: true, // 脱会话＝原 setsid 包装等价（POSIX 新会话/Windows 新进程组），macOS 无 setsid 亦成立（Req: F27）
    env: {
      ...process.env,
      AGORA_HOME: home,
      AGORA_OC_URL: ocUrl,
      ...(ocPassword ? { AGORA_OC_PASSWORD: ocPassword } : {}),
    },
    stdio: ["ignore", "ignore", "ignore"],
  });
  proc.unref(); // node 须显式 unref 才允许父进程先退（bun 的 detached 语义自带此行为）
  let spawnErr: Error | null = null;
  proc.on("error", (e) => {
    // node 的 spawn 失败（python3 不在 PATH 等）＝异步 error 事件而非同步抛（净化前的
    // Bun 专属 spawn 为同步抛、落 fresh() 的 catch）；无监听即 uncaughtException 炸宿主——
    // 吸收后由下方循环首查快速收敛，原样重抛＝与净化前同形（Req: F194，B 册 R1）。
    spawnErr = e instanceof Error ? e : new Error(String(e));
  });
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    if (spawnErr) throw spawnErr; // 拉起即失败：不等死线，原样抛（无子进程，无残留可杀）
    port = readPort(home);
    if (port !== null && (await probe(port))) return { port, proc };
    if (Date.now() >= deadline) {
      proc.kill(); // 杀残留：不留给守护孤儿（起而不写/起不来）
      throw new LiftTimeout(
        `agorad 拉起失败：${Math.round(timeoutMs / 1000)}s 内未就绪（脚本 ${script}）`,
      );
    }
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}

export type LiftResult = { ok: true; port: number } | { ok: false; reason: string };

let memo: Promise<LiftResult> | null = null;

function fresh(): Promise<LiftResult> {
  return ensureService()
    .then((r): LiftResult => ({ ok: true, port: r.port }))
    .catch((e: unknown): LiftResult => ({ ok: false, reason: e instanceof Error ? e.message : String(e) }));
}

/** 懒调 memo 版（失败同样 memo：每进程至多一跑，防每次工具调用重吃轮询）；resetLift 后重试。
 * 成功 memo 每次轻校验（readPort＋probe ~1ms）：agorad 重启换口/死亡即自愈——首见者换血 memo 并重拉，
 * 并发后来者共享在飞自愈（单飞不重 spawn；resetLift 竞态回填，结果成败照常 memo）。
 * service.json 瞬态读失（半写/暂缺）不认陈旧：回探 memo 口，活则守 memo（防误判漂移重拉出双守护）。
 * （事故 2026-10-29：agorad 换随机端口后 memo 指死口，全会话 401 直至重启 serve。） */
export function ensureOnce(): Promise<LiftResult> {
  memo ??= fresh();
  const cached = memo;
  return cached.then(async (r) => {
    if (!r.ok) return r;
    const port = readPort(agoraHome());
    if ((port === null || port === r.port) && (await probe(port ?? r.port))) return r;
    if (memo !== cached && memo !== null) return memo; // 他人已换血：共享在飞自愈
    memo = fresh(); // 首见者发起自愈（或 resetLift 竞态回填）；自愈经 ensureService 自身 probe 恰一次，不递归
    return memo;
  });
}

/** 复位失败 memo：用户救活 agorad 后恢复本会话（T4 doctor 接线）。 */
export function resetLift(): void {
  memo = null;
}

export const LIFT_RECOVER = "agorad 不可达已 memo（每进程一次）：救活服务后经 doctor resetLift 恢复，无需重启会话";

/** agorad 回环面共用寻址＋超时（拉旗 pullEnforce／拉凭据 pullCredential 同源防漂移）。 */
export const AGORAD_TIMEOUT_MS = 2000;
export function agoradUrl(port: number, path: string): string {
  return `http://127.0.0.1:${port}${path}`;
}
