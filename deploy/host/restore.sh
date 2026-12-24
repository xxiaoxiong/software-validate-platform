#!/usr/bin/env bash
# P7-06 / P7-07 平台恢复脚本（真实 pg_restore + tar + sha256 校验）
#
# 安全策略：
#   1. 校验备份 SHA256SUMS，任何一个文件不一致立即退出；
#   2. 恢复前必须确认平台已停机（backend/worker/migrate 都不在运行）；
#   3. 覆盖数据库前先做一次「恢复前快照」（pg_dump），避免恢复错版本无法回头；
#   4. 覆盖制品存储前把旧目录改名为 storage.bak-<时间戳>，不直接删除。
#
# 用法（root）：
#   sudo bash deploy/host/restore.sh /var/lib/vvp/backups/vvp-backup-20261214T101500 --stop-services
#   sudo bash deploy/host/restore.sh <备份目录>            # 交互输入 RESTORE 确认
#
# 参数：
#   --stop-services   已人工停机的确认（等价于 VVP_RESTORE_CONFIRM=1）
#   --db-only         只恢复数据库
#   --files-only      只恢复制品存储
#   --no-snapshot     跳过恢复前快照（不推荐）
#
# 环境变量：VVP_PG_CONTAINER / VVP_DB_USER / VVP_DB_NAME / VVP_STORAGE_DIR /
#           VVP_BACKUP_DIR / VVP_COMPOSE_FILE
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

# 容器名与存储目录：Compose 部署（vvp-postgres-1 / 命名卷）与本机开发（vvp-pg / 宿主目录）都能直接工作
if [ -n "${VVP_PG_CONTAINER:-}" ]; then
    PG_CONTAINER="$VVP_PG_CONTAINER"
elif command -v docker >/dev/null 2>&1; then
    PG_CONTAINER="$(docker ps --format '{{.Names}}' 2>/dev/null | grep -m1 -E '^(vvp-pg|vvp-postgres(-1)?)$' || true)"
    PG_CONTAINER="${PG_CONTAINER:-vvp-pg}"
else
    PG_CONTAINER="vvp-pg"
fi
DB_USER="${VVP_DB_USER:-vvp}"
DB_NAME="${VVP_DB_NAME:-vvp}"
STORAGE_DIR="${VVP_STORAGE_DIR:-}"
if [ -z "$STORAGE_DIR" ] && command -v docker >/dev/null 2>&1; then
    for candidate in vvp-backend-1 vvp-backend; do
        STORAGE_DIR="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/vvp/storage"}}{{.Source}}{{end}}{{end}}' "$candidate" 2>/dev/null || true)"
        [ -n "$STORAGE_DIR" ] && break
    done
fi
STORAGE_DIR="${STORAGE_DIR:-/var/lib/vvp/storage}"
BACKUP_ROOT="${VVP_BACKUP_DIR:-/var/lib/vvp/backups}"
COMPOSE_FILE="${VVP_COMPOSE_FILE:-$REPO_DIR/docker/docker-compose.yml}"
TS="$(date +%Y%m%dT%H%M%S)"

CONFIRM="${VVP_RESTORE_CONFIRM:-0}"
DO_DB=1
DO_FILES=1
DO_SNAPSHOT=1
BACKUP_DIR=""

die() {
    printf '[FAIL] %s\n' "$*" >&2
    exit 1
}
ok() { printf '[ OK ] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --stop-services) CONFIRM=1; shift ;;
        --db-only) DO_FILES=0; shift ;;
        --files-only) DO_DB=0; shift ;;
        --no-snapshot) DO_SNAPSHOT=0; shift ;;
        -h | --help) sed -n '2,26p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) die "未知参数: $1（--help 查看用法）" ;;
        *) BACKUP_DIR="$1"; shift ;;
    esac
done

[ "$(id -u)" -eq 0 ] || die "需要 root 执行"
[ -n "$BACKUP_DIR" ] || die "必须指定备份目录，例如 $BACKUP_ROOT/vvp-backup-YYYYmmddTHHMMSS"
[ -d "$BACKUP_DIR" ] || die "备份目录不存在: $BACKUP_DIR"
[ -f "$BACKUP_DIR/SHA256SUMS" ] || die "缺少 SHA256SUMS，无法校验备份完整性"

step "1. 校验备份完整性"
(cd "$BACKUP_DIR" && sha256sum -c SHA256SUMS) || die "备份文件校验失败，拒绝恢复"
ok "SHA256SUMS 校验通过"

manifest_alembic="$(sed -n 's/^alembic_version=//p' "$BACKUP_DIR/manifest.txt" 2>/dev/null | tr -d '\r')"
ok "备份 alembic 版本: ${manifest_alembic:-未记录}"
sed -n '1,12p' "$BACKUP_DIR/manifest.txt" 2>/dev/null | sed 's/^/       /'

step "2. 停机确认"
if [ "$CONFIRM" != "1" ]; then
    printf '恢复会覆盖数据库与制品存储。确认平台已停机后，输入 RESTORE 继续: '
    read -r answer </dev/tty || die "无法读取终端输入；非交互环境请使用 --stop-services"
    [ "$answer" = "RESTORE" ] || die "输入不匹配，已取消"
fi
ok "已确认停机"

if [ -f "$COMPOSE_FILE" ] && command -v docker >/dev/null 2>&1; then
    running_services="$(docker compose -f "$COMPOSE_FILE" ps --status running --services 2>/dev/null | tr -d '\r' || true)"
    if printf '%s\n' "$running_services" | grep -qE '^(backend|worker|migrate)$'; then
        die "检测到仍在运行的平台服务: $(printf '%s' "$running_services" | tr '\n' ' ')。先执行 docker compose -f $COMPOSE_FILE stop backend worker migrate"
    fi
    ok "平台服务已停止（compose 项目无 backend/worker/migrate 运行）"
else
    warn "未找到 $COMPOSE_FILE，跳过 compose 运行状态检查（请自行确认无进程占用）"
fi

running="$(docker inspect -f '{{.State.Running}}' "$PG_CONTAINER" 2>/dev/null || echo missing)"
[ "$running" = "true" ] || die "PostgreSQL 容器 $PG_CONTAINER 未运行，无法恢复数据库"

if [ "$DO_SNAPSHOT" -eq 1 ]; then
    step "3. 恢复前快照（可回退）"
    mkdir -p "$BACKUP_ROOT"
    pre="$BACKUP_ROOT/pre-restore-$TS.dump"
    docker exec "$PG_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" \
        --format=custom --no-owner --no-privileges >"$pre" || die "恢复前快照失败，已中止"
    ok "恢复前快照: $pre ($(du -h "$pre" | awk '{print $1}'))"
fi

if [ "$DO_DB" -eq 1 ]; then
    step "4. 恢复数据库（pg_restore --clean --if-exists）"
    docker exec "$PG_CONTAINER" psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -Atc \
        "select pg_terminate_backend(pid) from pg_stat_activity where datname = '$DB_NAME' and pid <> pg_backend_pid()" \
        >/dev/null || die "无法断开现有数据库连接"
    ok "已断开剩余连接"
    # pg_restore 对 --clean 时不存在对象的告警会返回非零，这里区分「致命」与「告警」
    restore_log="$BACKUP_ROOT/restore-$TS.log"
    if docker exec -i "$PG_CONTAINER" pg_restore -U "$DB_USER" -d "$DB_NAME" \
        --clean --if-exists --no-owner --no-privileges <"$BACKUP_DIR/db.dump" >"$restore_log" 2>&1; then
        ok "pg_restore 完成"
    else
        warn "pg_restore 返回非零（多为 drop 不存在对象的告警），日志: $restore_log"
        grep -iE 'error|fatal' "$restore_log" | head -5 | sed 's/^/       /' || true
    fi
    restored_rev="$(docker exec "$PG_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -Atc 'select version_num from alembic_version' 2>/dev/null | tr -d '\r')"
    ok "恢复后 alembic 版本: ${restored_rev:-空}"
    if [ -n "$manifest_alembic" ] && [ "$restored_rev" != "$manifest_alembic" ]; then
        warn "恢复后迁移版本与备份清单不一致（备份时 $manifest_alembic，当前 $restored_rev），启动后执行 alembic upgrade head"
    fi
    counts="$(docker exec "$PG_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -Atc \
        "select 'users='||(select count(*) from users)||' projects='||(select count(*) from projects)||' jobs='||(select count(*) from jobs)||' sandboxes='||(select count(*) from sandboxes)" 2>/dev/null | tr -d '\r')"
    ok "行数核对: ${counts:-无法统计（表名可能已变更，请查看 $restore_log）}"
fi

if [ "$DO_FILES" -eq 1 ]; then
    step "5. 恢复制品存储"
    [ -f "$BACKUP_DIR/storage.tar.gz" ] || warn "备份不含 storage.tar.gz，跳过"
    if [ -f "$BACKUP_DIR/storage.tar.gz" ]; then
        parent="$(dirname "$STORAGE_DIR")"
        base="$(basename "$STORAGE_DIR")"
        if [ -d "$STORAGE_DIR" ]; then
            mv "$STORAGE_DIR" "$STORAGE_DIR.bak-$TS"
            ok "旧目录已改名: $STORAGE_DIR.bak-$TS（确认无误后可删除）"
        fi
        tar -xzf "$BACKUP_DIR/storage.tar.gz" -C "$parent" || die "解包 storage.tar.gz 失败，旧目录仍在 $STORAGE_DIR.bak-$TS"
        ok "制品存储已恢复: $STORAGE_DIR"

        if [ -f "$BACKUP_DIR/assets.tar.gz" ]; then
            asset_base="$(sed -n 's/^assets_dir=//p' "$BACKUP_DIR/manifest.txt" | tr -d '\r')"
            if [ -n "$asset_base" ] && [ "$asset_base" != "none" ]; then
                tar -xzf "$BACKUP_DIR/assets.tar.gz" -C "$(dirname "$asset_base")" || warn "解包 assets.tar.gz 失败"
                ok "离线资产已恢复: $asset_base"
            fi
        fi
    fi
fi

step "6. 后续步骤"
cat <<EOF
  1) 启动平台:   docker compose -f $COMPOSE_FILE up -d
  2) 迁移对齐:   docker compose -f $COMPOSE_FILE run --rm migrate
  3) 健康检查:   curl -fsS http://127.0.0.1:8000/healthz && curl -fsS http://127.0.0.1:8000/readyz
  4) 页面验证:   http://127.0.0.1:8088/ （登录后确认项目/报告/沙箱记录）
  5) 若恢复后需要回退，使用快照: $BACKUP_ROOT/pre-restore-$TS.dump
EOF
printf '\n恢复流程结束。\n'
