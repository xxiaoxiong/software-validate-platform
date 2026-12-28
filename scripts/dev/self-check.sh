#!/usr/bin/env bash
# 开发者统一自检入口（Linux/Bash，C03）：支持 --scope 或 -Action（quick/full）。
# 测试库名严格限制为 ^vvp_test(_[a-z0-9]+)?$；前端构建默认输出 artifacts/selfcheck/dist-<pid>-<scope> 不覆盖 frontend/dist。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

SCOPE="quick"
OUT_DIR=""
DB_URL="${VVP_TEST_DATABASE_URL:-postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test}"
resolve_python() {
  local cand p
  for cand in python3 python; do
    p="$(command -v "$cand" 2>/dev/null || true)"
    if [ -n "$p" ] && "$p" -c 'import sys' >/dev/null 2>&1; then
      printf '%s\n' "$p"
      return 0
    fi
  done
  if command -v py >/dev/null 2>&1 && py -3 -c 'import sys' >/dev/null 2>&1; then
    py -3 -c 'import sys; print(sys.executable)'
    return 0
  fi
  return 1
}
if [ -z "${PYTHON:-}" ]; then
  PYTHON="$(resolve_python || true)"
fi
if [ -z "$PYTHON" ]; then
  echo "[self-check] 未找到可用 Python（python3/python/py -3）" >&2
  exit 2
fi

usage() {
  cat <<'EOF'
用法: bash scripts/dev/self-check.sh [选项]
  --scope quick|full   （或 -Action quick / -Scope full）自检范围，默认 quick
  --out-dir <path>     前端构建输出目录（默认 artifacts/selfcheck/dist-<pid>-<scope>，不覆盖 frontend/dist）
  --db-url <url>       测试数据库 URL（也可用 VVP_TEST_DATABASE_URL，库名须匹配 ^vvp_test(_[a-z0-9]+)?$）
  -h, --help           显示帮助
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --scope|-Action|-Scope|--action) [ $# -ge 2 ] || { echo "$1 缺少值" >&2; exit 2; }; SCOPE="$2"; shift 2 ;;
    --out-dir|-OutDir) [ $# -ge 2 ] || { echo "$1 缺少值" >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
    --db-url|-DatabaseUrl) [ $# -ge 2 ] || { echo "$1 缺少值" >&2; exit 2; }; DB_URL="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done
SCOPE="$(echo "$SCOPE" | tr '[:upper:]' '[:lower:]')"
if [ "$SCOPE" != "quick" ] && [ "$SCOPE" != "full" ]; then
  echo "[self-check] 非法 scope: $SCOPE（仅支持 quick 或 full）" >&2
  exit 2
fi

DB_NAME="$("$PYTHON" -c 'import sys,urllib.parse; u=urllib.parse.urlsplit(sys.argv[1]); print((u.path or "").rstrip("/").split("/")[-1])' "$DB_URL")"
if ! echo "$DB_NAME" | grep -Eq '^vvp_test(_[a-z0-9]+)?$'; then
  echo "[self-check] REFUSED: 数据库 '$DB_NAME' 不匹配 ^vvp_test(_[a-z0-9]+)?$，拒绝执行" >&2
  exit 2
fi
export VVP_TEST_DATABASE_URL="$DB_URL"
export VVP_DATABASE_URL="$DB_URL"

if [ -z "$OUT_DIR" ]; then
  OUT_DIR="$ROOT/artifacts/selfcheck/dist-$$-$SCOPE"
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) mkdir -p "$OUT_DIR"; OUT_DIR="$(cd "$OUT_DIR" && pwd -W)" ;;
  esac
fi

echo "自检模式: $SCOPE | 测试库: $DB_NAME | 前端输出: $OUT_DIR"

echo "==> ruff"
if [ "$SCOPE" = "quick" ]; then
  "$PYTHON" -m ruff check --config backend/pyproject.toml backend/app
else
  "$PYTHON" -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts
fi

echo "==> pytest"
if [ "$SCOPE" = "quick" ]; then
  (cd "$ROOT/backend" && PYTHONPATH=. "$PYTHON" -m pytest -q tests/test_auth_projects.py tests/test_runtime_guards.py)
else
  (cd "$ROOT/backend" && PYTHONPATH=. "$PYTHON" -m pytest -q)
fi

echo "==> Go vet/test（无本机 go 时用 golang:1.24-bookworm 容器）"
for module in agents/collector agents/host-agent; do
  if command -v go >/dev/null 2>&1; then
    if [ "$SCOPE" = "quick" ]; then
      (cd "$ROOT/$module" && go vet ./...)
    else
      (cd "$ROOT/$module" && go vet ./... && go test ./...)
    fi
  else
    CMD_STR="go vet ./..."
    [ "$SCOPE" = "full" ] && CMD_STR="go vet ./... && go test ./..."
    MOD_SRC="$ROOT/$module"
    case "$(uname -s)" in
      MINGW*|MSYS*|CYGWIN*) MOD_SRC="$(cd "$MOD_SRC" && pwd -W)" ;;
    esac
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' docker run --rm --network none -e CGO_ENABLED=0 -e GOCACHE=/tmp/vvp-go-cache -v "$MOD_SRC:/src" -w /src golang:1.24-bookworm sh -c "$CMD_STR"
  fi
done

echo "==> 前端 typecheck"
npm --prefix frontend run typecheck

if npm --prefix frontend pkg get scripts.lint 2>/dev/null | grep -Eq '"[^"]+"'; then
  echo "==> 前端 lint"
  npm --prefix frontend run lint
else
  echo "SKIPPED lint: package.json 无 scripts.lint"
fi

if npm --prefix frontend pkg get "scripts.test:unit" 2>/dev/null | grep -Eq '"[^"]+"'; then
  echo "==> 前端 test:unit"
  npm --prefix frontend run test:unit
else
  echo "SKIPPED test:unit: package.json 无 scripts.test:unit"
fi

echo "==> 前端 build（隔离目录）"
npm --prefix frontend run build -- --outDir "$OUT_DIR" --emptyOutDir

echo "==> 治理门禁"
if [ "$SCOPE" = "quick" ]; then
  "$PYTHON" scripts/ci/governance_scan.py --check --no-external-tools
else
  "$PYTHON" scripts/ci/governance_scan.py --check
fi

echo "==> 诊断导出校验器与证据采集器自检"
"$PYTHON" scripts/ci/verify_diagnostic_export.py --help >/dev/null
"$PYTHON" scripts/ci/capture_baseline.py self-test

echo "[self-check] 自检完成（scope=$SCOPE）"
