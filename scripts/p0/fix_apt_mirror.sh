#!/usr/bin/env bash
# 在 Guest 内把 apt 源切换到国内镜像并安装 docker.io / docker-compose（真实安装，不模拟）。
set -uo pipefail

export DEBIAN_FRONTEND=noninteractive

sudo pkill -9 apt-get 2>/dev/null || true
sleep 2
sudo rm -f /var/lib/apt/lists/lock /var/cache/apt/archives/lock /var/lib/dpkg/lock-frontend

sudo cp /etc/apt/sources.list "/etc/apt/sources.list.bak.$(date +%s)"
sudo sed -i "s|http://archive.ubuntu.com/ubuntu|http://mirrors.aliyun.com/ubuntu|g" /etc/apt/sources.list
sudo sed -i "s|http://security.ubuntu.com/ubuntu|http://mirrors.aliyun.com/ubuntu|g" /etc/apt/sources.list
sudo sed -i "s|http://ports.ubuntu.com/ubuntu-ports|http://mirrors.aliyun.com/ubuntu-ports|g" /etc/apt/sources.list

sudo apt-get update -qq
sudo apt-get install -y -o Acquire::Retries=5 docker.io docker-compose
echo "install_rc=$?"
command -v docker
docker --version 2>&1
docker-compose --version 2>&1
