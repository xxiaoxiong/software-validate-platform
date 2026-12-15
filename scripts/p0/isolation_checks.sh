#!/usr/bin/env bash
# 针对已存在的两隔离沙箱执行 P0-06 网络隔离检查（不重建沙箱）。
# 用法: isolation_checks.sh <evidence-dir> <ip-a> <ip-b>
set -uo pipefail

EVID=${1:?缺少证据目录}
IP_A=${2:?缺少 A 的 IP}
IP_B=${3:?缺少 B 的 IP}
KEY_A=/var/lib/vvp-agent/keys/sbx-iso-a/id_ed25519
KEY_B=/var/lib/vvp-agent/keys/sbx-iso-b/id_ed25519
mkdir -p "$EVID"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

ssh_as() {
    local key=$1 ip=$2
    shift 2
    ssh -i "$key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$ip" "$@"
}

log "A=$IP_A B=$IP_B"

ssh_as "$KEY_A" "$IP_A" "cd /tmp && printf '%s\n' '<html><body>vvp preview ok</body></html>' > index.html && (setsid nohup python3 -m http.server 8080 >/tmp/http.log 2>&1 &) ; sleep 2; ss -ltn | head" >"$EVID/a-listener.txt" 2>&1

HOST_ETH=$(ip -4 -o addr show scope global | awk '{print $4}' | head -1)
HOST_IP=${HOST_ETH%%/*}
GW_A=$(echo "$IP_A" | awk -F. '{print $1"."$2"."$3".1"}')
echo "guest_a=$IP_A guest_b=$IP_B host_eth=$HOST_ETH gateway_a=$GW_A" >"$EVID/layout.txt"

log "A -> 互联网（应被拒绝）"
ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://1.1.1.1 ; echo exit=\$?" >"$EVID/a-egress-internet.txt" 2>&1
ssh_as "$KEY_A" "$IP_A" "ping -c 2 -W 2 8.8.8.8; echo exit=\$?" >>"$EVID/a-egress-internet.txt" 2>&1

log "节点上开真实监听端口，验证 Guest -> 宿主管理端口被阻止"
(setsid nohup python3 -m http.server 9999 --bind 0.0.0.0 >/tmp/host-listener.log 2>&1 &)
sleep 2
ss -ltn | grep 9999 >"$EVID/host-listener.txt" 2>&1
{
    echo "--- A -> 宿主 eth0:$HOST_IP:9999 ---"
    ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$HOST_IP:9999 ; echo exit=\$?"
    echo "--- A -> 网关 $GW_A:9999 ---"
    ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$GW_A:9999 ; echo exit=\$?"
} >"$EVID/a-to-host-mgmt.txt" 2>&1
pkill -f "http.server 9999" 2>/dev/null || true

log "B -> A 服务（跨 Guest，应被拒绝）"
ssh_as "$KEY_B" "$IP_B" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$IP_A:8080 ; echo exit=\$?" >"$EVID/b-to-a.txt" 2>&1
ssh_as "$KEY_B" "$IP_B" "ping -c 2 -W 2 $IP_A; echo exit=\$?" >>"$EVID/b-to-a.txt" 2>&1

log "B -> 互联网（应被拒绝）"
ssh_as "$KEY_B" "$IP_B" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://1.1.1.1 ; echo exit=\$?" >"$EVID/b-egress-internet.txt" 2>&1

log "节点 -> relay 127.0.0.1:22084（应可达）"
curl -sS -m 10 "http://127.0.0.1:22084/" >"$EVID/relay-from-node.txt" 2>&1
echo "exit=$?" >>"$EVID/relay-from-node.txt"
curl -sS -m 10 "http://$HOST_IP:22084/" >"$EVID/relay-from-node-eth0.txt" 2>&1
echo "exit=$?" >>"$EVID/relay-from-node-eth0.txt"

{
    echo "=== filter VVP-ISO ==="
    iptables -t filter -S VVP-ISO
    echo
    for chain in $(iptables -t filter -S | grep -o 'VVP-vbp[0-9]*' | sort -u); do
        echo "--- $chain ---"
        iptables -t filter -S "$chain"
    done
    echo
    echo "=== INPUT jumps ==="
    iptables -t filter -S INPUT | head -20
    echo
    echo "=== nat DNAT ==="
    iptables -t nat -S PREROUTING | grep DNAT || true
    iptables -t nat -S OUTPUT | grep DNAT || true
} >"$EVID/iptables-rules.txt" 2>&1

log "完成"
