#!/usr/bin/env bash
# Linux/CI 统一检查流水线（P1-01）。前置：python3 venv 已装 requirements-dev、node/npm、go。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON="${PYTHON:-python3}"

step() { echo "==> $1"; }

step "ruff 静态检查"
"$PYTHON" -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts

step "pytest"
(cd "$ROOT/backend" && PYTHONPATH=. "$PYTHON" -m pytest -q)

step "collector go vet/build"
(cd "$ROOT/collector" && GOOS=linux GOARCH=amd64 go vet ./... && GOOS=linux GOARCH=amd64 go build ./...)

step "host-agent go vet/build"
(cd "$ROOT/host-agent" && GOOS=linux GOARCH=amd64 go vet ./... && GOOS=linux GOARCH=amd64 go build ./...)

step "frontend build"
(cd "$ROOT/frontend" && npm run build)

echo "全部检查通过"
