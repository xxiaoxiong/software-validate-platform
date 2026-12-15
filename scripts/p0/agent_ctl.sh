#!/usr/bin/env bash
# Host Agent 命令行封装：只通过本地 Unix Socket 调用类型化接口。
# 用法: agent_ctl.sh <子命令> [参数...]
set -uo pipefail

SOCK=${VVP_AGENT_SOCKET:-/run/vvp/agent.sock}
BASE="http://localhost"

die() {
    echo "$1" >&2
    exit 1
}

req() {
    local method=$1
    local path=$2
    local body=${3:-}
    if [ -n "$body" ]; then
        curl -sS --max-time 900 -X "$method" --unix-socket "$SOCK" -H 'Content-Type: application/json' \
            -H "X-VVP-Caller: ${VVP_CALLER:-local}" --data @"$body" "$BASE$path"
    else
        curl -sS --max-time 900 -X "$method" --unix-socket "$SOCK" -H "X-VVP-Caller: ${VVP_CALLER:-local}" "$BASE$path"
    fi
}

cmd=${1:-help}
shift || true

case "$cmd" in
    ping)   req GET /v1/ping ;;
    node)   req GET /v1/node ;;
    caps)   req GET /v1/capabilities ;;
    images) req GET /v1/images ;;
    list)   req GET /v1/domains ;;
    get)    req GET "/v1/domains/$1" ;;
    create)
        [ $# -ge 1 ] || die "用法: agent_ctl.sh create <request.json>"
        req POST /v1/domains "$1"
        ;;
    start)  req POST "/v1/domains/$1/start" ;;
    stop)   req POST "/v1/domains/$1/stop?force=${2:-false}" ;;
    reset)  req POST "/v1/domains/$1/reset" ;;
    waitip) req GET "/v1/domains/$1/wait-ip?timeout=${2:-300}" ;;
    serial) req GET "/v1/domains/$1/serial?tail=${2:-200}" ;;
    delete) req DELETE "/v1/domains/$1" ;;
    relays)
        [ $# -ge 2 ] || die "用法: agent_ctl.sh relays <name> <relay-request.json>"
        req POST "/v1/domains/$1/relays" "$2"
        ;;
    reconcile) req POST /v1/reconcile ;;
    *) die "未知子命令: $cmd" ;;
esac
echo
