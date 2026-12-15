#!/usr/bin/env bash
# P0 节点能力取证脚本：在实验节点（lab-node 容器）内执行，输出结构化证据。
set -uo pipefail

SOCK=${VVP_AGENT_SOCKET:-/run/vvp/agent.sock}
OUT=${1:-/tmp}

echo "=== uname ==="
uname -a
echo
echo "=== /dev/kvm ==="
ls -l /dev/kvm 2>&1
echo
echo "=== libvirt/qemu ==="
virsh -c qemu:///system version
echo
echo "=== host cpu flags (x86_64) ==="
grep -m1 '^flags' /proc/cpuinfo | tr ' ' '\n' | grep -E '^(sse2|sse3|ssse3|sse4_1|sse4_2|popcnt|cx16|avx|avx2|bmi1|bmi2|f16c|fma|movbe|xsave|avx512f|avx512bw|avx512cd|avx512dq|avx512vl)$' | sort | tr '\n' ' '
echo
echo
echo "=== cpu baselines ==="
if [ -S "$SOCK" ]; then
  curl -s --unix-socket "$SOCK" http://localhost/v1/node > "$OUT/node.json"
  python3 - "$OUT/node.json" <<'PY'
import json, sys
with open(sys.argv[1]) as fh:
    data = json.load(fh)
keys = ["arch", "kernel", "libvirt", "qemu", "kvm_available", "kvm_module", "nested_kvm",
        "logical_cpus", "mem_total_mib", "mem_available_mib", "disk_free_gib",
        "domain_types", "cpu_baselines_supported", "arm64_emulator_available", "arm64_firmware"]
for key in keys:
    print(f"{key}: {data.get(key)}")
PY
else
  echo "agent socket 不存在: $SOCK"
fi
echo
echo "=== images ==="
if [ -S "$SOCK" ]; then
  curl -s --unix-socket "$SOCK" http://localhost/v1/images > "$OUT/images.json"
  python3 - "$OUT/images.json" <<'PY'
import json, sys
with open(sys.argv[1]) as fh:
    data = json.load(fh)
for item in data.get("images", []):
    print(f"{item['name']} size={item['size_bytes']} format={item['format']} virtual_gib={item['virtual_gib']} arch={item['arch_guess']}")
PY
fi
