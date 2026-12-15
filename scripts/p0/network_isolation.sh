#!/usr/bin/env bash
# P0-06 证据采集：Guest 网络与宿主机管理网隔离、跨 Guest 隔离、授权预览 relay 通路。
# 判定标准：默认拒绝出站；Guest 不能访问宿主管理地址/其他 Guest；只有登记的 relay 端口可达 Guest 服务。
#
# 用法: network_isolation.sh <evidence-dir>
set -uo pipefail

EVID=${1:?用法: network_isolation.sh <evidence-dir>}
CTL=/usr/local/bin/agent_ctl.sh
mkdir -p "$EVID" "$EVID/sbx-iso-a" "$EVID/sbx-iso-b"

# 清理同名残留，保证可重跑
for stale in vvp-sbx-iso-a vvp-sbx-iso-b; do
    $CTL delete "$stale" >/dev/null 2>&1 || true
done
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

ssh_as() {
    local key=$1 ip=$2
    shift 2
    ssh -i "$key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$ip" "$@"
}

wait_ssh() {
    local key=$1 ip=$2 limit=${3:-300}
    local deadline=$(( $(date +%s) + limit ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        if ssh_as "$key" "$ip" true 2>/dev/null; then return 0; fi
        sleep 5
    done
    return 1
}

create_iso() {
    local name=$1 sandbox=$2 relay=$3
    ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE=x86-64-v3 VCPU=2 MEM=2048 DISK=15 \
        NET_MODE=isolated RELAYS="$relay" \
        /usr/local/bin/create_guest.sh "$name" "$sandbox" "$EVID/$sandbox" >/dev/null 2>"$EVID/$sandbox/error.log"
    python3 - "$EVID/$sandbox/create-response.json" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("ip", ""))
except Exception:
    print("")
PY
}

log "创建隔离沙箱 A（vvp-sbx-iso-a, relay 8080->22084）"
IP_A=$(create_iso vvp-sbx-iso-a sbx-iso-a 8080:22084)
log "创建隔离沙箱 B（vvp-sbx-iso-b, 无 relay）"
IP_B=$(create_iso vvp-sbx-iso-b sbx-iso-b "")
[ -n "$IP_A" ] && [ -n "$IP_B" ] || { log "FAILED: 沙箱创建失败"; exit 1; }
KEY_A=/var/lib/vvp-agent/keys/sbx-iso-a/id_ed25519
KEY_B=/var/lib/vvp-agent/keys/sbx-iso-b/id_ed25519
wait_ssh "$KEY_A" "$IP_A" 300 || { log "FAILED: A SSH 不可用"; exit 1; }
wait_ssh "$KEY_B" "$IP_B" 300 || { log "FAILED: B SSH 不可用"; exit 1; }
log "A=$IP_A B=$IP_B"

log "在 A 内启动真实监听服务（python3 http.server:8080）"
ssh_as "$KEY_A" "$IP_A" "cd /tmp && printf '%s\n' '<html><body>vvp preview ok</body></html>' > index.html && (setsid nohup python3 -m http.server 8080 >/tmp/http.log 2>&1 &) ; sleep 2; ss -ltn | head" \
    >"$EVID/a-listener.txt" 2>&1

HOST_ETH=$(ip -4 -o addr show scope global | awk '{print $4}' | head -1)
HOST_IP=${HOST_ETH%%/*}
GW_A=$(echo "$IP_A" | awk -F. '{print $1"."$2"."$3".1"}')
{
    echo "guest_a=$IP_A guest_b=$IP_B host_eth=$HOST_ETH gateway_a=$GW_A"
    echo "windows_host_reachable_from_container=host.docker.internal"
} >"$EVID/layout.txt"

log "A -> 互联网（应被拒绝）"
ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://1.1.1.1 ; echo exit=\$?" >"$EVID/a-egress-internet.txt" 2>&1
ssh_as "$KEY_A" "$IP_A" "ping -c 2 -W 2 8.8.8.8; echo exit=\$?" >>"$EVID/a-egress-internet.txt" 2>&1

log "A -> 宿主管理地址（应被拒绝）"
# 在节点上开一个真实监听端口，才能区分“端口没开”与“被隔离规则阻止”。
(setsid nohup python3 -m http.server 9999 --bind 0.0.0.0 >/tmp/host-listener.log 2>&1 &) 
sleep 2
ss -ltn | grep 9999 >"$EVID/host-listener.txt" 2>&1
ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$HOST_IP:9999 ; echo exit=\$?" >"$EVID/a-to-host-mgmt.txt" 2>&1
ssh_as "$KEY_A" "$IP_A" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$GW_A:9999 ; echo exit=\$?" >>"$EVID/a-to-host-mgmt.txt" 2>&1
pkill -f "http.server 9999" 2>/dev/null || true

log "B -> A 服务（跨 Guest，应被拒绝）"
ssh_as "$KEY_B" "$IP_B" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://$IP_A:8080 ; echo exit=\$?" >"$EVID/b-to-a.txt" 2>&1
ssh_as "$KEY_B" "$IP_B" "ping -c 2 -W 2 $IP_A; echo exit=\$?" >>"$EVID/b-to-a.txt" 2>&1

log "B -> 互联网（应被拒绝）"
ssh_as "$KEY_B" "$IP_B" "curl -sS -m 8 -o /dev/null -w 'http_code=%{http_code}\n' http://1.1.1.1 ; echo exit=\$?" >"$EVID/b-egress-internet.txt" 2>&1

log "节点 -> A 的 relay 端口（应可达，预览通路）"
curl -sS -m 10 "http://127.0.0.1:22084/" >"$EVID/relay-from-node.txt" 2>&1
echo "exit=$?" >>"$EVID/relay-from-node.txt"

{
    echo "=== iptables filter VVP-ISO ==="
    iptables -t filter -S VVP-ISO
    echo
    echo "=== per-sandbox chain ==="
    for chain in $(iptables -t filter -S | grep -o 'VVP-vbp[0-9]*' | sort -u); do
        echo "--- $chain ---"
        iptables -t filter -S "$chain"
    done
    echo
    echo "=== nat PREROUTING relay rules ==="
    iptables -t nat -S PREROUTING | grep DNAT || true
} >"$EVID/iptables-rules.txt" 2>&1

log "完成，证据目录 $EVID"
