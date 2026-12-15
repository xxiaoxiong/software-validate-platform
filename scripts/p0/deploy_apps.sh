#!/usr/bin/env bash
# P0-05 证据采集：在一个 KVM Guest 内分别用 Docker(Compose) 和原生方式部署小型 HTTP 应用，
# 并使用独立干净 overlay 的两个沙箱分别验证；同时记录安装耗时与访问结果。
#
# 用法: deploy_apps.sh <evidence-dir>
set -uo pipefail

EVID=${1:?用法: deploy_apps.sh <evidence-dir>}
CTL=/usr/local/bin/agent_ctl.sh
mkdir -p "$EVID" "$EVID/docker-sandbox" "$EVID/native-sandbox"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$EVID/timeline.log"; }

KEY_DOCKER=/var/lib/vvp-agent/keys/sbx-app-docker/id_ed25519
KEY_NATIVE=/var/lib/vvp-agent/keys/sbx-app-native/id_ed25519

ssh_as() {
    local key=$1 ip=$2
    shift 2
    ssh -i "$key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
        -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$ip" "$@"
}

wait_ssh() {
    local key=$1 ip=$2 limit=${3:-480}
    local deadline=$(( $(date +%s) + limit ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        if ssh_as "$key" "$ip" true 2>/dev/null; then
            return 0
        fi
        sleep 5
    done
    return 1
}

# ---------- Docker / Compose ----------
log "创建 Docker 部署沙箱 vvp-sbx-app-docker（allowlist 出站用于拉取官方仓库包）"
ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE=x86-64-v3 VCPU=2 MEM=3072 DISK=25 \
    NET_MODE=allowlist EGRESS_CIDR=0.0.0.0/0 RELAYS=8080:22082 \
    /usr/local/bin/create_guest.sh vvp-sbx-app-docker sbx-app-docker "$EVID/docker-sandbox" >/dev/null 2>"$EVID/docker-sandbox/error.log"
DOCKER_IP=$(python3 - "$EVID/docker-sandbox/create-response.json" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("ip", ""))
except Exception:
    print("")
PY
)
[ -n "$DOCKER_IP" ] || { log "FAILED: docker 沙箱无 IP"; exit 1; }
wait_ssh "$KEY_DOCKER" "$DOCKER_IP" 480 || { log "FAILED: docker 沙箱 SSH 不可用"; exit 1; }
log "docker 沙箱就绪 ip=$DOCKER_IP"

log "安装 docker.io + docker-compose（真实 apt 安装）"
T0=$(date +%s)
ssh_as "$KEY_DOCKER" "$DOCKER_IP" "sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose" \
    >"$EVID/docker-apt-install.log" 2>&1
T1=$(date +%s)
echo "docker_install_seconds=$((T1 - T0))" >"$EVID/docker-install-timing.txt"
log "docker 安装完成，耗时 $((T1 - T0))s"

ssh_as "$KEY_DOCKER" "$DOCKER_IP" "docker --version; docker-compose --version; docker info --format '{{.ServerVersion}} {{.Driver}} {{.CgroupVersion}}'" \
    >"$EVID/docker-version.txt" 2>&1

log "准备 compose 工程并启动"
ssh_as "$KEY_DOCKER" "$DOCKER_IP" "mkdir -p /home/vvp/app && cat > /home/vvp/app/compose.yaml <<'YAML'
services:
  web:
    image: nginx:1.27-alpine
    ports:
      - \"8080:80\"
    volumes:
      - ./site:/usr/share/nginx/html:ro
YAML
mkdir -p /home/vvp/app/site && printf '%s\n' '<html><body><h1>vvp docker deploy ok</h1></body></html>' > /home/vvp/app/site/index.html" \
    >"$EVID/docker-app-files.log" 2>&1

T2=$(date +%s)
ssh_as "$KEY_DOCKER" "$DOCKER_IP" "cd /home/vvp/app && sudo docker-compose up -d" >"$EVID/docker-compose-up.log" 2>&1
T3=$(date +%s)
echo "docker_compose_up_seconds=$((T3 - T2))" >>"$EVID/docker-install-timing.txt"
ssh_as "$KEY_DOCKER" "$DOCKER_IP" "cd /home/vvp/app && sudo docker-compose ps; sudo docker ps --format '{{.Names}} {{.Image}} {{.Status}} {{.Ports}}'" \
    >"$EVID/docker-ps.txt" 2>&1
sleep 5
ssh_as "$KEY_DOCKER" "$DOCKER_IP" "curl -sS -m 10 http://127.0.0.1:8080/ ; echo; curl -sS -m 10 -o /dev/null -w 'http_code=%{http_code}\n' http://127.0.0.1:8080/" \
    >"$EVID/docker-curl-inside.txt" 2>&1
curl -sS -m 10 "http://$DOCKER_IP:8080/" >"$EVID/docker-curl-from-node.txt" 2>&1
log "docker 部署访问结果已保存"

# ---------- 原生部署 ----------
log "创建原生部署沙箱 vvp-sbx-app-native（干净 overlay）"
ARCH=amd64 VIRT=kvm CPU_MODE=baseline CPU_BASELINE=x86-64-v3 VCPU=2 MEM=2048 DISK=20 \
    NET_MODE=allowlist EGRESS_CIDR=0.0.0.0/0 RELAYS=8080:22083 \
    /usr/local/bin/create_guest.sh vvp-sbx-app-native sbx-app-native "$EVID/native-sandbox" >/dev/null 2>"$EVID/native-sandbox/error.log"
NATIVE_IP=$(python3 - "$EVID/native-sandbox/create-response.json" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("ip", ""))
except Exception:
    print("")
PY
)
[ -n "$NATIVE_IP" ] || { log "FAILED: native 沙箱无 IP"; exit 1; }
wait_ssh "$KEY_NATIVE" "$NATIVE_IP" 480 || { log "FAILED: native 沙箱 SSH 不可用"; exit 1; }
log "native 沙箱就绪 ip=$NATIVE_IP"

T4=$(date +%s)
ssh_as "$KEY_NATIVE" "$NATIVE_IP" "sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nginx" \
    >"$EVID/native-apt-install.log" 2>&1
T5=$(date +%s)
echo "nginx_install_seconds=$((T5 - T4))" >"$EVID/native-install-timing.txt"
log "nginx 安装完成，耗时 $((T5 - T4))s"

ssh_as "$KEY_NATIVE" "$NATIVE_IP" "printf '%s\n' '<html><body><h1>vvp native deploy ok</h1></body></html>' | sudo tee /var/www/html/index.html >/dev/null; sudo systemctl enable --now nginx; systemctl is-active nginx; nginx -v" \
    >"$EVID/native-nginx-status.txt" 2>&1
sleep 3
ssh_as "$KEY_NATIVE" "$NATIVE_IP" "curl -sS -m 10 http://127.0.0.1/ ; echo; curl -sS -m 10 -o /dev/null -w 'http_code=%{http_code}\n' http://127.0.0.1/; ss -ltnp | head -10" \
    >"$EVID/native-curl-inside.txt" 2>&1
curl -sS -m 10 "http://$NATIVE_IP/" >"$EVID/native-curl-from-node.txt" 2>&1

{
    echo "docker_sandbox_ip=$DOCKER_IP"
    echo "native_sandbox_ip=$NATIVE_IP"
    echo "docker_relay=22082 native_relay=22083"
} >"$EVID/sandbox-ips.txt"
log "完成：docker=$DOCKER_IP native=$NATIVE_IP"
