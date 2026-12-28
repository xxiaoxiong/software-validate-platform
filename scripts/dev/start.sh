#!/usr/bin/env bash
# 开发入口薄 wrapper：统一转发到 deploy/start.sh（与 Windows start.bat -> deploy/start.ps1 对等，C03）。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec bash "$ROOT/deploy/start.sh" "$@"
