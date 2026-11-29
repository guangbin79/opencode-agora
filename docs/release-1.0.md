# agents-agora 1.0 发布检查单（Req: F192）

> 检查单而非执行记录：①②属不可逆／凭据面动作，执行权在派发方／用户；③为可选兼容迁移。逐项做完才视为 1.0 发布完成。

## ① GitHub 仓改名

- `guangbin79/opencode-agora` → `guangbin79/agents-agora`（仓库 Settings → General → Rename）。
- 旧 URL（clone/web/API）由 GitHub 自动重定向到新名；已 fork/clone 的本地仓可 `git remote set-url origin https://github.com/guangbin79/agents-agora.git` 刷新。
- README 双语 Quick Start 已指向新 URL（本单交付），改名后即时生效。

## ② PyPI 发布

- 构建＋上传 `agents-agora 1.0.0`：`python3 -m build && twine upload dist/agents-agora-1.0.0*`（pyproject `name = "agents-agora"`、`agorad.main._VERSION = "1.0.0"` 已就位）。
- 旧名 `opencode-agora` 末版指路：在旧项目下发最后一个版本（如 `0.1.1`），描述顶部加一句「renamed to agents-agora — use `pipx install agents-agora`」；或至少在旧项目页 README 留指路段。
- 需 PyPI 凭据（派发方／用户持有）——发布不可逆，不归任务 worker。
- 发布前把 `agora_mcp.py` 与 `agorad/serverv3.py` 各自的 `_VERSION` 常量同步 `1.0.0`（F192 只升了 pyproject 动态源 `agorad/main.py`；MCP serverInfo 与 v3 service.json 观测面仍报 `0.1.0`——已知分叉，属服务代码边界外、发布前对齐即可）。
- 发布后冒烟：`pipx install agents-agora && agora-install`（幂等，可重跑）。

## ③ AGORA_HOME 可选迁移（默认不迁）

- 缺省 `AGORA_HOME` 已随 1.0 更名换为 `~/.agents-agora-plaza`（plaza 概念保留）；更名前的存量安装经 `~/.agora-home` 指针发现既有 home，零迁移可用。
- 想迁移的用户（可选，先停 agorad；旧 home 路径＝`~/.agora-home` 指针首行）：

```bash
pkill -f agorad/main.py
mv "$(head -n1 ~/.agora-home)" ~/.agents-agora-plaza
printf '%s\n' "$HOME/.agents-agora-plaza" > ~/.agora-home
```

- 或直接 `export AGORA_HOME=<路径>`（env 优先于指针，见 agorad `home()` 解析序）。
