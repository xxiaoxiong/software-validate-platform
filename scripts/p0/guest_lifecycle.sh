#!/usr/bin/env bash
# P0 证据采集：Guest 创建 → SSH → CPU/探针实测 → 关机 → 重启 → 删除。
# 全部操作通过 Host Agent 的 Unix Socket 类型化接口完成；SSH 使用按实例注入的临时 key。
#
# 用法: guest_lifecycle.sh <domain-name> <sandbox-id> <evidence-dir>
# 环境变量:
#   ARCH(amd64|arm64) VIRT(kvm|tcg) IMAGE CPU_MODE(model|baseline) CPU_BASELINE CPU_MODEL
#   VCPU MEM DISK RELAYS SSH_WAIT(秒)
set -uo pipefail

NAME=${1:?用法: guest_lifecycle.sh <name> <sandbox> <evidence-dir>}
SANDBOX=${2:?缺少 sandbox-id}
EVID=${3:?缺少证据目录}

ARCH=${ARCH:-amd64}
VIRT=${VIRT:-kvm}
IMAGE=${IMAGE:-ubuntu-22.04-server-cloudimg-amd64.img}
CPU_MODE=${CPU_MODE:-baseline}
CPU_BASELINE=${CPU_BASELINE:-x86-64-v3}
CPU_MODEL=${CPU_MODEL:-}
VCPU=${VCPU:-2}
MEM=${MEM:-2048}
DISK=${DISK:-20}
RELAYS=${RELAYS:-8080:22080}
SSH_WAIT=${SSH_WAIT:-450}

KEY=/var/lib/vvp-agent/keys/$SANDBOX/id_ed25519
CTL=/usr/local/bin/agent_ctl.sh
# 采集器必须与 Guest 架构一致，否则会出现 Exec format error。
COLLECTOR=${COLLECTOR:-/usr/local/bin/vvp-collector-linux-$ARCH}

mkdir -p "$EVID"
START_EPOCH=$(date +%s)
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

ssh_guest() {
    local ip=$1
    shift
    ssh -i "$KEY" -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KEY.known" \
        -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$ip" "$@"
}

log "create $NAME arch=$ARCH virt=$VIRT image=$IMAGE cpu_mode=$CPU_MODE baseline=$CPU_BASELINE model=$CPU_MODEL"
ARCH="$ARCH" VIRT="$VIRT" IMAGE="$IMAGE" CPU_MODE="$CPU_MODE" CPU_BASELINE="$CPU_BASELINE" \
    CPU_MODEL="$CPU_MODEL" VCPU="$VCPU" MEM="$MEM" DISK="$DISK" RELAYS="$RELAYS" \
    /usr/local/bin/create_guest.sh "$NAME" "$SANDBOX" "$EVID" >/dev/null 2>"$EVID/create-error.log"
CREATE_EPOCH=$(date +%s)
echo "create_seconds=$((CREATE_EPOCH - START_EPOCH))" >>"$EVID/create-timing.txt"

IP=$(python3 - "$EVID/create-response.json" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("ip", ""))
except Exception:
    print("")
PY
)
if [ -z "$IP" ]; then
    log "FAILED: 创建后没有取得 Guest IP"
    cat "$EVID/create-error.log" >>"$EVID/timeline.log" 2>/dev/null
    exit 1
fi
echo "$IP $(cat /var/lib/vvp-agent/seed/$NAME/host.pub)" >"$KEY.known"
log "guest ip=$IP (create_seconds=$((CREATE_EPOCH - START_EPOCH)))"

$CTL get "$NAME" >"$EVID/domain-detail.json"
python3 - "$EVID/domain-detail.json" "$EVID/domain.xml" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write(data.get("xml", ""))
open(sys.argv[2].replace("domain.xml", "disk-info.txt"), "w").write(data.get("disk_info", ""))
PY
virsh -c qemu:///system dumpxml "$NAME" >"$EVID/domain-dumpxml.xml" 2>&1
qemu-img info --force-share /var/lib/libvirt/images/"$NAME"-overlay.qcow2 >"$EVID/overlay-info.txt" 2>&1
qemu-img info --force-share --backing-chain /var/lib/libvirt/images/"$NAME"-overlay.qcow2 >>"$EVID/overlay-info.txt" 2>&1

log "等待 SSH 可用（cloud-init 完成，最长 ${SSH_WAIT}s）"
READY=0
DEADLINE=$(( $(date +%s) + SSH_WAIT ))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
    if ssh_guest "$IP" true 2>/dev/null; then
        READY=1
        break
    fi
    sleep 5
done
SSH_EPOCH=$(date +%s)
if [ "$READY" != "1" ]; then
    log "FAILED: SSH 在 ${SSH_WAIT}s 内不可用"
    tail -60 /var/lib/vvp-agent/logs/"$NAME"-serial.log >"$EVID/serial-tail.log" 2>&1
    exit 2
fi
echo "ssh_ready_seconds=$((SSH_EPOCH - START_EPOCH))" >>"$EVID/create-timing.txt"
log "SSH 可用 (累计 $((SSH_EPOCH - START_EPOCH))s)"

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
    ssh_guest "$IP" "grep -m1 'model name' /proc/cpuinfo || grep -m1 'CPU part' /proc/cpuinfo; grep -m1 '^flags' /proc/cpuinfo || grep -m1 '^Features' /proc/cpuinfo"
    echo
    echo "=== disk ==="
    ssh_guest "$IP" "df -h / ; lsblk"
    echo
    echo "=== cloud-init status ==="
    ssh_guest "$IP" "cloud-init status --long || true"
    echo
    echo "=== pkg manager ==="
    ssh_guest "$IP" "which apt-get dnf yum zypper 2>/dev/null; cat /etc/default/grub 2>/dev/null | head -5"
    echo
    echo "=== init details (发行版初始化差异) ==="
    ssh_guest "$IP" "cloud-init --version; systemd --version | head -1; ls /etc/netplan 2>/dev/null; systemctl is-active systemd-networkd NetworkManager 2>/dev/null; dpkg-query -W -f='\${Package}=\${Version}\n' cloud-init netplan.io 2>/dev/null"
    echo
    echo "=== security policy ==="
    ssh_guest "$IP" "sudo aa-status 2>/dev/null | head -4 || echo 'apparmor 未启用'; sudo getenforce 2>/dev/null || true; sudo ufw status 2>/dev/null | head -3 || true"
} >"$EVID/guest-facts.txt" 2>&1

log "上传采集器并执行探针（Guest 内实测）"
scp -i "$KEY" -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KEY.known" -o LogLevel=ERROR \
    "$COLLECTOR" "vvp@$IP:/tmp/vvp-collector" >"$EVID/scp.log" 2>&1
ssh_guest "$IP" "chmod +x /tmp/vvp-collector && /tmp/vvp-collector probe-suite" >"$EVID/guest-probe-suite.json" 2>&1
ssh_guest "$IP" "command -v objdump >/dev/null && objdump -d /tmp/vvp-collector | grep -E 'aese|v0\.4s' | head -5 || echo 'objdump 不可用'" >"$EVID/probe-disassembly.txt" 2>&1
ssh_guest "$IP" "/tmp/vvp-collector --output /tmp/env-report.json --alias $SANDBOX --authorized-by p0; echo rc=\$?" >"$EVID/guest-collect.log" 2>&1
scp -i "$KEY" -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KEY.known" -o LogLevel=ERROR \
    "vvp@$IP:/tmp/env-report.json" "$EVID/guest-environment-report.json" >>"$EVID/scp.log" 2>&1

python3 - "$EVID" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
if not json.loads((p/'guest-environment-report.json').read_text())["facts"] or not json.loads((p/'guest-probe-suite.json').read_text())["probes"]:
    raise ValueError("无 Guest 实测")
PY
if [ "$?" != "0" ]; then exit 3; fi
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
log "完成，共 $(( $(date +%s) - START_EPOCH ))s，证据目录: $EVID"
