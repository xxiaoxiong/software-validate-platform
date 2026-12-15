#!/usr/bin/env bash
# P0-02/P0-03 证据采集：KVM Guest 创建 → SSH → CPU/探针实测 → 关机 → 重启 → 删除。
# 全部操作通过 Host Agent 的 Unix Socket 类型化接口完成；SSH 使用按实例注入的临时 key。
#
# 用法: kvm_lifecycle.sh <domain-name> <sandbox-id> <evidence-dir> [cpu-baseline]
set -uo pipefail

NAME=${1:?用法: kvm_lifecycle.sh <name> <sandbox> <evidence-dir> [baseline]}
SANDBOX=${2:?缺少 sandbox-id}
EVID=${3:?缺少证据目录}
BASELINE=${4:-x86-64-v3}
KEY=/var/lib/vvp-agent/keys/$SANDBOX/id_ed25519
CTL=/usr/local/bin/agent_ctl.sh
COLLECTOR=/usr/local/bin/vvp-collector-linux-amd64

mkdir -p "$EVID"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

ssh_guest() {
    local ip=$1
    shift
    ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$ip" "$@"
}

log "create $NAME (baseline=$BASELINE)"
ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE="$BASELINE" VCPU=2 MEM=2048 DISK=20 \
    RELAYS=8080:22080 /usr/local/bin/create_guest.sh "$NAME" "$SANDBOX" "$EVID" >/dev/null 2>&1
IP=$(python3 - "$EVID/create-response.json" <<'PY'
import json, sys
print(json.load(open(sys.argv[1])).get("ip", ""))
PY
)
if [ -z "$IP" ]; then
    log "FAILED: 创建后没有取得 Guest IP"
    exit 1
fi
log "guest ip=$IP"

log "inspect (domain xml / uuid / disk)"
$CTL get "$NAME" >"$EVID/domain-detail.json"
python3 - "$EVID/domain-detail.json" "$EVID/domain.xml" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write(data.get("xml", ""))
open(sys.argv[2].replace("domain.xml", "disk-info.txt"), "w").write(data.get("disk_info", ""))
PY
virsh -c qemu:///system dumpxml "$NAME" >"$EVID/domain-dumpxml.xml" 2>&1
qemu-img info /var/lib/libvirt/images/"$NAME"-overlay.qcow2 >"$EVID/overlay-info.txt" 2>&1
qemu-img info --backing-chain /var/lib/libvirt/images/"$NAME"-overlay.qcow2 >>"$EVID/overlay-info.txt" 2>&1

log "等待 SSH 可用（cloud-init 完成）"
READY=0
for i in $(seq 1 90); do
    if ssh_guest "$IP" true 2>/dev/null; then
        READY=1
        break
    fi
    sleep 5
done
if [ "$READY" != "1" ]; then
    log "FAILED: SSH 在 450s 内不可用"
    tail -40 /var/lib/vvp-agent/logs/"$NAME"-serial.log >"$EVID/serial-tail.log" 2>&1
    exit 2
fi
log "SSH 可用"

{
    echo "=== uname ==="
    ssh_guest "$IP" "uname -a"
    echo
    echo "=== os-release ==="
    ssh_guest "$IP" "cat /etc/os-release"
    echo
    echo "=== nproc/mem ==="
    ssh_guest "$IP" "nproc; free -m"
    echo
    echo "=== cpu model ==="
    ssh_guest "$IP" "grep -m1 'model name' /proc/cpuinfo; grep -m1 '^flags' /proc/cpuinfo"
    echo
    echo "=== disk ==="
    ssh_guest "$IP" "df -h / ; lsblk"
    echo
    echo "=== cloud-init status ==="
    ssh_guest "$IP" "cloud-init status --long || true"
    echo
    echo "=== host key fingerprint ==="
    ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub 2>/dev/null || true
} >"$EVID/guest-facts.txt" 2>&1

log "上传采集器并执行探针（Guest 内实测）"
scp -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    "$COLLECTOR" "vvp@$IP:/tmp/vvp-collector" >"$EVID/scp.log" 2>&1
ssh_guest "$IP" "chmod +x /tmp/vvp-collector && /tmp/vvp-collector probe-suite" >"$EVID/guest-probe-suite.json" 2>&1
ssh_guest "$IP" "/tmp/vvp-collector --output /tmp/env-report.json --alias $SANDBOX --authorized-by p0; echo rc=\$?" >"$EVID/guest-collect.log" 2>&1
scp -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    "vvp@$IP:/tmp/env-report.json" "$EVID/guest-environment-report.json" >>"$EVID/scp.log" 2>&1

log "优雅关机"
$CTL stop "$NAME" false >"$EVID/stop-response.json"
sleep 3
virsh -c qemu:///system domstate "$NAME" >"$EVID/state-after-stop.txt" 2>&1

log "重新启动"
$CTL start "$NAME" >"$EVID/start-response.json"
$CTL waitip "$NAME" 300 >"$EVID/waitip-response.json"
virsh -c qemu:///system domstate "$NAME" >"$EVID/state-after-start.txt" 2>&1

log "删除沙箱"
$CTL delete "$NAME" >"$EVID/delete-response.json"
virsh -c qemu:///system list --all >"$EVID/domain-list-after-delete.txt" 2>&1
virsh -c qemu:///system net-list --all >"$EVID/network-list-after-delete.txt" 2>&1
ls -l /var/lib/libvirt/images/ >"$EVID/images-dir-after-delete.txt" 2>&1
log "完成，证据目录: $EVID"
