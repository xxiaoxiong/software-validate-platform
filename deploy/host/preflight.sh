#!/usr/bin/env bash
# P7-06 交付部署：Linux 执行主机前置检查（只读，不修改系统）
#
# 用法：
#   sudo bash deploy/host/preflight.sh
#   sudo VVP_MIN_MEM_GIB=16 VVP_MIN_IMAGES_DISK_GIB=200 bash deploy/host/preflight.sh
#
# 退出码：
#   0 = 所有必需项通过（允许存在 WARN）
#   1 = 存在 FAIL 项（缺失即失败，脚本会把原因打印在 stderr/stdout 同一份报告里）
#   2 = 环境不可判断（例如无法读取 /proc、脚本非 Linux 环境的极端情况）
#
# 设计约束：
#   1. 只读：不写文件、不改内核参数、不安装软件包；
#   2. 全部检查均为真实探测（读 /proc、/sys、调用 virsh/qemu-img/docker/systemctl/ss），不使用占位值；
#   3. 阈值全部可用环境变量覆盖，默认值见下方。
set -u

# ---------------------------------------------------------------- 可配置阈值
VVP_MIN_MEM_GIB=${VVP_MIN_MEM_GIB:-8}                      # 宿主机内存下限（GiB）
VVP_MIN_DISK_GIB=${VVP_MIN_DISK_GIB:-20}                   # / 可用空间下限（GiB）
VVP_MIN_IMAGES_DISK_GIB=${VVP_MIN_IMAGES_DISK_GIB:-40}     # 镜像目录可用空间下限（GiB）
VVP_RELAY_START=${VVP_RELAY_START:-22000}                  # relay 端口池起点（与 Agent 一致）
VVP_RELAY_END=${VVP_RELAY_END:-22199}                      # relay 端口池终点（与 Agent 一致）
VVP_AGENT_TCP_PORT=${VVP_AGENT_TCP_PORT:-22200}            # Agent TCP 监听端口（跨机部署时）
VVP_GUEST_SSH_PORT=${VVP_GUEST_SSH_PORT:-22}               # Guest SSH 端口（不得落在 relay 池内）
VVP_DATA_DIR=${VVP_DATA_DIR:-/var/lib/vvp}                 # 平台数据根目录（storage 的父目录）
VVP_STORAGE_DIR=${VVP_STORAGE_DIR:-$VVP_DATA_DIR/storage}  # 平台制品存储
VVP_IMAGES_DIR=${VVP_IMAGES_DIR:-/var/lib/libvirt/images}  # 沙箱基础镜像目录（Agent 登记镜像）
VVP_AGENT_BIN=${VVP_AGENT_BIN:-/usr/local/bin/vvp-host-agent}
VVP_ALLOWED_OS_IDS=${VVP_ALLOWED_OS_IDS:-"ubuntu debian"}   # 允许的发行版（/etc/os-release ID）
VVP_LIBVIRT_MIN=${VVP_LIBVIRT_MIN:-8.0}                    # 最低 libvirt 版本
VVP_QEMU_MIN=${VVP_QEMU_MIN:-6.0}                          # 最低 QEMU 版本
VVP_REQUIRED_CMDS=${VVP_REQUIRED_CMDS:-"qemu-img virsh qemu-system-x86_64 iptables ip sysctl"}

PASSES=0
WARNS=0
FAILS=0

pass() { PASSES=$((PASSES + 1)); printf '[PASS] %-24s %s\n' "$1" "$2"; }
warn() { WARNS=$((WARNS + 1)); printf '[WARN] %-24s %s\n' "$1" "$2"; }
fail() { FAILS=$((FAILS + 1)); printf '[FAIL] %-24s %s\n' "$1" "$2"; }
info() { printf '[INFO] %-24s %s\n' "$1" "$2"; }

section() { printf '\n== %s ==\n' "$1"; }

# 版本比较：$1 实际版本，$2 最低版本；实际 >= 最低返回 0
ver_ge() {
    [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V 2>/dev/null | head -1)" = "$2" ]
}

# 取命令第一行的版本号数字（如 "qemu-img version 6.2.0" -> 6.2.0）
first_version() {
    printf '%s' "$1" | grep -oE '[0-9]+(\.[0-9]+)+' | head -1
}

# 目录存在性与权限（root 可写、非全局可写、属主为 root）
check_dir() {
    local dir="$1" desc="$2" mode owner others
    if [ ! -d "$dir" ]; then
        fail "${desc}" "目录不存在: $dir"
        return 1
    fi
    mode="$(stat -c '%a' "$dir" 2>/dev/null || echo '?')"
    owner="$(stat -c '%U:%G' "$dir" 2>/dev/null || echo '?')"
    if ! [ -w "$dir" ]; then
        fail "${desc}" "当前用户不可写: $dir (mode=$mode owner=$owner)"
        return 1
    fi
    if [ "$mode" != "?" ]; then
        others=$((0$mode & 002))
        if [ "$others" -ne 0 ]; then
            fail "${desc}" "其它用户可写，权限过宽: $dir (mode=$mode)"
            return 1
        fi
        if [ "$mode" != "700" ] && [ "$mode" != "750" ] && [ "$mode" != "755" ]; then
            warn "${desc}" "权限不是 700/750/755: $dir (mode=$mode owner=$owner)"
            return 0
        fi
    fi
    pass "${desc}" "$dir mode=$mode owner=$owner"
    return 0
}

# 可用空间（GiB），取整数
free_gib() {
    local kb
    kb="$(df -Pk "$1" 2>/dev/null | awk 'NR==2{print $4}')"
    [ -n "${kb:-}" ] || { echo ""; return; }
    echo $((kb / 1024 / 1024))
}

# 列出监听端口（TCP/UDP），优先 ss，回退 /proc/net/{tcp,udp}{,6}
listening_ports() {
    if command -v ss >/dev/null 2>&1; then
        { ss -H -lnt 2>/dev/null | awk '{print $4}'; ss -H -lnu 2>/dev/null | awk '{print $4}'; } |
            awk -F: 'NF>=2 {print $NF}' | grep -E '^[0-9]+$' | sort -un
        return
    fi
    local f
    for f in /proc/net/tcp /proc/net/tcp6 /proc/net/udp /proc/net/udp6; do
        [ -r "$f" ] || continue
        awk 'NR>1 {split($2, a, ":"); print a[2]}' "$f" | while read -r hex; do
            [ -n "$hex" ] && printf '%d\n' "0x$hex"
        done
    done | sort -un
}

printf 'VVP 执行主机前置检查（只读） %s\n' "$(date -Is 2>/dev/null || date)"
printf '主机: %s  内核: %s\n' "$(uname -n 2>/dev/null)" "$(uname -r 2>/dev/null)"

if [ ! -r /proc/cpuinfo ] || [ ! -d /sys ]; then
    printf '[FAIL] 无法读取 /proc 或 /sys，判断为非 Linux 主机，检查终止\n' >&2
    exit 2
fi

if [ "$(id -u)" -ne 0 ]; then
    warn root "当前非 root：/dev/kvm、目录权限、systemctl 检查可能因权限不足而误报"
else
    pass root "以 root 运行"
fi

# ------------------------------------------------------------------ 1. 架构 / OS
section "1. 架构与操作系统"
arch="$(uname -m)"
case "$arch" in
    x86_64) pass arch "$arch（x86 KVM，可跑 amd64 Guest）" ;;
    aarch64 | arm64) pass arch "$arch（ARM64），若仅有 TCG 则无法 KVM 加速 amd64 Guest" ;;
    *) fail arch "不支持的架构: $arch（需要 x86_64 或 aarch64）" ;;
esac

if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    os_id="${ID:-unknown}"
    os_ver="${VERSION_ID:-unknown}"
    os_pretty="${PRETTY_NAME:-$os_id $os_ver}"
    info os_release "$os_pretty"
    found=0
    for allowed in $VVP_ALLOWED_OS_IDS; do
        [ "$os_id" = "$allowed" ] && found=1
    done
    if [ "$found" -eq 1 ]; then
        pass os_supported "$os_id $os_ver"
    else
        fail os_supported "发行版 $os_id 不在允许列表 [$VVP_ALLOWED_OS_IDS]，需自行验证 libvirt/qemu 包行为"
    fi
else
    fail os_release "/etc/os-release 不存在，无法判断发行版"
fi

virt_type="$(systemd-detect-virt 2>/dev/null || echo unknown)"
if [ "$virt_type" = "none" ] || [ -z "$virt_type" ]; then
    pass virt_context "物理机或裸金属（systemd-detect-virt=none）"
else
    warn virt_context "当前运行在 $virt_type 内（嵌套虚拟化/KVM in VM）：仅可用于功能验证，不代表独立物理服务器性能"
fi

# ------------------------------------------------------------------ 2. CPU 与 KVM
section "2. CPU 虚拟化与 /dev/kvm"
cpu_flags="$(awk -F: '/^flags/{print $2; exit} /^Features/{print $2; exit}' /proc/cpuinfo 2>/dev/null)"
if [ -z "$cpu_flags" ]; then
    fail cpu_flags "无法从 /proc/cpuinfo 读取 flags/Features"
else
    virt_flag=""
    case " $cpu_flags " in
        *" vmx "*) virt_flag=vmx ;;
        *" svm "*) virt_flag=svm ;;
    esac
    if [ -n "$virt_flag" ]; then
        pass cpu_virt_flag "$virt_flag"
    elif [ "$arch" = "aarch64" ]; then
        warn cpu_virt_flag "ARM64 无 vmx/svm 标志，需确认宿主已透传 GIC/EL2；否则只能 TCG"
    else
        fail cpu_virt_flag "未发现 vmx/svm，BIOS 中未开启 VT-x/AMD-V"
    fi
fi

if [ -e /dev/kvm ]; then
    if [ -c /dev/kvm ]; then
        pass dev_kvm "存在字符设备 $(stat -c '%a %U:%G' /dev/kvm 2>/dev/null)"
    else
        fail dev_kvm "/dev/kvm 存在但不是字符设备"
    fi
    if { exec 9<>/dev/kvm; } 2>/dev/null; then
        exec 9>&-
        pass kvm_open "以读写方式打开 /dev/kvm 成功"
    else
        fail kvm_open "无法以读写方式打开 /dev/kvm（权限或宿主未透传）"
    fi
else
    fail dev_kvm "/dev/kvm 不存在：宿主未加载 kvm 模块或容器未加 --device /dev/kvm"
fi

nested_checked=0
for mod in kvm_intel kvm_amd; do
    p="/sys/module/$mod/parameters/nested"
    if [ -r "$p" ]; then
        nested_checked=1
        val="$(cat "$p" 2>/dev/null)"
        case "$val" in
            1 | Y | y) pass nested_virt "$mod nested=$val（可嵌套创建 KVM Guest）" ;;
            *) warn nested_virt "$mod nested=$val（套娃 KVM 不可用；单层 KVM 仍可工作）" ;;
        esac
    fi
done
[ "$nested_checked" -eq 0 ] && warn nested_virt "未找到 kvm_intel/kvm_amd 的 nested 参数（可能是无 KVM 模块或非 x86）"

# ------------------------------------------------------------------ 3. 内存与磁盘
section "3. 内存与磁盘余量"
mem_total_kb="$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null)"
if [ -n "${mem_total_kb:-}" ]; then
    mem_gib=$((mem_total_kb / 1024 / 1024))
    if [ "$mem_gib" -ge "$VVP_MIN_MEM_GIB" ]; then
        pass memory "${mem_gib} GiB >= 阈值 ${VVP_MIN_MEM_GIB} GiB"
    else
        fail memory "${mem_gib} GiB < 阈值 ${VVP_MIN_MEM_GIB} GiB（可用 VVP_MIN_MEM_GIB 调整）"
    fi
else
    fail memory "无法读取 /proc/meminfo"
fi

root_free="$(free_gib /)"
if [ -n "$root_free" ]; then
    if [ "$root_free" -ge "$VVP_MIN_DISK_GIB" ]; then
        pass disk_root "/ 可用 ${root_free} GiB >= 阈值 ${VVP_MIN_DISK_GIB} GiB"
    else
        fail disk_root "/ 可用 ${root_free} GiB < 阈值 ${VVP_MIN_DISK_GIB} GiB"
    fi
else
    fail disk_root "df 无法读取 /"
fi

if [ -d "$VVP_IMAGES_DIR" ]; then
    img_free="$(free_gib "$VVP_IMAGES_DIR")"
    if [ -n "$img_free" ] && [ "$img_free" -ge "$VVP_MIN_IMAGES_DISK_GIB" ]; then
        pass disk_images "$VVP_IMAGES_DIR 可用 ${img_free} GiB >= 阈值 ${VVP_MIN_IMAGES_DISK_GIB} GiB"
    else
        fail disk_images "$VVP_IMAGES_DIR 可用 ${img_free:-?} GiB < 阈值 ${VVP_MIN_IMAGES_DISK_GIB} GiB"
    fi
else
    fail disk_images "镜像目录不存在: $VVP_IMAGES_DIR"
fi

# ------------------------------------------------------------------ 4. libvirt / QEMU
section "4. libvirt 与 QEMU"
for cmd in $VVP_REQUIRED_CMDS; do
    if p="$(command -v "$cmd" 2>/dev/null)"; then
        pass "cmd_$cmd" "$p"
    else
        fail "cmd_$cmd" "缺少命令 $cmd"
    fi
done

libvirt_ver="$(virsh --version 2>/dev/null)"
if [ -n "$libvirt_ver" ]; then
    if ver_ge "$libvirt_ver" "$VVP_LIBVIRT_MIN"; then
        pass libvirt_version "$libvirt_ver >= $VVP_LIBVIRT_MIN"
    else
        fail libvirt_version "$libvirt_ver < $VVP_LIBVIRT_MIN"
    fi
else
    fail libvirt_version "virsh --version 无输出"
fi

qemu_ver_line="$(qemu-img --version 2>/dev/null | head -1)"
qemu_ver="$(first_version "${qemu_ver_line:-}")"
if [ -n "$qemu_ver" ]; then
    if ver_ge "$qemu_ver" "$VVP_QEMU_MIN"; then
        pass qemu_img_version "$qemu_ver >= $VVP_QEMU_MIN（${qemu_ver_line}）"
    else
        fail qemu_img_version "$qemu_ver < $VVP_QEMU_MIN"
    fi
else
    fail qemu_img_version "qemu-img 不可用"
fi

libvirtd_state="unknown"
if command -v systemctl >/dev/null 2>&1; then
    for unit in libvirtd virtqemud; do
        st="$(systemctl is-active "$unit" 2>/dev/null || true)"
        if [ "$st" = "active" ]; then
            libvirtd_state="active($unit)"
            break
        fi
        [ "$st" != "unknown" ] && [ "$st" != "inactive" ] && libvirtd_state="$st($unit)"
    done
fi
case "$libvirtd_state" in
    active*) pass libvirtd "$libvirtd_state" ;;
    *) fail libvirtd "libvirtd/virtqemud 未运行（$libvirtd_state ），执行 systemctl enable --now libvirtd" ;;
esac

nodeinfo="$(timeout 15 virsh -c qemu:///system nodeinfo 2>&1)"
if printf '%s' "$nodeinfo" | grep -q 'CPU model'; then
    pass virsh_nodeinfo "$(printf '%s' "$nodeinfo" | awk '/CPU\(s\)|CPU model|Memory size/{printf "%s ", $0}')"
else
    fail virsh_nodeinfo "virsh -c qemu:///system nodeinfo 失败: $(printf '%s' "$nodeinfo" | head -2 | tr '\n' ' ')"
fi

if command -v cloud-localds >/dev/null 2>&1; then
    pass cloudinit_tool "$(command -v cloud-localds)（cloud-image-utils）"
elif command -v genisoimage >/dev/null 2>&1; then
    pass cloudinit_tool "$(command -v genisoimage)（genisoimage 回退）"
else
    fail cloudinit_tool "缺少 cloud-localds 与 genisoimage，Agent 无法生成 cloud-init seed"
fi

# ------------------------------------------------------------------ 5. Docker
section "5. Docker 与 Compose 插件"
if command -v docker >/dev/null 2>&1; then
    docker_ver="$(timeout 20 docker version --format '{{.Server.Version}}' 2>&1)"
    if printf '%s' "$docker_ver" | grep -qE '^[0-9]+\.'; then
        pass docker_version "server $docker_ver"
    else
        fail docker_version "docker 服务不可用: $(printf '%s' "$docker_ver" | head -2 | tr '\n' ' ')"
    fi
    compose_ver="$(timeout 20 docker compose version --short 2>/dev/null | head -1)"
    if [ -n "$compose_ver" ]; then
        pass compose_plugin "$compose_ver"
    else
        fail compose_plugin "docker compose 插件缺失（需要 v2，且支持 dockerfile_inline）"
    fi
else
    fail docker_version "缺少 docker 命令"
    fail compose_plugin "缺少 docker compose 插件"
fi

# ------------------------------------------------------------------ 6. 端口
section "6. 端口占用与冲突"
if [ "$VVP_GUEST_SSH_PORT" -ge "$VVP_RELAY_START" ] && [ "$VVP_GUEST_SSH_PORT" -le "$VVP_RELAY_END" ]; then
    fail relay_range "Guest SSH 端口 $VVP_GUEST_SSH_PORT 落在 relay 池 $VVP_RELAY_START-$VVP_RELAY_END 内，会与转发规则冲突"
else
    pass relay_range "relay 池 $VVP_RELAY_START-$VVP_RELAY_END，Guest SSH 端口 $VVP_GUEST_SSH_PORT 不冲突"
fi

ports="$(listening_ports)"
if [ -z "$ports" ]; then
    warn port_scan "未取到任何监听端口（ss 与 /proc/net/* 均不可读）"
else
    busy="$(printf '%s\n' "$ports" | awk -v s="$VVP_RELAY_START" -v e="$VVP_RELAY_END" '$1>=s && $1<=e {printf "%s ", $1}')"
    if [ -z "$busy" ]; then
        pass relay_ports "relay 池内无监听端口"
    else
        fail relay_ports "relay 池内已有监听端口: $busy（先释放或改 VVP_AGENT_RELAY_START/END）"
    fi
    if printf '%s\n' "$ports" | grep -qx "$VVP_AGENT_TCP_PORT"; then
        warn agent_tcp_port "端口 $VVP_AGENT_TCP_PORT 已被占用（Agent TCP 将无法监听）"
    else
        pass agent_tcp_port "$VVP_AGENT_TCP_PORT 空闲"
    fi
    if printf '%s\n' "$ports" | grep -qx "8088"; then
        warn gateway_port "8088 已被占用（网关默认发布端口，需调整 VVP_GATEWAY_PORT）"
    else
        pass gateway_port "8088 空闲"
    fi
fi

# ------------------------------------------------------------------ 7. 目录与权限
section "7. 数据目录与权限"
check_dir "$VVP_DATA_DIR" data_dir
check_dir "$VVP_STORAGE_DIR" storage_dir
check_dir "$VVP_IMAGES_DIR" images_dir

if [ -x "$VVP_AGENT_BIN" ]; then
    pass agent_bin "$VVP_AGENT_BIN"
elif [ -f "$VVP_AGENT_BIN" ]; then
    fail agent_bin "$VVP_AGENT_BIN 存在但不可执行"
else
    warn agent_bin "$VVP_AGENT_BIN 不存在（尚未安装 Agent，可用 deploy/host/install-agent.sh 安装）"
fi

# ------------------------------------------------------------------ 8. 汇总
section "汇总"
printf 'PASS=%d  WARN=%d  FAIL=%d\n' "$PASSES" "$WARNS" "$FAILS"
if [ "$FAILS" -gt 0 ]; then
    printf '结论: FAIL —— 请先修复上述 %d 项，再部署平台\n' "$FAILS"
    exit 1
fi
printf '结论: PASS —— 必需项全部通过（WARN 项需人工确认是否影响目标场景）\n'
exit 0
