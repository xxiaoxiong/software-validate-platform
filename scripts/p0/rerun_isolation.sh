#!/usr/bin/env bash
# 清理卡住的隔离脚本与残留沙箱，然后重跑隔离验证。
set -uo pipefail
CTL=/usr/local/bin/agent_ctl.sh

for pid in $(pgrep -f "network_isolation.sh" 2>/dev/null); do
    if [ "$pid" != "$$" ]; then kill -9 "$pid" 2>/dev/null || true; fi
done
for pid in $(pgrep -f "agent_ctl.sh" 2>/dev/null); do
    if [ "$pid" != "$$" ]; then kill -9 "$pid" 2>/dev/null || true; fi
done
sleep 1

$CTL delete vvp-sbx-iso-a >/dev/null 2>&1 || true
$CTL delete vvp-sbx-iso-b >/dev/null 2>&1 || true
virsh -c qemu:///system list --all

rm -rf /evidence/p0-06-isolation
/usr/local/bin/network_isolation.sh /evidence/p0-06-isolation
