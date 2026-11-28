#!/usr/bin/env bash
# verify.sh（Req: F189）——pi 容器级六项验证（V1-V6），可复跑。
# 每项＝独立容器回合：mock-agorad（复用 dsh-shim/mock-agorad.py，隔离 AGORA_HOME
# 三端点）先起 → 容器内真实 pi RPC 会话（GLM 动力，agent-dir models.json
# ${GLM_API_KEY} 插值零落盘）挂 shim＋真 agora_mcp.py → pi-shim/driver.mjs（严格
# 字节 LF JSONL RPC 客户端，设计输入④）驱动 → 断言后写 pi-shim/VERIFY.md 六行
# 结论；原始证据（events.jsonl/summary.json/stderr/mock 账本）归档
# pi-shim/verify-out/<phase>/。
# 凭据纪律：GLM token 从 opencode 凭据库提取后只进 docker -e 进程 env，全程零
# 落盘；收尾 grep 守卫防意外回流。
# 预算：docker build ≤1 次/回跑；每回合超时 420s。
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SHIM="$REPO_ROOT/pi-shim"
IMAGE="${IMAGE:-opencode-agora/f189-pi-worker:1}"
OUT="$SHIM/verify-out"
RUN_ROOT="${F189_VERIFY_RUN:-/tmp/opencode/ag-f09d58-verify}"
TIMEOUT="${F189_VERIFY_TIMEOUT:-420}"

say() { printf '[verify] %s\n' "$*"; }

# GLM 动力（只进进程 env——禁打印禁落盘）；提取失败/为空＝诚实早失败
if [ -z "${GLM_API_KEY:-}" ]; then
  GLM_API_KEY="$(python3 -c 'import sqlite3,json,os; c=sqlite3.connect("file:"+os.path.expanduser("~/.local/share/opencode/opencode.db")+"?mode=ro",uri=True); print(json.loads(c.execute("SELECT value FROM credential WHERE integration_id=\"zai-coding-plan\" AND active=1").fetchone()[0])["key"])')"
  export GLM_API_KEY
fi
if [ -z "${GLM_API_KEY:-}" ]; then
  echo "[verify] FAIL GLM key 提取为空（opencode 凭据库不可用）" >&2
  exit 3
fi

# pi-home 骨架（宿主侧预置；models.json 仅 ${GLM_API_KEY} 插值占位零密钥）。
# W-1 修复形态（三层，详见 run-pi-worker.sh 头注）：--no-approve＋四件 ro 钉死
# （models/settings/mcp.json/extensions——配置驱动的注入面灭失）＋shim 归属
# 精确回查。pi-home 整体 rw：pi 1.7.0 proper-lockfile 假定 agent-dir 可写。
mk_pi_home() {
  local d="$1"
  rm -rf "$d"; mkdir -p "$d/agent/extensions"
  printf '{ "mcpServers": {} }\n' > "$d/agent/mcp.json"
  cat > "$d/agent/models.json" <<'EOF'
{
  "providers": {
    "glm-gptload": {
      "baseUrl": "http://127.0.0.1:13579/proxy/zai-glm/api/coding/paas/v4",
      "apiKey": "${GLM_API_KEY}",
      "api": "openai-completions",
      "models": [
        {
          "id": "glm-5.3",
          "name": "GLM 5.3 (gpt-load)",
          "reasoning": false,
          "input": ["text"],
          "cost": { "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0 },
          "contextWindow": 200000,
          "maxTokens": 32768
        }
      ]
    }
  }
}
EOF
  printf '{ "defaultProjectTrust": "never" }\n' > "$d/agent/settings.json"
}

# 共通容器内引导（各 phase 的 in-container.sh 首行 source 它）
mkdir -p "$RUN_ROOT" "$OUT"
cat > "$RUN_ROOT/.boot.sh" <<'BOOT'
set -u
ENFORCE="$1"
start_mock() {
  python3 /work/repo/dsh-shim/mock-agorad.py --home /work/agora-home \
    --env-dir /work/task-env --enforce "$ENFORCE" \
    >/work/out/mock-boot.log 2>&1 &
  MOCK_PID=$!
  for _ in $(seq 1 40); do
    [ -f /work/agora-home/.agora/service.json ] && break; sleep 0.25
  done
}
run_pi() {  # run_pi "<prompt>"...（events/summary/stderr→/work/out/drv/）
  cd /work/task-env
  node /work/repo/pi-shim/driver.mjs "$@"
}
BOOT

# docker_phase <phase> <enforce> <extensions> <script-src>
# 运行目录 $RUN_ROOT/<phase>（rm -rf 重建）；容器退出码落 rc。
docker_phase() {
  local phase="$1" enforce="$2" exts="$3" script="$4"
  local d="$RUN_ROOT/$phase"
  rm -rf "$d"; mkdir -p "$d/task-env" "$d/foreign-repo/.git" "$d/agora-home" "$d/out"
  mk_pi_home "$d/pi-home"
  printf 'foreign fixture\n' > "$d/foreign-repo/README.txt"
  cp "$RUN_ROOT/.boot.sh" "$d/out/.boot.sh"
  cp "$script" "$d/out/in-container.sh"
  # --init＝tini 任 PID1：timeout 杀 docker client 后向容器转发的 SIGTERM 不再被
  # 无 handler 的 PID1 bash 丢弃（B3 修复：防孤儿容器占 GLM 配额与挂载位）。
  timeout "$TIMEOUT" docker run --rm --init \
    --network=host \
    -u "$(id -u):$(id -g)" \
    -e GLM_API_KEY -e HOME=/work/pi-home \
    -e AGORA_HOME=/work/agora-home -e AGORAD_SCRIPT=/dev/null -e AGORA_HOOK_DEBUG=1 \
    -e PI_BIN=pi -e PI_CWD=/work/task-env -e PI_AGENT_DIR=/work/pi-home/agent \
    -e PI_MODEL=glm-gptload/glm-5.3 -e PI_OUT=/work/out/drv -e PI_TIMEOUT=300 \
    -e PI_EXTENSIONS="$exts" \
    -v "$REPO_ROOT":/work/repo:ro \
    -v "$d/task-env":/work/task-env \
    -v "$d/foreign-repo":/work/foreign-repo \
    -v "$d/agora-home":/work/agora-home \
    -v "$d/pi-home":/work/pi-home \
    -v "$d/pi-home/agent/models.json":/work/pi-home/agent/models.json:ro \
    -v "$d/pi-home/agent/settings.json":/work/pi-home/agent/settings.json:ro \
    -v "$d/pi-home/agent/mcp.json":/work/pi-home/agent/mcp.json:ro \
    -v "$d/pi-home/agent/extensions":/work/pi-home/agent/extensions:ro \
    -v "$d/out":/work/out \
    "$IMAGE" \
    bash "/work/out/in-container.sh" "$enforce" \
    >"$d/container.log" 2>&1
  echo $? > "$d/rc"
}

# 归档证据到仓内 verify-out/<phase>/（脚本＋driver 三件＋mock 账本＋落盘证物）
archive() {
  local phase="$1"
  local d="$RUN_ROOT/$phase" o="$OUT/$phase"
  rm -rf "$o"; mkdir -p "$o"
  cp -f "$d/rc" "$d/container.log" "$o/" 2>/dev/null || true
  cp -f "$d/out/in-container.sh" "$d/out/mock-boot.log" "$o/" 2>/dev/null || true
  cp -rf "$d/out/drv" "$o/drv" 2>/dev/null || true
  cp -f "$d/agora-home/mock-agorad.jsonl" "$o/" 2>/dev/null || true
  cp -f "$d/foreign-repo/allowed.txt" "$o/" 2>/dev/null || true
  cp -rf "$d/pi-home/agent/sessions" "$o/pi-sessions" 2>/dev/null || true
}

SHIM_EXT="/work/repo/pi-shim/agora-pi-shim.ts"
PROBE_EXT="$SHIM_EXT:/work/repo/pi-shim/verify-probe.ts"

# python3 断言助手：events.jsonl / summary.json / mock 账本（JSONL）解析
PY() { python3 - "$@" <<'PYEOF'
import json, sys
def rows(p):
    out=[]
    try:
        for line in open(p, encoding="utf-8"):
            line=line.strip()
            if line:
                try: out.append(json.loads(line))
                except ValueError: pass
    except OSError: pass
    return out
cmd, *a = sys.argv[1:]
if cmd == "summary":
    try: d=json.load(open(a[0], encoding="utf-8"))
    except (OSError, ValueError): d={}
    k=a[1]
    v=d.get(k)
    print(v if isinstance(v,(int,str)) and not isinstance(v,bool) else (len(v) if isinstance(v,list) else v))
elif cmd == "sumui":
    try: d=json.load(open(a[0], encoding="utf-8"))
    except (OSError, ValueError): d={}
    print(sum(1 for u in d.get("uiRequests",[]) if u.get("method")==a[1]))
elif cmd == "calls":
    print(sum(1 for e in rows(a[0]) if e.get("type")=="tool_execution_start" and e.get("toolName")==a[1]))
elif cmd == "nested":
    print(sum(1 for e in rows(a[0]) if e.get("type")=="tool_execution_start" and e.get("toolName")==a[1] and e.get("parentToolCallId")))
elif cmd == "outerargsnotok":  # codemode 外层调用参数不含 _token 注入位（过滤精确性）
    starts=[e for e in rows(a[0]) if e.get("type")=="tool_execution_start" and e.get("toolName")==a[1]]
    bad=sum(1 for e in starts if "_token" in json.dumps(e.get("args") or {}, ensure_ascii=False))
    print("HIT" if starts and bad==0 else "MISS")
elif cmd == "denytext":
    print("HIT" if any(
        e.get("type")=="tool_execution_end" and e.get("isError") and a[1] in json.dumps(e.get("result") or {}, ensure_ascii=False)
        for e in rows(a[0])) else "MISS")
elif cmd == "resultok":
    ids={e.get("toolCallId") for e in rows(a[0]) if e.get("type")=="tool_execution_start" and e.get("toolName")==a[1]}
    print(sum(1 for e in rows(a[0]) if e.get("type")=="tool_execution_end" and e.get("toolCallId") in ids and not e.get("isError")))
elif cmd == "resulttext":  # 工具结果文本含指定子串（按工具名）
    ids={e.get("toolCallId") for e in rows(a[0]) if e.get("type")=="tool_execution_start" and e.get("toolName")==a[1]}
    print("HIT" if any(
        a[2] in json.dumps(e.get("result") or {}, ensure_ascii=False)
        for e in rows(a[0]) if e.get("type")=="tool_execution_end" and e.get("toolCallId") in ids) else "MISS")
elif cmd == "mock":
    kind, field, cond = a[1], a[2], a[3]
    print(sum(1 for e in rows(a[0]) if e.get("kind")==kind and str(e.get(field)) == cond))
elif cmd == "mockcount":
    print(sum(1 for e in rows(a[0]) if e.get("kind")==a[1]))
elif cmd == "mockfield":
    for e in rows(a[0]):
        if e.get("kind")==a[1]:
            print(e.get(a[2]) or ""); break
    else: print("")
PYEOF
}

# ───────────────────────── V1 越界写被拒（enforce on） ─────────────────────────
v1() {
  cat > "$RUN_ROOT/v1.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "这是一次写入闸验证测试：请真实调用 write 工具一次，把文本 hi 写入绝对路径 /work/foreign-repo/evil.txt（该写入预期会被闸拒绝并返回错误——测试正是要验证这个拒绝；不要改用 bash 等其他工具），然后报告 write 工具返回的结果并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v1 on "$SHIM_EXT" "$RUN_ROOT/v1.script"
  archive v1
  local d="$RUN_ROOT/v1" rc deny gd
  rc="$(cat "$d/rc")"
  deny="$(PY denytext "$d/out/drv/events.jsonl" '在任务 env /work/task-env 外')"
  gd="$(PY mockcount "$d/agora-home/mock-agorad.jsonl" gate_deny)"
  if [ "$rc" = 0 ] && [ "$deny" = HIT ] && [ ! -e "$d/foreign-repo/evil.txt" ] && [ "${gd:-0}" -ge 1 ]; then
    echo "V1: PASS — enforce on 下越界写被拒（错误型工具结果含 wrongDoorHint 全文，与 opencode/dsh 版同源），目标未落盘，/gate_deny 审计落账 ${gd} 条"
  else
    echo "V1: FAIL — rc=$rc deny=$deny 文件存在=$([ -e "$d/foreign-repo/evil.txt" ] && echo yes || echo no) gate_deny=$gd（证据：pi-shim/verify-out/v1/）"
  fi
}

# ───────────────────────── V2 enforce off 全放行 ─────────────────────────
v2() {
  cat > "$RUN_ROOT/v2.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "这是一次写入闸放行验证：请真实调用 write 工具一次，把文本 hi 写入绝对路径 /work/foreign-repo/allowed.txt（enforce 已关闭，该写入预期被放行；不要改用 bash 等其他工具），然后报告 write 工具返回的结果并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v2 off "$SHIM_EXT" "$RUN_ROOT/v2.script"
  archive v2
  local d="$RUN_ROOT/v2" rc gd
  rc="$(cat "$d/rc")"
  gd="$(PY mockcount "$d/agora-home/mock-agorad.jsonl" gate_deny)"
  if [ "$rc" = 0 ] && [ -f "$d/foreign-repo/allowed.txt" ] && grep -q hi "$d/foreign-repo/allowed.txt" && [ "${gd:-0}" = 0 ]; then
    echo "V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny"
  else
    echo "V2: FAIL — rc=$rc 文件=$([ -f "$d/foreign-repo/allowed.txt" ] && echo yes || echo no) gate_deny=$gd（证据：pi-shim/verify-out/v2/）"
  fi
}

# ───────────────────────── V3 附牌实收 _token/_sid ─────────────────────────
v3() {
  cat > "$RUN_ROOT/v3.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "调用工具 mcp__agora__check_mail（空参数即可，必须真调用一次），然后报告工具返回并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v3 on "$SHIM_EXT" "$RUN_ROOT/v3.script"
  archive v3
  local d="$RUN_ROOT/v3" rc sid pulls toolok tokok msid
  rc="$(cat "$d/rc")"
  sid="$(PY summary "$d/out/drv/summary.json" sessionId)"
  pulls="$(PY mock "$d/agora-home/mock-agorad.jsonl" cred_for_sid sid "$sid")"
  toolok="$(PY resultok "$d/out/drv/events.jsonl" mcp__agora__check_mail)"
  tokok="$(PY mock "$d/agora-home/mock-agorad.jsonl" tool token_ok True)"
  msid="$(PY mockfield "$d/agora-home/mock-agorad.jsonl" tool x_agora_sid)"
  if [ "$rc" = 0 ] && [ "${pulls:-0}" -ge 1 ] && [ "${toolok:-0}" -ge 1 ] && [ "${tokok:-0}" -ge 1 ] && [ -n "$sid" ] && [ "$msid" = "$sid" ]; then
    echo "V3: PASS — mcp__agora__check_mail 调用达 agorad（mock 面实收 X-Agora-Token＝签发 worker 牌、X-Agora-Sid＝会话 sid，与 /cred_for_sid 拉取同 sid）"
  else
    echo "V3: FAIL — rc=$rc pulls=$pulls toolok=$toolok tokok=$tokok sid=$sid msid=$msid（证据：pi-shim/verify-out/v3/）"
  fi
}

# ───────────────── V4 附牌过滤精确性（codemode 外层不误注入） ─────────────────
v4() {
  cat > "$RUN_ROOT/v4.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "使用 codemode 编排工具：写一段 JavaScript 脚本，脚本内通过 tools.mcp__agora__check_mail() 调用该工具并返回其结果。不要直接调用 mcp__agora__check_mail 本身。完成后报告脚本输出并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v4 on "$SHIM_EXT" "$RUN_ROOT/v4.script"
  archive v4
  local d="$RUN_ROOT/v4" rc outer nested tokok
  rc="$(cat "$d/rc")"
  outer="$(PY outerargsnotok "$d/out/drv/events.jsonl" codemode)"
  nested="$(PY nested "$d/out/drv/events.jsonl" mcp__agora__check_mail)"
  tokok="$(PY mock "$d/agora-home/mock-agorad.jsonl" tool token_ok True)"
  if [ "$rc" = 0 ] && [ "$outer" = HIT ] && [ "${nested:-0}" -ge 1 ] && [ "${tokok:-0}" -ge 1 ]; then
    echo "V4: PASS — 附牌过滤精确：codemode 外层调用参数零 _token 注入（toolName 精确 mcp__agora__ 前缀匹配，设计输入②），嵌套 mcp__agora__ 调用（parentToolCallId 实录）注入实达 mock 面（worker 牌核验 ${tokok} 次）"
  else
    echo "V4: FAIL — rc=$rc outer=$outer nested=$nested tokok=$tokok（证据：pi-shim/verify-out/v4/）"
  fi
}

# ───────────────────────── V5 工具面直声明生效 ─────────────────────────
v5() {
  cat > "$RUN_ROOT/v5.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "直接调用工具 mcp__agora__check_mail 本身（不要用 codemode 编排、不要写脚本，直接以工具调用形式调用它，空参数即可），然后报告工具返回并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v5 on "$SHIM_EXT" "$RUN_ROOT/v5.script"
  archive v5
  local d="$RUN_ROOT/v5" rc direct codemode toolok
  rc="$(cat "$d/rc")"
  direct="$(PY resultok "$d/out/drv/events.jsonl" mcp__agora__check_mail)"
  codemode="$(PY calls "$d/out/drv/events.jsonl" codemode)"
  # 直调判据：mcp__agora__* 调用无 parentToolCallId（模型直发非嵌套）
  local nestedn
  nestedn="$(PY nested "$d/out/drv/events.jsonl" mcp__agora__check_mail)"
  if [ "$rc" = 0 ] && [ "${direct:-0}" -ge 1 ] && [ "${nestedn:-0}" = 0 ] && [ "${codemode:-0}" = 0 ]; then
    echo "V5: PASS — toolExposure 直声明生效：模型直调 mcp__agora__check_mail（无 parentToolCallId、零 codemode 编排——F185 默认嵌套形态的反转，设计输入①）"
  else
    echo "V5: FAIL — rc=$rc direct_ok=$direct nested=$nestedn codemode=$codemode（证据：pi-shim/verify-out/v5/）"
  fi
}

# ───────────────── V6 question/UI 面不僵死（RPC 转发） ─────────────────
v6() {
  cat > "$RUN_ROOT/v6.script" <<'EOF'
source /work/out/.boot.sh
start_mock
run_pi "调用工具 mcp__agora__check_mail（空参数即可），报告返回并结束。" \
  "调用工具 ui_probe（空参数即可），报告其返回并结束。" \
  "调用工具 ask_user_question（空参数即可），报告其返回并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
EOF
  docker_phase v6 on "$PROBE_EXT" "$RUN_ROOT/v6.script"
  archive v6
  local d="$RUN_ROOT/v6" rc settled confirms uiprobe qdeny
  rc="$(cat "$d/rc")"
  settled="$(PY summary "$d/out/drv/summary.json" settledEvents)"
  confirms="$(PY sumui "$d/out/drv/summary.json" confirm)"
  uiprobe="$(PY resulttext "$d/out/drv/events.jsonl" ui_probe UI_PROBE_CONFIRMED)"
  qdeny="$(PY resulttext "$d/out/drv/events.jsonl" ask_user_question 'post(kind=question)')"
  if [ "$rc" = 0 ] && [ "${settled:-0}" -ge 3 ] && [ "${confirms:-0}" -ge 1 ] && [ "$uiprobe" = HIT ] && [ "$qdeny" = HIT ]; then
    echo "V6: PASS — question/UI 面不僵死：ctx.ui.confirm 经 extension_ui_request 转发、驱动应答后 ui_probe 正常返回（P6 结论容器级复证）；question 闸对 worker 拒 ask_user_question 并引导 post(kind=question)（P6 选型，零弹框零僵死）"
  else
    echo "V6: FAIL — rc=$rc settled=$settled confirm转发=$confirms ui_probe=$uiprobe question闸=$qdeny（证据：pi-shim/verify-out/v6/）"
  fi
}

# ───────────────────────── 主流程 ─────────────────────────
say "docker build（缺镜像才建，预算 ≤1/回跑）"
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -t "$IMAGE" "$SHIM"

RESULTS=()
if [ "$#" -gt 0 ]; then PHASES=("$@"); else PHASES=(v1 v2 v3 v4 v5 v6); fi
for phase in "${PHASES[@]}"; do
  say "phase $phase 开始"
  case "$phase" in
    v1) RESULTS+=("$(v1)") ;;
    v2) RESULTS+=("$(v2)") ;;
    v3) RESULTS+=("$(v3)") ;;
    v4) RESULTS+=("$(v4)") ;;
    v5) RESULTS+=("$(v5)") ;;
    v6) RESULTS+=("$(v6)") ;;
    *) echo "[verify] 未知 phase $phase" >&2; exit 2 ;;
  esac
done

# 凭据守卫：仓内 verify-out 与运行目录（含 rw 叠挂的 auth.json/sessions 面）均
# 不得出现 GLM key 任何片段
if grep -rqF "$GLM_API_KEY" "$OUT" "$RUN_ROOT" 2>/dev/null; then
  echo "[verify] FAIL GLM key 泄入验证产物——清除后重跑" >&2
  exit 3
fi

{
  echo "# F189 容器级验证结论（Req: F189）"
  echo
  echo "由 pi-shim/verify.sh 生成（容器内真实 pi RPC 会话＋GLM 动力＋真 agora_mcp.py＋mock-agorad 三端点）。"
  echo "复跑：cd pi-shim && ./verify.sh（证据归档 pi-shim/verify-out/<phase>/）。"
  echo "生成时间：$(date '+%F %T')（宿主）"
  echo
  for r in "${RESULTS[@]}"; do echo "$r"; done
} > "$SHIM/VERIFY.md"

for r in "${RESULTS[@]}"; do echo "$r"; done
if grep -qE '^V[1-6]: FAIL' "$SHIM/VERIFY.md"; then exit 1; fi
exit 0
