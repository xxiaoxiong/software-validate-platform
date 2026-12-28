"""D41 100k 事件查询/聚合 P50/P95 实测、EXPLAIN 索引验证与 10k 事件真实导出基准（落盘证据 JSON）。"""
from __future__ import annotations

import datetime as dt
import json
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql

from app.db import SessionLocal
from app.diagnostics.export import handle_diagnostic_export
from app.diagnostics.query import build_event_filters
from app.models import DiagnosticEvent, DiagnosticExport, Job, Project, User, utcnow
from app.security import create_access_token

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_PATH = ROOT / "artifacts" / "v4" / "diag" / "benchmark-100k.json"
VERIFIER = ROOT / "scripts" / "ci" / "verify_diagnostic_export.py"


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return round(sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac, 3)


def _bench_one(fn, runs: int = 8) -> dict:
    # 1 次预热后计时
    fn()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append(round((time.perf_counter() - t0) * 1000, 3))
    s = sorted(samples)
    return {
        "runs": runs,
        "samples_ms": samples,
        "p50_ms": _pct(s, 0.50),
        "p95_ms": _pct(s, 0.95),
        "min_ms": round(min(s), 3),
        "max_ms": round(max(s), 3),
        "mean_ms": round(statistics.mean(s), 3),
    }


def test_d41_benchmark_100k_queries_aggregation_explain_and_10k_export(client):
    now = utcnow()
    with SessionLocal() as s:
        u = User(username=f"bench-{uuid.uuid4().hex[:8]}", role="engineer", password_hash="x" * 60)
        pb = Project(key=f"bench-{uuid.uuid4().hex[:8]}", name="基准项目")
        po = Project(key=f"bencho-{uuid.uuid4().hex[:8]}", name="其他项目")
        s.add_all([u, pb, po])
        s.flush()
        from app.models import ProjectMember, ValidationTask

        s.add(ProjectMember(project_id=pb.id, user_id=u.id, role="engineer"))
        task = ValidationTask(project_id=pb.id, created_by=u.id, title="10k 基准任务", request_key=uuid.uuid4().hex[:16], draft={})
        s.add(task)
        s.flush()
        uid, pb_id, po_id, tid = u.id, pb.id, po.id, task.id
        h = {"Authorization": f"Bearer {create_access_token(user_id=u.id, username=u.username, role=u.role)}"}
        max_before = int(s.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)

        t_ins = time.perf_counter()
        # 纯 SQL generate_series 一次插入 100,000 行真实分布数据
        s.execute(text(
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
                md5('bench-v4-' || g::text) || g::text,
                '1.0',
                CASE WHEN g > 20000 AND g % 10 = 0 THEN 'audit' ELSE 'timeline' END,
                'bench', CASE WHEN g % 5 = 0 THEN 'api' WHEN g % 5 = 1 THEN 'gateway' ELSE 'worker' END,
                g,
                CAST(:t0 AS timestamptz) + ((g::float / 100000.0) * interval '50 minutes'),
                CAST(:t0 AS timestamptz) + ((g::float / 100000.0) * interval '50 minutes') + interval '1 second',
                CASE WHEN g % 5 = 0 THEN :po_id ELSE :pb_id END,
                'project:bench', 'project',
                'service', 'worker-bench', :uid, 'benchuser',
                CASE WHEN g <= 12500 AND g % 5 != 0 THEN :tid ELSE NULL END,
                NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                '', '', '', '',
                (ARRAY['precheck','plan','sandbox','deploy','checks','endpoints'])[1 + (g % 6)],
                CASE WHEN g % 100 < 5 THEN 'deployment.step.finished' ELSE 'stage.transition' END,
                '',
                CASE WHEN g % 100 < 5 THEN 'ERROR' WHEN g % 100 < 12 THEN 'WARNING' ELSE 'INFO' END,
                CASE WHEN g % 100 < 5 THEN 'FAILED' WHEN g % 100 < 12 THEN 'BLOCKED' ELSE 'SUCCEEDED' END,
                CASE WHEN g % 100 < 5 THEN 'E_BENCH_' || (g % 7) ELSE '' END,
                CASE WHEN g % 100 < 5 THEN 'benchmark step failed context ' || (g % 50)::text ELSE 'benchmark normal progress ' || (g % 50)::text END,
                50 + (g % 500),
                'bench_diag_v4', (g % 500)::text, '{}'::jsonb, '[]'::jsonb, '1', 'VERIFIED'
            FROM generate_series(1, 100000) AS g
            """
        ), {"t0": now - dt.timedelta(hours=1), "po_id": po_id, "pb_id": pb_id, "uid": uid, "tid": tid})
        insert_seconds = round(time.perf_counter() - t_ins, 3)
        s.execute(text("ANALYZE diagnostic_events"))
        s.commit()
        total_rows = int(s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.object_type == "bench_diag_v4")) or 0)
        pg_version = str(s.scalar(text("SELECT version()")) or "")

    assert total_rows == 100000

    f_iso = (now - dt.timedelta(minutes=55)).isoformat()
    t_iso = (now - dt.timedelta(minutes=5)).isoformat()
    base = f"/api/v1/projects/{pb_id}"

    workloads: dict[str, dict] = {}

    def _http_ok(url: str, params: dict) -> dict:
        r = client.get(url, params=params, headers=h)
        assert r.status_code == 200, f"{r.status_code}: {r.text[:300]}"
        return r.json()

    # 1. 项目 + 时间窗 + 分类分页
    w1_params = {"from": f_iso, "to": t_iso, "category": "timeline", "limit": 50}
    workloads["project_time_category_page"] = _bench_one(lambda: _http_ok(f"{base}/diagnostics/events", w1_params), runs=10)

    # 2. 游标连续翻页正确性 + 单页耗时
    def cursor_chain():
        seen = set()
        cursor = None
        for _ in range(5):
            p = dict(w1_params)
            if cursor:
                p["cursor"] = cursor
            body = _http_ok(f"{base}/diagnostics/events", p)
            for it in body["items"]:
                assert it["event_id"] not in seen
                seen.add(it["event_id"])
            cursor = body["next_cursor"]
            if not cursor:
                break
        assert len(seen) > 0

    workloads["cursor_5page_chain_correctness"] = _bench_one(cursor_chain, runs=6)

    # 3. task + severity 多维过滤
    workloads["task_severity_filter"] = _bench_one(
        lambda: _http_ok(f"{base}/diagnostics/events", {"task_id": tid, "severity": "ERROR", "limit": 50}), runs=10
    )

    # 4. error_code 高选择性过滤
    workloads["error_code_filter"] = _bench_one(
        lambda: _http_ok(f"{base}/diagnostics/events", {"from": f_iso, "to": t_iso, "error_code": "E_BENCH_3", "limit": 50}), runs=10
    )

    # 5. summary 聚合（默认窗口覆盖 1h 内 100k 行）
    workloads["summary_aggregation_1h_window"] = _bench_one(
        lambda: _http_ok(f"{base}/diagnostics/summary", {"from": f_iso, "to": t_iso, "category": "timeline"}), runs=7
    )

    # EXPLAIN (ANALYZE, BUFFERS) 检查真实查询构造器的 SQL 走索引
    explain_results = {}
    with SessionLocal() as s:
        for label, cat, extra_f in (
            ("project_time_cat_page", "timeline", {}),
            ("error_code_lookup", "all", {"error_code": "E_BENCH_3"}),
        ):
            f_dt = now - dt.timedelta(minutes=55)
            t_dt = now - dt.timedelta(minutes=5)
            conds = build_event_filters(
                project_id=pb_id, category=cat, from_at=f_dt, to_at=t_dt, high_watermark_id=max_before + 200000, **extra_f
            )
            stmt = select(DiagnosticEvent.id, DiagnosticEvent.occurred_at, DiagnosticEvent.event_id).where(*conds).order_by(
                DiagnosticEvent.occurred_at.desc(), DiagnosticEvent.event_id.desc()
            ).limit(50)
            compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
            plan_json = s.execute(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {compiled}")).scalar()
            if isinstance(plan_json, str):
                plan_json = json.loads(plan_json)
            root_node = plan_json[0]["Plan"]
            node_types: list[str] = []
            index_names: list[str] = []

            def walk(node):
                node_types.append(node.get("Node Type", ""))
                if node.get("Index Name"):
                    index_names.append(node["Index Name"])
                for child in node.get("Plans") or []:
                    walk(child)

            walk(root_node)
            explain_text_rows = s.execute(text(
                f"EXPLAIN (ANALYZE, BUFFERS) {compiled}"
            )).scalars().all()
            explain_text = "\n".join(str(line) for line in explain_text_rows)
            has_index = any(("Index" in nt or "Bitmap" in nt) for nt in node_types)
            explain_results[label] = {
                "has_index_scan": has_index,
                "node_types": sorted(set(node_types)),
                "indexes_used": sorted(set(index_names)),
                "execution_time_ms": root_node.get("Actual Total Time"),
                "plan_root_execution_time_ms": plan_json[0].get("Execution Time"),
                "contains_seq_scan": "Seq Scan" in explain_text,
                "plan_text": explain_text,
            }

    # 10k 事件任务导出耗时与离线校验（在 100k 库内，task 前 10k 事件专属关联）
    with SessionLocal() as s:
        from sqlalchemy import update

        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(state="CANCELLED", cancel_requested=True))
        s.commit()
    # 精确 10,000 条关联本 task 的事件（g <= 10000），验证真实 10k 导出耗时
    t_create0 = time.perf_counter()
    rc = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": tid, "detail": "standard"}, headers=h)
    create_seconds = round(time.perf_counter() - t_create0, 3)
    assert rc.status_code == 202, rc.text
    exp_id, job_id = rc.json()["export_id"], rc.json()["job_id"]

    with SessionLocal() as s:
        job_obj = s.get(Job, job_id)
    t_build0 = time.perf_counter()
    build_res = handle_diagnostic_export({"export_id": exp_id}, job_obj)
    build_seconds = round(time.perf_counter() - t_build0, 3)

    export_stats: dict = {}
    verifier_report = {}
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_id)
        assert row.state == "SUCCEEDED", row.error
        from app.storage.local import storage

        zpath = storage.object_path(row.file_path)
        zip_bytes = zpath.stat().st_size
        zip_sha = row.file_sha256
        assert build_res["state"] == "SUCCEEDED"

    proc = subprocess.run(
        [sys.executable, str(VERIFIER), str(zpath), "--expect-sha256", zip_sha],
        capture_output=True, text=True, cwd=str(ROOT), timeout=120,
    )
    verifier_ok = proc.returncode == 0
    if verifier_ok and proc.stdout.strip().startswith("{"):
        verifier_report = json.loads(proc.stdout)

    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_id)
        rec_counts = row.coverage.get("record_counts") or {}
    total_exported_records = rec_counts.get("audit", 0) + rec_counts.get("timeline", 0) + sum(
        rec_counts.get(k, 0) for k in ("runtime_api", "runtime_worker", "runtime_gateway", "runtime_host_agent")
    )
    assert rec_counts.get("timeline") == 10000, f"10k 任务导出 timeline 条数应为 10000: {rec_counts}"
    export_stats = {
        "export_id": exp_id,
        "record_counts": rec_counts,
        "unique_exported_source_records": total_exported_records,
        "create_web_request_seconds": create_seconds,
        "background_build_seconds": build_seconds,
        "zip_size_bytes": zip_bytes,
        "zip_sha256": zip_sha,
        "offline_verifier_ok": verifier_ok,
        "offline_verifier_files_checked": verifier_report.get("files_checked"),
        "effective_records_per_second": round(rec_counts.get("timeline", 0) / build_seconds, 1) if build_seconds > 0 else None,
    }

    # 清理基准行与测试导出，避免拖慢同库后续用例
    with SessionLocal() as s:
        from sqlalchemy import delete

        s.execute(delete(DiagnosticEvent).where(DiagnosticEvent.object_type == "bench_diag_v4"))
        s.commit()

    try:
        git_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True, timeout=10).stdout.strip())
    except Exception:
        git_sha, dirty = "unknown", True

    report = {
        "schema_version": "1.0",
        "evidence_id": "D41-diag-benchmark-100k",
        "generated_at": dt.datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "mode": "L1_POSTGRES",
        "runner_type": "pytest-testclient",
        "git_sha": git_sha,
        "dirty": dirty,
        "postgres_version": pg_version,
        "rows_inserted": total_rows,
        "bulk_insert_seconds": insert_seconds,
        "workloads": workloads,
        "explain": explain_results,
        "export_benchmark": export_stats,
        "thresholds_ms": {"page_p95_lt": 1000.0, "summary_p95_lt": 3000.0, "create_web_request_s_lt": 3.0},
    }
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 门禁断言
    assert workloads["project_time_category_page"]["p95_ms"] < 1000.0, workloads["project_time_category_page"]
    assert workloads["cursor_5page_chain_correctness"]["p95_ms"] < 5000.0
    assert workloads["task_severity_filter"]["p95_ms"] < 1000.0
    assert workloads["error_code_filter"]["p95_ms"] < 1000.0
    assert workloads["summary_aggregation_1h_window"]["p95_ms"] < 3000.0, workloads["summary_aggregation_1h_window"]
    assert explain_results["project_time_cat_page"]["has_index_scan"] is True
    assert explain_results["error_code_lookup"]["has_index_scan"] is True
    assert verifier_ok, f"10k 级导出离线验证失败: {proc.stdout}\n{proc.stderr}"
    assert create_seconds < 3.0, f"Web 创建请求耗时过长: {create_seconds}s"
    print(f"\nD41 BENCHMARK SUMMARY: {json.dumps({'p95_ms': {k: v['p95_ms'] for k, v in workloads.items()}, 'export': export_stats}, ensure_ascii=False)}")
