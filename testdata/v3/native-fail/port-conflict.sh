#!/usr/bin/env bash
# 端口冲突样例：先在 Guest 内占用 8081，再由业务进程尝试监听同一端口，真实退出失败（E15）。
set -euo pipefail
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required on target system" >&2
  exit 2
fi
nohup python3 -m http.server 8081 --bind 0.0.0.0 >/tmp/vvp-port-holder.log 2>&1 &
sleep 1
exec python3 -m http.server 8081 --bind 0.0.0.0
