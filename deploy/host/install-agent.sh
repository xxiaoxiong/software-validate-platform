#!/usr/bin/env bash
# P7-06 Host Agent 安装 / 升级脚本（幂等，可在同一台机器重复执行）
#
# 作用：把 Go 静态二进制安装为 systemd 服务 vvp-host-agent，创建 /etc/vvp 与 token 文件，
#       可选安装 TCP drop-in（跨机调用平台时才需要），最后做一次真实自检。
#
# 用法（在目标 Linux 主机上以 root 执行）：
#   sudo VVP_AGENT_TOKEN='<从密钥管理系统取>  bash deploy/host/install-agent.sh
#   sudo bash deploy/host/install-agent.sh --binary /path/vvp-host-agent-linux-amd64 --tcp 0.0.0.0:22200
#   sudo bash deploy/host/install-agent.sh --no-tcp          # 仅 Unix Socket（平台与 Agent 同机）
#
# 环境变量：
#   VVP_AGENT_BINARY     待安装二进制路径（默认 <repo>/artifacts/bin/vvp-host-agent-linux-amd64）
#   VVP_AGENT_TOKEN      Bearer token 明文；不提供且 token 文件不存在时随机生成并只显示一次
#   VVP_AGENT_TOKEN_FILE token 文件路径（默认 /etc/vvp/agent.token）
#   VVP_AGENT_TCP        TCP 监听地址（默认空 = 不启用 TCP）
#   VVP_AGENT_UNIT_SRC   systemd 单元源文件（默认 <repo>/deploy/systemd/vvp-host-agent.service）
#
# 安全约束：token 只从环境变量/参数或已有文件读取，脚本内不写死任何密钥；token 文件 0600、目录 0700。
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

BINARY="${VVP_AGENT_BINARY:-$REPO_DIR/artifacts/bin/vvp-host-agent-linux-amd64}"
TOKEN_FILE="${VVP_AGENT_TOKEN_FILE:-/etc/vvp/agent.token}"
TCP_ADDR="${VVP_AGENT_TCP:-}"
UNIT_SRC="${VVP_AGENT_UNIT_SRC:-$REPO_DIR/deploy/systemd/vvp-host-agent.service}"

INSTALL_BIN=/usr/local/bin/vvp-host-agent
UNIT_DST=/etc/systemd/system/vvp-host-agent.service
DROPIN_DIR=/etc/systemd/system/vvp-host-agent.service.d
DISABLE_TCP=0

die() {
    printf '[FAIL] %s\n' "$*" >&2
    exit 1
}
ok() { printf '[ OK ] %s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

usage() {
    sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --binary) BINARY="${2:?--binary 需要参数}"; shift 2 ;;
        --token-file) TOKEN_FILE="${2:?--token-file 需要参数}"; shift 2 ;;
        --tcp) TCP_ADDR="${2:?--tcp 需要参数}"; shift 2 ;;
        --no-tcp) TCP_ADDR=""; DISABLE_TCP=1; shift ;;
        --unit) UNIT_SRC="${2:?--unit 需要参数}"; shift 2 ;;
        -h | --help) usage; exit 0 ;;
        *) die "未知参数: $1（--help 查看用法）" ;;
    esac
done

step "0. 环境检查"
[ "$(id -u)" -eq 0 ] || die "必须以 root 执行（需要写 /usr/local/bin、/etc/systemd/system、/etc/vvp）"
command -v systemctl >/dev/null 2>&1 || die "本机无 systemd（systemctl 不存在），无法安装为服务"
[ -f "$BINARY" ] || die "二进制不存在: $BINARY（先构建 agents/collector、agents/host-agent 或指定 --binary）"
[ -f "$UNIT_SRC" ] || die "systemd 单元源文件不存在: $UNIT_SRC"
ok "root + systemd + 源文件齐备"

# 真实执行一次 --help，确认架构匹配且可运行（flag.Parse 阶段即退出，不会读 token、不会创建目录）
# 注意：Go flag 的 Usage 只打印 flag 名与默认值，不打印 VVP_AGENT_SOCKET 等环境变量名，
# 因此不能用环境变量名做特征；改用 Agent 独有的 -token-file/-socket 组合（旧版本仍兼容 VVP_AGENT_SOCKET）。
help_out="$("$BINARY" --help 2>&1 || true)"
if printf '%s' "$help_out" | grep -q -- '-token-file'; then
    :
elif printf '%s' "$help_out" | grep -q 'VVP_AGENT_SOCKET'; then
    :
else
    die "二进制无法运行或不是 vvp-host-agent：$(printf '%s' "$help_out" | head -3 | tr '\n' ' ')"
fi
printf '%s' "$help_out" | grep -q -- '-socket' || die "不是 vvp-host-agent：缺少 -socket flag（$(printf '%s' "$help_out" | head -3 | tr '\n' ' ')）"
ok "二进制可执行：$(sha256sum "$BINARY" | awk '{print $1}')"

step "1. 安装二进制 -> $INSTALL_BIN"
install -m 0755 "$BINARY" "$INSTALL_BIN"
ok "$(ls -l "$INSTALL_BIN")"

step "2. 准备 /etc/vvp 与 token"
TOKEN_DIR="$(dirname "$TOKEN_FILE")"
mkdir -p "$TOKEN_DIR"
chmod 0700 "$TOKEN_DIR"
chown root:root "$TOKEN_DIR" 2>/dev/null || true

token_state="reused"
if [ -n "${VVP_AGENT_TOKEN:-}" ]; then
    # 用 printf 写入避免 echo 追加换行以外的东西；trap 不落盘到临时文件
    (umask 077 && printf '%s' "$VVP_AGENT_TOKEN" >"$TOKEN_FILE")
    token_state="from-env"
elif [ -s "$TOKEN_FILE" ]; then
    token_state="reused"
else
    (umask 077 && head -c 48 /dev/urandom | base64 | tr -d '\n' >"$TOKEN_FILE")
    token_state="generated"
fi
chmod 0600 "$TOKEN_FILE"
chown root:root "$TOKEN_FILE" 2>/dev/null || true

token_len="$(wc -c <"$TOKEN_FILE" | tr -d ' ')"
[ "$token_len" -ge 32 ] || die "token 长度不足（当前 ${token_len} 字节，要求 >=32；Agent TCP 模式要求 >=16）"
case "$token_state" in
    generated) ok "已生成 token（只显示一次，请立即登记到平台）" ;;
    from-env) ok "已写入环境变量提供的 token（未回显）" ;;
    *) ok "沿用已有 token 文件（未回显）：$TOKEN_FILE" ;;
esac

step "3. 安装 systemd 单元"
# 注意：Windows 上克隆的仓库文件可能是 CRLF，systemd 会因此解析失败，这里统一去 CR
sed -e 's/\r$//' "$UNIT_SRC" >"$UNIT_DST.tmp"
sed -i "s#^ExecStart=.*#ExecStart=$INSTALL_BIN#" "$UNIT_DST.tmp"
install -m 0644 "$UNIT_DST.tmp" "$UNIT_DST"
rm -f "$UNIT_DST.tmp"
ok "$UNIT_DST"

step "4. TCP drop-in"
if [ -n "$TCP_ADDR" ]; then
    mkdir -p "$DROPIN_DIR"
    # printf %b + 去 CR：drop-in 内容必须为纯 LF，否则 systemd 忽略或解析失败
    printf '%b\n' "[Service]" \
        "Environment=VVP_AGENT_TCP=$TCP_ADDR" \
        "Environment=VVP_AGENT_TOKEN_FILE=$TOKEN_FILE" |
        sed -e 's/\r$//' >"$DROPIN_DIR/tcp.conf"
    chmod 0644 "$DROPIN_DIR/tcp.conf"
    ok "已启用 TCP: $TCP_ADDR（token 强制校验）"
elif [ "$DISABLE_TCP" -eq 1 ]; then
    rm -f "$DROPIN_DIR/tcp.conf"
    ok "已移除 TCP drop-in（仅 Unix Socket）"
else
    ok "未启用 TCP（默认仅 Unix Socket；跨机部署请加 --tcp 0.0.0.0:22200）"
fi

step "5. 启动服务"
systemctl daemon-reload
systemctl enable vvp-host-agent >/dev/null 2>&1 || die "systemctl enable 失败"
systemctl restart vvp-host-agent || die "systemctl restart 失败，查看 journalctl -u vvp-host-agent -n 80"
sleep 2

step "6. 自检"
state="$(systemctl is-active vvp-host-agent 2>/dev/null || true)"
if [ "$state" != "active" ]; then
    # 单元带 ConditionPathExists=/dev/kvm：没有 KVM 的计算节点无法跑沙箱，必须明确告知，
    # 而不是让运维只看到 inactive 去猜。
    cond="$(systemctl show -p ConditionResult --value vvp-host-agent 2>/dev/null || true)"
    if [ ! -e /dev/kvm ] || [ "$cond" = "no" ]; then
        printf '[FAIL] 服务未启动：本机缺少 /dev/kvm（ConditionPathExists 未满足）。\n' >&2
        printf '       Agent 需要 KVM 才能创建沙箱；请在支持虚拟化的宿主机安装，或先在 BIOS/内核开启嵌套虚拟化。\n' >&2
        printf '       诊断: systemctl status vvp-host-agent; journalctl -u vvp-host-agent -n 80\n' >&2
        die "安装未完成：本机无 KVM（/dev/kvm 不存在或条件未满足），服务 $state"
    fi
    die "服务未处于 active（当前: $state），journalctl -u vvp-host-agent -n 80 查看原因"
fi
ok "systemctl is-active = $state"

socket_path="$(grep -oE 'VVP_AGENT_SOCKET=[^ ]+' "$UNIT_DST" | head -1 | cut -d= -f2)"
socket_path="${socket_path:-/run/vvp/agent.sock}"
for _ in 1 2 3 4 5; do
    [ -S "$socket_path" ] && break
    sleep 1
done
[ -S "$socket_path" ] && ok "Unix Socket 就绪: $socket_path" || die "Unix Socket 未出现: $socket_path"

if command -v curl >/dev/null 2>&1; then
    ping_out="$(curl -s --max-time 5 --unix-socket "$socket_path" http://localhost/v1/ping 2>&1 || true)"
    if printf '%s' "$ping_out" | grep -q '"ok"'; then
        ok "Socket 自检 /v1/ping -> $ping_out"
    else
        die "Socket 自检失败: $(printf '%s' "$ping_out" | head -2 | tr '\n' ' ')"
    fi
else
    printf '[WARN] 本机无 curl，跳过 /v1/ping 自检（服务已 active）\n'
fi

if [ -n "$TCP_ADDR" ]; then
    port="${TCP_ADDR##*:}"
    if command -v ss >/dev/null 2>&1; then
        ss -lnt 2>/dev/null | grep -q ":$port " && ok "TCP 端口 $port 正在监听" || die "TCP 端口 $port 未监听（检查 drop-in 与防火墙）"
    fi
    if command -v curl >/dev/null 2>&1; then
        token_val="$(cat "$TOKEN_FILE")"
        tcp_out="$(curl -s --max-time 5 -H "Authorization: Bearer $token_val" "http://127.0.0.1:$port/v1/ping" 2>&1 || true)"
        printf '%s' "$tcp_out" | grep -q '"ok"' && ok "TCP 自检 /v1/ping 通过" || die "TCP 自检失败: $(printf '%s' "$tcp_out" | head -2 | tr '\n' ' ')"
    fi
fi

printf '\n安装完成。\n'
printf '  服务:   systemctl status vvp-host-agent\n'
printf '  Socket: %s\n' "$socket_path"
if [ -n "$TCP_ADDR" ]; then
    printf '  注册:   平台「执行节点」填写 tcp://<本机IP>:%s + Bearer token\n' "${TCP_ADDR##*:}"
fi
if [ "$token_state" = "generated" ]; then
    printf '  令牌（仅此一次显示，请存入密钥管理系统，不要提交到仓库）:\n  %s\n' "$(cat "$TOKEN_FILE")"
else
    printf '  令牌:   已存在于 %s（未回显，需要时用 cat 查看）\n' "$TOKEN_FILE"
fi
