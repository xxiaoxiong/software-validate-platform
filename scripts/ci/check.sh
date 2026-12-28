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

# V4.1 治理与前端契约/测试扩展门禁（保持上方原有步骤不变，向后兼容 check.yml）
step "代码资产治理门禁（CG12/D31）"
"$PYTHON" scripts/ci/governance_scan.py --check

step "前端 ESLint（若 script 存在）"
npm --prefix frontend run lint --if-present

step "前端 Vitest 单测（若 script 存在）"
npm --prefix frontend run test:unit --if-present

step "OpenAPI TypeScript 生成一致性检查（若已生成类型文件）"
if [ -f scripts/dev/generate_openapi_types.py ] && [ -f frontend/src/api/openapi-types.ts ]; then
  "$PYTHON" scripts/dev/generate_openapi_types.py --check
else
  echo "SKIPPED: frontend/src/api/openapi-types.ts 尚未由 OpenAPI 生成器导出（主线集成后运行 scripts/dev/generate_openapi_types.py 生成）"
fi

if [ -f scripts/ci/capture_baseline.py ]; then
  step "证据防篡改 self-test（D27）"
  "$PYTHON" scripts/ci/capture_baseline.py self-test
fi

echo "全部检查通过"
