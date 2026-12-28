#!/usr/bin/env python3
"""C10 / D24 / D45 数据库迁移升降级、V3 数据保留与备份恢复演练脚本。

安全红线：
- 只允许操作库名匹配 `^vvp_test(_[a-z0-9]+)?$` 的一次性测试数据库；其它库名立即拒绝并返回退出码 2。
- 自建恢复库命名形如 `vvp_test_restore<hex>`（同样匹配该正则），默认演练结束后自动删除（`--keep-restored` 可保留排查）。
- 所有日志中的连接串与命令参数脱敏密码；绝不触碰业务库。

流程（--source-db-url 为空临时库或已有测试库）：
  1. 清空测试库 public schema → `alembic upgrade <from-version>`（默认 V3 head d5e6f7a8b9c0）
  2. 插入 V3 最小历史夹具（users/projects/audit_logs），记录行数与 audit(id,username,action,detail) 快照
  3. `pg_dump` 生成 V3 状态逻辑备份文件到 --work-dir
  4. `alembic upgrade head` → 校验 `alembic check`、head revision、行数不减、audit 原始字段逐行一致（D45 历史审计归属保留）
  5. `alembic downgrade <downgrade-to>`（默认 d5e6f7a8b9c0）→ 校验 V3 数据未丢、audit 快照一致 → 再 `alembic upgrade head`
  6. 新建 `vvp_test_restore<hex>` → `pg_restore` 恢复备份 → 校验恢复库行数与 V3 快照一致 → 对恢复库执行 upgrade head 验证备份可升级 → 清理恢复库
  7. 输出符合 shared/schemas/acceptance-manifest.schema.json 的 manifest.json 与完整日志。
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import uuid

DB_NAME_RE = re.compile(r"^vvp_test(?:_[a-z0-9]+)?$")
V3_HEAD_FALLBACK = "d5e6f7a8b9c0"


class DrillError(RuntimeError):
    pass


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def extract_db_name(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return (parsed.path or "").rstrip("/").split("/")[-1]


def redact(text: str) -> str:
    return re.sub(r"(://[^:/@\s]+:)[^@\s]+(@)", r"\1***\2", text or "")


def sqlalchemy_to_pg_url(url: str, database: str | None = None) -> tuple[str, str, dict]:
    """返回 (不含密码的 postgresql:// URL, 密码, libpq 环境)。"""
    u = urllib.parse.urlsplit(url.replace("postgresql+psycopg", "postgresql").replace("postgres://", "postgresql"))
    user = urllib.parse.unquote(u.username or "postgres")
    password = urllib.parse.unquote(u.password or "")
    host = u.hostname or "127.0.0.1"
    port = u.port or 5432
    db = database or extract_db_name(url)
    hostport = f"{host}:{port}"
    pg_url = f"postgresql://{urllib.parse.quote(user, safe='')}@{hostport}/{db}"
    env = {}
    if password:
        env["PGPASSWORD"] = password
    return pg_url, password, env


class DrillRunner:
    def __init__(self, work_dir: Path, pg_container: str | None, pg_user: str, pg_password: str) -> None:
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = work_dir / "migration-drill.log"
        self.log_fh = self.log_path.open("w", encoding="utf-8", newline="\n")
        self.pg_container = pg_container
        self.pg_user = pg_user
        self.pg_password = pg_password
        self.steps: list[dict] = []
        self.failed_reason: str | None = None

    def close_log(self) -> None:
        if not self.log_fh.closed:
            self.log_fh.close()

    def log(self, msg: str) -> None:
        clean = redact(msg)
        line = f"[{dt.datetime.now().strftime('%H:%M:%S')}] {clean}"
        print(line, flush=True)
        self.log_fh.write(line + "\n")
        self.log_fh.flush()

    def record(self, step: dict) -> None:
        self.steps.append(step)

    def run(
        self,
        name: str,
        argv: list[str],
        cwd: Path | None = None,
        env_extra: dict | None = None,
        check: bool = True,
        input_file: Path | None = None,
        output_file: Path | None = None,
    ) -> subprocess.CompletedProcess:
        display = [a for a in argv]
        display_str = redact(" ".join(display))
        self.log(f"STEP START {name}: {display_str}")
        t0 = time.monotonic()
        env = os.environ.copy()
        env.update(self._base_env())
        if env_extra:
            env.update(env_extra)
        stdin_fh = open(input_file, "rb") if input_file else None
        out_fh = open(output_file, "wb") if output_file else None
        try:
            p = subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                env=env,
                stdin=stdin_fh,
                stdout=out_fh if out_fh is not None else subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=600,
            )
            stdout_txt = (p.stdout or b"").decode("utf-8", errors="replace") if isinstance(p.stdout, bytes) else ""
            stderr_txt = (p.stderr or b"").decode("utf-8", errors="replace") if isinstance(p.stderr, bytes) else ""
        finally:
            if stdin_fh:
                stdin_fh.close()
            if out_fh:
                out_fh.close()
        dur_ms = round((time.monotonic() - t0) * 1000, 2)
        self.log(f"STEP END {name}: exit={p.returncode} duration_ms={dur_ms}")
        if stdout_txt.strip():
            self.log("  stdout: " + stdout_txt.strip()[-1200:])
        if stderr_txt.strip():
            self.log("  stderr: " + stderr_txt.strip()[-1200:])
        rec = {
            "check": name,
            "status": "PASS" if p.returncode == 0 else "FAIL",
            "exit_code": p.returncode,
            "command": display_str[:500],
            "duration_ms": dur_ms,
            "stdout_tail": stdout_txt.strip()[-800:],
            "stderr_tail": stderr_txt.strip()[-800:],
        }
        self.record(rec)
        if check and p.returncode != 0:
            raise DrillError(f"步骤 {name} 失败（退出码 {p.returncode}）: {stderr_txt[-400:]}")
        return p

    def _base_env(self) -> dict:
        env = {
            "PGPASSWORD": self.pg_password or "",
            "PGCONNECT_TIMEOUT": "15",
        }
        return env


def expected_alembic_head(root: Path) -> str:
    mdir = root / "backend/migrations/versions"
    revs: dict[str, list[str]] = {}
    for p in sorted(mdir.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        vals = {}
        for n in tree.body:
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("revision", "down_revision"):
                vals[n.targets[0].id] = ast.literal_eval(n.value)
        rev = vals.get("revision")
        down = vals.get("down_revision")
        parents = [down] if isinstance(down, str) and down else (list(down) if isinstance(down, (tuple, list)) else [])
        if isinstance(rev, str) and rev:
            revs[rev] = [str(x) for x in parents]
    referenced = {p for ps in revs.values() for p in ps}
    heads = [r for r in revs if r not in referenced]
    if len(heads) != 1:
        raise DrillError(f"期望单一迁移 head，实际 {heads}")
    return heads[0]


def _pg_cli(runner: DrillRunner, tool: str, db_url_plain: str, args: list[str]) -> list[str]:
    """构造 pg_dump/psql/pg_restore 命令（不在命令行参数中携带密码）。"""
    parsed = urllib.parse.urlsplit(db_url_plain)
    dbname = parsed.path.lstrip("/")
    if runner.pg_container:
        cmd = ["docker", "exec"]
        # stdin 注入时需要 -i（由调用方决定也可安全加 -i）
        cmd.append("-i")
        cmd += [runner.pg_container, tool, "-U", runner.pg_user, "-d", dbname, *args]
        return cmd
    return [tool, "--dbname", db_url_plain, *args]


def run_drill(
    root: Path,
    source_db_url: str,
    work_dir: Path,
    from_version: str = V3_HEAD_FALLBACK,
    downgrade_to: str = V3_HEAD_FALLBACK,
    pg_container: str | None = None,
    keep_restored: bool = False,
) -> dict:
    root = Path(root).resolve()
    work_dir = Path(work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    db_name = extract_db_name(source_db_url)
    if not DB_NAME_RE.fullmatch(db_name):
        raise ValueError(f"REFUSED: 库名 '{db_name}' 不匹配 ^vvp_test(_[a-z0-9]+)?$，拒绝在业务库执行迁移演练")

    from sqlalchemy import create_engine, text

    # 自动选择 pg 工具通道：显式 --pg-container 用容器；未指定时优先本地 pg_dump/psql/pg_restore，缺失回退 docker exec
    local_tools = all(shutil.which(t) for t in ("pg_dump", "pg_restore", "psql"))
    chosen_container = pg_container if pg_container is not None else (None if local_tools else "vvp-v4-test-pg")

    u = urllib.parse.urlsplit(source_db_url)
    pg_user = urllib.parse.unquote(u.username or "postgres")
    pg_pwd = urllib.parse.unquote(u.password or "")
    plain_src_url, _, _ = sqlalchemy_to_pg_url(source_db_url)
    admin_plain_url, _, _ = sqlalchemy_to_pg_url(source_db_url, database="postgres")
    admin_sa_url = source_db_url.rsplit("/", 1)[0] + "/postgres"

    runner = DrillRunner(work_dir, chosen_container, pg_user, pg_pwd)
    started_at = utcnow()
    t0 = time.monotonic()
    restore_db = f"vvp_test_restore{uuid.uuid4().hex[:10]}"
    restore_created = False
    restore_dropped = False
    head_rev = expected_alembic_head(root)
    status = "FAIL"
    artifacts: list[dict] = []

    backend_dir = root / "backend"
    alembic_env = {
        "VVP_DATABASE_URL": source_db_url,
        "VVP_TEST_DATABASE_URL": source_db_url,
        "VVP_ENV": "test",
        "VVP_JWT_SECRET": os.environ.get("VVP_JWT_SECRET") if len(os.environ.get("VVP_JWT_SECRET", "")) >= 32 else "vvp-migration-drill-test-jwt-secret-32bytes",
        "VVP_STORAGE_ROOT": str(work_dir / "storage"),
        "PYTHONPATH": str(backend_dir) + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
    }

    def alembic(args: list[str], name: str, db_url_override: str | None = None) -> subprocess.CompletedProcess:
        env = dict(alembic_env)
        if db_url_override:
            env["VVP_DATABASE_URL"] = db_url_override
            env["VVP_TEST_DATABASE_URL"] = db_url_override
        return runner.run(name, [sys.executable, "-m", "alembic", *args], cwd=backend_dir, env_extra=env)

    def db_scalar(url: str, sql: str, params: dict | None = None):
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                return conn.execute(text(sql), params or {}).scalar()
        finally:
            engine.dispose()

    def db_counts_and_audit(url: str, tables: list[str]) -> tuple[dict, list]:
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                counts = {}
                for t in tables:
                    exists = conn.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{t}"}).scalar()
                    counts[t] = int(conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar() or 0) if exists else None
                aud_cols = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='audit_logs'")).all()}
                if {"id", "username", "action", "detail"}.issubset(aud_cols):
                    aud = [list(r) for r in conn.execute(text("SELECT id, username, action, detail::text FROM audit_logs ORDER BY id")).all()]
                else:
                    aud = []
                return counts, aud
        finally:
            engine.dispose()

    def insert_v3_fixtures() -> None:
        engine = create_engine(source_db_url)
        try:
            with engine.begin() as conn:
                def table_cols(tname: str) -> dict[str, dict]:
                    rows = conn.execute(
                        text("SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns WHERE table_schema='public' AND table_name=:t"),
                        {"t": tname},
                    ).all()
                    return {r[0]: {"type": r[1], "nullable": r[2] == "YES", "default": r[3]} for r in rows}

                def defaults_for(col: str, meta: dict) -> str | None:
                    if col in ("created_at", "updated_at") or meta["type"].startswith("timestamp") or meta["type"] == "date":
                        return "now()"
                    if "json" in meta["type"]:
                        return "'{}'::jsonb"
                    if meta["type"] in ("boolean",):
                        return "false"
                    if meta["type"] in ("integer", "bigint", "smallint", "numeric", "real", "double precision"):
                        return "0"
                    if meta["type"] in ("character varying", "character", "text"):
                        presets = {
                            "username": "'v3_legacy_admin'",
                            "display_name": "'V3 Legacy Admin'",
                            "password_hash": "'$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewY5GyYqhO0y7'",
                            "role": "'admin'",
                            "key": "'v3-drill-project'",
                            "name": "'V3 Drill Project'",
                            "action": "'v3.legacy.signoff'",
                            "object_type": "'report'",
                            "object_id": "'1'",
                            "ip": "'127.0.0.1'",
                            "status": "'SUCCEEDED'",
                        }
                        return presets.get(col, "'v3drill'")
                    return None

                def insert_row(tname: str, preset_sql: dict[str, str], params: dict) -> int:
                    cols = table_cols(tname)
                    final = {k: v for k, v in preset_sql.items() if k in cols}
                    for cname, meta in cols.items():
                        if cname in final or meta["nullable"] or meta["default"] is not None or cname == "id":
                            continue
                        expr = defaults_for(cname, meta)
                        if expr is not None:
                            final[cname] = expr
                    col_list = ", ".join(f'"{c}"' for c in final)
                    val_list = ", ".join(final[c] for c in final)
                    row = conn.execute(text(f'INSERT INTO "{tname}" ({col_list}) VALUES ({val_list}) RETURNING id'), params).first()
                    return int(row[0])

                uc = table_cols("users")
                up = {k: v for k, v in {"username": "'v3_drill_user'", "display_name": "'V3 Drill User'", "role": "'admin'"}.items() if k in uc}
                if "password_hash" in uc:
                    up["password_hash"] = "'$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewY5GyYqhO0y7'"
                uid = insert_row("users", up, {})
                pc = table_cols("projects")
                pp = {k: v for k, v in {"key": "'v3-drill-proj'", "name": "'V3 Drill Project'"}.items() if k in pc}
                if "created_by" in pc:
                    pp["created_by"] = str(uid)
                pid = insert_row("projects", pp, {})

                ac = table_cols("audit_logs")
                audit_presets = [
                    {"username": "'v3_drill_user'", "action": "'auth.login.succeeded'", "project_id": str(pid), "user_id": str(uid)},
                    {"username": "'v3_drill_user'", "action": "'report.signoff.legacy'", "project_id": str(pid), "user_id": str(uid)},
                ]
                for ap in audit_presets:
                    if "detail" in ac:
                        ap["detail"] = "'{\"legacy_v3\": true, \"origin\": \"drill\"}'::jsonb"
                    insert_row("audit_logs", ap, {})
        finally:
            engine.dispose()

    try:
        runner.log(f"迁移演练开始：source_db={db_name} from_version={from_version} head={head_rev} pg_mode={'docker exec ' + chosen_container if chosen_container else 'local pg tools'}")
        pg_database_exists = _db_exists(admin_sa_url, db_name)
        if not pg_database_exists:
            admin_exec_safe(admin_sa_url, f'CREATE DATABASE "{db_name}"')
            runner.log(f"已创建全新测试库 {db_name}")

        # 清理源库 public schema（显式连接源库执行）
        engine = create_engine(source_db_url, isolation_level="AUTOCOMMIT")
        try:
            with engine.connect() as conn:
                conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
                conn.execute(text("CREATE SCHEMA public"))
        finally:
            engine.dispose()
        runner.record({"check": "reset_source_public_schema", "status": "PASS", "exit_code": 0})

        # 1. 升级到 V3 版本并插入夹具
        alembic(["upgrade", from_version], f"alembic_upgrade_{from_version}")
        current_rev = str(db_scalar(source_db_url, "SELECT version_num FROM alembic_version"))
        assert current_rev == from_version, f"预期版本 {from_version}，实际 {current_rev}"
        insert_v3_fixtures()
        track_tables = ["users", "projects", "audit_logs"]
        pre_counts, pre_audit = db_counts_and_audit(source_db_url, track_tables)
        runner.log(f"V3 夹具就绪 counts={pre_counts} audit_rows={len(pre_audit)}")
        runner.record({"check": "v3_fixture_inserted", "status": "PASS", "exit_code": 0, "counts": pre_counts, "audit_rows": len(pre_audit)})

        # 2. pg_dump 逻辑备份（custom 格式）
        dump_path = work_dir / "v3-backup.dump"
        dump_args = ["--format=custom", "--no-owner", "--no-privileges"]
        if not chosen_container:
            dump_args += ["--file", str(dump_path)]
            runner.run("pg_dump_v3_backup", _pg_cli(runner, "pg_dump", plain_src_url, dump_args))
        else:
            p = runner.run("pg_dump_v3_backup", _pg_cli(runner, "pg_dump", plain_src_url, dump_args), output_file=dump_path)
        dump_sha = sha256_file(dump_path)
        runner.log(f"pg_dump 完成：{dump_path.name} bytes={dump_path.stat().st_size} sha256={dump_sha}")

        # 3. 升级到 head 并校验
        alembic(["upgrade", "head"], "alembic_upgrade_head_1")
        alembic(["check"], "alembic_check_after_upgrade")
        ver1 = str(db_scalar(source_db_url, "SELECT version_num FROM alembic_version"))
        if ver1 != head_rev:
            raise DrillError(f"升级后 alembic_version={ver1}，预期 head={head_rev}")
        post_counts, post_audit = db_counts_and_audit(source_db_url, track_tables)
        for t in track_tables:
            if pre_counts.get(t) is not None and (post_counts.get(t) is None or post_counts[t] < pre_counts[t]):
                raise DrillError(f"升级后表 {t} 行数减少：{pre_counts[t]} -> {post_counts[t]}")
        if post_audit != pre_audit:
            raise DrillError("升级后历史 audit(id,username,action,detail) 发生变化（G02/D45 历史审计保留失败）")
        runner.record({"check": "upgrade_data_preserved", "status": "PASS", "exit_code": 0, "counts_before": pre_counts, "counts_after": post_counts, "audit_identical": True})

        # 4. 回滚演练：downgrade → 验证 V3 数据仍在 → 重新 upgrade head
        alembic(["downgrade", downgrade_to], f"alembic_downgrade_{downgrade_to}")
        ver_down = str(db_scalar(source_db_url, "SELECT version_num FROM alembic_version"))
        if ver_down != downgrade_to:
            raise DrillError(f"回滚后 alembic_version={ver_down}，预期 {downgrade_to}")
        down_counts, down_audit = db_counts_and_audit(source_db_url, track_tables)
        for t in ("users", "projects", "audit_logs"):
            if pre_counts.get(t) is not None and (down_counts.get(t) is None or down_counts[t] < pre_counts[t]):
                raise DrillError(f"回滚后 V3 表 {t} 数据丢失：{pre_counts[t]} -> {down_counts[t]}")
        if down_audit != pre_audit:
            raise DrillError("回滚后 V3 audit 核心字段快照发生变化")
        runner.record({"check": "downgrade_v3_data_preserved", "status": "PASS", "exit_code": 0, "counts": down_counts, "audit_identical": True})

        alembic(["upgrade", "head"], "alembic_reupgrade_head_2")
        ver2 = str(db_scalar(source_db_url, "SELECT version_num FROM alembic_version"))
        if ver2 != head_rev:
            raise DrillError(f"二次升级后版本 {ver2} != head {head_rev}")

        # 5. 备份恢复到全新临时库并核对
        admin_exec_safe(admin_sa_url, f'CREATE DATABASE "{restore_db}"')
        restore_created = True
        restore_sa_url = source_db_url.rsplit("/", 1)[0] + f"/{restore_db}"
        restore_plain_url, _, _ = sqlalchemy_to_pg_url(restore_sa_url)
        restore_args = ["--no-owner", "--no-privileges"]
        if not chosen_container:
            restore_args += ["--dbname", restore_plain_url]
            runner.run("pg_restore_to_fresh_db", ["pg_restore", *restore_args, str(dump_path)], env_extra={"PGPASSWORD": pg_pwd})
        else:
            restore_args = ["--no-owner", "--no-privileges", "-U", runner.pg_user, "-d", restore_db]
            runner.run("pg_restore_to_fresh_db", ["docker", "exec", "-i", chosen_container, "pg_restore", *restore_args], input_file=dump_path)

        r_counts, r_audit = db_counts_and_audit(restore_sa_url, track_tables)
        if r_counts != pre_counts or r_audit != pre_audit:
            raise DrillError(f"备份恢复后数据与 V3 源快照不一致：counts {r_counts} vs {pre_counts}")
        runner.record({"check": "backup_restore_exact_match", "status": "PASS", "exit_code": 0, "restored_db": restore_db, "counts": r_counts})

        # 恢复出的 V3 库也能顺利升级到当前 head 且历史审计保持
        alembic(["upgrade", "head"], "restored_backup_upgrade_head", db_url_override=restore_sa_url)
        r_counts2, r_audit2 = db_counts_and_audit(restore_sa_url, track_tables)
        if r_audit2 != pre_audit:
            raise DrillError("恢复备份并升级到 head 后历史审计内容不一致")
        runner.record({"check": "restored_backup_upgrade_preserves_audit", "status": "PASS", "exit_code": 0, "head": head_rev})

        status = "PASS"
    except Exception as exc:
        status = "FAIL"
        runner.failed_reason = str(exc)
        runner.log(f"DRILL FAILED: {exc}")
    finally:
        if restore_created and not keep_restored:
            try:
                admin_exec_safe(admin_sa_url, f'DROP DATABASE IF EXISTS "{restore_db}" WITH (FORCE)')
                restore_dropped = True
                runner.log(f"已清理自建恢复库 {restore_db}")
            except Exception as exc:
                runner.log(f"清理恢复库失败（需手动 drop {restore_db}）: {exc}")
        else:
            if restore_created:
                runner.log(f"--keep-restored 指定：保留恢复库 {restore_db}")

    runner.close_log()
    for f in (dump_path if "dump_path" in locals() else None, runner.log_path):
        if f and Path(f).is_file():
            artifacts.append({"path": str(Path(f).resolve()), "sha256": sha256_file(Path(f)), "size_bytes": Path(f).stat().st_size})

    commit = "unknown"
    dirty = True
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=10)
        if p.returncode == 0:
            commit = p.stdout.strip()
        s = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(root), capture_output=True, text=True, timeout=10)
        dirty = bool(s.stdout.strip())
    except Exception:
        pass

    manifest = {
        "schema_version": "1.0",
        "suite_id": "v4-migration-rollback-backup-drill-C10-D45",
        "task_ids": ["C10", "D24", "D45"],
        "scenario_ids": ["D24", "D45"],
        "git_sha": commit,
        "dirty": dirty,
        "mode": "L1_POSTGRES",
        "generated_at": utcnow(),
        "status": status,
        "started_at": started_at,
        "finished_at": utcnow(),
        "duration_ms": round((time.monotonic() - t0) * 1000, 2),
        "runner": {
            "type": "L1_POSTGRES",
            "command": [sys.executable, "scripts/release/migration_drill.py", "--source-db-url", redact(source_db_url)],
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
            "exit_code": 0 if status == "PASS" else 1,
        },
        "environment": {
            "source_db_name": db_name,
            "pg_container": chosen_container or "local-binaries",
            "from_version": from_version,
            "downgrade_to": downgrade_to,
            "expected_head": head_rev,
            "host_platform": sys.platform,
        },
        "steps": runner.steps,
        "artifacts": artifacts,
        "failure_or_block_reason": runner.failed_reason,
        "cleanup": {
            "restored_database": restore_db,
            "restored_database_dropped": restore_dropped,
            "restored_database_kept": bool(restore_created and keep_restored),
            "note": "恢复库默认演练后 DROP；源测试库仅用于演练保留最终 head 状态，未触碰任何非 vvp_test* 数据库或用户容器 vvpv3。",
        },
    }
    manifest_path = work_dir / "migration-drill-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    schema_file = root / "shared/schemas/acceptance-manifest.schema.json"
    if schema_file.is_file():
        try:
            import jsonschema

            jsonschema.validate(manifest, json.loads(schema_file.read_text(encoding="utf-8")))
            print("[drill] manifest schema 校验通过")
        except ImportError:
            pass
        except Exception as exc:
            print(f"[drill] WARN manifest schema 校验异常: {exc}", file=sys.stderr)
    print(f"[drill] status={status} manifest={manifest_path} log={runner.log_path} steps={len(runner.steps)}")
    return manifest


def _db_exists(admin_sa_url: str, name: str) -> bool:
    from sqlalchemy import create_engine, text

    engine = create_engine(admin_sa_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            return bool(conn.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": name}).scalar())
    finally:
        engine.dispose()


def admin_exec_safe(admin_sa_url: str, sql: str) -> None:
    # 只允许针对 vvp_test* 库名的 CREATE/DROP 管理语句，硬防线
    m = re.search(r'DATABASE\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?"([^"]+)"', sql, re.I)
    if m and not DB_NAME_RE.fullmatch(m.group(1)):
        raise ValueError(f"REFUSED unsafe admin SQL database target: {m.group(1)}")
    from sqlalchemy import create_engine, text

    engine = create_engine(admin_sa_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.begin() as conn:
            conn.execute(text(sql))
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    root_default = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="迁移升降级、备份恢复与回滚演练（仅允许 vvp_test* 测试库，C10/D45）")
    ap.add_argument("--source-db-url", required=True, help="如 postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test_drill")
    ap.add_argument("--work-dir", type=Path, default=root_default / "artifacts/v4/migration-drill")
    ap.add_argument("--from-version", default=V3_HEAD_FALLBACK)
    ap.add_argument("--downgrade-to", default=V3_HEAD_FALLBACK)
    ap.add_argument("--pg-container", default=None, help="指定则用 docker exec <container> 运行 pg_dump/pg_restore/psql；不传时优先本机 pg 工具、缺失自动回退 vvp-v4-test-pg")
    ap.add_argument("--keep-restored", action="store_true", help="演练后保留自建恢复库（默认删除）")
    args = ap.parse_args(argv)

    db_name = extract_db_name(args.source_db_url)
    if not DB_NAME_RE.fullmatch(db_name):
        print(f"[drill] REFUSED: 数据库名 '{db_name}' 不匹配 ^vvp_test(_[a-z0-9]+)?$，禁止对非测试库执行破坏性演练", file=sys.stderr)
        return 2

    manifest = run_drill(
        root_default,
        args.source_db_url,
        args.work_dir,
        from_version=args.from_version,
        downgrade_to=args.downgrade_to,
        pg_container=args.pg_container,
        keep_restored=args.keep_restored,
    )
    return 0 if manifest["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
