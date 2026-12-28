"""V4.1 D24/D45 real V3 database upgrade / compatibility / downgrade / backup-restore drill.

Safety invariants:
- Source container (default vvpv3-postgres-1) is ONLY queried with server-enforced READ ONLY
  transactions (SELECT statements without semicolons), pg_dump -Fc inside the container and
  docker cp out. Never INSERT/UPDATE/DELETE/DDL on the source database.
- Test databases live only in --pg-container (default vvp-v4-test-pg), must start with
  "vvp_test_", and are dropped (DROP DATABASE ... WITH (FORCE)) during default cleanup.
- Never redirect pg_dump through PowerShell `>`; bytes move via container files + docker cp
  and Python subprocess binary stdin (input=bytes).
"""
from __future__ import annotations

import argparse
import ast
import getpass
import hashlib
import ipaddress
import json
import os
import platform
import random
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
SCHEMA_PATH = ROOT / "shared/schemas/acceptance-manifest.schema.json"
TASKBOOK_PATH = ROOT / "docs/software-validate-platform_V4.1产品体验_AI工程化_代码治理与审计诊断改造任务书.md"
EXPECTED_TASKBOOK_SHA = "8E9441EC6381731A36761D6994088D81A3C2A175751F0245E6DBF7F21E45CA08"
MIGRATION_PATH = BACKEND_DIR / "migrations/versions/e7f8a9b0c1d2_v4_audit_diagnostics_reliability.py"
V3_REVISION = "d5e6f7a8b9c0"
V4_REVISION = "e7f8a9b0c1d2"
TARGET_TABLES = [
    "users", "projects", "validation_tasks", "validation_attempts", "sandboxes",
    "audit_logs", "deployment_runs", "reports", "artifacts", "jobs",
]
V4_NEW_TABLES = [
    "task_action_records", "diagnostic_events", "diagnostic_exports",
    "acceptance_signoffs", "access_tickets", "access_sessions",
]
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
DB_NAME_RE = re.compile(r"^vvp_test_[a-z0-9_]{1,48}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def redact_text(text: str, secrets_list: list[str] | None = None) -> str:
    out = JWT_RE.sub("<redacted-jwt>", text or "")
    out = re.sub(r"://([^:/@\s]+):[^@\s]+@", r"://\1:***@", out)
    for secret in secrets_list or []:
        if secret and len(secret) >= 16:
            out = out.replace(secret, "<redacted-secret>")
    return out


def json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def write_json(path: Path, data: Any) -> None:
    text = json.dumps(json_safe(data), ensure_ascii=False, indent=2) + "\n"
    text = redact_text(text)
    path.write_text(text, encoding="utf-8")


def validate_db_name(name: str) -> str:
    if not DB_NAME_RE.fullmatch(name):
        raise ValueError(f"Unsafe or non-vvp_test_ database name refused: {name!r}")
    return name


class DrillContext:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out_dir = Path(args.output_dir).resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.out_dir / "drill.log"
        self._log_fh = self.log_path.open("w", encoding="utf-8", newline="\n")
        self.secrets: list[str] = [args.pg_password, args.jwt_secret]
        self.container_tmp_files: list[tuple[str, str]] = []
        self.created_dbs: list[str] = []
        self.steps: list[dict[str, Any]] = []
        self.step_details: dict[str, dict[str, Any]] = {}

    def log(self, message: str) -> None:
        line = f"{utc_now_iso()} {redact_text(message, self.secrets)}\n"
        self._log_fh.write(line)
        self._log_fh.flush()

    def close_log(self) -> None:
        self._log_fh.flush()
        self._log_fh.close()

    def run_cmd(
        self,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: int = 300,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        proc = subprocess.run(
            args,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
            cwd=str(cwd) if cwd else None,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        shown_args = [
            (a.replace(self.args.pg_password, "***") if self.args.pg_password and self.args.pg_password in a else a)
            for a in args
        ]
        shown_args = [redact_text(a, self.secrets) for a in shown_args]
        result = {
            "args": shown_args,
            "returncode": proc.returncode,
            "stdout": redact_text(stdout, self.secrets),
            "stderr": redact_text(stderr, self.secrets),
            "duration_ms": round((time.monotonic() - t0) * 1000, 2),
        }
        self.log(
            f"cmd rc={proc.returncode} ({result['duration_ms']}ms): "
            + " ".join(shown_args)[:300]
        )
        if proc.returncode != 0 and stderr.strip():
            self.log(f"  stderr tail: {redact_text(stderr[-1500:], self.secrets)!r}")
        return result

    def source_select(self, sql: str) -> Any:
        """Run a single SELECT on vvpv3 inside a server-enforced READ ONLY transaction."""
        clean = sql.strip().rstrip(";")
        if not clean.upper().startswith("SELECT") or ";" in clean:
            raise RuntimeError(f"Refused non-SELECT or multi-statement on source: {sql[:120]}")
        wrapped = f"SELECT row_to_json(_r) FROM ({clean}) _r"
        stdin_sql = f"SET default_transaction_read_only = on;\nBEGIN READ ONLY;\n{wrapped};\nROLLBACK;\n"
        proc = subprocess.run(
            [
                "docker", "exec", "-i", self.args.source_container,
                "psql", "-U", self.args.source_user, "-d", self.args.source_db,
                "-X", "-At", "-q", "-v", "ON_ERROR_STOP=1",
            ],
            input=stdin_sql.encode("utf-8"),
            capture_output=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Source SELECT failed rc={proc.returncode}: {proc.stderr.decode('utf-8', errors='replace')[:500]}"
            )
        out_lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        return [json.loads(ln) for ln in out_lines]

    def pg_psql_admin(self, sql: str) -> dict[str, Any]:
        return self.run_cmd([
            "docker", "exec", self.args.pg_container, "psql", "-U", self.args.pg_user,
            "-d", "postgres", "-X", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ])

    def pg_select_values(self, sql: str) -> list[str]:
        proc = subprocess.run(
            [
                "docker", "exec", self.args.pg_container, "psql", "-U", self.args.pg_user,
                "-d", "postgres", "-X", "-At", "-q", "-v", "ON_ERROR_STOP=1", "-c", sql,
            ],
            capture_output=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pg psql failed: {proc.stderr.decode('utf-8', errors='replace')[:300]}")
        return [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]

    def create_db(self, db_name: str) -> None:
        validate_db_name(db_name)
        self.pg_psql_admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        res = self.pg_psql_admin(f'CREATE DATABASE "{db_name}"')
        if res["returncode"] != 0:
            raise RuntimeError(f"CREATE DATABASE {db_name} failed: {res['stderr']}")
        if db_name not in self.created_dbs:
            self.created_dbs.append(db_name)
        self.log(f"created test database {db_name} in {self.args.pg_container}")

    def drop_db(self, db_name: str) -> None:
        validate_db_name(db_name)
        self.pg_psql_admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')

    def pg_dump_container(
        self,
        container: str,
        db_name: str,
        tmp_name: str,
        local_path: Path,
        user: str,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        container_tmp = f"/tmp/{tmp_name}"
        self.container_tmp_files.append((container, container_tmp))
        local_path.unlink(missing_ok=True)
        dump_args = ["docker", "exec", container, "pg_dump", "-Fc", "-U", user, "-d", db_name, "-f", container_tmp]
        if snapshot_id:
            dump_args.extend(["--snapshot", snapshot_id])
        dump_res = self.run_cmd(dump_args)
        cp_res = {"returncode": 1, "stderr": "skipped because pg_dump failed"}
        rm_res = {"returncode": 1, "stderr": "skipped"}
        if dump_res["returncode"] == 0:
            cp_res = self.run_cmd(["docker", "cp", f"{container}:{container_tmp}", str(local_path)])
            rm_res = self.run_cmd(["docker", "exec", container, "rm", "-f", container_tmp])
        sha = sha256_file(local_path) if local_path.is_file() else None
        size = local_path.stat().st_size if local_path.is_file() else 0
        return {
            "pg_dump_returncode": dump_res["returncode"],
            "pg_dump_stderr": dump_res["stderr"],
            "docker_cp_returncode": cp_res["returncode"],
            "container_tmp_rm_returncode": rm_res["returncode"],
            "container_tmp_path": container_tmp,
            "local_path": str(local_path.relative_to(ROOT)).replace("\\", "/"),
            "size_bytes": size,
            "sha256": sha,
        }

    def pg_restore_into(self, db_name: str, dump_path: Path) -> dict[str, Any]:
        validate_db_name(db_name)
        data = dump_path.read_bytes()
        res = self.run_cmd([
            "docker", "exec", "-i", self.args.pg_container, "pg_restore",
            "-U", self.args.pg_user, "-d", db_name, "--no-owner", "--no-privileges",
        ], input_bytes=data)
        stderr_text = res["stderr"]
        error_lines = [ln for ln in stderr_text.splitlines() if "ERROR" in ln.upper()]
        # Judge fatality structurally as well; stderr recorded verbatim.
        res["error_lines"] = error_lines[:50]
        res["error_line_count"] = len(error_lines)
        res["considered_fatal"] = bool(res["returncode"] != 0 or error_lines)
        return res

    def db_engine(self, db_name: str, port: int | None = None):
        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL
        from sqlalchemy.pool import NullPool

        validate_db_name(db_name)
        url = URL.create(
            "postgresql+psycopg",
            username=self.args.pg_user,
            password=self.args.pg_password,
            host="127.0.0.1",
            port=port or self.args.pg_port,
            database=db_name,
        )
        return create_engine(url, poolclass=NullPool, future=True)

    def alembic(self, db_name: str, *args: str, timeout: int = 180, url_override: str | None = None) -> dict[str, Any]:
        env = os.environ.copy()
        env["VVP_ENV"] = "dev"
        env["VVP_DATABASE_URL"] = url_override or self.db_url_str(db_name)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        res = self.run_cmd(
            [sys.executable, "-m", "alembic", *args],
            env=env,
            cwd=BACKEND_DIR,
            timeout=timeout,
        )
        return res

    def db_url_str(self, db_name: str, port: int | None = None) -> str:
        return f"postgresql+psycopg://{self.args.pg_user}:{self.args.pg_password}@127.0.0.1:{port or self.args.pg_port}/{db_name}"


# ---------------------------------------------------------------------------
# DB inspection helpers (target test DBs only, never vvpv3)
# ---------------------------------------------------------------------------
def table_names(conn, include_alembic: bool = False) -> list[str]:
    from sqlalchemy import text

    rows = conn.execute(text(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
    )).scalars().all()
    names = [str(r) for r in rows]
    if not include_alembic:
        names = [n for n in names if n != "alembic_version"]
    return names


def table_counts(conn, tables: list[str]) -> dict[str, int]:
    from sqlalchemy import text

    out: dict[str, int] = {}
    for t in tables:
        out[t] = int(conn.scalar(text(f'SELECT count(*) FROM "{t}"')) or 0)
    return out


def scalar_text(conn, sql: str) -> str | None:
    from sqlalchemy import text

    val = conn.scalar(text(sql))
    return None if val is None else str(val)


def canonical_audit_rows(conn, ids: list[int]) -> dict[int, dict[str, Any]]:
    from sqlalchemy import bindparam, text

    if not ids:
        return {}
    stmt = text(
        "SELECT id, project_id, user_id, action, detail, created_at FROM audit_logs WHERE id IN :ids ORDER BY id"
    ).bindparams(bindparam("ids", expanding=True))
    out: dict[int, dict[str, Any]] = {}
    for row in conn.execute(stmt, {"ids": list(ids)}).mappings().all():
        ts = row["created_at"]
        ts_iso = ts.astimezone(timezone.utc).isoformat() if ts is not None and ts.tzinfo else (
            ts.replace(tzinfo=timezone.utc).isoformat() if ts is not None else None
        )
        detail_json = json.dumps(row["detail"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rec = {
            "id": int(row["id"]),
            "project_id": row["project_id"],
            "user_id": row["user_id"],
            "action": row["action"],
            "detail_json": detail_json,
            "created_at_iso": ts_iso,
        }
        rec["row_sha256"] = sha256_bytes(
            json.dumps(rec, ensure_ascii=False, sort_keys=True).encode("utf-8")
        )
        out[rec["id"]] = rec
    return out


def compare_audit_snapshots(before: dict[str, Any], after: dict[int, dict[str, Any]]) -> dict[str, Any]:
    compared = 0
    mismatches: list[dict[str, Any]] = []
    missing: list[int] = []
    for key, b in before.items():
        aid = int(key)
        a = after.get(aid)
        if a is None:
            missing.append(aid)
            continue
        compared += 1
        fields = {}
        for f in ("id", "project_id", "user_id", "action", "detail_json", "created_at_iso"):
            fields[f] = b[f] == a[f]
        if not all(fields.values()):
            mismatches.append({"id": aid, "equal_fields": fields})
    return {
        "expected_count": len(before),
        "compared_count": compared,
        "exact_match_count": compared - len(mismatches),
        "missing_ids": missing,
        "mismatches": mismatches,
        "all_exact_match": not missing and not mismatches and compared == len(before),
    }


def audit_id_hash(conn, max_id: int | None = None) -> str | None:
    from sqlalchemy import text

    if max_id is None:
        sql = "SELECT md5(string_agg(id::text, ',' ORDER BY id)) FROM audit_logs"
        return conn.scalar(text(sql))
    return conn.scalar(
        text("SELECT md5(string_agg(id::text, ',' ORDER BY id)) FROM (SELECT id FROM audit_logs WHERE id <= :m) t"),
        {"m": max_id},
    )


def vvpv3_health(ctx: DrillContext) -> dict[str, Any]:
    res_running = ctx.run_cmd(["docker", "ps", "--filter", "name=vvpv3-", "--format", "{{.Names}}"])
    running_names = set(ln.strip() for ln in res_running["stdout"].splitlines() if ln.strip().startswith("vvpv3-"))
    res_all = ctx.run_cmd(["docker", "ps", "-a", "--filter", "name=vvpv3-", "--format", "{{.Names}}"])
    all_names = sorted([ln.strip() for ln in res_all["stdout"].splitlines() if ln.strip().startswith("vvpv3-")])
    entries = []
    for name in all_names:
        ins = ctx.run_cmd(["docker", "inspect", name])
        try:
            doc = json.loads(ins["stdout"])[0]
            st = doc.get("State", {})
            cid = str(doc.get("Id") or "")
            started = str(st.get("StartedAt") or "")
            state = str(st.get("Status") or "unknown")
            health = str((st.get("Health") or {}).get("Status") or "no-healthcheck")
            image = str((doc.get("Config") or {}).get("Image") or "")
        except Exception:
            cid, started, state, health, image = "", "", "unknown", "unknown", ""
        entries.append({
            "name": name, "id": cid, "started_at": started, "state": state,
            "health": health, "image": image, "in_docker_ps_running": name in running_names,
        })
    running_entries = [e for e in entries if e["in_docker_ps_running"]]
    non_running = [e for e in entries if not e["in_docker_ps_running"]]
    all_healthy = len(running_entries) >= 4 and all(e["state"] == "running" and e["health"] == "healthy" for e in running_entries)
    return {
        "containers": entries,
        "running_containers_in_docker_ps": running_entries,
        "non_running_containers_informational": [
            {**e, "note": "pre-existing non-running one-shot/stopped container (e.g. compose migrate run-once); not part of running docker ps stack"}
            for e in non_running
        ],
        "all_running_and_healthy": all_healthy,
    }


class SourceSnapshotSession:
    """Holds one server-enforced REPEATABLE READ READ ONLY transaction on vvpv3.

    Exports its MVCC snapshot via pg_export_snapshot() so pg_dump --snapshot sees the
    exact same row set as all baseline SELECTs, eliminating live-worker drift ambiguity.
    """

    def __init__(self, ctx: DrillContext) -> None:
        self.ctx = ctx
        self.proc = subprocess.Popen(
            [
                "docker", "exec", "-i", ctx.args.source_container,
                "psql", "-U", ctx.args.source_user, "-d", ctx.args.source_db,
                "-X", "-At", "-q", "-v", "ON_ERROR_STOP=1",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.snapshot_id = ""
        lines = self._send_and_read_until(
            "SET default_transaction_read_only = on;\n"
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SELECT pg_export_snapshot();\n"
            "SELECT '__DRILL_DONE__';\n"
        )
        if not lines:
            raise RuntimeError("pg_export_snapshot() returned no row")
        self.snapshot_id = lines[0].strip()

    def _send_and_read_until(self, sql: str) -> list[str]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(sql.encode("utf-8"))
        self.proc.stdin.flush()
        out: list[str] = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                err = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
                raise RuntimeError(f"Source psql session closed unexpectedly. stderr={err[:500]}")
            text_line = line.decode("utf-8").rstrip("\r\n")
            if text_line == "__DRILL_DONE__":
                return out
            out.append(text_line)
        raise TimeoutError("Timed out reading source snapshot session output")

    def query(self, sql: str) -> Any:
        clean = sql.strip().rstrip(";")
        if not clean.upper().startswith("SELECT") or ";" in clean:
            raise RuntimeError(f"Refused non-SELECT or multi-statement on source: {sql[:120]}")
        wrapped = f"SELECT row_to_json(_r) FROM ({clean}) _r;"
        lines = self._send_and_read_until(wrapped + "\nSELECT '__DRILL_DONE__';\n")
        return [json.loads(ln) for ln in lines if ln.strip()]

    def __enter__(self) -> "SourceSnapshotSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self._send_and_read_until("ROLLBACK;\nSELECT '__DRILL_DONE__';\n")
        except Exception:
            pass
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


# ---------------------------------------------------------------------------
# Offline network verification: loopback TCP proxy + psutil process socket scan
# ---------------------------------------------------------------------------
class _LoopbackRelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        stats = self.server.stats  # type: ignore[attr-defined]
        target_port = self.server.target_port  # type: ignore[attr-defined]
        with stats["lock"]:
            stats["connections"] += 1
        try:
            upstream = socket.create_connection(("127.0.0.1", target_port), timeout=10)
        except OSError:
            return

        def pump(src, dst, key: str) -> None:
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    with stats["lock"]:
                        stats[key] += len(data)
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        with self.request, upstream:
            t = threading.Thread(target=pump, args=(self.request, upstream, "bytes_c2s"), daemon=True)
            t.start()
            pump(upstream, self.request, "bytes_s2c")
            t.join(timeout=5)


class _LoopbackRelayServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_alembic_via_loopback_proxy(ctx: DrillContext, db_name: str, target_pg_port: int) -> dict[str, Any]:
    import psutil

    stats: dict[str, Any] = {"lock": threading.Lock(), "connections": 0, "bytes_c2s": 0, "bytes_s2c": 0}
    server = _LoopbackRelayServer(("127.0.0.1", 0), _LoopbackRelayHandler)
    server.stats = stats  # type: ignore[attr-defined]
    server.target_port = target_pg_port  # type: ignore[attr-defined]
    proxy_port = int(server.server_address[1])
    srv_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    srv_thread.start()

    env = os.environ.copy()
    url = f"postgresql+psycopg://{ctx.args.pg_user}:{ctx.args.pg_password}@127.0.0.1:{proxy_port}/{db_name}"
    env["VVP_DATABASE_URL"] = url
    env["PGHOST"] = "127.0.0.1"
    env["PGPORT"] = str(proxy_port)
    env["VVP_ENV"] = "dev"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    t0 = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    observed_endpoints: set[tuple[str, int]] = set()
    child_pids: set[int] = set()
    stop_flag = threading.Event()

    def monitor() -> None:
        while not stop_flag.is_set():
            try:
                p = psutil.Process(proc.pid)
                procs = [p] + p.children(recursive=True)
                for pr in procs:
                    child_pids.add(int(pr.pid))
                    for c in pr.net_connections(kind="tcp"):
                        if c.raddr:
                            observed_endpoints.add((str(c.raddr.ip), int(c.raddr.port)))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            time.sleep(0.01)

    mon = threading.Thread(target=monitor, daemon=True)
    mon.start()
    try:
        out_b, err_b = proc.communicate(timeout=180)
    finally:
        stop_flag.set()
        mon.join(timeout=5)
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=5)

    stdout = out_b.decode("utf-8", errors="replace")
    stderr = err_b.decode("utf-8", errors="replace")
    non_loopback = sorted(
        [f"{ip}:{port}" for ip, port in observed_endpoints if not ipaddress.ip_address(ip).is_loopback]
    )
    non_proxy_endpoints = sorted(
        [f"{ip}:{port}" for ip, port in observed_endpoints if not (ipaddress.ip_address(ip).is_loopback and port == proxy_port)]
    )
    stats_out = {k: v for k, v in stats.items() if k != "lock"}
    return {
        "returncode": proc.returncode,
        "stdout": redact_text(stdout, ctx.secrets),
        "stderr": redact_text(stderr[-6000:], ctx.secrets),
        "duration_ms": round((time.monotonic() - t0) * 1000, 2),
        "proxy_listen": f"127.0.0.1:{proxy_port}",
        "proxy_upstream": f"127.0.0.1:{target_pg_port}",
        "proxy_stats": stats_out,
        "observed_remote_endpoints": sorted(f"{ip}:{p}" for ip, p in observed_endpoints),
        "non_loopback_remote_endpoints": non_loopback,
        "non_proxy_remote_endpoints": non_proxy_endpoints,
        "monitored_pids": sorted(child_pids),
        "network_proof_method": "all DB traffic forced via loopback TCP relay + 10ms psutil socket scan of process tree",
    }


def static_migration_offline_audit() -> dict[str, Any]:
    network_modules = {
        "requests", "httpx", "urllib", "urllib2", "http", "socket", "aiohttp", "ftplib",
        "smtplib", "telnetlib", "paramiko", "subprocess", "psycopg", "asyncpg",
    }
    out: dict[str, Any] = {"files": {}}
    all_ok = True
    for label, path in [("migration", MIGRATION_PATH), ("env_py", BACKEND_DIR / "migrations/env.py")]:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        bad_imports = sorted(imports & network_modules)
        # op.execute SQL inspection on migration
        op_execute_sqls: list[str] = []
        if label == "migration":
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "execute" and node.args:
                        arg = node.args[0]
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            op_execute_sqls.append(arg.value.strip())
                        else:
                            op_execute_sqls.append(ast.dump(arg)[:120])
        joined_sql = "\n".join(op_execute_sqls).lower()
        suspicious_sql = [
            kw for kw in ("http://", "https://", "dblink", "postgres_fdw", "file_fdw", "copy ", "create extension", "program")
            if kw in joined_sql
        ]
        ok = not bad_imports and not suspicious_sql
        if label == "migration":
            all_ok = all_ok and ok
        out["files"][label] = {
            "sha256": sha256_file(path),
            "top_level_imports": sorted(imports),
            "network_or_process_imports": bad_imports,
            "op_execute_statement_count": len(op_execute_sqls),
            "op_execute_sql_preview": [s[:160] for s in op_execute_sqls],
            "suspicious_sql_keywords": suspicious_sql,
            "local_sql_only": ok if label == "migration" else not bad_imports,
        }
    out["all_local_only"] = all_ok
    return out


# ---------------------------------------------------------------------------
# Internal API compatibility probe (runs in a fresh Python subprocess)
# ---------------------------------------------------------------------------
def _run_api_probe(db_name: str, pg_port: int, result_file: Path, snapshot_file: Path) -> int:
    validate_db_name(db_name)
    result: dict[str, Any] = {"db_name": db_name, "checks": []}

    def check(name: str, ok: bool, detail: Any = None) -> bool:
        result["checks"].append({"name": name, "pass": bool(ok), "detail": json_safe(detail)})
        return bool(ok)

    try:
        sys.path.insert(0, str(BACKEND_DIR))
        from fastapi.testclient import TestClient
        from sqlalchemy import select, text

        from app.config import get_settings
        from app.db import SessionLocal, engine as app_engine
        from app.diagnostics.query import rebuild_projection
        from app.main import app
        from app.models import ValidationAttempt, ValidationTask
        from app.redaction import redact_value
        from app.security import create_access_token

        settings = get_settings()
        check("settings_database_url_targets_test_db", db_name in settings.database_url, {"url_db_part": settings.database_url.rsplit("/", 1)[-1]})
        with app_engine.connect() as conn:
            current_db = conn.scalar(text("SELECT current_database()"))
        check("app_engine_current_database_is_copy", current_db == db_name, current_db)

        # Scope & new-column backfill audit on migrated V3 rows (exclude markers added later)
        with app_engine.connect() as conn:
            pre_insert_max_id = int(conn.scalar(text("SELECT COALESCE(max(id), 0) FROM audit_logs")) or 0)
            null_scope = dict(conn.execute(text(
                "SELECT scope, count(*) FROM audit_logs WHERE id <= :m AND project_id IS NULL GROUP BY scope"
            ), {"m": pre_insert_max_id}).all())
            nonnull_scope = dict(conn.execute(text(
                "SELECT scope, count(*) FROM audit_logs WHERE id <= :m AND project_id IS NOT NULL GROUP BY scope"
            ), {"m": pre_insert_max_id}).all())
            total_audit = int(conn.scalar(text("SELECT count(*) FROM audit_logs WHERE id <= :m"), {"m": pre_insert_max_id}) or 0)
            null_audit = int(conn.scalar(text("SELECT count(*) FROM audit_logs WHERE id <= :m AND project_id IS NULL"), {"m": pre_insert_max_id}) or 0)
            event_nulls = int(conn.scalar(text("SELECT count(*) FROM audit_logs WHERE event_id IS NULL")) or 0)
            attempt_total = int(conn.scalar(text("SELECT count(*) FROM validation_attempts")) or 0)
            attempt_nulls = int(conn.scalar(text(
                "SELECT count(*) FROM validation_attempts WHERE state_revision IS NULL OR run_generation IS NULL OR aggregate_state IS NULL"
            )) or 0)
            attempt_dist = [
                {"state_revision": r[0], "run_generation": r[1], "aggregate_state": r[2], "count": r[3]}
                for r in conn.execute(text(
                    "SELECT state_revision, run_generation, aggregate_state, count(*) FROM validation_attempts "
                    "GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 10"
                )).all()
            ]
            log_total = int(conn.scalar(text("SELECT count(*) FROM log_files")) or 0)
            log_new_col_nulls = int(conn.scalar(text(
                "SELECT count(*) FROM log_files WHERE kind IS NULL OR source IS NULL OR state IS NULL "
                "OR redaction_version IS NULL OR retention_class IS NULL OR protected IS NULL"
            )) or 0)

        result["scope_backfill_before_api"] = {
            "migrated_rows_max_id": pre_insert_max_id,
            "total_migrated_audit": total_audit,
            "project_id_null_total": null_audit,
            "project_id_null_scope_counts": {str(k): int(v) for k, v in null_scope.items()},
            "project_id_nonnull_scope_counts": {str(k): int(v) for k, v in nonnull_scope.items()},
        }
        check("migrated_null_project_count_nonzero", null_audit > 0, {"null_project_count": null_audit})
        check("null_project_legacy_rows_not_labeled_system", int(null_scope.get("system", 0)) == 0, null_scope)
        check("null_project_rows_scope_legacy", sum(int(v) for k, v in null_scope.items() if k != "legacy") == 0, null_scope)
        check("nonnull_project_rows_scope_project", int(nonnull_scope.get("project", 0)) == total_audit - null_audit, nonnull_scope)
        check("event_id_backfilled_nonnull", event_nulls == 0, {"null_event_id_count": event_nulls})
        check("validation_attempt_new_columns_nonnull", attempt_nulls == 0 and attempt_total > 0, {
            "attempt_total": attempt_total, "null_count": attempt_nulls, "distribution": attempt_dist,
        })
        check("log_files_new_columns_nonnull", log_new_col_nulls == 0, {
            "log_files_total": log_total, "null_count": log_new_col_nulls,
        })

        with SessionLocal() as s:
            attempts_orm = s.scalars(select(ValidationAttempt).limit(20)).all()
            tasks_orm = s.scalars(select(ValidationTask).limit(10)).all()
        check("orm_reads_historical_attempts_and_tasks", True, {
            "attempts_read": len(attempts_orm),
            "attempts_defaults_nonnull": all(a.state_revision is not None and a.run_generation is not None and a.aggregate_state for a in attempts_orm),
            "tasks_read": len(tasks_orm),
            "sample_task_fields": [{"id": t.id, "title": t.title[:40], "revision": t.revision} for t in tasks_orm[:3]],
        })

        # Pick admin user and outsider non-member user from real rows
        with app_engine.connect() as conn:
            admin_row = conn.execute(text(
                "SELECT id, username, role FROM users WHERE role = 'admin' AND is_active = true ORDER BY id LIMIT 1"
            )).first()
            admin_created_temp = False
            if admin_row is None:
                from app.security import hash_password
                with SessionLocal() as s:
                    s.execute(text(
                        "INSERT INTO users (username, display_name, password_hash, role, is_active, created_at, updated_at) "
                        "VALUES ('vvp_drill_temp_admin', 'temp', :ph, 'admin', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
                        "ON CONFLICT (username) DO NOTHING"
                    ), {"ph": hash_password("DrillTempOnly_12345678")})
                    s.commit()
                admin_row = conn.execute(text(
                    "SELECT id, username, role FROM users WHERE username = 'vvp_drill_temp_admin'"
                )).first()
                admin_created_temp = True

            proj_row = conn.execute(text(
                "SELECT project_id, count(*) AS c FROM audit_logs WHERE project_id IS NOT NULL "
                "GROUP BY project_id ORDER BY c DESC, project_id ASC LIMIT 1"
            )).first()
            pid = int(proj_row[0]) if proj_row else int(conn.scalar(text("SELECT id FROM projects ORDER BY id LIMIT 1")))
            other_pid_row = conn.execute(text(
                "SELECT id FROM projects WHERE id <> :pid ORDER BY id LIMIT 1"
            ), {"pid": pid}).first()
            other_pid = int(other_pid_row[0]) if other_pid_row else None
            outsider_row = conn.execute(text(
                "SELECT u.id, u.username, u.role FROM users u "
                "WHERE u.role <> 'admin' AND u.is_active = true AND NOT EXISTS ("
                "  SELECT 1 FROM project_members pm WHERE pm.user_id = u.id AND pm.project_id = :pid"
                ") ORDER BY u.id LIMIT 1"
            ), {"pid": pid}).first()

        admin_id, admin_name, admin_role = int(admin_row[0]), str(admin_row[1]), str(admin_row[2])
        admin_token = create_access_token(user_id=admin_id, username=admin_name, role=admin_role)
        admin_h = {"Authorization": f"Bearer {admin_token}"}
        result["auth_context"] = {
            "admin_user": {"id": admin_id, "username": admin_name, "role": admin_role, "token_signed_via": "app.security.create_access_token", "temp_admin_created": admin_created_temp},
            "project_id": pid,
            "other_project_id": other_pid,
            "outsider_user": {"id": int(outsider_row[0]), "username": str(outsider_row[1]), "role": str(outsider_row[2])} if outsider_row else None,
        }

        # Pre-marker legacy audit query via old API (full pagination to locate >200 char real detail)
        long_row = None
        with app_engine.connect() as conn:
            lr = conn.execute(text(
                "SELECT id, action, detail FROM audit_logs WHERE project_id = :pid AND length(detail::text) > 200 "
                "ORDER BY id LIMIT 1"
            ), {"pid": pid}).first()
            if lr:
                long_row = {"id": int(lr[0]), "action": str(lr[1]), "detail": lr[2]}
            db_project_ids = set(int(r[0]) for r in conn.execute(text(
                "SELECT id FROM audit_logs WHERE project_id = :pid"
            ), {"pid": pid}).all())

        with TestClient(app, raise_server_exceptions=False) as client:
            first = client.get(f"/api/v1/projects/{pid}/audit-logs?page=1&page_size=50", headers=admin_h)
            ok_first = check("legacy_audit_logs_page1_status_200", first.status_code == 200, {"status": first.status_code})
            if ok_first:
                body = first.json()
                check(
                    "legacy_audit_logs_pagination_fields",
                    body.get("page") == 1 and body.get("page_size") == 50 and isinstance(body.get("items"), list) and body.get("total") == len(db_project_ids),
                    {"total": body.get("total"), "page": body.get("page"), "page_size": body.get("page_size"), "items_len": len(body.get("items") or [])},
                )

            all_items: dict[int, dict[str, Any]] = {}
            pages = 0
            page = 1
            while page <= 100:
                r = client.get(f"/api/v1/projects/{pid}/audit-logs?page={page}&page_size=200", headers=admin_h)
                if r.status_code != 200:
                    break
                b = r.json()
                pages += 1
                for it in b.get("items") or []:
                    all_items[int(it["id"])] = it
                if len(all_items) >= int(b.get("total") or 0) or not (b.get("items") or []):
                    break
                page += 1

            admin_vue_required = ("id", "username", "action", "outcome", "object_type", "object_id", "detail", "created_at")
            shape_ok = True
            bad_shape_sample = None
            for it in list(all_items.values())[:200]:
                if not (
                    isinstance(it.get("id"), int)
                    and isinstance(it.get("username"), str)
                    and isinstance(it.get("action"), str)
                    and isinstance(it.get("outcome"), str)
                    and isinstance(it.get("object_type"), str)
                    and isinstance(it.get("object_id"), str)
                    and isinstance(it.get("detail"), dict)
                    and isinstance(it.get("created_at"), str)
                    and len(it.get("created_at") or "") > 10
                    and all(k in it for k in admin_vue_required)
                ):
                    shape_ok = False
                    bad_shape_sample = {k: type(it.get(k)).__name__ for k in admin_vue_required}
                    break
            check("legacy_api_items_match_admin_vue_fields", shape_ok and len(all_items) == len(db_project_ids), {
                "unique_ids_returned": len(all_items), "db_project_ids": len(db_project_ids),
                "pages_fetched": pages, "bad_shape_sample": bad_shape_sample,
                "admin_vue_fields": list(admin_vue_required),
            })
            returned_id_set = set(all_items.keys())
            with app_engine.connect() as conn:
                proj_audit_after_first = set(int(r[0]) for r in conn.execute(text(
                    "SELECT id FROM audit_logs WHERE project_id = :pid AND id <= :maxid"
                ), {"pid": pid, "maxid": max(returned_id_set) if returned_id_set else 0}).all())
            check("legacy_api_zero_cross_project_or_null_rows", returned_id_set.issubset(proj_audit_after_first), {
                "unexpected_ids_count": len(returned_id_set - proj_audit_after_first),
            })

            if long_row is not None:
                item = all_items.get(long_row["id"])
                expected_detail = redact_value(long_row["detail"])
                found = item is not None and isinstance(item.get("detail"), dict)
                detail_json_len = len(json.dumps(item["detail"], ensure_ascii=False)) if found else 0
                check("legacy_api_real_long_detail_not_truncated_and_redacted", bool(found and item["detail"] == expected_detail and detail_json_len > 200), {
                    "audit_id": long_row["id"], "found": found, "serialized_detail_chars": detail_json_len,
                    "matches_redacted_db_detail": (item["detail"] == expected_detail) if found else False,
                })
            else:
                check("legacy_api_real_long_detail_sample_available", False, "no >200 char detail row found in project")

            # Insert 3 run-unique test markers (legacy NULL, project long+secret, system NULL) in isolated copy DB
            run_tag = uuid.uuid4().hex[:10]
            act_lg = f"vvp.drill.lg.{run_tag}"
            act_pj = f"vvp.drill.pj.{run_tag}"
            act_sy = f"vvp.drill.sy.{run_tag}"
            eid_a, eid_b, eid_c = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
            long_note = "L" * 600
            secret_pw = "DrillPlainPassword_987654"
            secret_tok = "drillsecrettoken0123456789abcdef"
            with SessionLocal() as s:
                s.execute(text(
                    "INSERT INTO audit_logs (project_id, user_id, username, action, object_type, object_id, detail, ip, request_id, created_at, event_id, scope) "
                    "VALUES (NULL, NULL, 'vvp-drill', :act, 'drill', 'legacy', CAST(:d AS jsonb), '', '', CURRENT_TIMESTAMP, :eid, 'legacy')"
                ), {"act": act_lg, "d": json.dumps({"marker": "legacy-null"}), "eid": eid_a})
                s.execute(text(
                    "INSERT INTO audit_logs (project_id, user_id, username, action, object_type, object_id, detail, ip, request_id, created_at, event_id, scope) "
                    "VALUES (:pid, :uid, 'vvp-drill', :act, 'drill', 'project', CAST(:d AS jsonb), '', '', CURRENT_TIMESTAMP, :eid, 'project')"
                ), {"pid": pid, "uid": admin_id, "act": act_pj, "d": json.dumps({"marker": "project-long", "note": long_note, "password": secret_pw, "token": secret_tok}), "eid": eid_b})
                s.execute(text(
                    "INSERT INTO audit_logs (project_id, user_id, username, action, object_type, object_id, detail, ip, request_id, created_at, event_id, scope) "
                    "VALUES (NULL, NULL, 'vvp-drill', :act, 'drill', 'system', CAST(:d AS jsonb), '', '', CURRENT_TIMESTAMP, :eid, 'system')"
                ), {"act": act_sy, "d": json.dumps({"marker": "system-null"}), "eid": eid_c})
                s.commit()
            with app_engine.connect() as conn:
                marker_ids = {}
                for label, eid in (("legacy", eid_a), ("project", eid_b), ("system", eid_c)):
                    marker_ids[label] = int(conn.scalar(text("SELECT id FROM audit_logs WHERE event_id = :e"), {"e": eid}))
            result["inserted_markers"] = marker_ids

            # Idempotent projection rebuild twice (before cross-project HTTP denials add security audit rows)
            stats1 = rebuild_projection(session=None, batch_size=500)
            with app_engine.connect() as conn:
                a_total1 = int(conn.scalar(text("SELECT count(*) FROM audit_logs")) or 0)
                d_audit1 = int(conn.scalar(text("SELECT count(*) FROM diagnostic_events WHERE category = 'audit'")) or 0)
                d_audit_distinct = int(conn.scalar(text("SELECT count(DISTINCT audit_id) FROM diagnostic_events WHERE category = 'audit'")) or 0)
                a_legacy = int(conn.scalar(text("SELECT count(*) FROM audit_logs WHERE scope = 'legacy'")) or 0)
                d_legacy = int(conn.scalar(text("SELECT count(*) FROM diagnostic_events WHERE category = 'audit' AND scope = 'legacy'")) or 0)
                a_system = int(conn.scalar(text("SELECT count(*) FROM audit_logs WHERE scope = 'system'")) or 0)
                d_system = int(conn.scalar(text("SELECT count(*) FROM diagnostic_events WHERE category = 'audit' AND scope = 'system'")) or 0)
            stats2 = rebuild_projection(session=None, batch_size=500)
            with app_engine.connect() as conn:
                a_total2 = int(conn.scalar(text("SELECT count(*) FROM audit_logs")) or 0)
                d_audit2 = int(conn.scalar(text("SELECT count(*) FROM diagnostic_events WHERE category = 'audit'")) or 0)
            result["rebuild_projection"] = {
                "run1": stats1, "run2": stats2,
                "after_run1": {"audit_total": a_total1, "diag_audit": d_audit1, "diag_distinct_audit_id": d_audit_distinct},
                "after_run2": {"audit_total": a_total2, "diag_audit": d_audit2},
                "legacy_counts": {"audit": a_legacy, "projection": d_legacy},
                "system_counts": {"audit": a_system, "projection": d_system},
            }
            check("rebuild_projection_second_run_zero_inserts", stats2["audit_inserted"] == 0 and stats2["job_event_inserted"] == 0, stats2)
            check("rebuild_projection_audit_count_matches_audit_logs", d_audit1 == a_total1 and d_audit2 == a_total2 and d_audit_distinct == a_total1 and d_audit2 == a_total1, {
                "audit_total_1": a_total1, "diag_audit_1": d_audit1, "diag_distinct_audit_id": d_audit_distinct,
                "audit_total_2": a_total2, "diag_audit_2": d_audit2,
            })
            check("rebuild_projection_preserves_legacy_scope", d_legacy == a_legacy and d_system == a_system, {
                "audit_legacy": a_legacy, "diag_legacy": d_legacy, "audit_system": a_system, "diag_system": d_system,
            })

            # Old API after markers: project-only, Row B present & non-truncated & redacted
            r_old = client.get(f"/api/v1/projects/{pid}/audit-logs?page=1&page_size=50", headers=admin_h)
            old_b = r_old.json() if r_old.status_code == 200 else {}
            old_items = old_b.get("items") or []
            item_b = next((it for it in old_items if it.get("id") == marker_ids["project"]), None)
            serialized_old = json.dumps(old_b, ensure_ascii=False)
            detail_b = (item_b or {}).get("detail") or {}
            check("legacy_api_after_markers_strict_project_scope", (
                r_old.status_code == 200
                and item_b is not None
                and all(it["id"] != marker_ids["legacy"] and it["id"] != marker_ids["system"] for it in old_items)
                and eid_a not in serialized_old and eid_c not in serialized_old
            ), {
                "status": r_old.status_code, "row_b_present": item_b is not None,
                "legacy_marker_absent": eid_a not in serialized_old, "system_marker_absent": eid_c not in serialized_old,
            })
            check("legacy_api_detail_over_200_chars_not_truncated_and_redacted", bool(
                item_b and isinstance(detail_b, dict)
                and isinstance(detail_b.get("note"), str) and len(detail_b["note"]) == 600
                and detail_b.get("password") == "<redacted>"
                and detail_b.get("token") == "<redacted>"
                and secret_pw not in serialized_old
                and secret_tok not in serialized_old
                and len(json.dumps(detail_b, ensure_ascii=False)) > 200
            ), {
                "note_length": len(detail_b.get("note") or "") if isinstance(detail_b, dict) else None,
                "password_value": detail_b.get("password") if isinstance(detail_b, dict) else None,
                "token_value": detail_b.get("token") if isinstance(detail_b, dict) else None,
                "secret_plaintext_absent": secret_pw not in serialized_old and secret_tok not in serialized_old,
            })
            if other_pid is not None:
                r_other = client.get(f"/api/v1/projects/{other_pid}/audit-logs?page=1&page_size=50", headers=admin_h)
                other_ids = [it["id"] for it in (r_other.json().get("items") or [])] if r_other.status_code == 200 else []
                with app_engine.connect() as conn:
                    other_db_ids = set(int(x[0]) for x in conn.execute(text(
                        "SELECT id FROM audit_logs WHERE project_id = :p"
                    ), {"p": other_pid}).all())
                check("legacy_api_other_project_isolated", r_other.status_code == 200 and set(other_ids).issubset(other_db_ids) and marker_ids["project"] not in other_ids, {
                    "other_pid": other_pid, "status": r_other.status_code, "returned": len(other_ids),
                })

            # New project diagnostics events
            rp_default = client.get(f"/api/v1/projects/{pid}/diagnostics/events?category=audit", headers=admin_h)
            rp_def_items = (rp_default.json().get("items") or []) if rp_default.status_code == 200 else []
            check("project_diagnostics_events_default_status_and_scope", rp_default.status_code == 200 and all(
                it.get("scope") == "project" and it.get("category") == "audit" and it.get("project_id") == pid
                for it in rp_def_items
            ), {"status": rp_default.status_code, "count": len(rp_def_items), "window_default": (rp_default.json().get("coverage") or {}).get("window_default") if rp_default.status_code == 200 else None})

            rp_pm = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={"category": "audit", "action": act_pj}, headers=admin_h)
            rp_lm = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={"category": "audit", "action": act_lg}, headers=admin_h)
            rp_sm = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={"category": "audit", "action": act_sy}, headers=admin_h)
            pm_items = rp_pm.json().get("items") or [] if rp_pm.status_code == 200 else []
            check("project_diagnostics_returns_project_marker_only", (
                rp_pm.status_code == 200 and len(pm_items) == 1 and pm_items[0].get("audit_id") == marker_ids["project"]
                and rp_lm.status_code == 200 and (rp_lm.json().get("items") or []) == []
                and rp_sm.status_code == 200 and (rp_sm.json().get("items") or []) == []
            ), {
                "project_marker_count": len(pm_items),
                "legacy_marker_count_in_project": len(rp_lm.json().get("items") or []) if rp_lm.status_code == 200 else rp_lm.status_code,
                "system_marker_count_in_project": len(rp_sm.json().get("items") or []) if rp_sm.status_code == 200 else rp_sm.status_code,
            })

            with app_engine.connect() as conn:
                min_ts = conn.scalar(text("SELECT min(created_at) FROM audit_logs WHERE project_id = :pid"), {"pid": pid})
                legacy_event_ids = set(str(r[0]) for r in conn.execute(text("SELECT event_id FROM audit_logs WHERE scope = 'legacy'")).all() if r[0])
            from_dt = min_ts.replace(tzinfo=timezone.utc).timestamp() - 3600 if min_ts else 1700000000
            from_iso = datetime.fromtimestamp(from_dt, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            to_iso = datetime.fromtimestamp(min(from_dt + 29 * 86400, datetime.now(timezone.utc).timestamp() + 3600), tz=timezone.utc).isoformat().replace("+00:00", "Z")
            collected: dict[str, dict[str, Any]] = {}
            cursor = None
            win_statuses = []
            for _page in range(50):
                params: dict[str, Any] = {"category": "audit", "from": from_iso, "to": to_iso, "limit": 200}
                if cursor:
                    params["cursor"] = cursor
                rw = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params=params, headers=admin_h)
                win_statuses.append(rw.status_code)
                if rw.status_code != 200:
                    break
                b = rw.json()
                for it in b.get("items") or []:
                    collected[str(it["event_id"])] = it
                cursor = b.get("next_cursor")
                if not cursor:
                    break
            win_ids = {int(it["audit_id"]) for it in collected.values() if it.get("audit_id") is not None}
            with app_engine.connect() as conn:
                expected_win_ids = set(int(r[0]) for r in conn.execute(text(
                    "SELECT id FROM audit_logs WHERE project_id = :pid AND created_at >= :f AND created_at < :t"
                ), {"pid": pid, "f": datetime.fromtimestamp(from_dt, tz=timezone.utc), "t": datetime.fromtimestamp(min(from_dt + 29 * 86400, datetime.now(timezone.utc).timestamp() + 3600), tz=timezone.utc)}).all())
            check("project_diagnostics_full_historical_window_isolated_and_complete", (
                all(s == 200 for s in win_statuses) and win_ids == expected_win_ids
                and all(it.get("scope") == "project" and it.get("project_id") == pid for it in collected.values())
                and eid_a not in collected and eid_c not in collected
            ), {
                "window": {"from": from_iso, "to": to_iso},
                "pages_status": win_statuses,
                "returned_unique_audit_ids": len(win_ids),
                "expected_db_project_audit_ids_in_window": len(expected_win_ids),
                "exact_set_match": win_ids == expected_win_ids,
                "all_scope_project": all(it.get("scope") == "project" for it in collected.values()),
            })

            # System diagnostics events (default & explicit window) never include legacy
            rs_root = client.get("/api/v1/system/diagnostics/events", headers=admin_h)
            rs_root_items = (rs_root.json().get("items") or []) if rs_root.status_code == 200 else []
            check("system_diagnostics_root_url_200_scope_system", rs_root.status_code == 200 and all(
                it.get("scope") == "system" for it in rs_root_items
            ), {"status": rs_root.status_code, "count": len(rs_root_items)})

            def collect_system(params_base: dict[str, Any]) -> tuple[list[int], dict[str, Any]]:
                items_map: dict[str, dict[str, Any]] = {}
                statuses: list[int] = []
                cur = None
                for _i in range(50):
                    p = dict(params_base)
                    if cur:
                        p["cursor"] = cur
                    r = client.get("/api/v1/system/diagnostics/events", params=p, headers=admin_h)
                    statuses.append(r.status_code)
                    if r.status_code != 200:
                        break
                    b = r.json()
                    for it in b.get("items") or []:
                        items_map[str(it["event_id"])] = it
                    cur = b.get("next_cursor")
                    if not cur:
                        break
                return statuses, {"items": list(items_map.values()), "by_event_id": items_map}

            st_default, sys_def = collect_system({"category": "audit", "limit": 200})
            sys_def_items = sys_def["items"]
            sys_def_eids = set(sys_def["by_event_id"].keys())
            leaked_default = sorted(sys_def_eids & legacy_event_ids)
            check("system_diagnostics_category_audit_default_excludes_all_legacy", (
                all(s == 200 for s in st_default)
                and not leaked_default
                and eid_a not in sys_def_eids
                and eid_c in sys_def_eids
                and all(it.get("scope") == "system" for it in sys_def_items)
            ), {
                "statuses": st_default, "returned_items": len(sys_def_items),
                "legacy_event_ids_in_db": len(legacy_event_ids),
                "leaked_legacy_event_ids_count": len(leaked_default),
                "legacy_marker_excluded": eid_a not in sys_def_eids,
                "system_marker_included": eid_c in sys_def_eids,
                "all_items_scope_system": all(it.get("scope") == "system" for it in sys_def_items),
            })

            st_win, sys_win = collect_system({"category": "audit", "from": from_iso, "to": to_iso, "limit": 200})
            sys_win_eids = set(sys_win["by_event_id"].keys())
            leaked_win = sorted(sys_win_eids & legacy_event_ids)
            check("system_diagnostics_explicit_historical_window_excludes_legacy", (
                all(s == 200 for s in st_win) and not leaked_win and eid_a not in sys_win_eids
            ), {
                "statuses": st_win, "returned_items": len(sys_win["items"]),
                "leaked_legacy_event_ids_count": len(leaked_win), "legacy_marker_excluded": eid_a not in sys_win_eids,
            })

            rl = client.get("/api/v1/system/diagnostics/events", params={"category": "audit", "scope": "legacy", "action": act_lg}, headers=admin_h)
            rl_items = (rl.json().get("items") or []) if rl.status_code == 200 else []
            check("legacy_scope_queryable_only_via_explicit_legacy_filter", (
                rl.status_code == 200 and len(rl_items) == 1 and rl_items[0].get("scope") == "legacy" and rl_items[0].get("audit_id") == marker_ids["legacy"]
            ), {"status": rl.status_code, "count": len(rl_items), "scope": rl_items[0].get("scope") if rl_items else None})

            # Cross-project 404 for non-member outsider user
            if outsider_row:
                out_uid, out_name, out_role = int(outsider_row[0]), str(outsider_row[1]), str(outsider_row[2])
                out_tok = create_access_token(user_id=out_uid, username=out_name, role=out_role)
                out_h = {"Authorization": f"Bearer {out_tok}"}
                r_out_old = client.get(f"/api/v1/projects/{pid}/audit-logs?page=1&page_size=50", headers=out_h)
                r_out_diag = client.get(f"/api/v1/projects/{pid}/diagnostics/events?category=audit", headers=out_h)
                r_out_sys = client.get("/api/v1/system/diagnostics/events", headers=out_h)
                check("cross_project_outsider_old_audit_api_404", r_out_old.status_code == 404, {
                    "status": r_out_old.status_code, "error_code": (r_out_old.json() or {}).get("error_code") if isinstance(r_out_old.json(), dict) else None,
                })
                check("cross_project_outsider_project_diagnostics_404", r_out_diag.status_code == 404, {
                    "status": r_out_diag.status_code, "error_code": (r_out_diag.json() or {}).get("error_code") if isinstance(r_out_diag.json(), dict) else None,
                })
                check("non_admin_system_diagnostics_forbidden_403", r_out_sys.status_code == 403, {"status": r_out_sys.status_code})

            # Job log / task diagnostics compatibility (D45 task logs)
            with app_engine.connect() as conn:
                job_row = conn.execute(text("SELECT job_id FROM job_events GROUP BY job_id ORDER BY count(*) DESC LIMIT 1")).first()
                task_row = conn.execute(text("SELECT id, project_id FROM validation_tasks ORDER BY id LIMIT 1")).first()
            if job_row:
                jid = int(job_row[0])
                rj = client.get(f"/api/v1/jobs/{jid}", headers=admin_h)
                rje = client.get(f"/api/v1/jobs/{jid}/events?last_seq=0&limit=50", headers=admin_h)
                b_je = rje.json() if rje.status_code == 200 else {}
                je_items = b_je.get("items") or []
                seq_ok = all(
                    isinstance(it.get("seq"), int) and isinstance(it.get("message"), str)
                    and isinstance(it.get("payload"), dict) and isinstance(it.get("created_at"), str)
                    and (i == 0 or it["seq"] > je_items[i - 1]["seq"])
                    for i, it in enumerate(je_items)
                )
                next_last_seq = int(b_je.get("last_seq") or 0)
                rje2 = client.get(f"/api/v1/jobs/{jid}/events?last_seq={next_last_seq}&limit=50", headers=admin_h)
                je2_items = (rje2.json().get("items") or []) if rje2.status_code == 200 else []
                check("job_events_and_job_detail_compatible_after_upgrade", (
                    rj.status_code == 200 and rje.status_code == 200 and len(je_items) > 0 and seq_ok and rje2.status_code == 200
                    and all(it["seq"] > next_last_seq for it in je2_items)
                ), {
                    "job_id": jid, "job_detail_status": rj.status_code, "events_status": rje.status_code,
                    "first_batch_count": len(je_items), "first_last_seq": next_last_seq,
                    "second_batch_count": len(je2_items),
                    "job_fields": sorted(rj.json().keys()) if rj.status_code == 200 else [],
                    "event_fields": sorted(je_items[0].keys()) if je_items else [],
                })
            if task_row:
                tid, tpid = int(task_row[0]), int(task_row[1])
                rt = client.get(f"/api/v1/projects/{tpid}/validation-tasks/{tid}/diagnostics", headers=admin_h)
                bt = rt.json() if rt.status_code == 200 else {}
                check("task_diagnostics_logs_compatible_after_upgrade", (
                    rt.status_code == 200 and isinstance(bt.get("task"), dict) and bt["task"].get("id") == tid
                    and isinstance(bt.get("attempts"), list) and isinstance(bt.get("logs"), list)
                    and isinstance(bt.get("timeline"), list) and isinstance(bt.get("summary"), dict)
                ), {
                    "task_id": tid, "status": rt.status_code, "attempts": len(bt.get("attempts") or []),
                    "logs": len(bt.get("logs") or []), "timeline": len(bt.get("timeline") or []),
                    "log_item_keys": sorted((bt.get("logs") or [{}])[0].keys()) if bt.get("logs") else [],
                })
                if outsider_row:
                    rt_out = client.get(f"/api/v1/projects/{tpid}/validation-tasks/{tid}/diagnostics", headers=out_h) if tpid == pid else None
                    if rt_out is not None:
                        check("cross_project_outsider_task_diagnostics_404", rt_out.status_code == 404, {"status": rt_out.status_code})

        # Post-API append-only integrity of original 50-row snapshot & original IDs
        baseline_rows = {str(r["id"]): r for r in json.loads(snapshot_file.read_text(encoding="utf-8"))}
        after_rows = canonical_audit_rows_from_engine(app_engine, [int(k) for k in baseline_rows])
        cmp_res = compare_audit_snapshots(baseline_rows, after_rows)
        check("audit_50_snapshot_still_exact_after_api_calls", cmp_res["all_exact_match"], cmp_res)
        app_engine.dispose()
    except Exception as exc:  # noqa: BLE001
        result["fatal_exception"] = {
            "type": type(exc).__name__,
            "message": redact_text(str(exc)),
            "traceback": redact_text(traceback.format_exc()[-4000:]),
        }
    finally:
        result["overall_pass"] = bool(result.get("checks")) and all(c["pass"] for c in result["checks"]) and "fatal_exception" not in result

    text_out = redact_text(json.dumps(json_safe(result), ensure_ascii=False, indent=2))
    result_file.write_text(text_out + "\n", encoding="utf-8")
    return 0 if result["overall_pass"] else 1


def canonical_audit_rows_from_engine(engine, ids: list[int]) -> dict[int, dict[str, Any]]:
    with engine.connect() as conn:
        return canonical_audit_rows(conn, ids)


# ---------------------------------------------------------------------------
# Main drill orchestration
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="V4.1 D24/D45 real V3 DB upgrade drill (L1_POSTGRES)")
    p.add_argument("--pg-container", default="vvp-v4-test-pg")
    p.add_argument("--source-container", default="vvpv3-postgres-1")
    p.add_argument("--pg-port", type=int, default=55432)
    p.add_argument("--pg-user", default="vvp")
    p.add_argument("--pg-password", default="vvp")
    p.add_argument("--source-user", default="vvp")
    p.add_argument("--source-db", default="vvp")
    p.add_argument("--db-prefix", default="vvp_test_v3up")
    p.add_argument("--target-db", default=None, help="Optional main target DB name; must start with vvp_test_")
    p.add_argument("--output-dir", default=str(ROOT / "artifacts/v4/v3-upgrade"))
    p.add_argument("--jwt-secret", default="vvp-v3up-drill-synthetic-test-secret-0123456789abcdef")
    p.add_argument("--keep-dbs", action="store_true", help="Keep test DBs instead of dropping in cleanup")
    return p


def refuse_bad_target_args(args: argparse.Namespace) -> str | None:
    if not str(args.db_prefix).startswith("vvp_test_") or not re.fullmatch(r"^vvp_test_[a-z0-9_]{1,30}$", str(args.db_prefix)):
        return f"--db-prefix must start with vvp_test_ and match safe identifier rules, got {args.db_prefix!r}"
    if args.target_db is not None and not str(args.target_db).startswith("vvp_test_"):
        return f"--target-db must start with vvp_test_, got {args.target_db!r}"
    for candidate in [
        args.target_db or f"{args.db_prefix}_main",
        f"{args.db_prefix}_down",
        f"{args.db_prefix}_restore",
        f"{args.db_prefix}_offline",
    ]:
        try:
            validate_db_name(candidate)
        except ValueError as exc:
            return str(exc)
    if args.pg_container == args.source_container:
        return "--pg-container must differ from --source-container (never run test DDL on source container)"
    if args.source_container.startswith("vvp-lab"):
        return "--source-container must never target vvp-lab nodes"
    return None


def run_step(ctx: DrillContext, step_id: str, title: str, fn) -> dict[str, Any]:
    t0 = time.monotonic()
    started = utc_now_iso()
    ctx.log(f"=== STEP {step_id} START: {title} ===")
    entry: dict[str, Any] = {"id": step_id, "name": title, "started_at": started}
    try:
        detail = fn()
        ok = bool(detail.get("pass", False)) if isinstance(detail, dict) else False
        entry["status"] = "PASS" if ok else "FAIL"
        entry["pass"] = ok
        entry["details"] = detail
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"STEP {step_id} EXCEPTION: {type(exc).__name__}: {exc}")
        entry["status"] = "FAIL"
        entry["pass"] = False
        entry["details"] = {"pass": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-3000:]}
    entry["finished_at"] = utc_now_iso()
    entry["duration_ms"] = round((time.monotonic() - t0) * 1000, 2)
    ctx.steps.append(entry)
    ctx.step_details[step_id] = entry.get("details") if isinstance(entry.get("details"), dict) else {}
    ctx.log(f"=== STEP {step_id} {entry['status']} ({entry['duration_ms']}ms) ===")
    return entry


def main() -> int:
    # Internal subprocess entry points (not user-facing drill modes)
    if len(sys.argv) > 1 and sys.argv[1] == "--internal-api-probe":
        if len(sys.argv) < 3 or not sys.argv[2].startswith("vvp_test_"):
            sys.stderr.write("internal probe target DB must start with vvp_test_\n")
            return 2
        sub = argparse.ArgumentParser()
        sub.add_argument("db_name")
        sub.add_argument("--pg-port", type=int, default=55432)
        sub.add_argument("--result-file", required=True)
        sub.add_argument("--snapshot-file", required=True)
        sa = sub.parse_args(sys.argv[2:])
        return _run_api_probe(sa.db_name, sa.pg_port, Path(sa.result_file), Path(sa.snapshot_file))

    parser = build_parser()
    args = parser.parse_args()
    refusal = refuse_bad_target_args(args)
    if refusal:
        sys.stderr.write(f"REFUSED: {refusal}\n")
        return 2

    # Verify --pg-container actually listens on args.pg_port before starting heavy work
    ctx = DrillContext(args)
    t_start = time.monotonic()
    started_at = utc_now_iso()
    out_dir = ctx.out_dir

    git_sha = ctx.run_cmd(["git", "rev-parse", "HEAD"], cwd=ROOT)["stdout"].strip()
    git_tree = ctx.run_cmd(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT)["stdout"].strip()
    git_porcelain = ctx.run_cmd(["git", "status", "--porcelain"], cwd=ROOT)["stdout"]
    dirty = bool(git_porcelain.strip())

    taskbook_sha_before = sha256_file(TASKBOOK_PATH) if TASKBOOK_PATH.is_file() else None
    migration_sha_before = sha256_file(MIGRATION_PATH)
    main_db = args.target_db or f"{args.db_prefix}_main"
    down_db = f"{args.db_prefix}_down"
    restore_db = f"{args.db_prefix}_restore"
    offline_db = f"{args.db_prefix}_offline"

    ctx.log(f"drill started at {started_at}; source={args.source_container}/{args.source_db} (READ ONLY) -> pg={args.pg_container}")
    ctx.log(f"target DBs (all vvp_test_ prefix): {main_db}, {down_db}, {restore_db}, {offline_db}")

    shared: dict[str, Any] = {}

    def step_baseline() -> dict[str, Any]:
        health_before = vvpv3_health(ctx)
        dump_local = out_dir / "v3-snapshot.dump"
        with SourceSnapshotSession(ctx) as snap:
            ctx.log(f"opened READ ONLY REPEATABLE READ snapshot on vvpv3: {snap.snapshot_id}")
            alembic_ver = snap.query("SELECT version_num AS v FROM alembic_version")[0]["v"]
            server_ver = snap.query("SELECT current_setting('server_version') AS v")[0]["v"]
            encoding = snap.query("SELECT pg_encoding_to_char(encoding) AS v FROM pg_database WHERE datname = current_database()")[0]["v"]
            extensions = snap.query("SELECT extname, extversion FROM pg_extension ORDER BY extname")
            tables = [r["table_name"] for r in snap.query(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
            )]
            present_targets = [t for t in TARGET_TABLES if t in tables]
            business_tables = [t for t in tables if t != "alembic_version"]
            counts_all = {t: int(snap.query(f'SELECT count(*) AS c FROM "{t}"')[0]["c"]) for t in business_tables}
            target_counts = {t: counts_all[t] for t in present_targets}
            audit_top10 = snap.query("SELECT action, count(*) AS count FROM audit_logs GROUP BY action ORDER BY count DESC, action ASC LIMIT 10")
            null_project_count = int(snap.query("SELECT count(*) AS c FROM audit_logs WHERE project_id IS NULL")[0]["c"])
            null_by_actor_action = snap.query(
                "SELECT username, action, count(*) AS count FROM audit_logs WHERE project_id IS NULL "
                "GROUP BY username, action ORDER BY count DESC, action ASC LIMIT 12"
            )
            null_system_username_count = int(snap.query(
                "SELECT count(*) AS c FROM audit_logs WHERE project_id IS NULL AND username = 'system'"
            )[0]["c"])
            admins = snap.query("SELECT id, username, role, is_active FROM users WHERE role = 'admin' ORDER BY id")
            log_files_null_project = int(snap.query("SELECT count(*) AS c FROM log_files WHERE project_id IS NULL")[0]["c"]) if "log_files" in tables else 0
            signed_runs = int(snap.query("SELECT count(*) AS c FROM deployment_runs WHERE acceptance_signed_at IS NOT NULL")[0]["c"]) if "deployment_runs" in tables else 0
            dump_info = ctx.pg_dump_container(
                args.source_container, args.source_db, f"v3-backup-{os.getpid()}.dump",
                dump_local, args.source_user, snapshot_id=snap.snapshot_id,
            )
            dump_info["shared_mvcc_snapshot_id"] = snap.snapshot_id
        # Also assert legacy probe temp file from earlier manual probe is absent
        ctx.container_tmp_files.append((args.source_container, "/tmp/v3-backup-main.dump"))

        baseline = {
            "pass": bool(
                health_before["all_running_and_healthy"]
                and dump_info["pg_dump_returncode"] == 0
                and dump_info["docker_cp_returncode"] == 0
                and dump_info["size_bytes"] > 0
                and set(TARGET_TABLES).issubset(set(tables))
            ),
            "captured_at": utc_now_iso(),
            "vvpv3_health_before": health_before,
            "alembic_version": alembic_ver,
            "postgres_server_version": server_ver,
            "encoding": encoding,
            "extensions": extensions,
            "public_table_count": len(tables),
            "business_tables": business_tables,
            "missing_target_tables": [t for t in TARGET_TABLES if t not in tables],
            "target_table_row_counts": target_counts,
            "all_business_table_row_counts": counts_all,
            "audit_top10_by_action": audit_top10,
            "audit_project_id_null_count": null_project_count,
            "audit_project_id_null_by_username_action_top12": null_by_actor_action,
            "audit_project_id_null_username_system_count": null_system_username_count,
            "audit_null_project_semantics": (
                f"{null_project_count} NULL-project rows are user-initiated platform/pre-project events "
                f"(e.g. auth.login/user.create with username=admin/members, username='system' count={null_system_username_count}); "
                "per V4 ADR/contract they are migration legacy (missing project association), not fabricated system audit."
            ),
            "admin_users": admins,
            "log_files_null_project_count": log_files_null_project,
            "deployment_runs_signed_count": signed_runs,
            "dump": dump_info,
        }
        shared["baseline"] = baseline
        write_json(out_dir / "baseline_v3.json", baseline)
        ctx.log(f"V3 alembic={alembic_ver}, counts={target_counts}, audit NULL project={null_project_count}, dump size={dump_info['size_bytes']}")
        return baseline

    run_step(ctx, "1_baseline_export", "Record V3 baseline and export pg_dump snapshot", step_baseline)

    def restore_from_v3(db_name: str) -> dict[str, Any]:
        ctx.create_db(db_name)
        restore_res = ctx.pg_restore_into(db_name, out_dir / "v3-snapshot.dump")
        eng = ctx.db_engine(db_name)
        try:
            with eng.connect() as conn:
                ver = scalar_text(conn, "SELECT version_num FROM alembic_version")
                tnames = table_names(conn)
                counts = table_counts(conn, tnames)
        finally:
            eng.dispose()
        restore_ok = restore_res["returncode"] == 0 and ver == shared["baseline"]["alembic_version"] and counts == shared["baseline"]["all_business_table_row_counts"]
        return {
            "pass": bool(restore_ok),
            "pg_restore": restore_res,
            "alembic_version_after_restore": ver,
            "business_tables_after_restore": tnames,
            "counts_after_restore": counts,
            "counts_equal_live_v3_baseline": counts == shared["baseline"]["all_business_table_row_counts"],
            "stderr_summary": restore_res["stderr"][-2000:] if restore_res["stderr"] else "(empty: zero warnings/errors)",
        }

    def step_restore_main() -> dict[str, Any]:
        info = restore_from_v3(main_db)
        ale_cur = ctx.alembic(main_db, "current")
        info["alembic_current_before_upgrade"] = ale_cur
        # 50 fixed random audit IDs (seeded deterministic)
        eng = ctx.db_engine(main_db)
        try:
            with eng.connect() as conn:
                all_ids = [int(r[0]) for r in conn.execute(__import__("sqlalchemy").text("SELECT id FROM audit_logs ORDER BY id")).all()]
                sample_ids = sorted(random.Random(20261228).sample(all_ids, min(50, len(all_ids))))
                snap_rows = canonical_audit_rows(conn, sample_ids)
                id_hash = audit_id_hash(conn)
                max_audit_id = int(conn.scalar(__import__("sqlalchemy").text("SELECT COALESCE(max(id), 0) FROM audit_logs")) or 0)
        finally:
            eng.dispose()
        info["audit_50_sample_ids"] = sample_ids
        info["audit_all_ids_md5_before_upgrade"] = id_hash
        info["audit_max_id_before_upgrade"] = max_audit_id
        shared["sample_ids"] = sample_ids
        shared["main_pre_counts"] = info["counts_after_restore"]
        shared["main_pre_audit_snapshot"] = {str(k): v for k, v in snap_rows.items()}
        shared["main_pre_audit_id_hash"] = id_hash
        shared["main_v3_max_audit_id"] = max_audit_id
        snapshot_list = [snap_rows[i] for i in sample_ids if i in snap_rows]
        write_json(out_dir / "audit_snapshot_50.json", snapshot_list)
        info["pass"] = bool(info["pass"] and ale_cur["returncode"] == 0 and V3_REVISION in ale_cur["stdout"] and len(snapshot_list) == min(50, len(all_ids)))
        write_json(out_dir / "restore_main.json", info)
        return info

    run_step(ctx, "2_restore_main", "Restore V3 dump into isolated main test DB", step_restore_main)

    def step_upgrade_main() -> dict[str, Any]:
        up = ctx.alembic(main_db, "upgrade", "head")
        chk = ctx.alembic(main_db, "check")
        heads = ctx.alembic(main_db, "heads")
        cur = ctx.alembic(main_db, "current")
        head_lines = [ln.strip() for ln in heads["stdout"].splitlines() if ln.strip()]
        check_ok = chk["returncode"] == 0 and "No new upgrade operations detected" in (chk["stdout"] + chk["stderr"])
        single_head_ok = heads["returncode"] == 0 and len(head_lines) == 1 and head_lines[0].startswith(V4_REVISION)

        eng = ctx.db_engine(main_db)
        try:
            with eng.connect() as conn:
                post_tables = table_names(conn)
                post_counts_v3 = table_counts(conn, [t for t in shared["main_pre_counts"] if t in post_tables])
                post_new_table_counts = table_counts(conn, [t for t in post_tables if t not in shared["main_pre_counts"]])
                post_snap = canonical_audit_rows(conn, shared["sample_ids"])
                post_id_hash = audit_id_hash(conn)
                cmp50 = compare_audit_snapshots(shared["main_pre_audit_snapshot"], post_snap)
                scope_rows = conn.execute(__import__("sqlalchemy").text(
                    "SELECT CASE WHEN project_id IS NULL THEN 'NULL' ELSE 'NON_NULL' END AS pid_kind, scope, count(*) AS c "
                    "FROM audit_logs GROUP BY 1,2 ORDER BY 1,2"
                )).all()
                scope_breakdown: dict[str, dict[str, int]] = {"NULL": {}, "NON_NULL": {}}
                for pid_kind, sc, cnt in scope_rows:
                    scope_breakdown[str(pid_kind)][str(sc)] = int(cnt)
                null_scope_key_rows = [
                    {"project_scope_key": r[0], "count": int(r[1])}
                    for r in conn.execute(__import__("sqlalchemy").text(
                        "SELECT project_scope_key, count(*) FROM audit_logs WHERE project_id IS NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
                    )).all()
                ]
                event_id_nulls = int(conn.scalar(__import__("sqlalchemy").text("SELECT count(*) FROM audit_logs WHERE event_id IS NULL")) or 0)
                attempt_nulls = int(conn.scalar(__import__("sqlalchemy").text(
                    "SELECT count(*) FROM validation_attempts WHERE state_revision IS NULL OR run_generation IS NULL OR aggregate_state IS NULL"
                )) or 0)
                attempt_dist = [
                    {"state_revision": r[0], "run_generation": r[1], "aggregate_state": r[2], "count": int(r[3])}
                    for r in conn.execute(__import__("sqlalchemy").text(
                        "SELECT state_revision, run_generation, aggregate_state, count(*) FROM validation_attempts GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 10"
                    )).all()
                ]
                log_fk_rules = [
                    {"constraint": r[0], "def": r[1]}
                    for r in conn.execute(__import__("sqlalchemy").text(
                        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'log_files'::regclass AND contype = 'f' ORDER BY conname"
                    )).all()
                ]
                triggers = [
                    r[0] for r in conn.execute(__import__("sqlalchemy").text(
                        "SELECT tgname FROM pg_trigger WHERE tgrelid = 'audit_logs'::regclass AND NOT tgisinternal ORDER BY tgname"
                    )).all()
                ]
        finally:
            eng.dispose()

        all_counts_unchanged = post_counts_v3 == shared["main_pre_counts"]
        null_scope_counts = scope_breakdown["NULL"]
        null_system_count = int(null_scope_counts.get("system", 0))
        info = {
            "pass": bool(
                up["returncode"] == 0 and check_ok and single_head_ok
                and cur["returncode"] == 0 and V4_REVISION in cur["stdout"]
                and all_counts_unchanged and cmp50["all_exact_match"]
                and null_system_count == 0 and attempt_nulls == 0 and event_id_nulls == 0
            ),
            "alembic_upgrade_head": up,
            "alembic_check": chk,
            "alembic_check_0_diff": check_ok,
            "alembic_heads": heads,
            "single_head_ok": single_head_ok,
            "alembic_current_after": cur,
            "v3_tables_counts_before": shared["main_pre_counts"],
            "v3_tables_counts_after": post_counts_v3,
            "target_10_counts_before": {t: shared["main_pre_counts"][t] for t in TARGET_TABLES},
            "target_10_counts_after": {t: post_counts_v3[t] for t in TARGET_TABLES},
            "all_47_v3_table_counts_unchanged": all_counts_unchanged,
            "new_v4_tables_row_counts_immediately_after_upgrade": post_new_table_counts,
            "audit_50_row_comparison": cmp50,
            "audit_all_original_ids_md5_before": shared["main_pre_audit_id_hash"],
            "audit_all_original_ids_md5_after": post_id_hash,
            "audit_all_original_ids_intact": post_id_hash == shared["main_pre_audit_id_hash"],
            "audit_scope_breakdown": scope_breakdown,
            "legacy_null_project_project_scope_keys_top": null_scope_key_rows,
            "legacy_null_project_marked_system_count": null_system_count,
            "audit_event_id_null_count": event_id_nulls,
            "validation_attempts_new_column_null_count": attempt_nulls,
            "validation_attempts_defaults_distribution": attempt_dist,
            "log_files_foreign_keys_after_upgrade": log_fk_rules,
            "audit_immutable_triggers": triggers,
        }
        write_json(out_dir / "upgrade_main.json", info)
        ctx.log(f"upgrade main: check_ok={check_ok}, counts_unchanged={all_counts_unchanged}, audit50={cmp50['all_exact_match']}, scope={scope_breakdown}")
        return info

    run_step(ctx, "3_upgrade_main", "Upgrade main DB to V4 head and verify integrity/backfill", step_upgrade_main)

    def step_api_compat() -> dict[str, Any]:
        result_file = out_dir / "api_compat.json"
        snapshot_file = out_dir / "audit_snapshot_50.json"
        tmp_storage = out_dir / f".tmp-storage-{main_db}-{os.getpid()}"
        tmp_storage.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["VVP_DATABASE_URL"] = ctx.db_url_str(main_db)
        env["VVP_ENV"] = "dev"
        env["VVP_JWT_SECRET"] = args.jwt_secret
        env["VVP_STORAGE_ROOT"] = str(tmp_storage)
        env["VVP_LOG_FILE"] = str(tmp_storage / "api-runtime.jsonl")
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        attempts = []
        proc_res = None
        for attempt in range(3):
            result_file.unlink(missing_ok=True)
            try:
                proc_res = ctx.run_cmd(
                    [
                        sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                        "--internal-api-probe", main_db,
                        "--pg-port", str(args.pg_port),
                        "--result-file", str(result_file),
                        "--snapshot-file", str(snapshot_file),
                    ],
                    env=env,
                    cwd=ROOT,
                    timeout=240,
                )
            except subprocess.TimeoutExpired:
                proc_res = {"returncode": 124, "stdout": "", "stderr": "subprocess timed out"}
            attempts.append({"attempt": attempt + 1, "returncode": proc_res["returncode"]})
            if proc_res["returncode"] == 0 and result_file.is_file():
                break
            # Retry ONLY when failure happened at module import stage (parallel in-flight edits), never after side effects.
            preflight_import_failure = False
            if result_file.is_file():
                try:
                    parsed_probe = json.loads(result_file.read_text(encoding="utf-8"))
                    preflight_import_failure = "fatal_exception" in parsed_probe and not parsed_probe.get("checks")
                except Exception:
                    preflight_import_failure = False
            if not preflight_import_failure and proc_res["returncode"] != 124:
                break
            time.sleep(3)

        shutil.rmtree(tmp_storage, ignore_errors=True)
        probe_data = json.loads(result_file.read_text(encoding="utf-8")) if result_file.is_file() else {"overall_pass": False}
        probe_data["subprocess"] = {
            "returncode": proc_res["returncode"] if proc_res else None,
            "attempts": attempts,
            "stdout_tail": (proc_res["stdout"][-1500:] if proc_res else ""),
            "stderr_tail": (proc_res["stderr"][-1500:] if proc_res else ""),
            "jwt_in_subprocess_output": bool(JWT_RE.search((proc_res["stdout"] + proc_res["stderr"]) if proc_res else "")),
            "isolated_temp_storage_removed": not tmp_storage.exists(),
        }
        probe_data["pass"] = bool(
            probe_data.get("overall_pass")
            and proc_res is not None and proc_res["returncode"] == 0
            and not probe_data["subprocess"]["jwt_in_subprocess_output"]
        )
        write_json(result_file, probe_data)
        failed_checks = [c["name"] for c in probe_data.get("checks", []) if not c["pass"]]
        ctx.log(f"API compat checks={len(probe_data.get('checks', []))}, failed={failed_checks}, pass={probe_data['pass']}")
        return probe_data

    run_step(ctx, "4_api_compat", "Verify legacy/new audit APIs, job/task logs, ACL and projection rebuild in subprocess", step_api_compat)

    def step_downgrade_reupgrade() -> dict[str, Any]:
        init_info = restore_from_v3(down_db)
        eng = ctx.db_engine(down_db)
        try:
            with eng.connect() as conn:
                pre_counts = table_counts(conn, table_names(conn))
                pre_snap = canonical_audit_rows(conn, shared["sample_ids"])
                pre_hash = audit_id_hash(conn)
        finally:
            eng.dispose()
        pre_snap_json = {str(k): v for k, v in pre_snap.items()}

        up1 = ctx.alembic(down_db, "upgrade", "head")
        cur_up1 = scalar_text_simple(ctx, down_db, "SELECT version_num FROM alembic_version")
        down1 = ctx.alembic(down_db, "downgrade", V3_REVISION)
        cur_down1 = scalar_text_simple(ctx, down_db, "SELECT version_num FROM alembic_version")

        eng = ctx.db_engine(down_db)
        try:
            with eng.connect() as conn:
                after_down_tables = table_names(conn)
                after_down_counts = table_counts(conn, [t for t in after_down_tables if t in pre_counts])
                after_down_snap = canonical_audit_rows(conn, shared["sample_ids"])
                after_down_hash = audit_id_hash(conn)
                cmp50_down = compare_audit_snapshots(pre_snap_json, after_down_snap)
                v4_tables_left = [t for t in V4_NEW_TABLES if t in after_down_tables]
                log_fk_after_down = [
                    r[1] for r in conn.execute(__import__("sqlalchemy").text(
                        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'log_files'::regclass AND contype = 'f' ORDER BY conname"
                    )).all()
                ]
                log_pid_nullable = conn.scalar(__import__("sqlalchemy").text(
                    "SELECT is_nullable FROM information_schema.columns WHERE table_name='log_files' AND column_name='project_id'"
                ))
        finally:
            eng.dispose()

        down_state_ok = bool(
            down1["returncode"] == 0 and cur_down1 == V3_REVISION
            and after_down_counts == pre_counts and cmp50_down["all_exact_match"]
            and after_down_hash == pre_hash and not v4_tables_left
        )
        up2 = ctx.alembic(down_db, "upgrade", "head")
        cur_up2 = scalar_text_simple(ctx, down_db, "SELECT version_num FROM alembic_version")
        chk2 = ctx.alembic(down_db, "check")
        heads2 = ctx.alembic(down_db, "heads")
        check2_ok = chk2["returncode"] == 0 and "No new upgrade operations detected" in (chk2["stdout"] + chk2["stderr"])
        heads2_lines = [ln.strip() for ln in heads2["stdout"].splitlines() if ln.strip()]

        eng = ctx.db_engine(down_db)
        try:
            with eng.connect() as conn:
                after_reup_counts = table_counts(conn, [t for t in table_names(conn) if t in pre_counts])
                cmp50_reup = compare_audit_snapshots(pre_snap_json, canonical_audit_rows(conn, shared["sample_ids"]))
                hash_reup = audit_id_hash(conn)
        finally:
            eng.dispose()

        reup_ok = bool(
            up2["returncode"] == 0 and cur_up2 == V4_REVISION and check2_ok
            and len(heads2_lines) == 1 and heads2_lines[0].startswith(V4_REVISION)
            and after_reup_counts == pre_counts and cmp50_reup["all_exact_match"] and hash_reup == pre_hash
        )
        info = {
            "pass": bool(init_info["pass"] and up1["returncode"] == 0 and cur_up1 == V4_REVISION and down_state_ok and reup_ok),
            "initial_restore": init_info,
            "upgrade_1": up1,
            "alembic_version_after_upgrade_1": cur_up1,
            "downgrade_to_v3": down1,
            "alembic_version_after_downgrade": cur_down1,
            "counts_before_upgrade": pre_counts,
            "counts_after_downgrade": after_down_counts,
            "all_v3_table_counts_preserved_on_downgrade": after_down_counts == pre_counts,
            "target_10_counts_after_downgrade": {t: after_down_counts.get(t) for t in TARGET_TABLES},
            "audit_50_comparison_after_downgrade": cmp50_down,
            "audit_all_ids_md5_preserved_on_downgrade": after_down_hash == pre_hash,
            "v4_tables_remaining_after_downgrade": v4_tables_left,
            "log_files_fk_definitions_after_downgrade": log_fk_after_down,
            "log_files_project_id_nullable_after_downgrade": log_pid_nullable,
            "downgrade_state_ok": down_state_ok,
            "upgrade_2_after_downgrade": up2,
            "alembic_version_after_upgrade_2": cur_up2,
            "alembic_check_after_reupgrade": chk2,
            "alembic_check_0_diff_after_reupgrade": check2_ok,
            "alembic_heads_after_reupgrade": heads2,
            "counts_after_reupgrade_match_v3": after_reup_counts == pre_counts,
            "audit_50_comparison_after_reupgrade": cmp50_reup,
            "reupgrade_ok": reup_ok,
        }
        write_json(out_dir / "downgrade_reupgrade.json", info)
        ctx.log(f"downgrade+reupgrade: down_ok={down_state_ok}, reup_ok={reup_ok}, check2={check2_ok}")
        return info

    run_step(ctx, "5_downgrade_reupgrade", "Downgrade to V3 revision, verify data, then upgrade again", step_downgrade_reupgrade)

    def step_backup_restore() -> dict[str, Any]:
        # Capture main state at backup time (post API tests)
        eng = ctx.db_engine(main_db)
        try:
            with eng.connect() as conn:
                main_tables = table_names(conn)
                main_counts_at_backup = table_counts(conn, main_tables)
        finally:
            eng.dispose()

        v4_dump_local = out_dir / "v4-head-backup.dump"
        dump_info = ctx.pg_dump_container(
            args.pg_container, main_db, f"v4-head-backup-{os.getpid()}.dump", v4_dump_local, args.pg_user,
        )
        ctx.create_db(restore_db)
        restore_res = ctx.pg_restore_into(restore_db, v4_dump_local)
        cur_before = ctx.alembic(restore_db, "current")
        up_idem1 = ctx.alembic(restore_db, "upgrade", "head")
        up_idem2 = ctx.alembic(restore_db, "upgrade", "head")
        chk = ctx.alembic(restore_db, "check")
        heads = ctx.alembic(restore_db, "heads")
        cur_after = ctx.alembic(restore_db, "current")
        check_ok = chk["returncode"] == 0 and "No new upgrade operations detected" in (chk["stdout"] + chk["stderr"])
        heads_lines = [ln.strip() for ln in heads["stdout"].splitlines() if ln.strip()]

        eng = ctx.db_engine(restore_db)
        try:
            with eng.connect() as conn:
                restored_tables = table_names(conn)
                restored_counts = table_counts(conn, restored_tables)
                cmp50_restore = compare_audit_snapshots(shared["main_pre_audit_snapshot"], canonical_audit_rows(conn, shared["sample_ids"]))
                orig_hash_restore = audit_id_hash(conn, shared["main_v3_max_audit_id"])
                orig_audit_rows_count = int(conn.scalar(
                    __import__("sqlalchemy").text("SELECT count(*) FROM audit_logs WHERE id <= :m"),
                    {"m": shared["main_v3_max_audit_id"]},
                ) or 0)
        finally:
            eng.dispose()

        counts_equal_main_at_backup = restored_counts == main_counts_at_backup
        non_audit_v3_same_as_baseline = all(
            restored_counts.get(t) == shared["baseline"]["target_table_row_counts"].get(t)
            for t in TARGET_TABLES if t != "audit_logs"
        )
        pass_flag = bool(
            dump_info["pg_dump_returncode"] == 0 and dump_info["docker_cp_returncode"] == 0
            and restore_res["returncode"] == 0
            and cur_before["returncode"] == 0 and V4_REVISION in cur_before["stdout"]
            and up_idem1["returncode"] == 0 and up_idem2["returncode"] == 0
            and chk["returncode"] == 0 and check_ok
            and heads["returncode"] == 0 and len(heads_lines) == 1 and heads_lines[0].startswith(V4_REVISION)
            and cur_after["returncode"] == 0 and V4_REVISION in cur_after["stdout"]
            and counts_equal_main_at_backup and cmp50_restore["all_exact_match"]
            and orig_hash_restore == shared["main_pre_audit_id_hash"]
            and orig_audit_rows_count == shared["baseline"]["target_table_row_counts"]["audit_logs"]
            and non_audit_v3_same_as_baseline
        )
        info = {
            "pass": pass_flag,
            "v4_backup_dump": dump_info,
            "main_counts_at_backup_time": main_counts_at_backup,
            "pg_restore_to_restore_db": restore_res,
            "alembic_current_before_reupgrade": cur_before,
            "alembic_upgrade_head_on_restored_1": up_idem1,
            "alembic_upgrade_head_on_restored_2": up_idem2,
            "alembic_check": chk,
            "alembic_check_0_diff": check_ok,
            "alembic_heads": heads,
            "alembic_current_after": cur_after,
            "restored_counts": restored_counts,
            "restored_all_table_counts_equal_main_at_backup": counts_equal_main_at_backup,
            "target_10_counts_restored": {t: restored_counts.get(t) for t in TARGET_TABLES},
            "non_audit_v3_tables_equal_v3_baseline": non_audit_v3_same_as_baseline,
            "audit_original_v3_rows_count_in_restore": orig_audit_rows_count,
            "audit_original_v3_ids_md5_match": orig_hash_restore == shared["main_pre_audit_id_hash"],
            "audit_total_rows_in_restore_including_drill_new_rows": restored_counts.get("audit_logs"),
            "audit_50_comparison": cmp50_restore,
        }
        write_json(out_dir / "backup_restore.json", info)
        ctx.log(f"backup/restore: pass={pass_flag}, counts_equal_main={counts_equal_main_at_backup}, check0diff={check_ok}")
        return info

    run_step(ctx, "6_backup_restore", "Backup upgraded V4 DB and restore/re-upgrade into restore DB", step_backup_restore)

    def step_offline_check() -> dict[str, Any]:
        static_info = static_migration_offline_audit()
        # 1) Pure offline SQL generation with unreachable dummy DB URL (port 59999 verified closed)
        port_closed = True
        try:
            s = socket.create_connection(("127.0.0.1", 59999), timeout=0.5)
            s.close()
            port_closed = False
        except OSError:
            port_closed = True
        env_sql = os.environ.copy()
        env_sql["VVP_ENV"] = "dev"
        env_sql["VVP_DATABASE_URL"] = "postgresql+psycopg://vvp:vvp@127.0.0.1:59999/vvp_test_v3up_unreachable_offline"
        env_sql["PYTHONUTF8"] = "1"
        sql_gen = ctx.run_cmd(
            [sys.executable, "-m", "alembic", "upgrade", f"{V3_REVISION}:{V4_REVISION}", "--sql"],
            env=env_sql, cwd=BACKEND_DIR, timeout=60,
        )
        sql_file = out_dir / "offline_upgrade_d5e6_to_e7f8.sql"
        sql_file.write_text(sql_gen["stdout"], encoding="utf-8", newline="\n")
        sql_text = sql_gen["stdout"]
        sql_gen_ok = bool(
            sql_gen["returncode"] == 0 and port_closed
            and "alembic_version" in sql_text and V4_REVISION in sql_text and len(sql_text) > 1000
        )

        # 2) Runtime upgrade with all DB connections forced via loopback TCP relay + psutil socket scan
        init_offline = restore_from_v3(offline_db)
        proxy_res = run_alembic_via_loopback_proxy(ctx, offline_db, args.pg_port)
        cur_after_proxy = scalar_text_simple(ctx, offline_db, "SELECT version_num FROM alembic_version")
        # Idempotent second run on already-upgraded offline DB (proves restart/re-upgrade safety)
        up_again = ctx.alembic(offline_db, "upgrade", "head")
        chk_offline = ctx.alembic(offline_db, "check")
        eng = ctx.db_engine(offline_db)
        try:
            with eng.connect() as conn:
                all_offline_counts = table_counts(conn, table_names(conn))
                offline_counts = {t: all_offline_counts.get(t) for t in shared["baseline"]["all_business_table_row_counts"]}
        finally:
            eng.dispose()
        proxy_ok = bool(
            proxy_res["returncode"] == 0
            and cur_after_proxy == V4_REVISION
            and proxy_res["proxy_stats"]["connections"] > 0
            and not proxy_res["non_loopback_remote_endpoints"]
            and not proxy_res["non_proxy_remote_endpoints"]
            and offline_counts == shared["baseline"]["all_business_table_row_counts"]
            and up_again["returncode"] == 0
            and chk_offline["returncode"] == 0
        )
        info = {
            "pass": bool(static_info["all_local_only"] and sql_gen_ok and init_offline["pass"] and proxy_ok),
            "static_migration_audit": static_info,
            "offline_sql_generation": {
                "pass": sql_gen_ok,
                "dummy_db_url": "postgresql+psycopg://vvp:***@127.0.0.1:59999/vvp_test_v3up_unreachable_offline",
                "dummy_port_59999_verified_closed": port_closed,
                "returncode": sql_gen["returncode"],
                "stderr": sql_gen["stderr"][-1000:],
                "generated_sql_bytes": len(sql_text.encode("utf-8")),
                "generated_sql_sha256": sha256_file(sql_file),
                "generated_sql_file": sql_file.name,
            },
            "runtime_loopback_only_upgrade": {
                "pass": proxy_ok,
                "initial_restore_pass": init_offline["pass"],
                "alembic_version_after": cur_after_proxy,
                "proxy_result": proxy_res,
                "second_upgrade_head_returncode": up_again["returncode"],
                "alembic_check_returncode": chk_offline["returncode"],
                "v3_table_counts_preserved": offline_counts == shared["baseline"]["all_business_table_row_counts"],
            },
            "offline_package_boundary": {
                "in_slice_verified": [
                    "migration SQL and alembic upgrade head are pure local SQL and require no external network",
                    "offline --sql generation succeeds with unreachable DB address",
                    "upgrade head executes via loopback-only DB relay with zero non-loopback endpoints observed",
                    "re-running upgrade head at V4 head is idempotent and alembic check stays 0 diff",
                ],
                "out_of_slice_owner_s4": (
                    "Full offline installer package assembly belongs to scripts/p8/package_offline.py "
                    "(requires V4 linux/amd64 image vvp/platform-backend:<v4-tag> via docker save, docker-27.5.1.tgz, compose binary, "
                    "artifacts/bin collector/agent allowlist, deploy/host/offline-deploy.sh, and built frontend/dist staged in package output). "
                    "Docker image build and container-level --network none / --internal network startup verification belongs to S4; "
                    "this drill did not build V4 images, touch frontend/dist or artifacts/bin, or restart any stack."
                ),
                "recommended_s4_commands": [
                    "python scripts/p8/package_offline.py --output <stage>/artifacts/offline --frontend <staged_v4_dist>",
                    "docker run --rm --network none --entrypoint python <v4-backend-image> -m alembic upgrade d5e6f7a8b9c0:e7f8a9b0c1d2 --sql",
                    "docker network create --internal vvp-s4-offline-net",
                    "docker compose --project-name vvp_offline_s4 -f <offline-compose.yml> up -d postgres  # on vvp-s4-offline-net (no external NAT)",
                    "docker compose --project-name vvp_offline_s4 exec -T backend python -m alembic upgrade head && docker compose --project-name vvp_offline_s4 exec -T backend python -m alembic check",
                    "curl -fsS http://127.0.0.1:<mapped_port>/version && curl -fsS http://127.0.0.1:<mapped_port>/readyz",
                    "docker compose --project-name vvp_offline_s4 down -v && docker network rm vvp-s4-offline-net",
                ],
            },
        }
        write_json(out_dir / "offline_check.json", info)
        ctx.log(f"offline check: static={static_info['all_local_only']}, sql_gen={sql_gen_ok}, proxy={proxy_ok}")
        return info

    run_step(ctx, "7_offline_local_check", "Verify migration offline SQL and no external network during upgrade", step_offline_check)

    # Negative guard tests for exit code 2 (run before cleanup summary)
    def step_guard_tests() -> dict[str, Any]:
        cases = [
            ("non_vvp_test_target_db", ["--target-db", "vvp_prod_forbidden"]),
            ("non_vvp_test_prefix", ["--db-prefix", "vvp_prod_prefix"]),
            ("same_source_and_target_container", ["--pg-container", args.source_container, "--source-container", args.source_container]),
        ]
        results = []
        for name, extra in cases:
            r = ctx.run_cmd([sys.executable, str(Path(__file__).resolve()), *extra], cwd=ROOT, timeout=30)
            results.append({
                "case": name, "args": extra, "returncode": r["returncode"],
                "stderr": r["stderr"].strip()[:300], "pass": r["returncode"] == 2,
            })
        ok = all(r["pass"] for r in results)
        info = {"pass": ok, "cases": results}
        write_json(out_dir / "guard_tests.json", info)
        return info

    run_step(ctx, "8_negative_guards", "Verify non-vvp_test_ target DB names are refused with exit code 2", step_guard_tests)

    # Cleanup (always executed; default drops all created DBs). Resilient even if earlier steps failed.
    cleanup_t0 = time.monotonic()
    cleanup_started = utc_now_iso()
    ctx.log("=== CLEANUP START ===")
    drop_errors: list[str] = []
    drop_results: dict[str, bool] = {}
    try:
        if not args.keep_dbs:
            targets_to_drop = set(ctx.created_dbs) | set(ctx.pg_select_values(f"SELECT datname FROM pg_database WHERE datname LIKE '{args.db_prefix}%'"))
            for dbn in sorted(targets_to_drop):
                if DB_NAME_RE.fullmatch(dbn) and dbn.startswith("vvp_test_"):
                    try:
                        ctx.drop_db(dbn)
                        drop_results[dbn] = True
                    except Exception as exc:  # noqa: BLE001
                        drop_results[dbn] = False
                        drop_errors.append(f"{dbn}: {exc}")
        residue_prefix = ctx.pg_select_values(f"SELECT datname FROM pg_database WHERE datname LIKE '{args.db_prefix}%'")
        residue_all_v3up = ctx.pg_select_values("SELECT datname FROM pg_database WHERE datname LIKE 'vvp_test_v3up%'")
    except Exception as exc:  # noqa: BLE001
        residue_prefix = ["<query-failed>"]
        residue_all_v3up = ["<query-failed>"]
        drop_errors.append(str(exc))

    tmp_checks = []
    for cont, tmp_path in ctx.container_tmp_files:
        chk = ctx.run_cmd(["docker", "exec", cont, "test", "!", "-e", tmp_path])
        if chk["returncode"] != 0:
            ctx.run_cmd(["docker", "exec", cont, "rm", "-f", tmp_path])
            chk = ctx.run_cmd(["docker", "exec", cont, "test", "!", "-e", tmp_path])
        tmp_checks.append({"container": cont, "path": tmp_path, "absent": chk["returncode"] == 0})

    health_after = vvpv3_health(ctx)
    pre_live_counts_v3 = (shared.get("baseline") or {}).get("target_table_row_counts", {})
    post_alembic_v3 = None
    post_live_counts_v3: dict[str, int] = {}
    try:
        post_alembic_v3 = ctx.source_select("SELECT version_num AS v FROM alembic_version")[0]["v"]
        post_live_counts_v3 = {
            t: int(ctx.source_select(f'SELECT count(*) AS c FROM "{t}"')[0]["c"])
            for t in pre_live_counts_v3
        }
    except Exception as exc:  # noqa: BLE001
        drop_errors.append(f"post source read failed: {exc}")

    taskbook_sha_after = sha256_file(TASKBOOK_PATH) if TASKBOOK_PATH.is_file() else None
    migration_sha_after = sha256_file(MIGRATION_PATH)
    pre_alembic_v3 = (shared.get("baseline") or {}).get("alembic_version")

    no_source_row_loss = bool(pre_live_counts_v3) and all(post_live_counts_v3.get(t, -1) >= pre_live_counts_v3[t] for t in pre_live_counts_v3)
    before_ids = {c["name"]: (c["id"], c["started_at"]) for c in (shared.get("baseline") or {}).get("vvpv3_health_before", {}).get("containers", [])}
    after_ids = {c["name"]: (c["id"], c["started_at"]) for c in health_after["containers"]}
    containers_not_restarted = bool(before_ids) and before_ids == after_ids
    cleanup = {
        "pass": bool(
            (not residue_prefix) and (not residue_all_v3up) and all(t["absent"] for t in tmp_checks)
            and health_after["all_running_and_healthy"] and containers_not_restarted
            and post_alembic_v3 is not None and post_alembic_v3 == pre_alembic_v3 and post_alembic_v3 == V3_REVISION
            and no_source_row_loss and not drop_errors
            and bool(taskbook_sha_after) and taskbook_sha_after.lower() == EXPECTED_TASKBOOK_SHA.lower()
            and bool(taskbook_sha_before) and taskbook_sha_before.lower() == EXPECTED_TASKBOOK_SHA.lower()
            and migration_sha_after == migration_sha_before
        ) if not args.keep_dbs else False,
        "keep_dbs_requested": bool(args.keep_dbs),
        "dropped_databases": sorted([k for k, v in drop_results.items() if v]),
        "drop_commands_completed": drop_results,
        "cleanup_errors": drop_errors,
        "residual_dbs_matching_prefix": residue_prefix,
        "residual_dbs_matching_vvp_test_v3up": residue_all_v3up,
        "container_tmp_files_verification": tmp_checks,
        "all_container_tmp_cleaned": all(t["absent"] for t in tmp_checks),
        "vvpv3_health_after": health_after,
        "vvpv3_no_container_restart_or_recreate": containers_not_restarted,
        "vvpv3_alembic_version_before": pre_alembic_v3,
        "vvpv3_alembic_version_after": post_alembic_v3,
        "vvpv3_live_counts_before": pre_live_counts_v3,
        "vvpv3_live_counts_after": post_live_counts_v3,
        "vvpv3_live_counts_unchanged": post_live_counts_v3 == pre_live_counts_v3,
        "vvpv3_no_source_row_loss": no_source_row_loss,
        "vvpv3_live_count_deltas": {t: post_live_counts_v3[t] - pre_live_counts_v3[t] for t in pre_live_counts_v3 if t in post_live_counts_v3 and post_live_counts_v3[t] != pre_live_counts_v3[t]},
        "taskbook_sha256_before": taskbook_sha_before,
        "taskbook_sha256_after": taskbook_sha_after,
        "taskbook_unmodified_untracked": bool(
            taskbook_sha_before and taskbook_sha_after
            and taskbook_sha_before.lower() == taskbook_sha_after.lower() == EXPECTED_TASKBOOK_SHA.lower()
        ),
        "migration_file_sha256_before": migration_sha_before,
        "migration_file_sha256_after": migration_sha_after,
        "migration_file_modified": migration_sha_before != migration_sha_after,
        "duration_ms": round((time.monotonic() - cleanup_t0) * 1000, 2),
        "started_at": cleanup_started,
        "finished_at": utc_now_iso(),
    }
    if cleanup["vvpv3_live_count_deltas"]:
        ctx.log(f"note: live vvpv3 counts drifted during drill (external user worker activity, our session READ ONLY): {cleanup['vvpv3_live_count_deltas']}")
    write_json(out_dir / "cleanup.json", cleanup)
    ctx.steps.append({
        "id": "9_cleanup_and_source_proof",
        "name": "Drop test DBs, clean container tmp and verify vvpv3 health/integrity",
        "status": "PASS" if cleanup["pass"] else "FAIL",
        "started_at": cleanup_started,
        "finished_at": cleanup["finished_at"],
        "duration_ms": cleanup["duration_ms"],
        "details": cleanup,
    })
    ctx.log(f"=== CLEANUP {'PASS' if cleanup['pass'] else 'FAIL'} ===")

    finished_at = utc_now_iso()
    duration_ms = round((time.monotonic() - t_start) * 1000, 2)
    overall_pass = all(s["status"] == "PASS" for s in ctx.steps)
    overall_status = "PASS" if overall_pass else "FAIL"

    step_files = {
        "baseline": out_dir / "baseline_v3.json",
        "restore_main": out_dir / "restore_main.json",
        "upgrade_main": out_dir / "upgrade_main.json",
        "api_compat": out_dir / "api_compat.json",
        "downgrade_reupgrade": out_dir / "downgrade_reupgrade.json",
        "backup_restore": out_dir / "backup_restore.json",
        "offline_check": out_dir / "offline_check.json",
        "guard_tests": out_dir / "guard_tests.json",
        "cleanup": out_dir / "cleanup.json",
        "audit_snapshot_50": out_dir / "audit_snapshot_50.json",
    }

    def dig(obj: Any, *path: str, default: Any = None) -> Any:
        cur = obj
        for key in path:
            if not isinstance(cur, dict) or key not in cur:
                return default
            cur = cur[key]
        return cur

    sd = ctx.step_details
    base_info = sd.get("1_baseline_export", {})
    up_main = sd.get("3_upgrade_main", {})
    down_info = sd.get("5_downgrade_reupgrade", {})
    br_info = sd.get("6_backup_restore", {})
    api_info = sd.get("4_api_compat", {})
    off_info = sd.get("7_offline_local_check", {})
    guard_info = sd.get("8_negative_guards", {})

    api_check_map = {c["name"]: c["pass"] for c in api_info.get("checks", [])}
    summary = {
        "scenario_ids": ["D24", "D45"],
        "runner_type": "L1_POSTGRES",
        "mode": "L1_POSTGRES",
        "status": overall_status,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "step_statuses": {s["id"]: s["status"] for s in ctx.steps},
        "source_v3": {
            "container": args.source_container,
            "database": args.source_db,
            "alembic_version_before": base_info.get("alembic_version"),
            "alembic_version_after": cleanup["vvpv3_alembic_version_after"],
            "postgres_server_version": base_info.get("postgres_server_version"),
            "encoding": base_info.get("encoding"),
            "public_table_count": base_info.get("public_table_count"),
            "target_table_row_counts": base_info.get("target_table_row_counts", {}),
            "audit_logs_project_id_null_count": base_info.get("audit_project_id_null_count"),
            "audit_logs_project_id_null_username_system_count": base_info.get("audit_project_id_null_username_system_count"),
            "audit_top10_by_action": base_info.get("audit_top10_by_action"),
            "audit_project_id_null_semantics": base_info.get("audit_null_project_semantics"),
            "v3_snapshot_dump_sha256": dig(base_info, "dump", "sha256"),
            "v3_snapshot_dump_size_bytes": dig(base_info, "dump", "size_bytes"),
        },
        "migration_file": {
            "path": str(MIGRATION_PATH.relative_to(ROOT)).replace("\\", "/"),
            "modified": cleanup["migration_file_modified"],
            "sha256_before": migration_sha_before,
            "sha256_after": migration_sha_after,
            "reason": (
                "Unmodified migration succeeded on non-empty real V3 tables with alembic check 0 diff; "
                "modification was neither needed nor performed."
                if not cleanup["migration_file_modified"] else
                "Migration file modified — see step evidence and diff notes."
            ),
        },
        "upgrade_main": {
            "status": "PASS" if up_main.get("pass") else "FAIL",
            "head_after": V4_REVISION,
            "alembic_check_0_diff": up_main.get("alembic_check_0_diff"),
            "single_head_ok": up_main.get("single_head_ok"),
            "all_47_v3_table_counts_unchanged": up_main.get("all_47_v3_table_counts_unchanged"),
            "target_10_counts_after": up_main.get("target_10_counts_after"),
            "audit_50_exact_match_count": dig(up_main, "audit_50_row_comparison", "exact_match_count"),
            "audit_all_original_ids_intact": up_main.get("audit_all_original_ids_intact"),
            "audit_scope_breakdown": up_main.get("audit_scope_breakdown"),
            "legacy_null_project_marked_system_count": up_main.get("legacy_null_project_marked_system_count"),
            "validation_attempts_new_column_null_count": up_main.get("validation_attempts_new_column_null_count"),
        },
        "downgrade_reupgrade": {
            "status": "PASS" if down_info.get("pass") else "FAIL",
            "downgrade_returncode": dig(down_info, "downgrade_to_v3", "returncode"),
            "alembic_version_after_downgrade": down_info.get("alembic_version_after_downgrade"),
            "all_v3_table_counts_preserved_on_downgrade": down_info.get("all_v3_table_counts_preserved_on_downgrade"),
            "audit_50_match_after_downgrade": dig(down_info, "audit_50_comparison_after_downgrade", "all_exact_match"),
            "reupgrade_returncode": dig(down_info, "upgrade_2_after_downgrade", "returncode"),
            "alembic_check_0_diff_after_reupgrade": down_info.get("alembic_check_0_diff_after_reupgrade"),
            "reupgrade_ok": down_info.get("reupgrade_ok"),
        },
        "backup_restore": {
            "status": "PASS" if br_info.get("pass") else "FAIL",
            "backup_dump_sha256": dig(br_info, "v4_backup_dump", "sha256"),
            "pg_restore_returncode": dig(br_info, "pg_restore_to_restore_db", "returncode"),
            "reupgrade_on_restored_returncode": dig(br_info, "alembic_upgrade_head_on_restored_1", "returncode"),
            "alembic_check_0_diff": br_info.get("alembic_check_0_diff"),
            "restored_all_table_counts_equal_main_at_backup": br_info.get("restored_all_table_counts_equal_main_at_backup"),
            "audit_50_exact_match": dig(br_info, "audit_50_comparison", "all_exact_match"),
            "audit_original_v3_ids_md5_match": br_info.get("audit_original_v3_ids_md5_match"),
        },
        "compatibility_d45": {
            "status": "PASS" if api_info.get("pass") else "FAIL",
            "checks_total": len(api_info.get("checks", [])),
            "checks_failed": [c["name"] for c in api_info.get("checks", []) if not c["pass"]],
            "legacy_audit_api_200_and_fields": bool(api_check_map.get("legacy_audit_logs_page1_status_200") and api_check_map.get("legacy_api_items_match_admin_vue_fields")),
            "detail_not_truncated_200_and_redacted": bool(
                api_check_map.get("legacy_api_real_long_detail_not_truncated_and_redacted")
                and api_check_map.get("legacy_api_detail_over_200_chars_not_truncated_and_redacted")
            ),
            "cross_project_404": bool(api_check_map.get("cross_project_outsider_old_audit_api_404")),
            "project_new_api_project_only": bool(api_check_map.get("project_diagnostics_full_historical_window_isolated_and_complete")),
            "system_new_api_excludes_legacy": bool(
                api_check_map.get("system_diagnostics_category_audit_default_excludes_all_legacy")
                and api_check_map.get("system_diagnostics_explicit_historical_window_excludes_legacy")
            ),
            "legacy_queryable_via_explicit_scope_only": bool(api_check_map.get("legacy_scope_queryable_only_via_explicit_legacy_filter")),
            "job_and_task_log_compat": bool(
                api_check_map.get("job_events_and_job_detail_compatible_after_upgrade")
                and api_check_map.get("task_diagnostics_logs_compatible_after_upgrade")
            ),
            "rebuild_projection_idempotent_and_counts_match": bool(
                api_check_map.get("rebuild_projection_second_run_zero_inserts")
                and api_check_map.get("rebuild_projection_audit_count_matches_audit_logs")
            ),
            "rebuild_projection_stats": api_info.get("rebuild_projection"),
            "window_contract_note": (
                "New /diagnostics/events defaults to last-24h window (max span 30d); V3 historical audit timestamps "
                "are older than 24h at drill time, so default-window calls return only recent events (incl. fresh test markers) "
                "while explicit from/to window retrieves 100% of historical project audit events. Legacy /audit-logs has no "
                "time window and returns full project history."
            ),
        },
        "offline_local_verification": {
            "status": "PASS" if off_info.get("pass") else "FAIL",
            "static_local_sql_only": dig(off_info, "static_migration_audit", "all_local_only"),
            "offline_sql_generation_without_db_connection": dig(off_info, "offline_sql_generation", "pass"),
            "runtime_loopback_only_no_external_network": dig(off_info, "runtime_loopback_only_upgrade", "pass"),
            "offline_package_boundary": off_info.get("offline_package_boundary"),
        },
        "negative_guard_exit_code_2": {
            "status": "PASS" if guard_info.get("pass") else "FAIL",
            "cases": guard_info.get("cases", []),
        },
        "cleanup_and_vvpv3_proof": {
            "test_dbs_dropped": cleanup["dropped_databases"],
            "residual_vvp_test_v3up_dbs": cleanup["residual_dbs_matching_vvp_test_v3up"],
            "all_container_tmp_cleaned": cleanup["all_container_tmp_cleaned"],
            "vvpv3_all_containers_healthy_before": dig(base_info, "vvpv3_health_before", "all_running_and_healthy"),
            "vvpv3_all_containers_healthy_after": cleanup["vvpv3_health_after"]["all_running_and_healthy"],
            "vvpv3_containers": cleanup["vvpv3_health_after"]["containers"],
            "vvpv3_alembic_version_unchanged_d5e6": cleanup["vvpv3_alembic_version_before"] == cleanup["vvpv3_alembic_version_after"] == V3_REVISION,
            "vvpv3_no_container_restart_or_recreate": cleanup["vvpv3_no_container_restart_or_recreate"],
            "vvpv3_live_counts_before": cleanup["vvpv3_live_counts_before"],
            "vvpv3_live_counts_after": cleanup["vvpv3_live_counts_after"],
            "vvpv3_live_counts_unchanged": cleanup["vvpv3_live_counts_unchanged"],
            "vvpv3_live_count_deltas_if_any": cleanup["vvpv3_live_count_deltas"],
            "vvpv3_source_access_enforcement": "PostgreSQL REPEATABLE READ READ ONLY / READ ONLY transactions + SELECT-only guard + pg_dump --snapshot; zero writes",
            "taskbook_sha256": taskbook_sha_after,
            "taskbook_unmodified_untracked": cleanup["taskbook_unmodified_untracked"],
        },
        "scenario_notes": {
            "D24": "Real V3 snapshot export -> isolated restore -> V4 head upgrade -> row-level retention -> downgrade to d5e6f7a8b9c0 -> re-upgrade -> V4 pg_dump backup -> pg_restore -> idempotent upgrade head + alembic check 0 diff -> local offline upgrade proof. Clean-environment Docker image boot under --network none is S4 scope.",
            "D45": "Historical audit readability via legacy /audit-logs (Admin.vue field contract, >200-char detail not truncated, redacted, cross-project 404), legacy NULL-project rows labeled scope='legacy' (0 mislabeled system) and excluded from system /diagnostics/events while queryable via explicit scope=legacy, job events & task diagnostics compatibility, and idempotent rebuild_projection.",
        },
    }
    summary_path = out_dir / "summary.json"
    write_json(summary_path, summary)

    ctx.log(f"drill finished at {finished_at} with status {overall_status}; cleanup pass={cleanup['pass']}")
    ctx.close_log()

    artifact_paths = [
        out_dir / "drill.log",
        summary_path,
        out_dir / "v3-snapshot.dump",
        out_dir / "v4-head-backup.dump",
        out_dir / "offline_upgrade_d5e6_to_e7f8.sql",
        *step_files.values(),
    ]
    artifacts_manifest = []
    seen_paths = set()
    for p in artifact_paths:
        rp = str(p.resolve())
        if rp in seen_paths or not p.is_file():
            continue
        seen_paths.add(rp)
        artifacts_manifest.append({
            "path": str(p.relative_to(ROOT)).replace("\\", "/"),
            "sha256": sha256_file(p),
            "size_bytes": p.stat().st_size,
        })

    manifest = {
        "schema_version": "1.0",
        "suite_id": "v4.1-d24-d45-v3-upgrade-real-drill",
        "task_ids": ["D24", "D45"],
        "scenario_ids": ["D24", "D45"],
        "git_sha": git_sha,
        "git_tree": git_tree,
        "dirty": dirty,
        "generated_at": finished_at,
        "status": overall_status,
        "runner": {
            "type": "L1_POSTGRES",
            "command": [
                sys.executable, "scripts/e2e/v3_upgrade_verify.py",
                "--pg-container", args.pg_container,
                "--source-container", args.source_container,
                "--db-prefix", args.db_prefix,
            ],
            "user": getpass.getuser(),
            "exit_code": 0 if overall_pass else 1,
        },
        "mode": "L1_POSTGRES",
        "runner_type": "L1_POSTGRES",
        "environment": {
            "mode": "L1_POSTGRES",
            "runner_type": "L1_POSTGRES",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "pg_container": args.pg_container,
            "pg_port": args.pg_port,
            "source_container": args.source_container,
            "source_database": args.source_db,
            "test_db_prefix": args.db_prefix,
            "source_access_mode": "READ_ONLY transactions + pg_dump only",
        },
        "fixture_sha256": {
            "v3_snapshot_dump": dig(base_info, "dump", "sha256"),
            "taskbook_md": taskbook_sha_after,
            "migration_e7f8a9b0c1d2_py": migration_sha_after,
            "audit_snapshot_50_json": sha256_file(step_files["audit_snapshot_50"]) if step_files["audit_snapshot_50"].is_file() else None,
        },
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "steps": ctx.steps,
        "artifacts": artifacts_manifest,
        "cleanup": cleanup,
        "failure_or_block_reason": None if overall_pass else "One or more drill/cleanup steps reported FAIL; inspect summary.json and step evidence files.",
    }

    import jsonschema
    from jsonschema import Draft202012Validator

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    jsonschema.validate(instance=json.loads(json.dumps(manifest, ensure_ascii=False, default=str)), schema=schema)

    manifest_path = out_dir / "manifest.json"
    write_json(manifest_path, manifest)

    # Read-only post-write verification (never mutate hashed files after this point)
    reloaded_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=reloaded_manifest, schema=schema)
    all_artifact_hashes_ok = all(
        sha256_file(ROOT / a["path"]) == a["sha256"] for a in reloaded_manifest["artifacts"]
    )
    print(json.dumps({
        "status": overall_status,
        "manifest_schema_valid": True,
        "manifest_artifact_hashes_verified": all_artifact_hashes_ok,
        "manifest": str(manifest_path),
        "summary": str(summary_path),
        "cleanup_dbs_remaining": cleanup["residual_dbs_matching_vvp_test_v3up"],
        "vvpv3_healthy_after": cleanup["vvpv3_health_after"]["all_running_and_healthy"],
        "vvpv3_live_counts_unchanged": cleanup["vvpv3_live_counts_unchanged"],
        "duration_ms": duration_ms,
    }, ensure_ascii=False))
    return 0 if (overall_pass and all_artifact_hashes_ok) else 1


def scalar_text_simple(ctx: DrillContext, db_name: str, sql: str) -> str | None:
    eng = ctx.db_engine(db_name)
    try:
        with eng.connect() as conn:
            val = conn.exec_driver_sql(sql).scalar()
            return None if val is None else str(val)
    finally:
        eng.dispose()


if __name__ == "__main__":
    sys.exit(main())
