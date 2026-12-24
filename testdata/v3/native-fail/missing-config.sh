#!/usr/bin/env bash
# 配置文件缺失样例：安装脚本尝试安装交付包内 config/app.yaml，但交付包未包含该文件，真实失败（E15）。
set -euo pipefail
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -d -m 0755 /opt/vvp-missing-config-app
install -m 0644 "${BASE_DIR}/config/app.yaml" /opt/vvp-missing-config-app/app.yaml
