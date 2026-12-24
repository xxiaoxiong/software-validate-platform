#!/usr/bin/env bash
# P7-06 / P7-07 平台备份脚本（真实执行 pg_dump + tar + sha256 清单，幂等）
#
# 备份内容：
#   1. PostgreSQL 逻辑备份（pg_dump -Fc，custom 格式，可用 pg_restore 校验）；
#   2. 平台制品存储目录（VVP_STORAGE_ROOT，默认 /var/lib/vvp/storage）；
#   3. 可选：离线资产目录（VVP_ASSETS_DIR，例如 artifacts/bin 里的 Docker 静态包）；
#   4. manifest.txt（时间/主机/提交号/PG 版本/alembic 版本/大小）+ SHA256SUMS 校验清单。
#
# 不备份：运行中的 Guest 磁盘/内存快照、libvirt 基础镜像（体积大且可重新获取），
#         需要时请单独备份 $VVP_IMAGES_DIR。
#
# 用法：
#   sudo bash deploy/host/backup.sh
#   sudo VVP_BACKUP_DIR=/backup/vvp VVP_BACKUP_KEEP=14 bash deploy/host/backup.sh
#
# 退出码：0 成功；1 失败（任一必需步骤失败）。
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

BACKUP_ROOT="${VVP_BACKUP_DIR:-/var/lib/vvp/backups}"
# PG 容器名：本机开发常用 vvp-pg，Compose 部署为 vvp-postgres-1；未显式指定时自动识别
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
# 制品存储：Compose 部署为命名卷，未显式指定时从 backend 容器挂载点反查宿主路径
STORAGE_DIR="${VVP_STORAGE_DIR:-}"
if [ -z "$STORAGE_DIR" ] && command -v docker >/dev/null 2>&1; then
    for candidate in vvp-backend-1 vvp-backend; do
        STORAGE_DIR="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/vvp/storage"}}{{.Source}}{{end}}{{end}}' "$candidate" 2>/dev/null || true)"
        [ -n "$STORAGE_DIR" ] && break
    done
fi
STORAGE_DIR="${STORAGE_DIR:-/var/lib/vvp/storage}"
ASSETS_DIR="${VVP_ASSETS_DIR:-}"
KEEP="${VVP_BACKUP_KEEP:-7}"
TS="$(date +%Y%m%dT%H%M%S)"
DEST="$BACKUP_ROOT/vvp-backup-$TS"

die() {
    printf '[FAIL] %s\n' "$*" >&2
    exit 1
}
ok() { printf '[ OK ] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

step "0. 前置检查"
[ "$(id -u)" -eq 0 ] || die "需要 root（要读 /var/lib/vvp 并写备份目录）"
command -v docker >/dev/null 2>&1 || die "缺少 docker 命令"
running="$(docker inspect -f '{{.State.Running}}' "$PG_CONTAINER" 2>/dev/null || echo missing)"
[ "$running" = "true" ] || die "PostgreSQL 容器 $PG_CONTAINER 未运行（docker ps 确认名字，或用 VVP_PG_CONTAINER 指定）"
[ -d "$STORAGE_DIR" ] || die "制品存储目录不存在: $STORAGE_DIR（用 VVP_STORAGE_DIR 指定）"
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || die "备份保留数必须为正整数"
mkdir -p "$BACKUP_ROOT"
chmod 0700 "$BACKUP_ROOT"
mkdir -p "$DEST"
chmod 0700 "$DEST"
ok "备份目录: $DEST"

step "1. 数据库逻辑备份（pg_dump -Fc）"
if ! docker exec "$PG_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" \
    --format=custom --no-owner --no-privileges >"$DEST/db.dump"; then
    die "pg_dump 失败（检查数据库名/用户/PG 容器日志）"
fi
[ -s "$DEST/db.dump" ] || die "db.dump 为空"
ok "db.dump $(du -h "$DEST/db.dump" | awk '{print $1}')"

step "2. 校验备份可读（pg_restore --list）"
if ! docker exec -i "$PG_CONTAINER" pg_restore --list >"$DEST/db.toc.txt" <"$DEST/db.dump"; then
    die "pg_restore --list 无法读取备份，备份不可信"
fi
entries="$(grep -c . "$DEST/db.toc.txt" || true)"
[ "$entries" -gt 10 ] || die "备份目录项过少（$entries），疑似空库"
ok "目录项 $entries 条"

step "3. 记录版本信息"
pg_version="$(docker exec "$PG_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -Atc 'show server_version' 2>/dev/null | tr -d '\r')"
alembic_rev="$(docker exec "$PG_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" -Atc 'select version_num from alembic_version' 2>/dev/null | tr -d '\r')"
git_commit="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
ok "PG=$pg_version alembic=$alembic_rev commit=${git_commit:0:12}"

step "4. 制品存储目录"
if tar --exclude="$(basename "$STORAGE_DIR")/keys" -czf "$DEST/storage.tar.gz" -C "$(dirname "$STORAGE_DIR")" "$(basename "$STORAGE_DIR")" 2>"$DEST/storage.tar.err"; then
    ok "storage.tar.gz $(du -h "$DEST/storage.tar.gz" | awk '{print $1}')"
else
    die "打包 $STORAGE_DIR 失败: $(head -2 "$DEST/storage.tar.err" | tr '\n' ' ')"
fi
rm -f "$DEST/storage.tar.err"

if [ -n "$ASSETS_DIR" ] && [ -d "$ASSETS_DIR" ]; then
    step "5. 离线资产目录（可选）"
    if tar -czf "$DEST/assets.tar.gz" -C "$(dirname "$ASSETS_DIR")" "$(basename "$ASSETS_DIR")"; then
        ok "assets.tar.gz $(du -h "$DEST/assets.tar.gz" | awk '{print $1}')"
    else
        warn "打包 $ASSETS_DIR 失败，本次备份不含离线资产"
    fi
else
    printf '\n== 5. 离线资产目录 ==\n[WARN] 未设置 VVP_ASSETS_DIR 或目录不存在，跳过离线资产备份\n'
fi

step "6. 生成 manifest 与校验清单"
{
    printf 'backup_id=%s\n' "vvp-backup-$TS"
    printf 'created_at=%s\n' "$(date -Is)"
    printf 'hostname=%s\n' "$(uname -n)"
    printf 'repo_commit=%s\n' "$git_commit"
    printf 'pg_container=%s\n' "$PG_CONTAINER"
    printf 'pg_server_version=%s\n' "$pg_version"
    printf 'database=%s db_user=%s\n' "$DB_NAME" "$DB_USER"
    printf 'alembic_version=%s\n' "$alembic_rev"
    printf 'storage_dir=%s\n' "$STORAGE_DIR"
    printf 'assets_dir=%s\n' "${ASSETS_DIR:-none}"
    printf 'note=不包含 Guest 运行磁盘/内存快照与 libvirt 基础镜像\n'
    printf 'files:\n'
    ls -l "$DEST" | awk 'NR>1 {printf "  %s %s %s\n", $5, $6" "$7" "$8, $9}'
} >"$DEST/manifest.txt"
ok "manifest.txt"

if ! (cd "$DEST" && sha256sum ./* >SHA256SUMS 2>/dev/null); then
    die "生成 SHA256SUMS 失败"
fi
# SHA256SUMS 自身不参与校验，避免自引用
sed -i '/SHA256SUMS/d' "$DEST/SHA256SUMS"
(cd "$DEST" && sha256sum -c SHA256SUMS >/dev/null) || die "备份文件校验失败"
ok "SHA256SUMS 校验通过（$(grep -c . "$DEST/SHA256SUMS") 个文件）"

step "7. 保留策略（保留最近 $KEEP 份）"
# 按目录名时间戳排序，删除超出的旧备份
mapfile -t all < <(find "$BACKUP_ROOT" -maxdepth 1 -type d -name 'vvp-backup-*' | sort)
count="${#all[@]}"
if [ "$count" -gt "$KEEP" ]; then
    for old in "${all[@]:0:$((count - KEEP))}"; do
        rm -rf "$old"
        printf '[INFO] 已删除旧备份 %s\n' "$old"
    done
fi
ok "当前保留 $((count > KEEP ? KEEP : count)) 份"

printf '\n备份完成: %s\n' "$DEST"
printf '恢复命令: sudo bash %s/restore.sh %s --stop-services\n' "$SCRIPT_DIR" "$DEST"
