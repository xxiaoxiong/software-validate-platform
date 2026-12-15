#!/usr/bin/env bash
# 在实验节点上快速验证 CPU model 组合是否可启动（用于确定可用的 custom feature 配置）。
# 用法: cpu_probe.sh <model> <feature...>
set -uo pipefail

MODEL=${1:?用法: cpu_probe.sh <model> [feature...]}
shift || true

NAME=vvp-cpuprobe
BASE=/var/lib/libvirt/images/ubuntu-22.04-server-cloudimg-amd64.img
OVERLAY=/var/lib/libvirt/images/vvp-cpuprobe-overlay.qcow2

virsh -c qemu:///system destroy "$NAME" >/dev/null 2>&1
virsh -c qemu:///system undefine "$NAME" >/dev/null 2>&1
rm -f "$OVERLAY"
qemu-img create -f qcow2 -b "$BASE" -F qcow2 "$OVERLAY" 10G >/dev/null

{
    echo "<domain type='kvm'>"
    echo "  <name>$NAME</name>"
    echo "  <memory unit='MiB'>1024</memory>"
    echo "  <vcpu>1</vcpu>"
    echo "  <os><type arch='x86_64' machine='q35'>hvm</type></os>"
    echo "  <cpu mode='custom' match='exact' check='partial'>"
    echo "    <model fallback='forbid'>$MODEL</model>"
    for feat in "$@"; do
        echo "    <feature policy='require' name='$feat'/>"
    done
    echo "  </cpu>"
    echo "  <devices>"
    echo "    <disk type='file' device='disk'><driver name='qemu' type='qcow2'/>"
    echo "      <source file='$OVERLAY'/><target dev='vda' bus='virtio'/></disk>"
    echo "    <interface type='network'><source network='default'/><model type='virtio'/></interface>"
    echo "  </devices>"
    echo "</domain>"
} >/tmp/cpuprobe.xml

if ! virsh -c qemu:///system define /tmp/cpuprobe.xml >/dev/null 2>/tmp/cpuprobe.err; then
    echo "DEFINE_FAILED: $(cat /tmp/cpuprobe.err)"
    exit 1
fi
if virsh -c qemu:///system start "$NAME" >/dev/null 2>/tmp/cpuprobe.err; then
    echo "START_OK model=$MODEL features=$*"
    virsh -c qemu:///system destroy "$NAME" >/dev/null 2>&1
else
    echo "START_FAILED: $(cat /tmp/cpuprobe.err)"
fi
virsh -c qemu:///system undefine "$NAME" >/dev/null 2>&1
rm -f "$OVERLAY"
