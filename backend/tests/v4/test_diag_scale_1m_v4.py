"""V4.1 诊断规模验证切片：D41 100k 与 1,000,000 事件真实 PostgreSQL 基准、EXPLAIN、并发导出/取消/配额。

- 独占测试库：通过环境变量 VVP_TEST_DATABASE_URL 指向 vvp_test_bench（禁止指向共享 vvp_test）。
- 100k 子集先在 g∈[1,100000] 实测后，再补齐至完整 1,000,000 行（同一确定性分布公式）。
- 认证：全部走真实 POST /api/v1/auth/login 获取 JWT（无 get_current_user 覆盖）。
- 内存：无 psutil，使用 ctypes.windll.psapi.GetProcessMemoryInfo 读取 Python RSS/峰值 RSS，并用 docker stats 读取 PG 容器内存。
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
import platform
import shutil
import statistics
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects import postgresql

from app.audit import record_audit
from app.config import get_settings
from app.db import SessionLocal
from app.diagnostics.export import cancel_export, handle_diagnostic_export
from app.diagnostics.query import build_event_filters
from app.diagnostics.retention import load_policy, update_policy
from app.errors import ApiError
from app.main import app
from app.models import (
    AuditLog, DiagnosticEvent, DiagnosticExport, Job, Project, ProjectMember,
    User, ValidationAttempt, ValidationTask, utcnow,
)
from app.security import hash_password
from app.storage.local import storage

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = ROOT / "artifacts" / "v4" / "diag-extra"
RAW_DIR = EVIDENCE_DIR / "raw"
VERIFIER = ROOT / "scripts" / "ci" / "verify_diagnostic_export.py"
BENCH_ORIGIN = "bench_scale_1m_v4"
BENCH_PASSWORD = "BenchScalePass-12345"
TRACE_PROBE = "fedcba9876543210fedcba9876543210"
EQUAL_TS = dt.datetime(2026, 12, 28, 0, 0, 0, 123456, tzinfo=UTC)

# 任务书指标基线（第 625/627 行）：常用时间/任务/级别分页 P95 ≤ 1s，聚合 ≤ 3s，提交导出 202 P95 ≤ 1s
SLO_PAGE_P95_MS = 1000.0
SLO_SUMMARY_P95_MS = 3000.0
SLO_EXPORT_CREATE_P95_MS = 1000.0

_SLO_RESULTS: dict[str, Any] = {}
_MEM_SAMPLES: list[dict[str, Any]] = []


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _parse_docker_bytes(text_val: str) -> float | None:
    s = text_val.strip()
    for suffix, mult in (("GiB", 1024**3), ("MiB", 1024**2), ("KiB", 1024), ("GB", 1000**3), ("MB", 1000**2), ("kB", 1000), ("B", 1)):
        if s.endswith(suffix):
            try:
                return float(s[: -len(suffix)]) * mult
            except ValueError:
                return None
    return None


def _memory_snapshot(label: str) -> dict[str, Any]:
    snap: dict[str, Any] = {"label": label, "at": utcnow().isoformat().replace("+00:00", "Z"), "host_platform": platform.platform(), "python": platform.python_version()}
    if sys.platform == "win32":
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = _ProcessMemoryCounters()
        pmc.cb = ctypes.sizeof(_ProcessMemoryCounters)
        ok = psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        if ok:
            snap["python_working_set_bytes"] = int(pmc.WorkingSetSize)
            snap["python_peak_working_set_bytes"] = int(pmc.PeakWorkingSetSize)
            snap["python_pagefile_bytes"] = int(pmc.PagefileUsage)
        else:
            snap["python_memory_error"] = f"GetProcessMemoryInfo failed WinError={ctypes.GetLastError()}"
    try:
        proc = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}", "vvp-v4-test-pg"],
            capture_output=True, text=True, timeout=20,
        )
        raw = proc.stdout.strip()
        snap["pg_container_docker_stats"] = raw if proc.returncode == 0 else f"exit={proc.returncode}:{proc.stderr[:120]}"
        if proc.returncode == 0 and "|" in raw:
            mem_part = raw.split("|")[0]
            used_txt = mem_part.split("/")[0].strip()
            b = _parse_docker_bytes(used_txt)
            if b is not None:
                snap["pg_container_mem_used_bytes"] = b
    except Exception as exc:
        snap["pg_stats_error"] = str(exc)[:200]
    with SessionLocal() as s:
        snap["pg_database_size_bytes"] = int(s.scalar(text("SELECT pg_database_size(current_database())")) or 0)
        snap["diag_table_size_bytes"] = int(s.scalar(text("SELECT pg_relation_size('diagnostic_events')")) or 0)
        snap["diag_total_relation_size_bytes"] = int(s.scalar(text("SELECT pg_total_relation_size('diagnostic_events')")) or 0)
    _MEM_SAMPLES.append(snap)
    return snap


@pytest.fixture(scope="module", autouse=True)
def _persist_scale_meta():
    yield
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / "scale-slo.json").write_text(
        json.dumps(_SLO_RESULTS, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (RAW_DIR / "memory-samples.json").write_text(
        json.dumps(_MEM_SAMPLES, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 3)
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return round(sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac, 3)


def _stats(samples_ms: list[float]) -> dict[str, Any]:
    s = sorted(samples_ms)
    return {
        "runs": len(samples_ms),
        "min_ms": round(min(s), 3) if s else 0.0,
        "p50_ms": _pct(s, 0.50),
        "p95_ms": _pct(s, 0.95),
        "max_ms": round(max(s), 3) if s else 0.0,
        "mean_ms": round(statistics.mean(s), 3) if s else 0.0,
        "samples_ms": [round(x, 3) for x in samples_ms],
    }


def _bench(fn, runs: int = 12, warmup: int = 1) -> dict[str, Any]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return _stats(samples)


def _record_slo(key: str, actual_ms: float, threshold_ms: float) -> bool:
    ok = bool(actual_ms <= threshold_ms)
    _SLO_RESULTS[key] = {"actual_ms": actual_ms, "threshold_ms": threshold_ms, "pass": ok}
    return ok


def _login_real(username: str, password: str) -> dict[str, str]:
    with TestClient(app) as c:
        r = c.post("/api/v1/auth/login", json={"username": username, "password": password})
        assert r.status_code == 200, f"真实登录失败: {r.status_code} {r.text}"
        return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _bulk_insert_sql(s, g_lo: int, g_hi: int, p: dict[str, Any]) -> None:
    """纯 SQL generate_series 批量插入（列名/非空约束以 models.py 与 information_schema 实测为准）。"""
    s.execute(
        text(
            """
            INSERT INTO diagnostic_events (
                event_id, schema_version, category, origin, source, source_seq,
                occurred_at, observed_at, project_id, project_scope_key, scope,
                actor_type, actor_id, initiator_user_id, username,
                task_id, attempt_id, job_id, job_attempt_no, sandbox_id, deployment_run_id,
                check_run_id, endpoint_id, node_id, trace_id, request_id, span_id, operation_id,
                stage, event_type, action, severity, outcome, error_code, message, duration_ms,
                object_type, object_id, attributes, evidence_refs, redaction_version, integrity_status
            )
            SELECT
                lpad(to_hex(g), 32, '0'),
                '1.0',
                CASE
                    WHEN g % 10 = 0 AND g <= 300000 THEN 'timeline'
                    WHEN g % 200 = 2 THEN 'timeline'
                    WHEN g % 5 = 0 THEN 'audit'
                    WHEN g % 5 = 4 THEN 'runtime'
                    ELSE 'timeline'
                END,
                'bench_scale_1m_v4',
                CASE
                    WHEN g % 10 = 0 AND g <= 300000 THEN 'worker'
                    WHEN g % 5 = 4 THEN (ARRAY['api','gateway','worker','host-agent'])[1 + (g % 4)]
                    ELSE (ARRAY['api','worker','gateway','orchestrator','host-agent'])[1 + (g % 5)]
                END,
                g,
                CASE
                    WHEN g % 200 = 2 THEN CAST(:ts_equal AS timestamptz)
                    ELSE CAST(:t_start AS timestamptz)
                         + ((g::float / 1000000.0) * interval '23 hours')
                         + ((g % 977) * interval '1 millisecond')
                END,
                CAST(:t_start AS timestamptz) + interval '23 hours 5 minutes',
                CASE WHEN g % 10 < 6 THEN :pa_id WHEN g % 10 < 9 THEN :pb_id ELSE NULL END,
                CASE WHEN g % 10 < 6 THEN :pa_key WHEN g % 10 < 9 THEN :pb_key ELSE 'system' END,
                CASE WHEN g % 10 < 9 THEN 'project' ELSE 'system' END,
                CASE WHEN g % 3 = 0 THEN 'user' ELSE 'service' END,
                CASE WHEN g % 3 = 0 THEN :uid_str ELSE 'worker-bench' END,
                :uid, 'bench_eng',
                CASE
                    WHEN g % 10 = 0 AND g <= 100000 THEN :tid_exp0
                    WHEN g % 10 = 0 AND g > 100000 AND g <= 200000 THEN :tid_exp1
                    WHEN g % 10 = 0 AND g > 200000 AND g <= 300000 THEN :tid_exp2
                    WHEN g % 10 < 6 AND g % 7 = 3 THEN :tid_main
                    ELSE NULL
                END,
                CASE
                    WHEN g % 10 = 0 AND g <= 100000 THEN :aid_exp0
                    WHEN g % 10 = 0 AND g > 100000 AND g <= 200000 THEN :aid_exp1
                    WHEN g % 10 = 0 AND g > 200000 AND g <= 300000 THEN :aid_exp2
                    WHEN g % 10 < 6 AND g % 7 = 3 THEN :aid_main
                    ELSE NULL
                END,
                NULL, NULL, NULL, NULL,
                NULL, NULL, NULL,
                CASE WHEN g % 2 = 0 THEN :trace_probe WHEN g % 3 = 0 THEN lpad(to_hex(g % 50000), 32, '0') ELSE '' END,
                lpad(to_hex(g % 100000), 16, '0') || 'req', '', '',
                (ARRAY['precheck','plan','sandbox','deploy','checks','endpoints'])[1 + (g % 6)],
                CASE
                    WHEN g % 200 = 2 THEN 'bench.equal_ts'
                    WHEN g % 5 = 0 THEN (ARRAY['deployment.create','validation.bind','report.generate'])[1 + (g % 3)]
                    WHEN g % 5 = 4 THEN 'api.error'
                    WHEN g % 10 < 5 THEN 'deployment.step.finished'
                    ELSE 'stage.transition'
                END,
                CASE WHEN g % 5 = 0 THEN 'deployment.create' ELSE '' END,
                CASE
                    WHEN g % 100 < 3 THEN 'CRITICAL'
                    WHEN g % 100 < 20 THEN 'ERROR'
                    WHEN g % 100 < 35 THEN 'WARNING'
                    WHEN g % 100 < 45 THEN 'DEBUG'
                    ELSE 'INFO'
                END,
                CASE
                    WHEN g % 100 < 12 THEN 'FAILED'
                    WHEN g % 100 < 17 THEN 'BLOCKED'
                    WHEN g % 100 < 21 THEN 'DENIED'
                    WHEN g % 100 < 31 THEN 'STARTED'
                    WHEN g % 100 < 34 THEN 'CANCELLED'
                    WHEN g % 100 < 40 THEN 'UNKNOWN'
                    ELSE 'SUCCEEDED'
                END,
                CASE
                    WHEN g % 20000 = 13 THEN 'E_RARE_BENCH'
                    WHEN g % 40 = 0 THEN 'E_BENCH_' || ((g / 40) % 8)::text
                    ELSE ''
                END,
                CASE
                    WHEN g % 20000 = 13 THEN 'benchmark rare failure anchor EXP_MARK_NONE g=' || g::text
                    WHEN g % 40 = 0 THEN 'benchmark step failed context code=' || (g % 8)::text || ' g=' || g::text
                    ELSE 'benchmark normal progress step=' || (g % 50)::text || ' g=' || g::text
                END,
                50 + (g % 900),
                'bench_scale_v4', (g % 20000)::text,
                jsonb_build_object('g', g, 'bench', 'scale_v4'), jsonb_build_array(), '1', 'VERIFIED'
            FROM generate_series(:g_lo, :g_hi) AS g
            """
        ),
        {**p, "g_lo": g_lo, "g_hi": g_hi},
    )


@pytest.fixture(scope="module")
def scale_1m_env() -> dict[str, Any]:
    t_fixture_start = time.perf_counter()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    pg_ver = ""
    with SessionLocal() as s:
        # 防止上次异常中断残留 1M 行或活动导出
        s.execute(text("DELETE FROM diagnostic_events WHERE origin = :org"), {"org": BENCH_ORIGIN})
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
            state="CANCELLED", cancel_requested=True,
        ))
        s.commit()
        min_audit_id_next = int(s.scalar(select(func.coalesce(func.max(AuditLog.id), 0))) or 0) + 1
        pg_ver = str(s.scalar(text("SELECT version()")) or "")

    pw_hash = hash_password(BENCH_PASSWORD)
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as s:
        pa = Project(key=f"b1ma-{suffix}", name="1M基准项目A")
        pb = Project(key=f"b1mb-{suffix}", name="1M基准项目B")
        u_eng = User(username=f"beng-{suffix}", display_name="基准工程师", role="engineer", password_hash=pw_hash)
        u_adm = User(username=f"badm-{suffix}", display_name="基准管理员", role="admin", password_hash=pw_hash)
        s.add_all([pa, pb, u_eng, u_adm])
        s.flush()
        s.add_all([
            ProjectMember(project_id=pa.id, user_id=u_eng.id, role="engineer"),
            ProjectMember(project_id=pb.id, user_id=u_eng.id, role="engineer"),
        ])
        uid, adm_uid, pa_id, pb_id = u_eng.id, u_adm.id, pa.id, pb.id
        eng_name, adm_name = u_eng.username, u_adm.username

        t_main = ValidationTask(project_id=pa_id, created_by=uid, title="基准过滤主任务", request_key=uuid.uuid4().hex[:20], draft={})
        t_exps = [
            ValidationTask(project_id=pa_id, created_by=uid, title=f"基准并发导出任务{k}", request_key=uuid.uuid4().hex[:20], draft={})
            for k in range(3)
        ]
        s.add_all([t_main, *t_exps])
        s.flush()
        a_main = ValidationAttempt(task_id=t_main.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={}, aggregate_state="FAILED")
        a_exps = [
            ValidationAttempt(task_id=t.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={}, aggregate_state="SUCCEEDED")
            for t in t_exps
        ]
        s.add_all([a_main, *a_exps])
        s.commit()
        tid_main, aid_main = t_main.id, a_main.id
        tids_exp = [t.id for t in t_exps]
        aids_exp = [a.id for a in a_exps]

    h_eng = _login_real(eng_name, BENCH_PASSWORD)
    h_admin = _login_real(adm_name, BENCH_PASSWORD)

    now = utcnow()
    t_start = now - dt.timedelta(hours=23, minutes=30)
    ts_equal = t_start + dt.timedelta(hours=12)  # 固定完全相同微秒时间戳
    sql_params = {
        "pa_id": pa_id, "pb_id": pb_id, "pa_key": f"project:{pa_id}", "pb_key": f"project:{pb_id}",
        "uid": uid, "uid_str": str(uid), "t_start": t_start, "ts_equal": ts_equal,
        "tid_main": tid_main, "aid_main": aid_main,
        "tid_exp0": tids_exp[0], "aid_exp0": aids_exp[0],
        "tid_exp1": tids_exp[1], "aid_exp1": aids_exp[1],
        "tid_exp2": tids_exp[2], "aid_exp2": aids_exp[2],
        "trace_probe": TRACE_PROBE,
    }

    mem_before = _memory_snapshot("before_insert_100k")
    # 第一阶段：插入 100k 行 + ANALYZE + 100k 基准
    with SessionLocal() as s:
        t0 = time.perf_counter()
        _bulk_insert_sql(s, 1, 100000, sql_params)
        s.commit()
        insert_100k_s = time.perf_counter() - t0
        t_an0 = time.perf_counter()
        s.execute(text("ANALYZE diagnostic_events"))
        s.commit()
        analyze_100k_s = time.perf_counter() - t_an0

    f_100k = t_start.isoformat()
    t_100k = (t_start + dt.timedelta(hours=23)).isoformat()
    f_100k_1h = t_start.isoformat()
    t_100k_1h = (t_start + dt.timedelta(hours=1)).isoformat()
    base_a = f"/api/v1/projects/{pa_id}"

    with TestClient(app) as c:
        def get_ok_100k(params: dict[str, Any]) -> dict[str, Any]:
            r = c.get(f"{base_a}/diagnostics/events", params=params, headers=h_eng)
            assert r.status_code == 200, r.text
            return r.json()

        w100k_page = _bench(lambda: get_ok_100k({"from": f_100k, "to": t_100k, "category": "timeline", "limit": 50}), runs=10)
        w100k_task = _bench(lambda: get_ok_100k({"task_id": tid_main, "severity": "ERROR,CRITICAL", "outcome": "FAILED,STARTED", "limit": 50}), runs=10)
        w100k_err = _bench(lambda: get_ok_100k({"from": f_100k, "to": t_100k, "error_code": "E_BENCH_3", "limit": 50}), runs=10)

        def cursor_10_chain_100k() -> list[float]:
            page_times = []
            cursor = None
            seen = set()
            for _ in range(10):
                p: dict[str, Any] = {"from": f_100k, "to": t_100k, "category": "timeline", "limit": 200}
                if cursor:
                    p["cursor"] = cursor
                t0 = time.perf_counter()
                r = c.get(f"{base_a}/diagnostics/events", params=p, headers=h_eng)
                page_times.append((time.perf_counter() - t0) * 1000.0)
                assert r.status_code == 200
                b = r.json()
                for it in b["items"]:
                    assert it["event_id"] not in seen
                    seen.add(it["event_id"])
                cursor = b["next_cursor"]
            return page_times

        page_samples_100k: list[float] = []
        for _ in range(10):
            page_samples_100k.extend(cursor_10_chain_100k())
        sum100k_1h = _bench(
            lambda: _http_json(c, f"{base_a}/diagnostics/summary", {"from": f_100k_1h, "to": t_100k_1h, "category": "timeline"}, h_eng),
            runs=10,
        )
        sum100k_24h = _bench(
            lambda: _http_json(c, f"{base_a}/diagnostics/summary", {"from": f_100k, "to": t_100k, "category": "timeline"}, h_eng),
            runs=10,
        )

    # 第二阶段：插入至完整 1,000,000 行 + ANALYZE
    with SessionLocal() as s:
        t0 = time.perf_counter()
        _bulk_insert_sql(s, 100001, 1000000, sql_params)
        s.commit()
        insert_900k_more_s = time.perf_counter() - t0
        t_an1 = time.perf_counter()
        s.execute(text("ANALYZE diagnostic_events"))
        s.commit()
        analyze_1m_s = time.perf_counter() - t_an1

    # 每个导出任务补充真实 AuditLog（走 record_audit 写源表 + 投影）用于审计导出
    with SessionLocal() as s:
        eng_user = s.get(User, uid)
        for k in range(3):
            for j in range(20):
                record_audit(
                    s, action="deployment.bind", user=eng_user, project_id=pa_id, task_id=tids_exp[k],
                    attempt_id=aids_exp[k], object_type="validation_task", object_id=str(tids_exp[k]),
                    detail={"mark": f"EXP_AUDIT_MARK_{k}", "seq": j},
                )
        s.commit()

    # 验证 1M 精确分布与 5,000 等时戳行
    with SessionLocal() as s:
        total_1m = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.origin == BENCH_ORIGIN)) or 0)
        proj_a_cnt = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.origin == BENCH_ORIGIN, DiagnosticEvent.project_id == pa_id, DiagnosticEvent.scope == "project",
        )) or 0)
        proj_b_cnt = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.origin == BENCH_ORIGIN, DiagnosticEvent.project_id == pb_id, DiagnosticEvent.scope == "project",
        )) or 0)
        sys_cnt = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.origin == BENCH_ORIGIN, DiagnosticEvent.project_id.is_(None), DiagnosticEvent.scope == "system",
        )) or 0)
        eq_ts_cnt = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.origin == BENCH_ORIGIN, DiagnosticEvent.occurred_at == ts_equal,
            DiagnosticEvent.project_id == pa_id,
        )) or 0)
        task_exp_counts = [
            int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
                DiagnosticEvent.task_id == tids_exp[k], DiagnosticEvent.category == "timeline",
            )) or 0)
            for k in range(3)
        ]
        last_analyze = s.execute(text("SELECT last_analyze FROM pg_stat_user_tables WHERE relname = 'diagnostic_events'")).scalar()
        hw_at_insert = int(s.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)

    mem_after_insert = _memory_snapshot("after_insert_1m")

    env = {
        "pa_id": pa_id, "pb_id": pb_id, "eng_uid": uid, "adm_uid": adm_uid,
        "h_eng": h_eng, "h_admin": h_admin, "base_a": base_a,
        "tid_main": tid_main, "aid_main": aid_main,
        "tids_exp": tids_exp, "aids_exp": aids_exp,
        "t_start": t_start.isoformat(), "t_end_24h": (t_start + dt.timedelta(hours=24)).isoformat(),
        "t_start_dt": t_start, "ts_equal": ts_equal,
        "f_24h": (now - dt.timedelta(hours=24)).isoformat(), "t_24h": now.isoformat(),
        "insert_100k_s": round(insert_100k_s, 4), "insert_900k_more_s": round(insert_900k_more_s, 4),
        "insert_1m_total_s": round(insert_100k_s + insert_900k_more_s, 4),
        "analyze_100k_s": round(analyze_100k_s, 4), "analyze_1m_s": round(analyze_1m_s, 4),
        "fixture_setup_s": round(time.perf_counter() - t_fixture_start, 3),
        "pg_version": pg_ver, "last_analyze": last_analyze.isoformat() if last_analyze else None,
        "counts": {
            "origin_total": total_1m, "project_a": proj_a_cnt, "project_b": proj_b_cnt,
            "system_null": sys_cnt, "equal_ts_project_a": eq_ts_cnt, "task_exp_timeline_counts": task_exp_counts,
        },
        "hw_after_insert": hw_at_insert,
        "mem_before_insert": mem_before, "mem_after_insert": mem_after_insert,
        "storage_free_bytes_before": shutil.disk_usage(settings.storage_path).free,
        "benchmark_100k": {
            "rows": 100000, "bulk_insert_s": round(insert_100k_s, 4),
            "workloads": {
                "project_time_category_page": w100k_page,
                "task_severity_filter": w100k_task,
                "error_code_filter": w100k_err,
                "cursor_10page_chain_page_latencies": _stats(page_samples_100k),
                "summary_1h_window": sum100k_1h,
                "summary_24h_window": sum100k_24h,
            },
        },
        "min_audit_id_next": min_audit_id_next,
        "created_export_ids": [],
    }

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / "scale-insert-and-100k.json").write_text(
        json.dumps({k: v for k, v in env.items() if k not in ("h_eng", "h_admin", "t_start_dt", "ts_equal")},
                   ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )

    try:
        yield env
    finally:
        # 清理全部自建基准行与测试期新增审计投影，避免污染同库后续测试
        t_clean0 = time.perf_counter()
        with SessionLocal() as s:
            s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
                state="CANCELLED", cancel_requested=True,
            ))
            res_del = s.execute(text("DELETE FROM diagnostic_events WHERE origin = :org OR (audit_id IS NOT NULL AND audit_id >= :min_aid)"),
                                {"org": BENCH_ORIGIN, "min_aid": env["min_audit_id_next"]})
            deleted_cnt = max(0, int(res_del.rowcount or 0))
            s.commit()
            remain_bench = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.origin == BENCH_ORIGIN)) or 0)
            s.execute(text("ANALYZE diagnostic_events"))
            s.commit()
        # 清理自建导出记录与磁盘文件
        with SessionLocal() as s:
            rows_exp = list(s.scalars(select(DiagnosticExport).where(DiagnosticExport.requested_by.in_([uid, adm_uid]))).all())
            for r_exp in rows_exp:
                if r_exp.file_path:
                    try:
                        storage.delete(r_exp.file_path)
                    except Exception:
                        pass
                s.execute(delete(DiagnosticExport).where(DiagnosticExport.id == r_exp.id))
            s.commit()
        cleanup_info = {
            "deleted_diag_rows": deleted_cnt,
            "remaining_bench_origin_rows": remain_bench,
            "cleanup_seconds": round(time.perf_counter() - t_clean0, 3),
            "verified_clean": remain_bench == 0,
        }
        (RAW_DIR / "scale-cleanup.json").write_text(json.dumps(cleanup_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        assert remain_bench == 0


def _http_json(c: TestClient, url: str, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    r = c.get(url, params=params, headers=headers)
    assert r.status_code == 200, f"{url} {params} -> {r.status_code}: {r.text[:300]}"
    return r.json()


def test_d41_scale_1m_insert_distribution_and_100k_baseline(client, scale_1m_env):
    e = scale_1m_env
    cnt = e["counts"]
    assert cnt["origin_total"] == 1_000_000, cnt
    assert cnt["project_a"] == 600_000 and cnt["project_b"] == 300_000 and cnt["system_null"] == 100_000, cnt
    assert cnt["equal_ts_project_a"] == 5_000, f"完全相同微秒时间戳行数应为 5000: {cnt['equal_ts_project_a']}"
    assert cnt["task_exp_timeline_counts"] == [10_000, 10_000, 10_000], cnt["task_exp_timeline_counts"]
    assert e["last_analyze"] is not None, "插入后必须执行 ANALYZE diagnostic_events"

    # 真实 ACL 通过 JWT 访问项目 A 与项目 B（同一工程师账号均为两个项目成员）
    r_a = client.get(f"{e['base_a']}/diagnostics/events", params={"limit": 5}, headers=e["h_eng"])
    r_b = client.get(f"/api/v1/projects/{e['pb_id']}/diagnostics/events", params={"limit": 5}, headers=e["h_eng"])
    assert r_a.status_code == 200 and r_a.json()["items"], r_a.text
    assert r_b.status_code == 200 and r_b.json()["items"], r_b.text
    assert all(it["project_id"] == e["pa_id"] for it in r_a.json()["items"])
    assert all(it["project_id"] == e["pb_id"] for it in r_b.json()["items"])


def test_d41_scale_1m_pagination_and_filter_benchmarks(client, scale_1m_env):
    e = scale_1m_env
    base = e["base_a"]
    h = e["h_eng"]
    f24, t24 = e["t_start"], e["t_end_24h"]

    # 1. 项目 + 24h 窗口 + category 分页 limit=50（≥10 次计时）
    p_main = {"from": f24, "to": t24, "category": "timeline", "limit": 50}

    def run_main_page():
        body = _http_json(client, f"{base}/diagnostics/events", p_main, h)
        assert len(body["items"]) == 50
        assert all(it["project_id"] == e["pa_id"] and it["category"] == "timeline" for it in body["items"])
        return body

    w_main = _bench(run_main_page, runs=12, warmup=2)

    # 2. 连续 10 页游标翻页链路（每页 limit=200，跨页无重复 event_id，顺序一致，高水位固定）
    chain_total_ms: list[float] = []
    chain_page_samples: list[float] = []
    for _ in range(12):
        cursor = None
        seen: set[str] = set()
        prev_key: tuple[dt.datetime, str] | None = None
        hwm_seen = None
        t_chain0 = time.perf_counter()
        for page_idx in range(10):
            p = {"from": f24, "to": t24, "category": "timeline", "limit": 200}
            if cursor:
                p["cursor"] = cursor
            t0 = time.perf_counter()
            r = client.get(f"{base}/diagnostics/events", params=p, headers=h)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert r.status_code == 200, r.text
            body = r.json()
            items = body["items"]
            assert len(items) == 200, f"第 {page_idx} 页返回 {len(items)} != 200"
            cur_hw = body["coverage"]["high_watermark_id"]
            if hwm_seen is None:
                hwm_seen = cur_hw
            assert cur_hw == hwm_seen, "10 页翻页过程中高水位发生变化"
            for it in items:
                eid = it["event_id"]
                assert eid not in seen, f"游标翻页出现重复 event_id: {eid}"
                seen.add(eid)
                assert it["project_id"] == e["pa_id"], "项目 A 查询混入他项目事件"
                key = (dt.datetime.fromisoformat(it["occurred_at"].replace("Z", "+00:00")), eid)
                if prev_key is not None:
                    assert (key[0] < prev_key[0]) or (key[0] == prev_key[0] and key[1] < prev_key[1]), "游标顺序非 occurred_at DESC, event_id DESC"
                prev_key = key
            cursor = body["next_cursor"]
            assert cursor, f"第 {page_idx} 页游标意外终止"
            chain_page_samples.append(dt_ms)
        chain_total_ms.append((time.perf_counter() - t_chain0) * 1000.0)
        assert len(seen) == 2000

    # 3. task_id + severity + outcome 组合过滤
    p_task = {"task_id": e["tid_main"], "severity": "ERROR,CRITICAL,WARNING", "outcome": "FAILED,STARTED,BLOCKED", "limit": 50}
    exp_task_cnt = 0
    with SessionLocal() as s:
        exp_task_cnt = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.project_id == e["pa_id"], DiagnosticEvent.scope == "project",
            DiagnosticEvent.task_id == e["tid_main"],
            DiagnosticEvent.severity.in_(["ERROR", "CRITICAL", "WARNING"]),
            DiagnosticEvent.outcome.in_(["FAILED", "STARTED", "BLOCKED"]),
        )) or 0)
    assert exp_task_cnt > 1000

    def run_task_filter():
        body = _http_json(client, f"{base}/diagnostics/events", p_task, h)
        assert body["items"] and sum(body["coverage"]["sources"].values()) == exp_task_cnt
        for it in body["items"]:
            assert it["task_id"] == e["tid_main"] and it["severity"] in {"ERROR", "CRITICAL", "WARNING"}
            assert it["outcome"] in {"FAILED", "STARTED", "BLOCKED"}
        return body

    w_task = _bench(run_task_filter, runs=12, warmup=2)

    # 4. error_code 精确过滤（常用码与稀疏码各测）
    def make_err_runner(code: str):
        def _run():
            body = _http_json(client, f"{base}/diagnostics/events", {"from": f24, "to": t24, "error_code": code, "limit": 50}, h)
            assert body["items"] and all(it["error_code"] == code for it in body["items"])
            return body
        return _run

    w_err_common = _bench(make_err_runner("E_BENCH_3"), runs=12, warmup=2)
    w_err_rare = _bench(make_err_runner("E_RARE_BENCH"), runs=12, warmup=2)

    # 5. trace_id 过滤（部分索引）
    def run_trace():
        body = _http_json(client, f"{base}/diagnostics/events", {"from": f24, "to": t24, "trace_id": TRACE_PROBE, "limit": 200}, h)
        assert body["items"] and all(it["trace_id"] == TRACE_PROBE for it in body["items"])
        return body

    w_trace = _bench(run_trace, runs=12, warmup=2)

    # 6. q 关键词：默认 24h 窗内 + 无 task_id 超 7 天拒绝 + 指定 task_id 超 7 天允许
    def run_q_default():
        b = _http_json(client, f"{base}/diagnostics/events", {"q": "rare failure anchor", "limit": 50}, h)
        assert b["coverage"]["window_default"] == "last_24h"
        assert len(b["items"]) == 50 and all("rare failure anchor" in it["message"] for it in b["items"])
        return b

    w_q_default = _bench(run_q_default, runs=12, warmup=2)

    # 无 task_id 的 >7 天 q 查询 → 422 INVALID_TIME_RANGE
    from_8d = (e["t_start_dt"] - dt.timedelta(days=7)).isoformat()
    r_q_8d_no_task = client.get(f"{base}/diagnostics/events", params={"q": "rare failure anchor", "from": from_8d, "to": e["t_end_24h"]}, headers=h)
    assert r_q_8d_no_task.status_code == 422 and r_q_8d_no_task.json()["error_code"] == "INVALID_TIME_RANGE"

    # 指定 task_id 的 >7 天窗（10 天）q 查询 → 允许（200），且全部属于该 task 且匹配 q
    from_10d = (e["t_start_dt"] - dt.timedelta(days=9)).isoformat()
    p_q_task_10d = {"task_id": e["tid_main"], "q": "benchmark", "from": from_10d, "to": e["t_end_24h"], "limit": 50}

    def run_q_task_10d():
        body = _http_json(client, f"{base}/diagnostics/events", p_q_task_10d, h)
        assert body["items"] and all(it["task_id"] == e["tid_main"] for it in body["items"])
        return body

    w_q_task_10d = _bench(run_q_task_10d, runs=12, warmup=2)
    q_no_win = _http_json(client, f"{base}/diagnostics/events", {"task_id": e["tid_main"], "q": "benchmark", "limit": 50}, h)
    assert q_no_win["coverage"]["window_default"] == "task_scope_no_time_limit" and q_no_win["items"]

    # 7. 5,000 条完全相同微秒时间戳游标翻页（limit=200 → 25 页全部无重无漏）
    eq_expected = set()
    with SessionLocal() as s:
        eq_expected = set(s.scalars(select(DiagnosticEvent.event_id).where(
            DiagnosticEvent.project_id == e["pa_id"], DiagnosticEvent.event_type == "bench.equal_ts",
            DiagnosticEvent.occurred_at == e["ts_equal"],
        )).all())
    assert len(eq_expected) == 5000
    cursor = None
    eq_got: list[str] = []
    eq_pages = 0
    while True:
        p_eq: dict[str, Any] = {"event_type": "bench.equal_ts", "limit": 200}
        if cursor:
            p_eq["cursor"] = cursor
        body_eq = _http_json(client, f"{base}/diagnostics/events", p_eq, h)
        eq_got.extend(it["event_id"] for it in body_eq["items"])
        assert all(it["occurred_at"] == body_eq["items"][0]["occurred_at"] for it in body_eq["items"])
        eq_pages += 1
        cursor = body_eq["next_cursor"]
        if not cursor:
            break
        assert eq_pages < 40
    assert eq_pages == 25 and len(eq_got) == 5000 and set(eq_got) == eq_expected and len(set(eq_got)) == 5000

    # 8. 项目隔离与系统端点 ACL（1M 数据下）
    r_b = _http_json(client, f"/api/v1/projects/{e['pb_id']}/diagnostics/events", {"from": f24, "to": t24, "limit": 200}, h)
    assert r_b["items"] and all(it["project_id"] == e["pb_id"] and it["scope"] == "project" for it in r_b["items"])
    r_sys_nonadm = client.get("/api/v1/system/diagnostics/events", params={"limit": 50}, headers=h)
    assert r_sys_nonadm.status_code == 403

    workloads = {
        "project_24h_category_limit50": w_main,
        "cursor_10page_chain_limit200_total": _stats(chain_total_ms),
        "cursor_10page_chain_limit200_per_page": _stats(chain_page_samples),
        "task_severity_outcome_filter": w_task,
        "error_code_filter_common": w_err_common,
        "error_code_filter_rare": w_err_rare,
        "trace_id_filter": w_trace,
        "q_keyword_default_24h": w_q_default,
        "q_keyword_task_id_10d_window": w_q_task_10d,
    }
    slo_ok = all([
        _record_slo("1m_project_24h_category_p95", w_main["p95_ms"], SLO_PAGE_P95_MS),
        _record_slo("1m_cursor_per_page_p95", _stats(chain_page_samples)["p95_ms"], SLO_PAGE_P95_MS),
        _record_slo("1m_task_sev_out_p95", w_task["p95_ms"], SLO_PAGE_P95_MS),
        _record_slo("1m_error_code_common_p95", w_err_common["p95_ms"], SLO_PAGE_P95_MS),
        _record_slo("1m_error_code_rare_p95", w_err_rare["p95_ms"], SLO_PAGE_P95_MS),
        _record_slo("1m_trace_id_p95", w_trace["p95_ms"], SLO_PAGE_P95_MS),
    ])
    payload = {
        "scale_rows": 1_000_000, "workloads": workloads, "slo_results": dict(_SLO_RESULTS), "slo_pass": slo_ok,
        "task_filter_expected_count": exp_task_cnt,
        "equal_ts_5000_pages": eq_pages,
        "q_8d_no_task_status": r_q_8d_no_task.status_code,
    }
    (RAW_DIR / "scale-1m-queries.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert slo_ok, f"1M 分页/过滤 P95 超任务书 ≤1s 建议基线: {_SLO_RESULTS}"


def test_d41_scale_1m_summary_benchmarks_and_denominators(client, scale_1m_env):
    e = scale_1m_env
    base = e["base_a"]
    h = e["h_eng"]

    # 1h 窗口与 24h 窗口（显式窗口，保证边界确定、包含充足样本）
    f1 = (e["t_start_dt"] + dt.timedelta(hours=2)).isoformat()
    t1 = (e["t_start_dt"] + dt.timedelta(hours=3)).isoformat()
    f24, t24 = e["t_start"], e["t_end_24h"]
    p1 = {"from": f1, "to": t1}
    p24 = {"from": f24, "to": t24}

    def check_summary(params: dict[str, Any], label: str) -> dict[str, Any]:
        body = _http_json(client, f"{base}/diagnostics/summary", params, h)
        total = body["total_events"]
        assert total > 0, f"{label} total_events 为空"
        assert sum(b["count"] for b in body["buckets"]) == total, f"{label} buckets 计数之和 != total_events"
        assert body["denominators"]["event_count"] == total and body["denominators"]["events"] == total
        assert sum(body["by_severity"].values()) == total
        assert sum(body["by_category"].values()) == total
        assert sum(body["by_outcome"].values()) == total
        assert body["sampled"] is False and body["coverage"]["sampled"] is False
        assert len(body["buckets"]) <= 200
        return body

    b1_sample = check_summary(p1, "summary_1h")
    b24_sample = check_summary(p24, "summary_24h")

    # 与 SQL COUNT(*) 精确比对（同高水位、同过滤）
    with SessionLocal() as s:
        hw = int(s.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)
        sql_cnt_1h = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.project_id == e["pa_id"], DiagnosticEvent.scope == "project",
            DiagnosticEvent.occurred_at >= e["t_start_dt"] + dt.timedelta(hours=2),
            DiagnosticEvent.occurred_at < e["t_start_dt"] + dt.timedelta(hours=3),
            DiagnosticEvent.id <= hw,
        )) or 0)
        sql_cnt_24h = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.project_id == e["pa_id"], DiagnosticEvent.scope == "project",
            DiagnosticEvent.occurred_at >= e["t_start_dt"],
            DiagnosticEvent.occurred_at < e["t_start_dt"] + dt.timedelta(hours=24),
            DiagnosticEvent.id <= hw,
        )) or 0)
    assert b1_sample["total_events"] == sql_cnt_1h, (b1_sample["total_events"], sql_cnt_1h)
    assert b24_sample["total_events"] == sql_cnt_24h, (b24_sample["total_events"], sql_cnt_24h)

    # 计时各 ≥10 次（显式 1h、显式 24h、默认 24h 无参窗口）
    w_1h = _bench(lambda: _http_json(client, f"{base}/diagnostics/summary", p1, h), runs=12, warmup=1)
    w_24h = _bench(lambda: _http_json(client, f"{base}/diagnostics/summary", p24, h), runs=12, warmup=1)
    w_def24 = _bench(lambda: _http_json(client, f"{base}/diagnostics/summary", {}, h), runs=10, warmup=1)
    def_body = _http_json(client, f"{base}/diagnostics/summary", {}, h)
    assert def_body["window"]["window_default"] == "last_24h"
    assert sum(b["count"] for b in def_body["buckets"]) == def_body["total_events"]

    slo_ok = all([
        _record_slo("1m_summary_1h_p95", w_1h["p95_ms"], SLO_SUMMARY_P95_MS),
        _record_slo("1m_summary_24h_p95", w_24h["p95_ms"], SLO_SUMMARY_P95_MS),
        _record_slo("1m_summary_default_24h_p95", w_def24["p95_ms"], SLO_SUMMARY_P95_MS),
    ])
    payload = {
        "workloads": {"summary_1h": w_1h, "summary_24h": w_24h, "summary_default_24h": w_def24},
        "totals": {"1h": b1_sample["total_events"], "24h": b24_sample["total_events"], "default_24h": def_body["total_events"]},
        "buckets_sum_equals_total": True, "slo_pass": slo_ok,
    }
    (RAW_DIR / "scale-1m-summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert slo_ok, f"1M summary 聚合 P95 超任务书 ≤3s 建议基线: {w_1h['p95_ms']}, {w_24h['p95_ms']}"


def _walk_plan(node: dict[str, Any], node_types: list[str], indexes: list[str], seq_scan_tables: list[str], buffers: dict[str, int]) -> None:
    nt = node.get("Node Type", "")
    node_types.append(nt)
    if node.get("Index Name"):
        indexes.append(node["Index Name"])
    if nt == "Seq Scan":
        seq_scan_tables.append(str(node.get("Relation Name") or ""))
    buffers["hit"] += int(node.get("Shared Hit Blocks") or 0)
    buffers["read"] += int(node.get("Shared Read Blocks") or 0)
    for ch in node.get("Plans") or []:
        _walk_plan(ch, node_types, indexes, seq_scan_tables, buffers)


def test_d41_scale_1m_explain_analyze_buffers(scale_1m_env):
    e = scale_1m_env
    f_dt = e["t_start_dt"]
    t_dt = e["t_start_dt"] + dt.timedelta(hours=24)
    hw = e["hw_after_insert"]
    pa = e["pa_id"]

    cases: dict[str, Any] = {}
    page_conds_kw = dict(project_id=pa, is_system=False, from_at=f_dt, to_at=t_dt, high_watermark_id=hw)

    specs = [
        ("main_project_24h_category_page", build_event_filters(**page_conds_kw, category="timeline"), "page"),
        ("task_severity_outcome_filter", build_event_filters(
            **page_conds_kw, category="all", task_id=e["tid_main"], severity="ERROR,CRITICAL,WARNING", outcome="FAILED,STARTED,BLOCKED",
        ), "page"),
        ("error_code_exact", build_event_filters(**page_conds_kw, category="all", error_code="E_BENCH_3"), "page"),
        ("trace_id_filter", build_event_filters(**page_conds_kw, category="all", trace_id=TRACE_PROBE), "page"),
        ("q_keyword_default_24h", build_event_filters(**page_conds_kw, category="all", q="rare failure anchor"), "page"),
        ("summary_24h_count", build_event_filters(**page_conds_kw, category="all"), "count"),
        ("sources_groupby_coverage", build_event_filters(**page_conds_kw, category="timeline"), "group_source"),
    ]

    with SessionLocal() as s:
        pg_ver = str(s.scalar(text("SELECT version()")) or "")
        s.execute(text("SET LOCAL statement_timeout = '120s'"))
        for name, conds, kind in specs:
            if kind == "page":
                stmt = select(DiagnosticEvent.id, DiagnosticEvent.occurred_at, DiagnosticEvent.event_id).where(*conds).order_by(
                    DiagnosticEvent.occurred_at.desc(), DiagnosticEvent.event_id.desc(),
                ).limit(51)
            elif kind == "count":
                stmt = select(func.count(DiagnosticEvent.id)).select_from(DiagnosticEvent).where(*conds)
            else:
                stmt = select(DiagnosticEvent.source, func.count(DiagnosticEvent.id)).where(*conds).group_by(
                    DiagnosticEvent.source,
                ).order_by(func.count(DiagnosticEvent.id).desc()).limit(32)

            compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
            sql_str = str(compiled)
            pj = s.execute(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql_str}")).scalar()
            if isinstance(pj, str):
                pj = json.loads(pj)
            plan_root = pj[0]["Plan"]
            ntypes: list[str] = []
            idxs: list[str] = []
            seq_tables: list[str] = []
            bufs = {"hit": 0, "read": 0}
            _walk_plan(plan_root, ntypes, idxs, seq_tables, bufs)
            text_lines = s.execute(text(f"EXPLAIN (ANALYZE, BUFFERS) {sql_str}")).scalars().all()
            text_plan = "\n".join(str(x) for x in text_lines)
            has_idx = any(("Index" in t or "Bitmap" in t) for t in ntypes)
            cases[name] = {
                "sql": sql_str[:1500],
                "has_index_scan": has_idx,
                "indexes_used": sorted(set(idxs)),
                "node_types": sorted(set(ntypes)),
                "seq_scan_relations": sorted(set(seq_tables)),
                "seq_scan_on_diagnostic_events": "diagnostic_events" in seq_tables,
                "contains_seq_scan": "Seq Scan" in text_plan,
                "planning_time_ms": pj[0].get("Planning Time"),
                "execution_time_ms": pj[0].get("Execution Time"),
                "root_actual_total_time_ms": plan_root.get("Actual Total Time"),
                "shared_hit_blocks": bufs["hit"],
                "shared_read_blocks": bufs["read"],
                "plan_text": text_plan,
            }

    (EVIDENCE_DIR / "explain-1m.json").write_text(json.dumps({
        "mode": "L1_POSTGRES", "rows": 1_000_000, "postgres_version": pg_ver, "cases": cases,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for key in ("main_project_24h_category_page", "task_severity_outcome_filter", "error_code_exact", "trace_id_filter"):
        assert cases[key]["has_index_scan"], f"{key} 未走索引: {cases[key]['plan_text']}"
        assert not cases[key]["seq_scan_on_diagnostic_events"], f"{key} 对主表做了 Seq Scan: {cases[key]['plan_text']}"


def test_d41_scale_1m_export_create_p95_and_concurrent_exports(client, scale_1m_env):
    e = scale_1m_env
    base = e["base_a"]
    h = e["h_eng"]
    created_ids: list[str] = []

    # 提交导出 202 P95 测量（10 次真实创建计时，计时结束后立即取消释放并发额度与存储）
    create_samples_ms: list[float] = []
    orig_policy: dict[str, Any] = {}
    with SessionLocal() as s:
        orig_policy = load_policy(s)
    with SessionLocal() as s:
        adm_u = s.get(User, e["adm_uid"])
        update_policy(s, adm_u, {"export_max_concurrent": 4, "export_max_records": 200000})
        s.commit()
        pol_after = load_policy(s)
        assert pol_after["export_max_concurrent"] == 4

    try:
        for i in range(10):
            body = {"mode": "task", "task_id": e["tids_exp"][i % 3], "detail": "standard", "idempotency_key": f"create-slo-{uuid.uuid4().hex[:16]}"}
            t0 = time.perf_counter()
            r = client.post(f"{base}/diagnostics/exports", json=body, headers=h)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert r.status_code == 202, r.text
            create_samples_ms.append(dt_ms)
            eid = r.json()["export_id"]
            client.post(f"{base}/diagnostics/exports/{eid}/cancel", headers=h)
        create_stats = _stats(create_samples_ms)
        _record_slo("1m_export_create_202_p95", create_stats["p95_ms"], SLO_EXPORT_CREATE_P95_MS)

        # 并发创建 3 个各 10k 事件的任务导出
        exp_ids: list[str] = []
        job_ids: list[int] = []
        for k in range(3):
            r = client.post(
                f"{base}/diagnostics/exports",
                json={"mode": "task", "task_id": e["tids_exp"][k], "detail": "standard",
                      "idempotency_key": f"conc-3exp-{uuid.uuid4().hex[:16]}"},
                headers=h,
            )
            assert r.status_code == 202, r.text
            exp_ids.append(r.json()["export_id"])
            job_ids.append(r.json()["job_id"])
        created_ids = list(exp_ids)

        rss_before = _memory_snapshot("before_3_concurrent_exports")
        assert isinstance(rss_before.get("python_working_set_bytes"), int) and rss_before["python_working_set_bytes"] > 0, rss_before
        t_all0 = time.perf_counter()
        barrier = threading.Barrier(4)
        thread_results: list[dict[str, Any] | None] = [None, None, None]
        thread_errors: list[str | None] = [None, None, None]
        thread_elapsed_s: list[float | None] = [None, None, None]

        def worker(idx: int, eid: str, jid: int) -> None:
            try:
                with SessionLocal() as s:
                    job_obj = s.get(Job, jid)
                barrier.wait(timeout=30)
                t0 = time.perf_counter()
                res = handle_diagnostic_export({"export_id": eid}, job_obj)
                thread_elapsed_s[idx] = round(time.perf_counter() - t0, 4)
                thread_results[idx] = res
            except Exception as exc:
                thread_errors[idx] = f"{type(exc).__name__}: {exc}"

        threads = [
            threading.Thread(target=worker, args=(i, exp_ids[i], job_ids[i]), name=f"diag-exp-{i}", daemon=True)
            for i in range(3)
        ]
        for t in threads:
            t.start()
        barrier.wait(timeout=30)
        t_join0 = time.perf_counter()
        for t in threads:
            t.join(timeout=200)
        concurrent_wall_s = time.perf_counter() - t_join0
        assert all(not t.is_alive() for t in threads), "并发导出线程超时未结束"
        assert all(err is None for err in thread_errors), f"并发导出异常: {thread_errors}"
        assert all(res is not None and res.get("state") == "SUCCEEDED" for res in thread_results), thread_results
        rss_after = _memory_snapshot("after_3_concurrent_exports")

        exports_report = []
        for k, eid in enumerate(exp_ids):
            with SessionLocal() as s:
                row = s.get(DiagnosticExport, eid)
                assert row is not None and row.state == "SUCCEEDED", (row.state if row else None, row.error if row else None)
                zp = storage.object_path(row.file_path)
                fsize = row.file_size
                fsha = row.file_sha256
                rec_counts = dict(row.coverage.get("record_counts") or {})
            assert zp.is_file() and fsize == zp.stat().st_size
            report_out = EVIDENCE_DIR / f"verifier-conc-export-{k}.json"
            cmd = [sys.executable, str(VERIFIER), str(zp), "--expect-sha256", fsha, "--write-report", str(report_out)]
            proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=120)
            assert proc.returncode == 0, f"导出 {k} 离线验证失败:\n{proc.stdout}\n{proc.stderr}"

            with zipfile.ZipFile(zp, "r") as zf:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                tl_rows = [json.loads(ln) for ln in zf.read("events/timeline.jsonl").decode("utf-8").splitlines() if ln.strip()]
                au_rows = [json.loads(ln) for ln in zf.read("events/audit.jsonl").decode("utf-8").splitlines() if ln.strip()]
                task_ctx = json.loads(zf.read("context/task.json").decode("utf-8"))
                all_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in zf.namelist() if not n.endswith("/"))

            assert len(tl_rows) == 10_000, f"导出 {k} timeline 条数 {len(tl_rows)} != 10000"
            assert rec_counts.get("timeline") == 10_000
            assert task_ctx["task"]["id"] == e["tids_exp"][k]
            assert f"EXP_AUDIT_MARK_{k}" in all_text
            for j in range(3):
                if j != k:
                    assert f"EXP_AUDIT_MARK_{j}" not in all_text, f"导出 {k} 全包文本混入导出 {j} 审计标记"
            assert all(r["task_id"] == e["tids_exp"][k] for r in tl_rows)
            # 包内 events/*.jsonl 绝不混入其他两个导出任务的事件
            for j in range(3):
                other_tid = e["tids_exp"][j]
                if j != k:
                    assert all(r["task_id"] != other_tid for r in tl_rows), f"导出 {k} 混入任务 {j} 的时间线事件"
                    assert all(r.get("task_id") != other_tid for r in au_rows), f"导出 {k} 混入任务 {j} 的审计"
            # 核对 timeline event_id 集合与该任务 SQL 事件集合完全相等（最强不串包证据）
            with SessionLocal() as s:
                expected_eids = set(s.scalars(select(DiagnosticEvent.event_id).where(
                    DiagnosticEvent.task_id == e["tids_exp"][k], DiagnosticEvent.category == "timeline",
                )).all())
            assert {r["event_id"] for r in tl_rows} == expected_eids and len(expected_eids) == 10_000

            total_unique_records = rec_counts.get("timeline", 0) + rec_counts.get("audit", 0)
            build_s = thread_elapsed_s[k] or 0.0
            exports_report.append({
                "index": k, "export_id": eid, "task_id": e["tids_exp"][k],
                "build_seconds": build_s,
                "zip_size_bytes": fsize, "zip_sha256": fsha,
                "record_counts": rec_counts, "timeline_rows": len(tl_rows), "audit_rows": len(au_rows),
                "unique_source_records": total_unique_records,
                "per_export_records_per_second": round(total_unique_records / build_s, 2) if build_s > 0 else None,
                "offline_verifier_exit_code": proc.returncode,
                "isolated_task_context_and_events": True,
                "integrity_status": manifest.get("integrity_status"),
            })

        total_records_all = sum(x["unique_source_records"] for x in exports_report)
        summary_payload = {
            "concurrency": 3, "records_per_export": 10_000,
            "export_max_concurrent_policy_used": 4, "export_max_concurrent_policy_default": int(orig_policy["export_max_concurrent"]),
            "create_202_submit": create_stats,
            "concurrent_wall_seconds": round(concurrent_wall_s, 4),
            "parallel_threads_build_seconds": thread_elapsed_s,
            "total_wall_including_launch_seconds": round(time.perf_counter() - t_all0, 4),
            "aggregate_throughput_events_per_second": round(total_records_all / concurrent_wall_s, 2) if concurrent_wall_s > 0 else None,
            "total_unique_records_exported": total_records_all,
            "all_offline_verifier_exit_0": True,
            "exports": exports_report,
            "memory": {
                "rss_before_bytes": rss_before.get("python_working_set_bytes"),
                "rss_after_bytes": rss_after.get("python_working_set_bytes"),
                "python_peak_working_set_bytes_after": rss_after.get("python_peak_working_set_bytes"),
                "pg_container_mem_used_before": rss_before.get("pg_container_mem_used_bytes"),
                "pg_container_mem_used_after": rss_after.get("pg_container_mem_used_bytes"),
                "raw_snapshots": [rss_before, rss_after],
            },
        }
        (RAW_DIR / "scale-1m-concurrent-exports.json").write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        assert all(x["build_seconds"] < 60.0 for x in exports_report), "单个 10k 导出包生成超过任务书 ≤100MiB 1 分钟目标"
    finally:
        with SessionLocal() as s:
            # 恢复并发配额等策略为默认值
            for r_exp in list(s.scalars(select(DiagnosticExport).where(DiagnosticExport.id.in_(created_ids))).all()):
                if r_exp.state in ("QUEUED", "RUNNING"):
                    r_exp.state = "CANCELLED"
                    r_exp.cancel_requested = True
            s.commit()
        with SessionLocal() as s:
            adm_u = s.get(User, e["adm_uid"])
            restore_map = {
                "export_max_concurrent": int(orig_policy["export_max_concurrent"]),
                "export_max_records": int(orig_policy["export_max_records"]),
            }
            update_policy(s, adm_u, restore_map)
            s.commit()
            restored = load_policy(s)
            assert restored["export_max_concurrent"] == orig_policy["export_max_concurrent"]
            assert restored["export_max_records"] == orig_policy["export_max_records"]


def test_d41_scale_1m_cancel_and_quota_boundaries(client, scale_1m_env, monkeypatch):
    e = scale_1m_env
    import app.diagnostics.export as export_mod

    base = e["base_a"]
    h = e["h_eng"]
    pa = e["pa_id"]
    exp_cancel_running_thread_ids: list[str] = []

    # 确保起始无遗留活动导出
    with SessionLocal() as s:
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
            state="CANCELLED", cancel_requested=True,
        ))
        s.commit()
        orig_policy = load_policy(s)

    try:
        # --- 1. QUEUED 取消（HTTP cancel 与 service cancel_export 双路径） ---
        rq = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][0], "idempotency_key": f"cq-{uuid.uuid4().hex[:12]}"}, headers=h)
        assert rq.status_code == 202, rq.text
        eq1, jq1 = rq.json()["export_id"], rq.json()["job_id"]
        cq = client.post(f"{base}/diagnostics/exports/{eq1}/cancel", headers=h)
        assert cq.status_code == 200 and cq.json()["state"] == "CANCELLED" and cq.json()["cancel_requested"] is True
        with SessionLocal() as s:
            row1 = s.get(DiagnosticExport, eq1)
            jb1 = s.get(Job, jq1)
            assert row1.state == "CANCELLED" and row1.finished_at is not None and not row1.file_path
            assert jb1.cancel_requested is True and jb1.status == "CANCELLED"
        # 已取消导出即使后台 handler 被调度也不生成包、不覆盖状态
        with pytest.raises(ApiError) as exc_q:
            handle_diagnostic_export({"export_id": eq1}, None)
        assert exc_q.value.error_code == "CANCELLED"
        assert client.get(f"{base}/diagnostics/exports/{eq1}/download", headers=h).status_code != 200
        assert not export_mod._tmp_dir_for(eq1).exists()
        final_dir1 = export_mod._final_dir_for(eq1)
        assert not final_dir1.exists() or list(final_dir1.glob("*.zip")) == []
        # 终态不可重复取消语义：CANCELLED 幂等返回 200
        assert client.post(f"{base}/diagnostics/exports/{eq1}/cancel", headers=h).status_code == 200

        # service 直接取消 QUEUED
        with SessionLocal() as s:
            from app.diagnostics.export import create_export_with_status

            eng_u = s.get(User, e["eng_uid"])
            row_svc, _, created_svc = create_export_with_status(
                s, eng_u, project_id=pa, payload={"mode": "task", "task_id": e["tids_exp"][1]}, is_system=False,
            )
            assert created_svc is True
            ret_row = cancel_export(s, eng_u, row_svc.id, project_id=pa, is_system=False)
            assert ret_row.state == "CANCELLED" and ret_row.cancel_requested is True
            eq_svc = ret_row.id
        assert client.get(f"{base}/diagnostics/exports/{eq_svc}/download", headers=h).status_code != 200

        # --- 2. 模拟 RUNNING 状态取消 + 真实执行中后台取消 ---
        r_run = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][2], "idempotency_key": f"cr-{uuid.uuid4().hex[:12]}"}, headers=h)
        assert r_run.status_code == 202
        er1, jr1 = r_run.json()["export_id"], r_run.json()["job_id"]
        with SessionLocal() as s:
            s.get(DiagnosticExport, er1).state = "RUNNING"
            s.get(DiagnosticExport, er1).progress = 40
            s.get(Job, jr1).status = "RUNNING"
            s.commit()
        with SessionLocal() as s:
            eng_u = s.get(User, e["eng_uid"])
            ret_run = cancel_export(s, eng_u, er1, project_id=pa, is_system=False)
            assert ret_run.state == "CANCELLED" and ret_run.cancel_requested is True
        with SessionLocal() as s:
            jb_run = s.get(Job, jr1)
            assert jb_run.status == "CANCEL_REQUESTED" and jb_run.cancel_requested is True
        with pytest.raises(ApiError) as exc_r:
            handle_diagnostic_export({"export_id": er1}, None)
        assert exc_r.value.error_code == "CANCELLED"
        assert client.get(f"{base}/diagnostics/exports/{er1}/download", headers=h).status_code != 200
        fd_r1 = export_mod._final_dir_for(er1)
        assert not fd_r1.exists() or list(fd_r1.glob("*.zip")) == []

        # 真实运行中线程：进度推进到 50 时触发 cancel_export，验证后台清理半包与终态
        trig = {"fired": False}
        orig_set_progress = export_mod._set_progress

        def hooked_progress(export_id_arg: str, pct: int) -> None:
            orig_set_progress(export_id_arg, pct)
            if pct >= 50 and not trig["fired"]:
                trig["fired"] = True
                with SessionLocal() as s_cancel:
                    eng_u = s_cancel.get(User, e["eng_uid"])
                    cancel_export(s_cancel, eng_u, export_id_arg, project_id=pa, is_system=False)

        monkeypatch.setattr(export_mod, "_set_progress", hooked_progress)
        r_mid = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][0], "idempotency_key": f"cmid-{uuid.uuid4().hex[:12]}"}, headers=h)
        assert r_mid.status_code == 202
        e_mid, j_mid = r_mid.json()["export_id"], r_mid.json()["job_id"]
        exp_cancel_running_thread_ids.append(e_mid)
        with SessionLocal() as s:
            job_obj_mid = s.get(Job, j_mid)
        with pytest.raises(ApiError) as exc_mid:
            handle_diagnostic_export({"export_id": e_mid}, job_obj_mid)
        assert exc_mid.value.error_code == "CANCELLED" and trig["fired"] is True
        monkeypatch.undo()

        with SessionLocal() as s:
            row_mid = s.get(DiagnosticExport, e_mid)
            assert row_mid.state == "CANCELLED" and row_mid.cancel_requested is True
            assert not row_mid.file_path and row_mid.file_size == 0
        assert client.get(f"{base}/diagnostics/exports/{e_mid}/download", headers=h).status_code != 200
        assert not export_mod._tmp_dir_for(e_mid).exists(), "取消后临时目录未清理"
        fd_mid = export_mod._final_dir_for(e_mid)
        assert not fd_mid.exists() or list(fd_mid.glob("*")) == [], "取消后目标目录残留半包或临时 ZIP"

        # --- 3. 并发配额拒绝：export_max_concurrent=1 时新键 429 EXPORT_QUOTA_EXCEEDED，同幂等键 200 duplicate ---
        with SessionLocal() as s:
            adm_u = s.get(User, e["adm_uid"])
            update_policy(s, adm_u, {"export_max_concurrent": 1})
            s.commit()
        idem_k = f"conc-cap-{uuid.uuid4().hex[:12]}"
        r_cap1 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][0], "idempotency_key": idem_k}, headers=h)
        assert r_cap1.status_code == 202, r_cap1.text
        r_cap_dup = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][0], "idempotency_key": idem_k}, headers=h)
        assert r_cap_dup.status_code == 200 and r_cap_dup.json()["duplicate"] is True and r_cap_dup.json()["export_id"] == r_cap1.json()["export_id"]
        r_cap2 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][1], "idempotency_key": f"conc-cap-other-{uuid.uuid4().hex[:10]}"}, headers=h)
        assert r_cap2.status_code == 429 and r_cap2.json()["error_code"] == "EXPORT_QUOTA_EXCEEDED"
        client.post(f"{base}/diagnostics/exports/{r_cap1.json()['export_id']}/cancel", headers=h)

        # --- 4. 记录数配额超限（update_policy 调小 export_max_records=1000，10k 任务超限 → FAILED EXPORT_TOO_LARGE） ---
        with SessionLocal() as s:
            adm_u = s.get(User, e["adm_uid"])
            upd, _prev = update_policy(s, adm_u, {"export_max_records": 1000, "export_max_concurrent": int(orig_policy["export_max_concurrent"])})
            s.commit()
            assert upd["export_max_records"] == 1000
            assert load_policy(s)["export_max_records"] == 1000

        # 预览接口应提前给出 within_limit=False 警告
        prev = client.post(f"{base}/diagnostics/exports/preview", json={"mode": "task", "task_id": e["tids_exp"][2]}, headers=h)
        assert prev.status_code == 200 and prev.json()["within_limit"] is False and prev.json()["warnings"]

        r_big = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["tids_exp"][2], "idempotency_key": f"toobig-{uuid.uuid4().hex[:12]}"}, headers=h)
        assert r_big.status_code == 202, r_big.text
        e_big, j_big = r_big.json()["export_id"], r_big.json()["job_id"]
        with SessionLocal() as s:
            job_big = s.get(Job, j_big)
        with pytest.raises(ApiError) as exc_big:
            handle_diagnostic_export({"export_id": e_big}, job_big)
        assert exc_big.value.error_code == "EXPORT_TOO_LARGE", exc_big.value
        assert exc_big.value.status_code == 413
        with SessionLocal() as s:
            row_big = s.get(DiagnosticExport, e_big)
            assert row_big.state == "FAILED" and row_big.error.get("error_code") == "EXPORT_TOO_LARGE", (row_big.state, row_big.error)
            assert not row_big.file_path and row_big.file_sha256 == ""
            assert not (row_big.coverage or {}).get("record_counts"), "超限失败不得写入看似成功的 record_counts"
        assert not export_mod._tmp_dir_for(e_big).exists()
        fd_big = export_mod._final_dir_for(e_big)
        assert not fd_big.exists() or list(fd_big.glob("*.zip")) == [], "超配额失败残留 ZIP 文件"
        r_dl_big = client.get(f"{base}/diagnostics/exports/{e_big}/download", headers=h)
        assert r_dl_big.status_code != 200 and r_dl_big.status_code in (409, 410, 404)
        assert client.get(f"{base}/diagnostics/exports/{e_big}", headers=h).json()["state"] == "FAILED"

        quota_result = {
            "queued_cancel_state": "CANCELLED",
            "running_cancel_job_status": "CANCEL_REQUESTED",
            "mid_flight_thread_cancel": {"state": "CANCELLED", "tmp_dir_removed": True, "no_partial_zip": True, "download_http": client.get(f"{base}/diagnostics/exports/{e_mid}/download", headers=h).status_code},
            "concurrency_cap_429_error_code": r_cap2.json()["error_code"],
            "over_quota_records": {"policy_max_records": 1000, "task_records": 10000, "final_state": "FAILED", "error_code": row_big.error["error_code"], "partial_zip_left": False, "download_http": r_dl_big.status_code},
        }
        (RAW_DIR / "scale-1m-cancel-quota.json").write_text(json.dumps(quota_result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        monkeypatch.undo()
        # 恢复默认策略并提交，确保共享策略不泄漏到其他测试
        with SessionLocal() as s:
            adm_u = s.get(User, e["adm_uid"])
            restore_vals = {
                k: orig_policy[k]
                for k in ("export_max_records", "export_max_concurrent", "export_max_bytes", "export_max_uncompressed_bytes")
                if k in orig_policy
            }
            update_policy(s, adm_u, restore_vals)
            s.commit()
            after_policy = load_policy(s)
            for k, v in restore_vals.items():
                assert after_policy[k] == v, f"策略恢复失败: {k} {after_policy[k]} != {v}"
            s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
                state="CANCELLED", cancel_requested=True,
            ))
            s.commit()
