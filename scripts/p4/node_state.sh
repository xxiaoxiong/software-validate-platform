#!/bin/bash
# P4-10 节点状态快照：用于证明 Reaper/对账前后没有残留域/网络/overlay/iptables 规则。
set -u
echo "## virsh list --all"
virsh list --all 2>&1
echo "## virsh net-list --all"
virsh net-list --all 2>&1
echo "## overlay images"
ls -l /var/lib/libvirt/images/*.overlay.qcow2 2>/dev/null || echo "(no overlay qcow2)"
echo "## iptables nat (relay ports 22000-22199)"
iptables -t nat -S 2>/dev/null | grep -E '22(0|1)[0-9][0-9]' || echo "(no relay nat rules)"
echo "## iptables filter (relay ports 22000-22199)"
iptables -S 2>/dev/null | grep -E '22(0|1)[0-9][0-9]' || echo "(no relay filter rules)"
echo "## listening relay ports"
(ss -lntp 2>/dev/null || netstat -lntp 2>/dev/null) | awk 'NR==1 || $4 ~ /:22[01][0-9][0-9]$/'
echo "## vvp agent seed/logs"
ls -l /var/lib/vvp-agent/seed /var/lib/vvp-agent/logs 2>/dev/null || echo "(no agent dirs)"
