"""P7-07 备份恢复演练（真实 pg_dump/pg_restore，非模拟）。

流程：
  1) 对运行库 vvp 执行 pg_dump -Fc，落到证据目录并计算 SHA-256；
  2) 用 pg_restore --list 校验归档可读；
  3) 在同一 PostgreSQL 实例创建 vvp_restore 临时库并完整恢复；
  4) 对比关键表行数、alembic 版本；
  5) 在恢复库上执行 alembic downgrade -1 + upgrade head，验证迁移可回滚/前滚；
  6) 抽样 3 个制品文件，核对数据库 sha256 与磁盘文件一致（外键无关的制品校验）；
  7) 删除临时库，保留 dump 与日志作为证据。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\backup_restore_drill.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-07-backup")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%Y%m%d%H%M%S")
PG = os.environ.get("VVP_PG_CONTAINER", "vvp-pg")
SOURCE_DB = os.environ.get("VVP_PG_DB", "vvp")
RESTORE_DB = "vvp_restore_drill"
DUMP_IN_CONTAINER = f"/tmp/vvp-{STAMP}.dump"
DUMP_LOCAL = EVID / f"vvp-{STAMP}.dump"
STORAGE = ROOT / "var/storage"
TABLES = ("projects", "users", "sandboxes", "jobs", "artifacts", "environment_snapshots", "audit_logs", "sandbox_templates", "worker_heartbeats")

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def sh(cmd: list[str], timeout: int = 600, env: dict[str, str] | None = None) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            cwd=str(BACKEND),
            env=env,
        )
        return {"cmd": cmd, "code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except subprocess.TimeoutExpired as exc:
        return {"cmd": cmd, "code": -1, "stdout": str(exc.stdout or ""), "stderr": "timeout"}


def psql(db: str, sql: str) -> str:
    out = sh(["docker", "exec", PG, "psql", "-U", "vvp", "-d", db, "-t", "-A", "-c", sql], timeout=120)
    return out["stdout"].strip()


def table_counts(db: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in TABLES:
        raw = psql(db, f"select count(*) from {table}")
        counts[table] = int(raw) if raw.isdigit() else -1
    return counts


def alembic_version(db: str) -> str:
    return psql(db, "select version_num from alembic_version")


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-07 开始，证据目录={EVID}")
    version = sh(["docker", "exec", PG, "pg_dump", "--version"])
    size_before = psql(SOURCE_DB, "select pg_size_pretty(pg_database_size(current_database()))")
    save("environment.json", {"pg_container": PG, "pg_dump_version": version["stdout"].strip(), "source_db_size": size_before})

    started = time.time()
    dump = sh(["docker", "exec", PG, "pg_dump", "-U", "vvp", "-d", SOURCE_DB, "-Fc", "-f", DUMP_IN_CONTAINER], timeout=900)
    dump_seconds = time.time() - started
    save("pg-dump.txt", f"$ {' '.join(dump['cmd'])}\n{dump['stdout']}\n{dump['stderr']}")
    check("pg_dump_succeeded", dump["code"] == 0)
    copied = sh(["docker", "cp", f"{PG}:{DUMP_IN_CONTAINER}", str(DUMP_LOCAL)], timeout=600)
    check("dump_copied_to_evidence", copied["code"] == 0 and DUMP_LOCAL.exists())
    digest = hashlib.sha256(DUMP_LOCAL.read_bytes()).hexdigest() if DUMP_LOCAL.exists() else ""
    listing = sh(["docker", "exec", PG, "pg_restore", "--list", DUMP_IN_CONTAINER], timeout=300)
    entries = [line for line in listing["stdout"].splitlines() if line and not line.startswith(";")]
    save(
        "dump.json",
        {
            "path": str(DUMP_LOCAL),
            "size_bytes": DUMP_LOCAL.stat().st_size if DUMP_LOCAL.exists() else 0,
            "sha256": digest,
            "dump_seconds": round(dump_seconds, 1),
            "archive_entries": len(entries),
        },
    )
    check("dump_sha256_recorded", bool(digest))
    check("dump_archive_listable", listing["code"] == 0 and len(entries) > 50, f"entries={len(entries)}")

    source_counts = table_counts(SOURCE_DB)
    source_version = alembic_version(SOURCE_DB)
    save("source-counts.json", {"counts": source_counts, "alembic_version": source_version})

    psql("postgres", f"drop database if exists {RESTORE_DB}")
    created = psql("postgres", f"create database {RESTORE_DB}")
    check("restore_db_created", created == "" or "CREATE" in created.upper(), created)
    restore_started = time.time()
    restore = sh(
        ["docker", "exec", PG, "pg_restore", "-U", "vvp", "-d", RESTORE_DB, "--no-owner", "--no-acl", DUMP_IN_CONTAINER],
        timeout=900,
    )
    restore_seconds = time.time() - restore_started
    save("pg-restore.txt", f"$ {' '.join(restore['cmd'])}\n{restore['stdout']}\n{restore['stderr']}")
    check("pg_restore_succeeded", restore["code"] == 0, f"{restore_seconds:.1f}s")
    restore_counts = table_counts(RESTORE_DB)
    restore_version = alembic_version(RESTORE_DB)
    mismatches = {table: [source_counts[table], restore_counts[table]] for table in TABLES if source_counts[table] != restore_counts[table]}
    save(
        "restore-compare.json",
        {
            "source": source_counts,
            "restored": restore_counts,
            "mismatches": mismatches,
            "alembic_source": source_version,
            "alembic_restored": restore_version,
            "restore_seconds": round(restore_seconds, 1),
        },
    )
    check("row_counts_match", not mismatches, str(mismatches))
    check("alembic_version_match", bool(source_version) and source_version == restore_version, f"{source_version} vs {restore_version}")

    env = os.environ.copy()
    env["PYTHONPATH"] = "."
    env["VVP_DATABASE_URL"] = f"postgresql+psycopg://vvp:vvp@127.0.0.1:55432/{RESTORE_DB}"
    down = sh(["..\\.venv\\Scripts\\python.exe", "-m", "alembic", "downgrade", "-1"], timeout=300, env=env)
    after_down = alembic_version(RESTORE_DB)
    up = sh(["..\\.venv\\Scripts\\python.exe", "-m", "alembic", "upgrade", "head"], timeout=300, env=env)
    after_up = alembic_version(RESTORE_DB)
    save(
        "alembic-roundtrip.txt",
        f"downgrade -1 → {after_down}\n{downgrade_stdout(down)}\n\nupgrade head → {after_up}\n{downgrade_stdout(up)}",
    )
    check("alembic_downgrade_works", down["code"] == 0 and after_down != source_version, f"{source_version} → {after_down}")
    check("alembic_upgrade_returns_head", up["code"] == 0 and after_up == source_version, f"{after_down} → {after_up}")

    # 制品抽样校验（与数据库外键无关，直接核对文件哈希）
    from app.db import SessionLocal
    from app.models import Artifact

    samples: list[dict[str, Any]] = []
    with SessionLocal() as session:
        rows = session.query(Artifact).order_by(Artifact.id.desc()).limit(3).all()
        for row in rows:
            storage_path = getattr(row, "storage_path", "")
            candidates = [Path(storage_path)] if storage_path else []
            if storage_path:
                candidates += [STORAGE / storage_path, ROOT / storage_path]
            path = next((candidate for candidate in candidates if candidate.exists()), Path(""))
            actual = ""
            if path and path.exists():
                hasher = hashlib.sha256()
                with path.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        hasher.update(chunk)
                actual = hasher.hexdigest()
            samples.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "storage_path": storage_path,
                    "resolved_path": str(path) if path and path.exists() else "",
                    "db_sha256": row.sha256,
                    "disk_sha256": actual,
                    "exists": bool(path and path.exists()),
                }
            )
    save("artifact-samples.json", samples)
    check(
        "artifact_files_match_db_hash",
        bool(samples) and all(item["exists"] and item["db_sha256"] == item["disk_sha256"] for item in samples),
        str([(item["id"], item["exists"]) for item in samples]),
    )

    psql("postgres", f"drop database {RESTORE_DB}")
    left = psql("postgres", "select count(*) from pg_database where datname = 'vvp_restore_drill'")
    check("temp_restore_db_dropped", left == "0", f"remaining={left}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-07",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "dump": {"path": str(DUMP_LOCAL), "sha256": digest, "seconds": round(dump_seconds, 1)},
        "restore_seconds": round(restore_seconds, 1),
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    FINDINGS.append("恢复演练在同一 PostgreSQL 实例的临时库进行，未模拟整机故障；dump 文件保留了 SHA-256，可用于离线归档比对。")
    FINDINGS.append("真实备份/恢复脚本 deploy/host/backup.sh、restore.sh 面向 Linux+docker 环境；Windows 开发机用本脚本的等价 docker exec 链路实测。")
    save("result.json", result)
    log(f"P7-07 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


def downgrade_stdout(result: dict[str, Any]) -> str:
    return (result.get("stdout") or "")[-3000:] + (result.get("stderr") or "")[-3000:]


if __name__ == "__main__":
    sys.exit(main())
