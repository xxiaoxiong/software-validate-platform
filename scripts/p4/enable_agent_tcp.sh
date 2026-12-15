#!/usr/bin/env bash
# 在执行节点上启用 Agent 的 TCP 监听（跨机平台访问），生成 Bearer token 并打印一次。
# 用法: enable_agent_tcp.sh [port]
set -euo pipefail
PORT=${1:-22200}
DROPIN_DIR=/etc/systemd/system/vvp-host-agent.service.d
mkdir -p "$DROPIN_DIR" /etc/vvp
if [ ! -f /etc/vvp/agent.token ]; then
    head -c 48 /dev/urandom | base64 | tr -d '\n' > /etc/vvp/agent.token
    chmod 600 /etc/vvp/agent.token
    echo "generated: /etc/vvp/agent.token"
fi
cat >"$DROPIN_DIR/tcp.conf" <<EOF
[Service]
Environment=VVP_AGENT_TCP=0.0.0.0:$PORT
Environment=VVP_AGENT_TOKEN_FILE=/etc/vvp/agent.token
EOF
systemctl daemon-reload
systemctl restart vvp-host-agent
sleep 2
systemctl is-active vvp-host-agent
ss -lnt | grep ":$PORT" || true
echo "TOKEN=$(cat /etc/vvp/agent.token)"
