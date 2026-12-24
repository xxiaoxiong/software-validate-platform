#!/usr/bin/env bash
# 离线部署平台（Linux Host，需 root/sudo）。
# 前置：将 artifacts/offline/platform-images.tar 与 platform-bundle.tar.gz 放到本脚本同目录或指定目录。
# 用法：
#   sudo bash offline-deploy.sh [/path/to/offline-assets]
# 环境变量：
#   VVP_INSTALL_DIR   部署目录，默认 /opt/vvp-deploy
#   VVP_API_BIND      API 绑定地址，默认 127.0.0.1
#   VVP_GATEWAY_PORT  网关端口，默认 8088
#   VVP_ADMIN_PASSWORD 管理员初始密码（不提供则随机生成并输出一次）
set -euo pipefail

ASSET_DIR="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
INSTALL_DIR="${VVP_INSTALL_DIR:-/opt/vvp-deploy}"
API_BIND="${VVP_API_BIND:-127.0.0.1}"
GATEWAY_PORT="${VVP_GATEWAY_PORT:-8088}"
IMAGES="${ASSET_DIR}/platform-images.tar"
BUNDLE="${ASSET_DIR}/platform-bundle.tar.gz"

log() { echo "==> $*"; }
fail() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "请用 root/sudo 执行"
[ -f "$IMAGES" ] || fail "缺少 $IMAGES"
[ -f "$BUNDLE" ] || fail "缺少 $BUNDLE"

[ "$(uname -m)" = x86_64 ] || fail "当前平台离线包仅支持 Linux AMD64"
command -v python3 >/dev/null || fail "需要 python3 生成配置"
(cd "$ASSET_DIR" && test "$(wc -l <SHA256SUMS)" = 3 &&
  for f in platform-images.tar platform-bundle.tar.gz offline-deploy.sh; do
    grep -Eq "^[0-9a-f]{64}  $f$" SHA256SUMS || exit 1
  done && sha256sum --strict -c SHA256SUMS) || fail "离线资产校验失败"
umask 022

# HTTP 探测：优先 curl，最小化主机（无 curl）退化为 python3，避免离线环境装不了包
if command -v curl >/dev/null 2>&1; then
  probe() { curl -fsS "$1"; }
elif command -v python3 >/dev/null 2>&1; then
  probe() { python3 -c 'import sys, urllib.request; sys.stdout.write(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())' "$1"; }
else
  fail "缺少 curl 与 python3，无法执行健康检查"
fi

log "解包部署文件到 $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
tar -xzf "$BUNDLE" -C "$INSTALL_DIR"

if ! command -v docker >/dev/null 2>&1; then
[ ! -e /etc/systemd/system/docker.service ] || fail "已存在 docker.service，请先修复本机 Docker"
# 内核对 bridge/转发的设置必须落盘：sysctl -w 只在本次开机生效，服务器重启后容器网络会不可用。
modprobe overlay || true
modprobe br_netfilter || true
mkdir -p /etc/sysctl.d
printf '%s\n' 'net.ipv4.ip_forward=1' 'net.bridge.bridge-nf-call-iptables=1' >/etc/sysctl.d/99-vvp-docker.conf
sysctl --system >/dev/null 2>&1 || sysctl -w net.ipv4.ip_forward=1 >/dev/null

  log "安装 Docker 静态包"
  tar -xzf "$INSTALL_DIR/artifacts/bin/docker-27.5.1.tgz" --strip-components=1 -C /usr/local/bin
  mkdir -p /usr/local/lib/docker/cli-plugins
  install -m0755 "$INSTALL_DIR/artifacts/bin/docker-compose-linux-x86_64" /usr/local/lib/docker/cli-plugins/docker-compose

# 有 systemd 时注册 docker.service 并 enable，保证宿主重启后平台容器按 restart 策略自动恢复；
# 无 systemd 的极简主机退化为后台进程，并在输出中明确提示重启需手工拉起。
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  log "注册并启用 docker.service（重启宿主后自动启动）"
  cat >/etc/systemd/system/docker.service <<'UNIT'
[Unit]
Description=Docker Engine (static, vvp platform)
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
ExecStart=/usr/local/bin/dockerd --host=unix:///var/run/docker.sock
ExecReload=/bin/kill -s HUP $MAINPID
LimitNOFILE=infinity
TasksMax=infinity
Delegate=yes
KillMode=process
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now docker
else
  log "非 systemd 主机：后台启动 dockerd（宿主重启后需手工启动）"
  pgrep -x dockerd >/dev/null 2>&1 || nohup dockerd >/tmp/dockerd.log 2>&1 &
fi
fi
docker compose version >/dev/null 2>&1 || fail "需要 Docker Compose v2"
for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info >/dev/null 2>&1 || fail "Docker 未就绪，请检查 docker.service 状态或 /tmp/dockerd.log"

log "导入离线镜像"
docker load -i "$IMAGES"
for image in vvp/platform-backend:1.0.0 postgres:16-alpine nginx:1.27-alpine; do
  docker image inspect "$image" >/dev/null 2>&1 || fail "镜像缺失: $image"
done

ENV_FILE="$INSTALL_DIR/backend/.env"
if [ ! -f "$ENV_FILE" ]; then
  log "生成配置 $ENV_FILE"
  JWT_SECRET="$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')"
  PG_PASSWORD="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
  # 预览上游由 nginx 以「变量 + Docker DNS」解析，host.docker.internal 只在 /etc/hosts，
  # Linux 宿主的 Docker DNS 不认；compose 网络使用固定网段，网关 IP 可预测（默认 172.28.0.1）。
  NET_SUBNET="${VVP_NET_SUBNET:-172.28.0.0/16}"
  NET_GATEWAY="$(python3 -c 'import ipaddress,sys;print(next(ipaddress.ip_network(sys.argv[1]).hosts()))' "$NET_SUBNET" 2>/dev/null || true)"
  PREVIEW_HOST="${VVP_PREVIEW_BACKEND_HOST:-$NET_GATEWAY}"
  umask 077
  cat > "$ENV_FILE" <<EOF
VVP_JWT_SECRET=${JWT_SECRET}
POSTGRES_USER=vvp
POSTGRES_PASSWORD=${PG_PASSWORD}
POSTGRES_DB=vvp
VVP_PG_PORT=${VVP_PG_PORT:-55432}
VVP_NET_SUBNET=${NET_SUBNET}
VVP_API_PORT=${VVP_API_PORT:-8000}
VVP_GATEWAY_BIND=${VVP_GATEWAY_BIND:-127.0.0.1}
VVP_PREVIEW_PORT=${VVP_PREVIEW_PORT:-8089}
VVP_PREVIEW_PUBLIC_BASE=${VVP_PREVIEW_PUBLIC_BASE:-http://127.0.0.1:${VVP_PREVIEW_PORT:-8089}}
VVP_API_BIND=${API_BIND}
VVP_GATEWAY_PORT=${GATEWAY_PORT}
VVP_SANDBOX_SSH_HOST=${VVP_SANDBOX_SSH_HOST:-host.docker.internal}
VVP_PREVIEW_BACKEND_HOST=${PREVIEW_HOST:-host.docker.internal}
EOF
  chmod 600 "$ENV_FILE"
fi

cd "$INSTALL_DIR"
log "校验并启动"
docker compose --env-file backend/.env -f docker/docker-compose.yml config --quiet
# --no-build：只使用上面 docker load 的镜像，避免离线机因缺少构建上下文/网络而失败
docker compose --env-file backend/.env -f docker/docker-compose.yml up -d --no-build --wait --wait-timeout 180

API_PORT=$(docker compose --env-file backend/.env -f docker/docker-compose.yml port backend 8000 | awk -F: 'NR==1 {print $NF}')
GATEWAY_PORT=$(docker compose --env-file backend/.env -f docker/docker-compose.yml port gateway 80 | awk -F: 'NR==1 {print $NF}')
log "等待后端健康"
for _ in $(seq 1 60); do
  if probe http://127.0.0.1:${API_PORT}/healthz >/dev/null 2>&1; then break; fi
  sleep 2
done
probe http://127.0.0.1:${API_PORT}/healthz >/dev/null || fail "后端未通过 healthz，请查看 docker compose logs backend"

ADMIN_PASSWORD="${VVP_ADMIN_PASSWORD:-}"
if [ -z "$ADMIN_PASSWORD" ]; then
  ADMIN_PASSWORD="$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')"
  GENERATED=1
fi
if output=$(printf '%s\n' "$ADMIN_PASSWORD" | docker compose --env-file backend/.env -f docker/docker-compose.yml exec -T backend \
     python -m app.cli create-admin --username admin --password-stdin); then
  log "管理员已创建"
elif [[ "$output" == "用户 admin 已存在" ]]; then
  GENERATED=0
  log "管理员已存在，保留原密码"
else
  fail "创建管理员失败"
fi

docker compose --env-file backend/.env -f docker/docker-compose.yml ps
log "部署完成"
echo "工作台: http://<host>:${GATEWAY_PORT}/"
echo "API:    http://127.0.0.1:${API_PORT}/healthz（监听 ${API_BIND}:${API_PORT}，请用防火墙限制来源）"
[ "${GENERATED:-0}" = "1" ] && echo "初始管理员 admin 密码（仅本次显示）: ${ADMIN_PASSWORD}"
echo "首次使用后请修改管理员密码，并按 docs/DEPLOY.md 配置执行节点与 Host Agent。"
