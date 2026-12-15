#!/usr/bin/env bash
# 清理卡住的隔离脚本进程，重启 Agent，并输出当前沙箱及 IP。
set -uo pipefail

for pid in $(pgrep -f rerun_isolation 2>/dev/null); do
    [ "$pid" != "$$" ] && kill -9 "$pid" 2>/dev/null || true
done
for pid in $(pgrep -f network_isolation.sh 2>/dev/null); do
    [ "$pid" != "$$" ] && kill -9 "$pid" 2>/dev/null || true
done
sleep 1
systemctl restart vvp-host-agent
sleep 2
systemctl is-active vvp-host-agent
/usr/local/bin/agent_ctl.sh list >/tmp/domains.json
python3 - <<'PY'
import json
data = json.load(open('/tmp/domains.json'))
for d in data.get('domains', []):
    print(d['name'], d.get('ip'), d['state'], d.get('relays'))
PY
