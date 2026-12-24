#!/usr/bin/env bash
# Docker 自管安装脚本样例：脚本自己 docker load 全部镜像并执行 docker compose up；
# 平台在脚本模式下只确保 Guest 有 Docker 运行时，不再执行内置镜像加载/Compose 流程。
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$BASE_DIR"

command -v docker >/dev/null 2>&1 || { echo "docker runtime is missing on target host" >&2; exit 2; }

for archive in images/*.tar; do
  echo "self-managed docker load: ${archive}"
  sudo docker load -i "$archive"
done

sudo docker compose -p vvp-selfmanaged -f compose.yaml --env-file .env.example up -d --remove-orphans --pull never --no-build

python3 - <<'PROBE'
import time, urllib.request
for _ in range(60):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8080/", timeout=2) as response:
            if response.status == 200:
                print("self-managed compose application is ready")
                raise SystemExit(0)
    except Exception:
        time.sleep(1)
raise SystemExit("self-managed compose application did not become ready")
PROBE
