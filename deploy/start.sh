#!/usr/bin/env bash
# Linux / POSIX 对等启动脚本（与 deploy/start.ps1 共用 deploy/check_frontend_stamp.py ensure，A02 / C03）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ENV_FILE="${VVP_ENV_FILE:-}"
OVERRIDE="${VVP_COMPOSE_OVERRIDE:-}"
LAB=0
NO_BUILD=0
REBUILD_FRONTEND=0
OFFLINE_FRONTEND=0
ALLOW_STALE_FRONTEND=0
CONFIG_ONLY=0
NO_BROWSER=0
NO_PAUSE=0
TIMEOUT_SECONDS=300

usage() {
  cat <<'EOF'
用法: bash deploy/start.sh [选项]
  -EnvFile, --env-file <path>          指定环境文件（默认 VVP_ENV_FILE -> backend/.env -> 模板生成）
  -Override, --override <path>         追加 compose override 文件
  -Lab, --lab                          追加 docker/lab-node/compose.override.yml
  -NoBuild, --no-build                 不重新构建后端镜像（复用已有镜像）
  -RebuildFrontend, --rebuild-frontend 强制 npm ci 并重建前端静态资源
  -OfflineFrontend, --offline-frontend 离线前端模式：npm ci 仅用本地缓存（无缓存明确阻断）
  -AllowStaleFrontend, --allow-stale-frontend
                                       显式调试逃生门：指纹不匹配也允许跳过重建（输出 WARN）
  -ConfigOnly, --config-only           仅校验 compose 配置不启动
  -NoBrowser, --no-browser             启动后不自动打开浏览器
  -TimeoutSeconds, --timeout-seconds <n>
                                       健康等待超时秒数（默认 300）
  -NoPause, --no-pause                 结束时暂停兼容参数（非交互 shell 自动忽略）
  -Help, --help, -h                    显示帮助
EOF
}

need_next() {
  if [ $# -lt 2 ] || [ -z "${2:-}" ]; then
    echo "[start.sh] 参数 $1 缺少值" >&2
    exit 2
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    -EnvFile|--env-file|-envfile) need_next "$@"; ENV_FILE="$2"; shift 2 ;;
    -Override|--override|-override) need_next "$@"; OVERRIDE="$2"; shift 2 ;;
    -Lab|--lab|-lab) LAB=1; shift ;;
    -NoBuild|--no-build|-nobuild) NO_BUILD=1; shift ;;
    -RebuildFrontend|--rebuild-frontend|-rebuildfrontend) REBUILD_FRONTEND=1; shift ;;
    -OfflineFrontend|--offline-frontend|-offlinefrontend) OFFLINE_FRONTEND=1; shift ;;
    -AllowStaleFrontend|--allow-stale-frontend|-allowstalefrontend) ALLOW_STALE_FRONTEND=1; shift ;;
    -ConfigOnly|--config-only|--check|-configonly) CONFIG_ONLY=1; shift ;;
    -NoBrowser|--no-browser|-nobrowser) NO_BROWSER=1; shift ;;
    -TimeoutSeconds|--timeout-seconds|-timeoutseconds) need_next "$@"; TIMEOUT_SECONDS="$2"; shift 2 ;;
    -NoPause|--no-pause|-nopause) NO_PAUSE=1; shift ;;
    -Help|--help|-h|help) usage; exit 0 ;;
    *) echo "[start.sh] 未知参数: $1（使用 --help 查看帮助）" >&2; exit 2 ;;
  esac
done

PY=""
for cand in python3 python; do
  p="$(command -v "$cand" 2>/dev/null || true)"
  if [ -n "$p" ] && "$p" -c 'import sys' >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ] && command -v py >/dev/null 2>&1; then
  PY="$(py -3 -c 'import sys; print(sys.executable)' 2>/dev/null || true)"
fi
if [ -z "$PY" ]; then
  echo "[start.sh] 未找到可用 python3/python，无法计算前端构建指纹。" >&2
  exit 1
fi
command -v docker >/dev/null 2>&1 || { echo "[start.sh] 未找到 docker CLI" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[start.sh] 未找到 docker compose v2 插件" >&2; exit 1; }

COMPOSE_FILE="$ROOT/docker/docker-compose.yml"
LAB_FILE="$ROOT/docker/lab-node/compose.override.yml"
LOG_DIR="$ROOT/log/launcher"
mkdir -p "$LOG_DIR"
STAMP_TS="$(date +%Y%m%d-%H%M%S)"
LOG_FILE="$LOG_DIR/start-${STAMP_TS}.log"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }

# 选择环境文件
if [ -z "$ENV_FILE" ]; then
  if [ -f "$ROOT/backend/.env" ]; then
    ENV_FILE="$ROOT/backend/.env"
  else
    ENV_FILE="$ROOT/backend/.env"
    cp "$ROOT/backend/.env.example" "$ENV_FILE"
    log "已从 backend/.env.example 生成 $ENV_FILE"
  fi
fi
if [ ! -f "$ENV_FILE" ]; then
  echo "[start.sh] 环境文件不存在: $ENV_FILE" >&2
  exit 1
fi

# 确保随机密钥满足长度要求（不打印明文）
"$PY" - "$ENV_FILE" <<'PYEOF'
import secrets
import sys
from pathlib import Path

p = Path(sys.argv[1])
lines = p.read_text(encoding="utf-8").splitlines()
keys = {}
for ln in lines:
    s = ln.strip()
    if s and not s.startswith("#") and "=" in s:
        k, v = s.split("=", 1)
        keys[k.strip()] = v.strip().strip('"').strip("'")
def need(name):
    v = keys.get(name, "")
    return not v or len(v) < 32 or "CHANGE_ME" in v
changed = False
for key in ("VVP_JWT_SECRET", "POSTGRES_PASSWORD"):
    if need(key):
        val = secrets.token_urlsafe(36)
        pat = key + "="
        found = False
        for i, ln in enumerate(lines):
            if ln.strip().startswith(pat):
                lines[i] = f"{key}={val}"
                found = True
        if not found:
            lines.append(f"{key}={val}")
        changed = True
if changed:
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
PYEOF

COMPOSE_ARGS=(compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")
if [ -n "$OVERRIDE" ]; then
  COMPOSE_ARGS+=(-f "$OVERRIDE")
elif [ "$LAB" -eq 1 ]; then
  COMPOSE_ARGS+=(-f "$LAB_FILE")
fi

if [ "$CONFIG_ONLY" -eq 1 ]; then
  docker "${COMPOSE_ARGS[@]}" config --quiet
  log "compose 配置校验通过（--config-only）"
  exit 0
fi

# A02 统一前端 ensure（stdout 输出 JSON，日志在 stderr）
ENSURE_JSON_FILE="$LOG_DIR/frontend-ensure-${STAMP_TS}.json"
ENSURE_ARGS=(ensure --root "$ROOT")
[ "$REBUILD_FRONTEND" -eq 1 ] && ENSURE_ARGS+=(--rebuild)
if [ "$OFFLINE_FRONTEND" -eq 1 ] || [ "${VVP_NPM_OFFLINE:-0}" = "1" ]; then ENSURE_ARGS+=(--offline); fi
[ "$ALLOW_STALE_FRONTEND" -eq 1 ] && ENSURE_ARGS+=(--allow-stale)

set +e
"$PY" "$ROOT/deploy/check_frontend_stamp.py" "${ENSURE_ARGS[@]}" > "$ENSURE_JSON_FILE"
ENSURE_RC=$?
set -e
if [ "$ENSURE_RC" -ne 0 ]; then
  log "前端依赖/构建保障失败（退出码 $ENSURE_RC），详情："
  cat "$ENSURE_JSON_FILE" | tee -a "$LOG_FILE"
  exit "$ENSURE_RC"
fi

eval "$("$PY" - "$ENSURE_JSON_FILE" <<'PYEOF'
import json
import shlex
import sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
for k in ("VVP_COMMIT_SHA", "VVP_BUILD_ID", "VVP_BUILD_STAMP"):
    print(f"export {k}={shlex.quote(str(d['env'][k]))}")
print(f"export VVP_APP_VERSION={shlex.quote(str(d['env']['VVP_APP_VERSION']))}")
PYEOF
)"
log "前端指纹就绪 stamp=$VVP_BUILD_STAMP commit=$VVP_COMMIT_SHA build_id=$VVP_BUILD_ID"

UP_ARGS=(up -d)
[ "$NO_BUILD" -eq 0 ] && UP_ARGS+=(--build)
UP_ARGS+=(--wait "--wait-timeout" "$TIMEOUT_SECONDS")
log "执行 docker ${COMPOSE_ARGS[*]} ${UP_ARGS[*]}"
docker "${COMPOSE_ARGS[@]}" "${UP_ARGS[@]}" 2>&1 | tee -a "$LOG_FILE"

GW_PORT="$(sed -n 's/^VVP_GATEWAY_PORT=//p' "$ENV_FILE" | tail -n 1 | tr -d ' \r"')"
API_PORT="$(sed -n 's/^VVP_API_PORT=//p' "$ENV_FILE" | tail -n 1 | tr -d ' \r"')"
GW_PORT="${GW_PORT:-8088}"
API_PORT="${API_PORT:-8000}"

GW_URL="http://127.0.0.1:${GW_PORT}/"
log "等待工作台 HTTP 就绪: $GW_URL"
DEADLINE=$(( $(date +%s) + 120 ))
READY=0
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if command -v curl >/dev/null 2>&1; then
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$GW_URL" || echo 000)"
    if [ "${CODE#2}" != "$CODE" ] || [ "${CODE#3}" != "$CODE" ]; then READY=1; break; fi
  fi
  sleep 2
done
if [ "$READY" -ne 1 ]; then
  log "工作台未在预期时间内就绪，请查看 docker compose logs"
  exit 1
fi

log "后端 /version: $(curl -s --max-time 8 "http://127.0.0.1:${API_PORT}/version" || true)"
log "网关 build-stamp.json: $(curl -s --max-time 8 "http://127.0.0.1:${GW_PORT}/build-stamp.json" || true)"
printf '%s\n' "${ENSURE_JSON_FILE}" > "$LOG_DIR/.start-last-ensure.txt"

if [ "$NO_BROWSER" -eq 0 ] && [ -n "${DISPLAY:-}" ] && command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$GW_URL" >/dev/null 2>&1 || true
fi
log "服务已启动: $GW_URL"
exit 0
