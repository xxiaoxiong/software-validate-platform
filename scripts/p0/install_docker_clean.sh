#!/usr/bin/env bash
# 清理残留 apt 进程后安装 docker.io / docker-compose（真实安装）。
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive

sudo pkill -9 apt-get 2>/dev/null || true
sudo pkill -9 apt 2>/dev/null || true
sudo pkill -9 dpkg 2>/dev/null || true
sleep 3
sudo rm -f /var/lib/apt/lists/lock /var/cache/apt/archives/lock /var/lib/dpkg/lock /var/lib/dpkg/lock-frontend /var/lib/apt/lists/partial/* || true
sudo dpkg --configure -a 2>&1 | tail -3

sudo apt-get update -qq 2>&1 | tail -3
sudo apt-get install -y -o Acquire::Retries=5 docker.io docker-compose 2>&1 | tail -8
echo "install_rc=$?"
command -v docker || true
docker --version 2>&1 || true
docker-compose --version 2>&1 || true
