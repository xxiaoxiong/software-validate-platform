#!/usr/bin/env bash
# P0-01 执行节点可行性预检（只读，不修改系统）
# 用法: bash scripts/p0/preflight_linux.sh [--json]
# 输出: 人类可读报告或单行 JSON（供平台登记 ExecutionNode 能力）
set -u

json_mode=0
[ "${1:-}" = "--json" ] && json_mode=1

j() { # 安全转义 JSON 字符串
  printf '%s' "$1" | tr -d '\000-\010\013\014\016-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/\t/ /g' -e 's/\r//g'
}

kv() { # 采集单个键值，失败给出 NOT_SUPPORTED/NO_PERMISSION/ERROR
  local key="$1"; shift
  local out rc
  out="$("$@" 2>/dev/null)"; rc=$?
  if [ $rc -ne 0 ]; then
    case $rc in
      126|127) echo "$key|NOT_SUPPORTED|command unavailable: $*" ;;
      *)       echo "$key|ERROR|rc=$rc" ;;
    esac
  else
    echo "$key|COLLECTED|$out"
  fi
}

declare -a ROWS

add() { ROWS+=("$1|$2|$3"); }

arch="$(uname -m)"
kernel="$(uname -r)"
os_pretty="$( [ -r /etc/os-release ] && . /etc/os-release && echo "${PRETTY_NAME:-unknown}" || echo unknown)"

add arch "$([ -n "$arch" ] && echo COLLECTED || echo ERROR)" "$arch"
add kernel_release COLLECTED "$kernel"
add os_release COLLECTED "$os_pretty"
add cpu_logical COLLECTED "$(nproc 2>/dev/null || echo 0)"
add mem_total_kb COLLECTED "$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"

if [ -c /dev/kvm ]; then
  add dev_kvm COLLECTED "present $(stat -c '%a %U:%G' /dev/kvm 2>/dev/null)"
else
  add dev_kvm NOT_PRESENT "/dev/kvm missing"
fi

# KVM 实际可用性：ioctl 询问 API 版本，避免只凭设备节点判断
kvm_api="$(python3 - <<'PY' 2>/dev/null || echo ""
import fcntl, os
try:
    fd = os.open('/dev/kvm', os.O_RDWR)
    print(fcntl.ioctl(fd, 0xAE00, 0))
except Exception:
    print("")
PY
)"
if [ -n "$kvm_api" ]; then
  add kvm_api_version COLLECTED "$kvm_api"
else
  add kvm_api_version NO_PERMISSION "ioctl KVM_GET_API_VERSION failed"
fi

cpu_flags="$(grep -m1 '^flags' /proc/cpuinfo 2>/dev/null | cut -d: -f2- | xargs 2>/dev/null)"
if [ -n "$cpu_flags" ]; then
  vmx=""
  case " $cpu_flags " in *" vmx "*) vmx=vmx;; *" svm "*) vmx=svm;; esac
  add cpu_virt_flag "$([ -n "$vmx" ] && echo COLLECTED || echo NOT_PRESENT)" "${vmx:-none}"
else
  add cpu_flags NO_PERMISSION "cannot read /proc/cpuinfo"
fi

for bin in qemu-system-x86_64 qemu-system-aarch64 virsh virt-install cloud-localds genisoimage ssh; do
  p="$(command -v "$bin" 2>/dev/null)"
  if [ -n "$p" ]; then add "bin_$bin" COLLECTED "$p"; else add "bin_$bin" NOT_SUPPORTED "not installed"; fi
done

qemu_ver="$(qemu-system-x86_64 --version 2>/dev/null | head -1)"
[ -n "$qemu_ver" ] && add qemu_version COLLECTED "$qemu_ver" || add qemu_version NOT_SUPPORTED "qemu not installed"
libvirt_ver="$(virsh --version 2>/dev/null)"
[ -n "$libvirt_ver" ] && add libvirt_version COLLECTED "$libvirt_ver" || add libvirt_version NOT_SUPPORTED "virsh missing"

libvirtd_state="$(systemctl is-active libvirtd 2>/dev/null || echo unknown)"
add libvirtd_state "$([ "$libvirtd_state" = active ] && echo COLLECTED || echo ERROR)" "$libvirtd_state"

cgroup_mode="$(stat -fc %T /sys/fs/cgroup 2>/dev/null)"
case "$cgroup_mode" in cgroup2fs) cg=v2;; tmpfs) cg=v1;; *) cg=unknown;; esac
add cgroup_mode COLLECTED "$cg"
add cgroup_namespace COLLECTED "$(basename "$(readlink /proc/self/ns/cgroup)" 2>/dev/null)"

add disk_root_free_kb COLLECTED "$(df -Pk / 2>/dev/null | awk 'NR==2{print $4}')"
add varlibvirt_free_kb COLLECTED "$(df -Pk /var/lib/libvirt/images 2>/dev/null | awk 'NR==2{print $4}')"

# 嵌套虚拟化/外层隔离提示
if [ -r /sys/module/kvm_intel/parameters/nested ]; then
  add kvm_nested_intel COLLECTED "$(cat /sys/module/kvm_intel/parameters/nested)"
fi

if [ "$json_mode" = 1 ]; then
  printf '{'
  first=1
  for row in "${ROWS[@]}"; do
    k="${row%%|*}"; rest="${row#*|}"; st="${rest%%|*}"; v="${rest#*|}"
    [ $first -eq 0 ] && printf ','
    first=0
    printf '"%s":{"status":"%s","value":"%s"}' "$(j "$k")" "$(j "$st")" "$(j "$v")"
  done
  printf '}\n'
else
  printf '%-22s %-14s %s\n' KEY STATUS VALUE
  for row in "${ROWS[@]}"; do
    k="${row%%|*}"; rest="${row#*|}"; st="${rest%%|*}"; v="${rest#*|}"
    printf '%-22s %-14s %s\n' "$k" "$st" "$v"
  done
fi
