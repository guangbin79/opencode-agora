#!/usr/bin/env bash
# run-pi-worker.sh（Req: F189）——pi worker 容器运行配方（形态对齐 dsh-shim/
# run-worker.sh）。--network=host（GLM 代理与 agorad 均 127.0.0.1）＋-u 对齐宿主
# UID（写产物归宿主用户）＋pi-home 独立目录（--agent-dir，会话/配置载体）＋
# AGORA_HOME 隔离目录。挂载位：本仓 /work/repo（shim 源/共享核心/agora_mcp.py，
# 只读）；任务 worktree /work/task-env；隔离 AGORA_HOME /work/agora-home（只读
# ＝信任锚保护：service.json/root.token 不可被容器内 worker 改写关闸）；gitdir
# 同路径 rw 挂载位预留（F187 形态——env/.git 指针解析与挂载归服务侧下一单
# access/pi.py 接线，本脚本经 `--` 透传追加 docker 参数即得）。
# pi-home 须预置 agent 子目录四件（经 mk 形态；服务侧/调用方同款预置）：
#   models.json（${GLM_API_KEY} 插值占位零落盘——ro 钉死防 worker 改 baseUrl
#     把解析出的 key 引去攻击者端点）、settings.json（{"defaultProjectTrust":
#     "never"}）、空 {} mcp.json（ro 钉死＝同名/异名抢注服务器面全灭）、空
#   extensions/ 目录（ro 钉死＝agent-dir 扩展自动发现面灭失——进程内恶意扩展
#     可直接 import 共享核心拉牌，此面必须物理封死）。四件均以 ro 子挂载钉死
#   （挂载点在 pi-home 内预建）；pi-home 其余路径 rw——pi 1.7.0 的 proper-
#   lockfile（trust/settings/auth 仓锁）假定 agent-dir 可写，ro 整挂会 EROFS
#   崩（实测：auth.json.lock mkdir/rmdir 两段皆炸）。
# 安全形态（W-1 修复，C 册 2026-11-28，三层）：①本条四点 ro 钉死＋--no-approve
#   （projectTrustOverride＝false：任务 env 的 .pi/（mcp.json/extensions）动态
#   配置恒不信任，trust store 全短路零落盘）＝worker 可写面上一切配置驱动的
#   工具/扩展注入面灭失；②shim 的 project_trust handler 恒拒（无旗启动形态的
#   兜底）；③shim 附牌归属精确回查（namespace 恰＝mcp__agora，前缀仅快筛）。
# 凭据纪律：GLM_API_KEY 只从调用方环境透传（docker -e），本脚本零落盘零回显。
set -euo pipefail

IMAGE="${IMAGE:-opencode-agora/f189-pi-worker:1}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

build() {
  docker build -t "$IMAGE" "$REPO_ROOT/pi-shim"
}

# 用法：
#   ./run-pi-worker.sh build
#   GLM_API_KEY=... ./run-pi-worker.sh run <task-env-dir> <agora-home-dir> <pi-home-dir> \
#       [-- extra docker args...] -- [pi 内层参数...]
#     内层缺省＝--mode rpc --no-approve --agent-dir /work/pi-home/agent
#     --model glm-gptload/glm-5.3 --extension /work/repo/pi-shim/agora-pi-shim.ts
#     （RPC 模式＝生产 worker 形态：stdin/stdout 承载 JSONL RPC 帧，服务侧
#     access/pi.py 下一单按此指挥——F185 探针实证协议）
cmd="${1:-}"
case "$cmd" in
  build) build; exit 0 ;;
  run) shift ;;
  *) echo "usage: $0 build | run <task-env-dir> <agora-home-dir> <pi-home-dir> [-- docker-args] -- [pi-args]" >&2; exit 2 ;;
esac

TASK_ENV_HOST="$1"; shift
AGORA_HOME_HOST="$1"; shift
PI_HOME_HOST="$1"; shift

# 评审环 R2-B1：四件 ro 钉死源的存在性守卫——缺失时 docker 会在宿主静默建
# root 属主目录（models.json 成目录），预置被锁死且难清理；缺失即响亮早失败。
for f in models.json settings.json mcp.json; do
  [ -f "$PI_HOME_HOST/agent/$f" ] || { echo "run-pi-worker: 预置缺失 $PI_HOME_HOST/agent/$f（见头注 mk 形态）" >&2; exit 2; }
done
[ -d "$PI_HOME_HOST/agent/extensions" ] || { echo "run-pi-worker: 预置缺失 $PI_HOME_HOST/agent/extensions/" >&2; exit 2; }

docker_args=()
while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do docker_args+=("$1"); shift; done
[ "$#" -gt 0 ] && shift || true

# AGORA_HOME 只读挂载＝信任锚保护（C 册 R1 同款）：shim 只读消费该目录；
# mock 验证流的读写挂载归 verify.sh 自管。AGORAD_SCRIPT=/dev/null＝lift 兜底
# 拉起重定向到空脚本（容器内 agorad 由调用方/host 网络侧供给）。
exec docker run --rm \
  --network=host \
  -u "$(id -u):$(id -g)" \
  -e GLM_API_KEY \
  -e HOME=/work/pi-home \
  -e AGORA_HOME=/work/agora-home \
  -e AGORAD_SCRIPT=/dev/null \
  -v "$REPO_ROOT":/work/repo:ro \
  -v "$(readlink -f "$TASK_ENV_HOST")":/work/task-env \
  -v "$(readlink -f "$AGORA_HOME_HOST")":/work/agora-home:ro \
  -v "$(readlink -f "$PI_HOME_HOST")":/work/pi-home \
  -v "$(readlink -f "$PI_HOME_HOST")/agent/models.json":/work/pi-home/agent/models.json:ro \
  -v "$(readlink -f "$PI_HOME_HOST")/agent/settings.json":/work/pi-home/agent/settings.json:ro \
  -v "$(readlink -f "$PI_HOME_HOST")/agent/mcp.json":/work/pi-home/agent/mcp.json:ro \
  -v "$(readlink -f "$PI_HOME_HOST")/agent/extensions":/work/pi-home/agent/extensions:ro \
  ${docker_args[@]+"${docker_args[@]}"} \
  "$IMAGE" \
  pi --mode rpc --no-approve --agent-dir /work/pi-home/agent \
  --model glm-gptload/glm-5.3 \
  --extension /work/repo/pi-shim/agora-pi-shim.ts "$@"
