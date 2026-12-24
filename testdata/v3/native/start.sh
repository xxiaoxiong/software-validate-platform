#!/usr/bin/env bash
# 手动启动（供在线排障/手工模式参考，安装脚本已创建 systemd 服务）
set -euo pipefail
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p /var/lib/vvp-native-demo
exec python3 "$BASE_DIR/app/app.py" --port 8081 --data /var/lib/vvp-native-demo/data.db --config "$BASE_DIR/config/app.yaml"
