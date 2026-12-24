#!/usr/bin/env bash
# Linux/CI 统一检查流水线（P1-01）。前置：python3 venv 已装 requirements-dev、node/npm、go。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON="${PYTHON:-python3}"
cd "$ROOT"
: "${VVP_TEST_DATABASE_URL:?Set VVP_TEST_DATABASE_URL to a disposable vvp_test database}"

step() { echo "==> $1"; }

step "ruff 静态检查"
"$PYTHON" -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts

step "pytest"
(cd "$ROOT/backend" && PYTHONPATH=. "$PYTHON" -m pytest -q)

for module in agents/collector agents/host-agent; do
  step "$module vet/test"
  (cd "$module" && go vet ./... && go test ./...)
done

step "build Linux binaries and workbench"
bash scripts/ci/build.sh
npm --prefix frontend run typecheck

echo "全部检查通过"
