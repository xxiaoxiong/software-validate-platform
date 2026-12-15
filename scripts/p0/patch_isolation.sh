#!/usr/bin/env bash
# 修复既有沙箱的 INPUT 隔离链（补 conntrack 放行），重新应用 relay，然后跑隔离检查。
set -uo pipefail
A_IP=${1:?缺少 A 的 IP}
B_IP=${2:?缺少 B 的 IP}
EVID=${3:-/evidence/p0-06-isolation}

for chain in $(iptables -t filter -S | grep -o 'VVP-vbp[0-9]*-IN' | sort -u); do
    if ! iptables -t filter -C "$chain" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null; then
        iptables -t filter -I "$chain" 1 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
        echo "patched $chain"
    fi
done

cat >/tmp/relay-request.json <<'JSON'
{"operation_id": "op-relay-reapply-0001", "add": [{"guest_port": 8080, "host_port": 22084}], "remove_ports": []}
JSON
/usr/local/bin/agent_ctl.sh relays vvp-sbx-iso-a /tmp/relay-request.json
sleep 1

rm -rf "$EVID"
/usr/local/bin/isolation_checks.sh "$EVID" "$A_IP" "$B_IP"
