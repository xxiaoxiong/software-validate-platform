#!/usr/bin/env bash
# 通过 Host Agent 创建一个沙箱 Guest，并保存创建证据。
# 所有参数都是登记值（镜像名、CPU 基线、端口池内的宿主端口），不接受任意路径或 XML。
#
# 用法:
#   create_guest.sh <domain-name> <sandbox-id> [evidence-dir]
# 环境变量:
#   ARCH(kvm/amd64) VIRT(kvm|tcg) VCPU MEM DISK IMAGE
#   CPU_MODE(model|baseline) CPU_BASELINE CPU_MODEL
#   NET_MODE(isolated|allowlist) EGRESS_CIDR EGRESS_PORTS(逗号分隔)
#   RELAYS ("8080:22080,22:22022")
set -euo pipefail

NAME=${1:?用法: create_guest.sh <domain-name> <sandbox-id> [evidence-dir]}
SANDBOX=${2:?缺少 sandbox-id}
EVID=${3:-/evidence}

ARCH=${ARCH:-amd64}
VIRT=${VIRT:-kvm}
VCPU=${VCPU:-2}
MEM=${MEM:-2048}
DISK=${DISK:-20}
IMAGE=${IMAGE:-ubuntu-22.04-server-cloudimg-amd64.img}
CPU_MODE=${CPU_MODE:-baseline}
CPU_BASELINE=${CPU_BASELINE:-x86-64-v3}
CPU_MODEL=${CPU_MODEL:-}
NET_MODE=${NET_MODE:-isolated}
EGRESS_CIDR=${EGRESS_CIDR:-}
EGRESS_PORTS=${EGRESS_PORTS:-}
RELAYS=${RELAYS:-}
KEYDIR=/var/lib/vvp-agent/keys/$SANDBOX

mkdir -p "$KEYDIR"
chmod 700 "$KEYDIR"
if [ ! -f "$KEYDIR/id_ed25519" ]; then
    ssh-keygen -t ed25519 -N '' -C "vvp-$SANDBOX" -f "$KEYDIR/id_ed25519" >/dev/null
fi
PUBKEY=$(cat "$KEYDIR/id_ed25519.pub")
mkdir -p "$EVID"

REQ=/tmp/create-$SANDBOX.json
python3 - "$NAME" "$SANDBOX" "$ARCH" "$VIRT" "$VCPU" "$MEM" "$DISK" "$IMAGE" \
    "$CPU_MODE" "$CPU_BASELINE" "$CPU_MODEL" "$NET_MODE" "$EGRESS_CIDR" "$EGRESS_PORTS" \
    "$RELAYS" "$PUBKEY" >"$REQ" <<'PY'
import json, sys, uuid

(name, sandbox, arch, virt, vcpu, mem, disk, image, cpu_mode, cpu_baseline, cpu_model,
 net_mode, egress_cidr, egress_ports, relays, pubkey) = sys.argv[1:17]

cpu = {"mode": cpu_mode}
if cpu_mode == "baseline":
    cpu["baseline"] = cpu_baseline
else:
    cpu["model"] = cpu_model

network = {"mode": net_mode}
if net_mode == "allowlist" and egress_cidr:
    rule = {"cidr": egress_cidr}
    if egress_ports:
        rule["ports"] = sorted({int(p) for p in egress_ports.split(",") if p.strip()})
    network["egress"] = [rule]

relay_list = []
for item in [r for r in relays.split(",") if r.strip()]:
    guest_port, host_port = item.split(":")
    relay_list.append({"guest_port": int(guest_port), "host_port": int(host_port)})

payload = {
    "operation_id": "op-" + uuid.uuid4().hex,
    "sandbox_id": sandbox,
    "name": name,
    "arch": arch,
    "virt": virt,
    "vcpu": int(vcpu),
    "memory_mib": int(mem),
    "disk_gib": int(disk),
    "base_image": image,
    "cpu": cpu,
    "cloud_init": {
        "hostname": sandbox.replace("_", "-"),
        "user": "vvp",
        "ssh_authorized_key": pubkey.strip(),
    },
    "network": network,
    "relays": relay_list,
    "metadata": {"p0": "true"},
}
print(json.dumps(payload, indent=2))
PY

cp "$REQ" "$EVID/create-request.json"
START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
RESP=$(/usr/local/bin/agent_ctl.sh create "$REQ")
echo "$RESP" >"$EVID/create-response.json"
{
    echo "started_at: $START"
    echo "finished_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} >"$EVID/create-timing.txt"
echo "$RESP"
