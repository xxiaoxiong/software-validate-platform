#!/usr/bin/env bash
# P0-09 最小容量实测：并发创建多个 KVM 沙箱，记录创建耗时、内存/磁盘占用与并发行为。
# 结论仅用于参考试点宿主机规格，不作为采购硬指标。
#
# 用法: capacity_test.sh <evidence-dir> [并发数]
set -uo pipefail

EVID=${1:?用法: capacity_test.sh <evidence-dir> [并发数]}
N=${2:-3}
mkdir -p "$EVID"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

mem_snapshot() {
    free -m | awk 'NR==2 {print "mem_used_mib="$3" mem_available_mib="$7}'
    df -BG /var/lib/libvirt/images | awk 'NR==2 {print "images_dir_used="$3" avail="$4}'
}

mem_snapshot >"$EVID/baseline-resources.txt"

log "并发创建 $N 个 KVM 沙箱（2 vCPU / 2048 MiB / 20 GiB）"
pids=()
for i in $(seq 1 "$N"); do
    (
        name="vvp-cap-$i"
        sandbox="cap-$i"
        t0=$(date +%s)
        ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE=x86-64-v3 VCPU=2 MEM=2048 DISK=20 \
            RELAYS="" /usr/local/bin/create_guest.sh "$name" "$sandbox" "$EVID/$sandbox" >/dev/null 2>"$EVID/$sandbox-error.log"
        t1=$(date +%s)
        echo "$name create_seconds=$((t1 - t0))" >"$EVID/$sandbox-timing.txt"
    ) &
    pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid"; done
log "并发创建结束"
cat "$EVID"/cap-*-timing.txt >"$EVID/create-timings.txt" 2>/dev/null

mem_snapshot >"$EVID/peak-resources.txt"
virsh -c qemu:///system list --all >"$EVID/domains.txt" 2>&1
for i in $(seq 1 "$N"); do
    qemu-img info --force-share /var/lib/libvirt/images/"vvp-cap-$i"-overlay.qcow2 2>&1 | sed "s/^/[cap-$i] /"
done >"$EVID/overlay-sizes.txt"
for i in $(seq 1 "$N"); do
    echo "[cap-$i] $(virsh -c qemu:///system dommemstat vvp-cap-$i 2>/dev/null | tr '\n' ' ')"
done >"$EVID/guest-memory.txt"

log "清理并发测试沙箱"
for i in $(seq 1 "$N"); do
    /usr/local/bin/agent_ctl.sh delete "vvp-cap-$i" >/dev/null 2>&1
done
mem_snapshot >"$EVID/after-cleanup-resources.txt"
log "完成"
