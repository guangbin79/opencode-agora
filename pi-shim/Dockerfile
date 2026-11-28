# pi worker 容器配方（Req: F189）——node24（pi@1.7.0，jiti 装载扩展）＋python3
# （跑 agora_mcp.py / mock-agorad）＋git（同路径 gitdir 挂载位预留——生产 done
# 路径 worker 自主提交用，F187 形态，服务侧下一单接线）＋ripgrep（pi grep 工具
# 后端）＋procps（验证流 pkill 取证）。仓内载荷（shim 源码/共享核心/
# agora_mcp.py）不烧镜像——按任务契约经挂载位注入（见 run-pi-worker.sh：
# /work/repo）。对齐 pi 官方容器化指引（docs/containerization.md Plain Docker）。
FROM node:24-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 ca-certificates git ripgrep procps \
    && rm -rf /var/lib/apt/lists/* \
    && git --version && python3 --version

RUN npm install -g --omit=dev @earendil-works/pi-coding-agent@1.7.0

WORKDIR /work
CMD ["bash"]
