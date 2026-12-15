#!/usr/bin/env bash
# 清理节点上所有由 Agent 管理的沙箱域（按 /v1/domains 列表逐个 delete）。
# 用途：容量实测前腾空节点；不删除基础镜像。
set -uo pipefail
SOCK=${VVP_AGENT_SOCKET:-/run/vvp/agent.sock}
list=$(curl -sS --unix-socket "$SOCK" -H 'X-VVP-Caller: local' http://localhost/v1/domains)
names=$(printf '%s' "$list" | grep -o '"name":"[^"]*"' | sed 's/"name":"//; s/"$//')
if [ -z "$names" ]; then
    echo "no domains"
    exit 0
fi
for name in $names; do
    echo "== delete $name"
    curl -sS --max-time 300 --unix-socket "$SOCK" -H 'X-VVP-Caller: local' -X DELETE "http://localhost/v1/domains/$name"
    echo
done
curl -sS --unix-socket "$SOCK" -H 'X-VVP-Caller: local' http://localhost/v1/domains
echo
