#!/usr/bin/env bash
# 在 x86_64 节点上用 TCG 验证 aarch64 域能否启动；用于确定 libvirt/QEMU 6.2 下可用的 CPU 配置写法。
# 用法: tcg_probe.sh <variant>
#   variant: custom-partial | custom-none | model-only | no-cpu | maximum
set -uo pipefail

VARIANT=${1:-custom-partial}
NAME=vvp-tcgprobe
BASE=/var/lib/libvirt/images/ubuntu-22.04-server-cloudimg-arm64.img
OVERLAY=/var/lib/libvirt/images/vvp-tcgprobe-overlay.qcow2
FW=/usr/share/AAVMF/AAVMF_CODE.fd

virsh -c qemu:///system destroy "$NAME" >/dev/null 2>&1
virsh -c qemu:///system undefine "$NAME" --nvram >/dev/null 2>&1
virsh -c qemu:///system net-start default >/dev/null 2>&1
rm -f "$OVERLAY"
qemu-img create -f qcow2 -b "$BASE" -F qcow2 "$OVERLAY" 10G >/dev/null

case "$VARIANT" in
    custom-partial) CPU="  <cpu mode='custom' match='exact' check='partial'><model fallback='forbid'>cortex-a72</model></cpu>" ;;
    custom-none)    CPU="  <cpu mode='custom' match='exact' check='none'><model fallback='forbid'>cortex-a72</model></cpu>" ;;
    model-only)     CPU="  <cpu><model>cortex-a72</model></cpu>" ;;
    no-cpu)         CPU="" ;;
    maximum)        CPU="  <cpu mode='maximum'/>" ;;
    *) echo "未知 variant: $VARIANT"; exit 9 ;;
esac

{
    echo "<domain type='qemu'>"
    echo "  <name>$NAME</name>"
    echo "  <memory unit='MiB'>1024</memory>"
    echo "  <vcpu>2</vcpu>"
    echo "  <os>"
    echo "    <type arch='aarch64' machine='virt'>hvm</type>"
    echo "    <loader readonly='yes' type='pflash'>$FW</loader>"
    echo "    <nvram template='/usr/share/AAVMF/AAVMF_VARS.fd'>/var/lib/libvirt/qemu/nvram/$NAME.fd</nvram>"
    echo "  </os>"
    echo "  <features><acpi/></features>"
    echo "$CPU"
    echo "  <devices>"
    echo "    <emulator>/usr/bin/qemu-system-aarch64</emulator>"
    echo "    <disk type='file' device='disk'><driver name='qemu' type='qcow2'/>"
    echo "      <source file='$OVERLAY'/><target dev='vda' bus='virtio'/></disk>"
    echo "    <interface type='network'><source network='default'/><model type='virtio'/></interface>"
    echo "    <serial type='file'><source path='/tmp/$NAME-serial.log'/><target port='0'/></serial>"
    echo "  </devices>"
    echo "</domain>"
} >/tmp/tcgprobe.xml

if ! virsh -c qemu:///system define /tmp/tcgprobe.xml >/dev/null 2>/tmp/tcgprobe.err; then
    echo "$VARIANT DEFINE_FAILED: $(tr '\n' ' ' </tmp/tcgprobe.err)"
    exit 1
fi
if virsh -c qemu:///system start "$NAME" >/dev/null 2>/tmp/tcgprobe.err; then
    echo "$VARIANT START_OK"
    sleep 5
    virsh -c qemu:///system domstate "$NAME"
    virsh -c qemu:///system destroy "$NAME" >/dev/null 2>&1
else
    echo "$VARIANT START_FAILED: $(tr '\n' ' ' </tmp/tcgprobe.err)"
fi
virsh -c qemu:///system undefine "$NAME" --nvram >/dev/null 2>&1
rm -f "$OVERLAY"
