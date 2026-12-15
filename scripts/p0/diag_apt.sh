#!/usr/bin/env bash
set -uo pipefail
echo "=== sources.list ==="
cat /etc/apt/sources.list
echo
echo "=== sources.list.d ==="
ls /etc/apt/sources.list.d/ 2>/dev/null && cat /etc/apt/sources.list.d/* 2>/dev/null
echo
echo "=== apt update ==="
sudo apt-get update 2>&1 | tail -12
echo
echo "=== policy docker.io ==="
apt-cache policy docker.io 2>&1 | head -8
