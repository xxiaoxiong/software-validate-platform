#!/usr/bin/env bash
# 在 Guest 内重试安装 docker.io（真实 apt），失败时切换到国内镜像源后重试。
# 用法: install_docker_retry.sh <ssh-key> <guest-ip> <evidence-dir>
set -uo pipefail

KEY=${1:?缺少 ssh key}
IP=${2:?缺少 guest ip}
EVID=${3:?缺少证据目录}
mkdir -p "$EVID"

ssh_g() { ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 -o LogLevel=ERROR "vvp@$IP" "$@"; }

attempt() {
    local label=$1
    local t0 t1
    t0=$(date +%s)
    ssh_g "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -o Acquire::Retries=5 docker.io docker-compose" \
        >"$EVID/docker-apt-$label.log" 2>&1
    local rc=$?
    t1=$(date +%s)
    echo "attempt=$label rc=$rc seconds=$((t1 - t0))" >>"$EVID/docker-install-attempts.txt"
    return $rc
}

attempt 1 || {
    ssh_g "sudo cp /etc/apt/sources.list /etc/apt/sources.list.bak && sudo sed -i 's|http://archive.ubuntu.com/ubuntu|http://mirrors.aliyun.com/ubuntu|g; s|http://security.ubuntu.com/ubuntu|http://mirrors.aliyun.com/ubuntu|g' /etc/apt/sources.list && sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq" \
        >"$EVID/docker-apt-mirror-switch.log" 2>&1
    attempt 2
}

ssh_g "command -v docker; docker --version; command -v docker-compose; docker-compose --version" >"$EVID/docker-version-retry.txt" 2>&1
