#!/usr/bin/env bash
# P4 验证：relay 端口经宿主对外可达（SSH 22 → 宿主 22082）。
# 背景：libvirt 的 LIBVIRT_FWI 会 REJECT 出 vbpN 的新建连接；且 Guest 内 docker0 使用
#       172.17.0.0/16，与 Docker Desktop 网关 172.17.0.1 冲突，relay 必须做 SNAT。
# 用法: relay_check.sh <evidence-dir> [宿主端口]
set -uo pipefail
EVID=${1:?用法: relay_check.sh <evidence-dir> [host-port]}
HP=${2:-22082}
mkdir -p "$EVID"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

log "创建带 SSH relay($HP) 的 Guest"
RELAYS="22:$HP" ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE=x86-64-v3 \
    VCPU=2 MEM=2048 DISK=20 /usr/local/bin/create_guest.sh vvp-sbx-relay relay "$EVID" >"$EVID/create.json" 2>"$EVID/create.err"
log "创建返回: $(cat "$EVID/create.json" | head -c 200)"

/usr/local/bin/agent_ctl.sh waitip vvp-sbx-relay 300 >"$EVID/wait-ip.json" 2>&1
IP=$(grep -o '"ip":"[^"]*"' "$EVID/wait-ip.json" | head -1 | sed 's/.*:"//; s/"//')
log "Guest IP=$IP"

{
    echo "=== nat PREROUTING ==="
    iptables -t nat -S PREROUTING
    echo "=== nat POSTROUTING ==="
    iptables -t nat -S POSTROUTING
    echo "=== filter VVP-ISO ==="
    iptables -t filter -S VVP-ISO
} >"$EVID/rules.txt" 2>&1

# 从节点 eth0 地址（非 loopback）访问 relay，验证外部可达路径
ETH0=$(ip -4 -o addr show eth0 | awk '{print $4}' | cut -d/ -f1)
log "节点 eth0=$ETH0"
for i in $(seq 1 30); do
    if timeout 3 bash -c "exec 3<>/dev/tcp/$ETH0/$HP && head -c 40 <&3" >"$EVID/relay-banner.txt" 2>"$EVID/relay-banner.err"; then
        log "relay 可访问: $(head -c 40 "$EVID/relay-banner.txt" | tr -d '\r')"
        break
    fi
    sleep 2
done
cat "$EVID/relay-banner.txt" >/dev/null 2>&1 || true
log "完成"
