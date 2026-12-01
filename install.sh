#!/usr/bin/env bash
# agora 三部件装配＋root 牌接管（F1，T4）。幂等：连跑两遍落盘结果不变。
# 流程：依赖检查→骨架（含 F12 名册）→MCP 注册（合并不覆盖）→插件/skills 复制→root 牌接管→持牌冒烟→停。
# 更新路径：git pull 后重跑本脚本——插件（~/.config/opencode/plugins/agora）与 agorad
# 载荷（$AGORA_HOME/.agora/agorad）是拷贝不是引用，拉新代码不重跑不生效。
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
if [ -z "${AGORA_HOME:-}" ] && [ -s "$HOME/.agora-home" ]; then  # 复跑保既有装（评审环）：env > 指针 > 缺省
  AGORA_HOME="$(python3 -c 'import sys
try:
    print(open(sys.argv[1], encoding="utf-8").read().split("\n", 1)[0].strip())
except (OSError, ValueError):
    pass' "$HOME/.agora-home" 2>/dev/null || true)"  # 坏指针严格解码失败→空→缺省（读全量取首行，与 pointer_home 同契约，评审环）
fi
AGORA_HOME="${AGORA_HOME:-$HOME/.agents-agora-plaza}"          # 与 agorad env_config 同缺省（设计 §3）
# F31 pkg 分发：AGORA_PKG_ROOT 在位＝wheel 数据面（plugin/skills/install.sh/agora 拷贝源，
# 由 agora-install 注入）；SRC 统一两模式拷贝源（repo 模式即本仓）
PKG="${AGORA_PKG_ROOT:-}"
SRC="${PKG:-$REPO}"
printf '%s\n' "$AGORA_HOME" > "$HOME/.agora-home"  # gt-32c051 指针：无 env 组件统一发现（MCP 壳启动亦写）
STATE_OC="$HOME/.local/state/opencode/service.json"  # T5 实证：serve --service 写此处 {url,password}
OC_URL="${AGORA_OC_URL:-}"
OC_PASSWORD="${AGORA_OC_PASSWORD:-}"
if [ -z "$OC_URL" ] && [ -r "$STATE_OC" ]; then  # T5 服务发现回填；读不到回落占位（oc 不可达不挡服务）
  OC_URL="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("url",""))' "$STATE_OC" 2>/dev/null || true)"
  OC_PASSWORD="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("password",""))' "$STATE_OC" 2>/dev/null || true)"
fi
OC_URL="${OC_URL:-http://127.0.0.1:4096}"        # 占位：仅当 service.json 缺失
OC_DIR="$HOME/.config/opencode"
PLUGIN_DIR="$OC_DIR/plugins/agora"
SERVICE_JSON="$AGORA_HOME/.agora/service.json"
ROOT_TOKEN="$AGORA_HOME/.agora/root.token"
AD_LOG="$AGORA_HOME/.agora/install-agorad.log"  # 拉起稳定日志唯一权威路径（step6 与 cleanup 扫尾同源，防单侧改名漂移）
AD_PID=""; LOG=""

fail() { echo "install: $*" >&2; exit 1; }
cleanup() {
  [ -n "$AD_PID" ] && { kill "$AD_PID" 2>/dev/null || true; wait "$AD_PID" 2>/dev/null || true; }
  # 取牌即抹（GNU/BSD 通吃 -i.bak；换 inode，先抹＝丢 fd 后续留痕）。连同 .1 一起抹：
  # 前轮被信号打断（无 EXIT trap）时牌行滞留旧日志，本轮 mv 成 .1 后会长驻留档
  [ -n "$LOG" ] && { for f in "$LOG" "$LOG.1"; do
      sed -i.bak '/^AGORA_ROOT_TOKEN: /d' "$f" 2>/dev/null && rm -f "$f.bak"; done; }
  # 残牌无条件扫尾（键 AGORA_HOME——复用实例轮 LOG 空亦压着前轮被杀 cleanup 的残留）：
  # .bak 全清；.1 通常不被活实例持 fd（例外：前轮信号打断的孤儿实例在 alive 探测
  # 0.5s 窗内恰不可达时仍持 .1 fd——换 inode 会吞其尾部留痕，牌行已不可经路径触达，
  # 无暴露面，属接受面）；活 .log 本体不抹（sed -i 换 inode 会吞活实例后续留痕，
  # gt-e38e41）——活轮残牌属接受面，下一轮启动路径必抹
  [ -n "$AGORA_HOME" ] && {
    sed -i.bak '/^AGORA_ROOT_TOKEN: /d' "$AD_LOG.1" 2>/dev/null || true
    rm -f "$AD_LOG.bak" "$AD_LOG.1.bak"; }
  return 0
}
trap cleanup EXIT

# ---- 1) 依赖检查 ----
missing=""
for c in python3 git opencode bun; do  # setsid 软依赖（F27）：macOS 原生无，缺位走拉起处 nohup 兜底
  command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
done
[ -z "$missing" ] || fail "缺依赖:$missing —— 安装后重试"

# ---- 2) 骨架 ----
mkdir -p "$AGORA_HOME/state/messages" "$AGORA_HOME/wiki" "$AGORA_HOME/.agora"
# F12 名册空骨架：已有不覆盖（用户自录条目不可破坏）；0644 owner 可追加
[ -e "$AGORA_HOME/.agora/inactive-repos" ] || (umask 022; : > "$AGORA_HOME/.agora/inactive-repos")
# agorad.env 旋钮缺省模板：已有不覆盖（用户旋钮不可破坏）——daemon 由 supervisor 代管
# 重生环境干净，旋钮写此文件免疫任意重启（main.py load_env_file：显式 env 优先，ag-fc67bc）。
# umask 077＝0600：通用 env 层用户可能持久化凭据（AGORA_OC_PASSWORD），与 .agora 凭据件同口径
[ -e "$AGORA_HOME/.agora/agorad.env" ] || (umask 077; cat > "$AGORA_HOME/.agora/agorad.env" <<'EOF'
# agorad 运行时旋钮（KEY=VALUE 一行一个，# 注释；shell 显式 export 优先于此文件）
# 安装面缺省 3600（代码/README 缺省 300：软顶仅提醒不杀，安装面放宽——差异见 README 配置表脚注）
AGORA_VERIFY_TIMEOUT=3600
# AGORA_VERIFY_CEILING=14400
# AGORA_QUICK_MAX_FILES=3
# AGORA_QUICK_MAX_LINES=30
# 终态邮件分级：仅受阻/取消发信（缺省 all 全发，值域 {all, abnormal}）
# AGORA_MAIL_TERMINAL=abnormal
EOF
)
chmod 600 "$AGORA_HOME/.agora/agorad.env"  # 存量收权：只动权限不动内容（前版 0644/手创升级路径，评审环 R2）

# ---- 3) MCP 注册（mcp 段合并不覆盖；注册形状 T5 对账）----
# F31：pkg 模式命令走 PATH 入口 agora-mcp；repo 模式仍指本仓壳（命令 JSON bash 侧构造作 heredoc 第 4 参）
mkdir -p "$OC_DIR"
if [ -n "$PKG" ]; then
  MCP_CMD='["agora-mcp"]'
else
  MCP_CMD="$(python3 -c 'import json,sys;print(json.dumps([sys.argv[1],sys.argv[2]]))' python3 "$REPO/agora_mcp.py")"
fi
python3 - "$OC_DIR/opencode.json" "$REPO/agora_mcp.py" "$AGORA_HOME" "$MCP_CMD" <<'PY'
import json, sys
from pathlib import Path
p, mcp_py, home = (Path(a) for a in sys.argv[1:4])
cfg = {}
if p.exists():
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        sys.exit(f"install: {p} 非法 JSON——拒改，请手修后重试")
if not isinstance(cfg, dict):
    sys.exit(f"install: {p} 顶层须为 JSON 对象——拒改")
cfg.setdefault("mcp", {})["agora"] = {  # 重跑同值覆写＝幂等；他 server 原样保留
    "type": "local",
    "command": json.loads(sys.argv[4]),
    "environment": {"AGORA_HOME": str(home)},
}
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

# ---- 4) 插件复制（opencode 只扫插件目录；整目录复制保相对导入；测试件不随装）----
mkdir -p "$PLUGIN_DIR" "$PLUGIN_DIR/core"
for f in "$SRC"/agora-plugin/*.ts; do
  case "$f" in *.test.ts) continue ;; esac
  cp -f "$f" "$PLUGIN_DIR"/
done
# Req: F176 core/ 子目录（harness 无关判定核心）随装——index 相对导入依赖目录形状
for f in "$SRC"/agora-plugin/core/*.ts; do
  case "$f" in *.test.ts) continue ;; esac
  cp -f "$f" "$PLUGIN_DIR/core/"/
done
# Req: F176 布局迁移收敛：抹旧平铺件防混版滞留（fresh 装无此五件＝no-op，幂等不变；
# 4b rm -rf 载荷/旧 board_tui 清理同款惯例）
rm -f "$PLUGIN_DIR/cred.ts" "$PLUGIN_DIR/envPath.ts" "$PLUGIN_DIR/hook.ts" \
      "$PLUGIN_DIR/inject.ts" "$PLUGIN_DIR/lift.ts"

# ---- 4a) skills 复制（主会话编排剧本；纯 md 整目录拷，同值覆写＝幂等）----
mkdir -p "$OC_DIR/skills"
for d in "$SRC"/skills/*/; do
  cp -rf "${d%/}" "$OC_DIR/skills/"
done

# ---- 4b) agorad 载荷随装（T5 追加项：lift 不再假定与插件同仓——独立安装场景从
#      $AGORA_HOME/.agora/agorad/main.py 解析；env AGORAD_SCRIPT 可覆写）。
#      递归拷贝含 access 子包（Req: F218——v2 core/transport 子包已删）----
mkdir -p "$AGORA_HOME/.agora" "$HOME/.local/bin"
if [ -n "$PKG" ]; then
  # F31 pkg 模式：载荷源＝agora-install 注入的 site-packages agorad 包；
  # board_tui 载荷＋chmod＋agora-board 符号链接三行跳过（console script 替代）
  # 收敛 repo→pkg 迁移残留：旧载荷删之防混版；符号链接只清指向本仓载荷位的残留——
  # pipx 活链接同在 ~/.local/bin（默认 bin 目录），无差别 rm 即自毁 console script（round-2 B 册）
  rm -f "$AGORA_HOME/.agora/board_tui.py"
  if [ -L "$HOME/.local/bin/agora-board" ] && [ "$(readlink "$HOME/.local/bin/agora-board")" = "$AGORA_HOME/.agora/board_tui.py" ]; then
    rm -f "$HOME/.local/bin/agora-board"
  fi
  AD_SRC="${AGORA_AGORAD_SRC:?pkg 模式须由 agora-install 注入 AGORA_AGORAD_SRC}"
  rm -rf "$AGORA_HOME/.agora/agorad"
  cp -r "$AD_SRC" "$AGORA_HOME/.agora/"
else
  rm -rf "$AGORA_HOME/.agora/agorad"
  cp -r "$REPO/agorad" "$AGORA_HOME/.agora/"
  cp -f "$REPO/board_tui.py" "$AGORA_HOME/.agora/"
  chmod +x "$AGORA_HOME/.agora/board_tui.py"
  ln -sf "$AGORA_HOME/.agora/board_tui.py" "$HOME/.local/bin/agora-board"
  # P2-13 版本指纹：载荷=拷贝，「源码已前进未重装」由 daemon 启动自检发现
  printf '%s\n%s\n' "$REPO" "$(git -C "$REPO" rev-parse HEAD)" \
    > "$AGORA_HOME/.agora/agorad/PAYLOAD_VERSION"
fi

# ---- 4c) agora CLI（F14：wait 阻塞谓词；bin 目录 4b 已建）----
cp -f "$SRC/agora" "$HOME/.local/bin/agora"
chmod +x "$HOME/.local/bin/agora"
find "$AGORA_HOME/.agora/agorad" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

# ---- 5) AGORA_OC_URL 发现结果落档（lift 运行时自发现同源；此处只留档不作为消费面）----
cat > "$AGORA_HOME/.agora/env" <<EOF
# opencode 服务发现（T5 实证：\$XDG_STATE_HOME/opencode/service.json）
# AGORA_OC_URL=$OC_URL
EOF

# ---- 5b) systemd 用户单元（ag-3ee03d，判例 108 开机竞态）：service 不入自启（disable），serve 落 service.json → path 触发拉起（PathExists 兼既有文件），不起则 agorad 不存在；service 已存在不覆盖（手改守卫），path 同值覆写＝幂等 ----
if command -v systemctl >/dev/null 2>&1; then
  ! printf '%s\n' "$AGORA_HOME" "$(command -v python3)" | grep -q "[\\\"'\$\`%[:space:]]" || fail "AGORA_HOME/解释器路径含引号元字符/空白——systemd 单元 sh 载荷不可安全内插（ag-3ee03d）"
  mkdir -p "$HOME/.config/systemd/user"
  [ -e "$HOME/.config/systemd/user/agorad.service" ] || cat > "$HOME/.config/systemd/user/agorad.service" <<EOF
[Unit]
Wants=network-online.target
After=network-online.target
[Service]
ExecStart=/bin/sh -c 'umask 077; exec $(command -v python3) "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u "/^AGORA_ROOT_TOKEN: /d" >>"$AGORA_HOME/.agora/install-agorad.log"'
Restart=always
RestartSec=5
EOF
  cat > "$HOME/.config/systemd/user/agorad.path" <<'EOF'
[Unit]
[Path]
PathExists=%h/.local/state/opencode/service.json
PathModified=%h/.local/state/opencode/service.json
Unit=agorad.service
[Install]
WantedBy=default.target
EOF
  if systemctl --user daemon-reload >/dev/null 2>&1; then
    systemctl --user disable agorad >/dev/null 2>&1 || true  # 开机自启退位（幂等；总线不可用整段静默跳过走 legacy）
    systemctl --user enable --now agorad.path >/dev/null 2>&1 || true
  fi
fi

# ---- 6) root 牌接管 ----
agorad_alive() {  # service.json port 可连＝在运行（任意应答含 401 同义）
  python3 - "$SERVICE_JSON" <<'PY'
import json, socket, sys
try:
    port = json.load(open(sys.argv[1]))["port"]
    socket.create_connection(("127.0.0.1", int(port)), timeout=0.5).close()
except Exception:
    sys.exit(1)
PY
}

if agorad_alive; then
  echo "install: agorad 已在运行——复用既有实例与 root.token"
elif systemctl --user is-enabled --quiet agorad.path >/dev/null 2>&1; then
  echo "install: agorad 未在运行——opencode serve 落 service.json 后由 agorad.path 拉起（serve 不起则 agorad 不存在；root 牌由 daemon 首启自落）"
else
  LOG="$AD_LOG"  # 稳定日志（gt-e38e41）：不随 install 清理，拉起/死因可后验
  [ -f "$LOG" ] && mv -f "$LOG" "$LOG.1"  # 上一轮留档一轮
  (umask 077; : > "$LOG")  # 0600：日志含 root 牌行，不得按 umask 0644 落盘
  # 脱会话（gt-71b6af）：setsid 在位原位 exec（$! 即 daemon pid）；macOS 无 setsid → nohup
  # 兜底（F27：$! 同为 python pid，cleanup/第 8 步击杀语义两形态一致；SIGHUP 由 main.py handler 留痕退出）。
  # 凭据经子壳 export 进 environ——不落 argv（env 变参形会随 /proc/<pid>/cmdline 对全体本地用户可读）
  (
    export AGORA_HOME="$AGORA_HOME" AGORA_OC_URL="$OC_URL"
    if [ -n "$OC_PASSWORD" ]; then export AGORA_OC_PASSWORD="$OC_PASSWORD"; fi
    if [ -n "$PKG" ]; then  # F31 pkg 模式：agorad 走 PATH console script
      if command -v setsid >/dev/null 2>&1; then exec setsid nohup agorad; fi
      exec nohup agorad
    fi
    if command -v setsid >/dev/null 2>&1; then
      exec setsid nohup python3 "$REPO/agorad/main.py"
    fi
    exec nohup python3 "$REPO/agorad/main.py"
  ) >"$LOG" 2>&1 &
  AD_PID=$!
  ready=""
  for _ in {1..100}; do  # 10s 上限：等就绪行（root 牌行在其前 flush）
    if grep -q "^agorad-v3 ready" "$LOG" 2>/dev/null; then ready=1; break; fi  # Req: F218 恒 v3（v2 双 ready 行已删）
    kill -0 "$AD_PID" 2>/dev/null || break
    sleep 0.1
  done
  # 失败转储抹牌行：token 行先于 ready 行落日志（main.py），起而不就绪的转储
  # 不得把 root 牌泼进终端/agent 转录（流式过滤，无 -i，GNU/BSD 同形）
  [ -n "$ready" ] || { sed '/^AGORA_ROOT_TOKEN: /d' "$LOG" >&2; fail "agorad 启动失败（10s 未就绪，见上方输出）"; }
  # Req: F218——恒 v3：authsvc 已在 start 落 JSON 形 root.token（0600，
  # JSON 权威），壳不再以纯文本覆写（会与 sweep 对账打架）；复装复用既有
  # root.token（牌持久化，重启不换）
  [ -s "$ROOT_TOKEN" ] || fail "root.token 未落（v3 authsvc 应于 start 落牌）——异常态，请清 $AGORA_HOME 后重装"
fi

for _ in {1..50}; do agorad_alive && break; sleep 0.1; done  # 复查存活（ag-3ee03d）：path 触发异步，有界等待 5s 后照常接管冒烟；serve 不起则照选定语义跳过
if agorad_alive; then
[ -s "$ROOT_TOKEN" ] || fail "root.token 缺失（运行中实例无牌可接管）"

# ---- 7) 冒烟：持 root 牌 /health 只读可达（不碰 enforce——复用既有实例的更新场景
#      若做 off→on 写冒烟，会在真实例上开毫秒级 enforce OFF 窗；enforce 面由插件/e2e 覆盖）----
python3 - "$SERVICE_JSON" "$ROOT_TOKEN" <<'PY'
import json, sys, urllib.request
port = json.load(open(sys.argv[1]))["port"]
token = open(sys.argv[2]).read().strip()
if token.startswith("{"):  # Req: F218 v3 authsvc JSON 形（历史 v2 纯文本容错）——两形同读
    try:
        token = json.loads(token)["token"]
    except (ValueError, KeyError, TypeError) as e:
        sys.exit(f"install: root.token JSON 坏形或缺 token 键: {e}")  # 清洁报因非 traceback（评审环 A2）
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/health",
    headers={"X-Agora-Token": token})
with urllib.request.urlopen(req, timeout=10) as r:
    d = json.loads(r.read() or b"{}")
assert d.get("ok"), f"冒烟失败: {d}"
PY
elif [ -n "$AD_PID" ]; then
  fail "install: agorad ready 后复查窗内死亡——legacy 拉起失败（日志 $LOG 留痕）"  # 恢复基线响亮失败（B 册 W1）：legacy 无重启机制，静默 0 即假成功
fi

# ---- 8) 停（只停本脚本拉起的实例）----
if [ -n "$AD_PID" ]; then
  kill "$AD_PID" 2>/dev/null || true
  wait "$AD_PID" 2>/dev/null || true
  AD_PID=""
  echo "install: 冒烟毕已停本脚本拉起的实例（装后服务由插件 lift 按需拉起）——拉起日志 $LOG"
fi

echo "install: 完成（$AGORA_HOME）"
[ -n "$PKG" ] && echo "install: 更新＝pipx upgrade agents-agora 后重跑 agora-install"  # pkg 用户无 git 仓，git pull 指引不适用
echo "install: 启用域名册 $AGORA_HOME/.agora/inactive-repos（空＝全启用；仓根路径一行一个，新会话生效）"
echo "install: 更新＝git pull 后重跑本脚本（插件与 agorad 载荷是拷贝不是引用，不重跑不生效）"
echo "install: lift 失败可重启会话或等 doctor；工具拒因携 resetLift 恢复指引"
