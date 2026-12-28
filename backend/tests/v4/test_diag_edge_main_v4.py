"""V4.1 诊断规模与边界验证切片 S1/S4 L1：D34 联合过滤精确预期核对 + D35/D36/D37 导出边界与离线核验。

独占数据库：vvp_test_bench（通过 VVP_TEST_DATABASE_URL 指定）。
所有用户均通过真实 POST /api/v1/auth/login 获取 JWT（不使用 get_current_user 覆盖）。
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import secrets
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

import app.diagnostics.export as export_mod
from app.audit import record_audit
from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.diagnostics.export import handle_diagnostic_export
from app.main import app
from app.models import (
    Artifact, DeploymentRecipe, DeploymentRun, DeploymentStep, DiagnosticEvent,
    DiagnosticExport, Job, LogFile, OSImage, Product, ProductVersion, Project,
    ProjectMember, Sandbox, SandboxTemplate, User, ValidationAttempt, ValidationTask, utcnow,
)
from app.security import hash_password
from app.storage.local import storage

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = ROOT / "artifacts" / "v4" / "diag-extra"
RAW_DIR = EVIDENCE_DIR / "raw"
VERIFIER = ROOT / "scripts" / "ci" / "verify_diagnostic_export.py"
EVENT_SCHEMA = json.loads((ROOT / "shared" / "schemas" / "diagnostic-event.schema.json").read_text(encoding="utf-8"))

LOGIN_PASSWORD = "EdgeSlicePass-12345"
_EDGE_METRICS: dict[str, Any] = {"d34": {}, "export_cases": [], "verifier_runs": []}


@pytest.fixture(scope="module", autouse=True)
def _persist_edge_metrics():
    yield
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / "edge-results.json").write_text(
        json.dumps(_EDGE_METRICS, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )


def _login_headers(username: str) -> dict[str, str]:
    with TestClient(app) as c:
        resp = c.post("/api/v1/auth/login", json={"username": username, "password": LOGIN_PASSWORD})
        assert resp.status_code == 200, f"真实登录失败 {username}: {resp.status_code} {resp.text}"
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture(scope="module")
def identities() -> dict[str, Any]:
    """创建真实 User（PBKDF2 口令哈希）并通过真实登录接口获取 JWT。"""
    pw_hash = hash_password(LOGIN_PASSWORD)
    suffix = uuid.uuid4().hex[:8]
    specs = {
        "eng": "engineer",
        "viewer": "viewer",
        "delivery": "delivery",
        "both_eng": "engineer",
        "proj_admin_nonplat": "engineer",
        "stranger": "engineer",
        "plat_admin": "admin",
    }
    out: dict[str, Any] = {"users": {}, "headers": {}, "usernames": {}}
    with SessionLocal() as s:
        for key, role in specs.items():
            uname = f"edg-{key[:6]}-{suffix}"
            u = User(username=uname, display_name=f"edge-{key}", role=role, password_hash=pw_hash)
            s.add(u)
            s.flush()
            out["users"][key] = u.id
            out["usernames"][key] = uname
        s.commit()
    for key in specs:
        out["headers"][key] = _login_headers(out["usernames"][key])
    return out


# ---------------------------------------------------------------------------
# D34：独立纯 Python 预期筛选器（不调用 SQLAlchemy / build_event_filters）
# ---------------------------------------------------------------------------
def _parse_iso_utc(raw: str | None) -> dt.datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    v = dt.datetime.fromisoformat(s)
    if v.tzinfo is None:
        return v.replace(tzinfo=UTC)
    return v.astimezone(UTC)


def _csv_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (list, tuple, set)):
        parts = [str(x).strip() for x in val]
    else:
        parts = [p.strip() for p in str(val).split(",")]
    return [p for p in parts if p]


def _pure_expected_ids(
    specs: list[dict[str, Any]],
    *,
    project_id: int,
    params: dict[str, Any],
    now_utc: dt.datetime,
) -> list[str]:
    f_raw = params.get("from", params.get("from_at"))
    t_raw = params.get("to", params.get("to_at"))
    f_dt, t_dt = _parse_iso_utc(f_raw), _parse_iso_utc(t_raw)
    if f_dt is None and t_dt is None:
        if params.get("task_id") is not None or params.get("attempt_id") is not None:
            pass
        else:
            f_dt, t_dt = now_utc - dt.timedelta(hours=24), now_utc
    elif f_dt is not None and t_dt is None:
        t_dt = now_utc
    elif f_dt is None and t_dt is not None:
        f_dt = t_dt - dt.timedelta(hours=24)

    cat = params.get("category") or "all"
    sevs = [s.upper() for s in (_csv_list(params.get("severity")) + _csv_list(params.get("levels")))]
    outs = [o.upper() for o in _csv_list(params.get("outcome"))]
    srcs = _csv_list(params.get("sources")) + _csv_list(params.get("source"))
    ets = _csv_list(params.get("event_type"))
    kw = str(params.get("q") or "").strip().lower()
    only_fail = params.get("only_failures") in (True, "true", 1, "1")

    matched: list[dict[str, Any]] = []
    for r in specs:
        if r["project_id"] != project_id or r["scope"] != "project":
            continue
        if f_dt is not None and r["occurred_at"] < f_dt:
            continue
        if t_dt is not None and r["occurred_at"] >= t_dt:
            continue
        if cat != "all" and r["category"] != cat:
            continue
        if params.get("task_id") is not None and r["task_id"] != int(params["task_id"]):
            continue
        if params.get("attempt_id") is not None and r["attempt_id"] != int(params["attempt_id"]):
            continue
        if params.get("job_id") is not None and r["job_id"] != int(params["job_id"]):
            continue
        if params.get("sandbox_id") is not None and r["sandbox_id"] != int(params["sandbox_id"]):
            continue
        if params.get("deployment_run_id") is not None and r["deployment_run_id"] != int(params["deployment_run_id"]):
            continue
        if params.get("endpoint_id") is not None and r["endpoint_id"] != int(params["endpoint_id"]):
            continue
        if params.get("node_id") is not None and r["node_id"] != int(params["node_id"]):
            continue
        if sevs and r["severity"] not in sevs:
            continue
        if outs and r["outcome"] not in outs:
            continue
        if srcs and r["source"] not in srcs:
            continue
        skip = False
        for fld in ("stage", "error_code", "trace_id", "request_id", "object_type", "object_id"):
            if params.get(fld) is not None and str(params[fld]) != "" and str(r[fld]) != str(params[fld]):
                skip = True
                break
        if skip:
            continue
        if params.get("action"):
            act = str(params["action"])
            if r["event_type"] != act and r["action"] != act:
                continue
        if ets and r["event_type"] not in ets:
            continue
        if params.get("actor_id") is not None and str(params["actor_id"]) != "":
            aid = str(params["actor_id"])
            if aid.isdigit():
                if r["actor_id"] != aid and r["initiator_user_id"] != int(aid):
                    continue
            elif r["actor_id"] != aid:
                continue
        if params.get("user_id") is not None:
            uid = int(params["user_id"])
            if r["actor_id"] != str(uid) and r["initiator_user_id"] != uid:
                continue
        if only_fail and not (r["outcome"] in {"FAILED", "DENIED", "BLOCKED"} or r["severity"] in {"ERROR", "CRITICAL"}):
            continue
        if kw:
            hay = f"{r['message']}\n{r['event_type']}\n{r['error_code']}".lower()
            if kw not in hay:
                continue
        matched.append(r)

    # 稳定两次排序实现 (occurred_at DESC, event_id DESC)，避免浮点 timestamp 精度问题
    matched.sort(key=lambda r: r["event_id"], reverse=True)
    matched.sort(key=lambda r: r["occurred_at"], reverse=True)
    return [r["event_id"] for r in matched]


def _ev_spec(
    *,
    event_id: str,
    project_id: int | None,
    scope: str,
    occurred_at: dt.datetime,
    category: str = "timeline",
    task_id: int | None = None,
    attempt_id: int | None = None,
    severity: str = "INFO",
    outcome: str = "SUCCEEDED",
    source: str = "worker",
    error_code: str = "",
    trace_id: str = "",
    request_id: str = "",
    stage: str = "deploy",
    actor_id: str = "",
    initiator_user_id: int | None = None,
    event_type: str = "stage.transition",
    action: str = "",
    object_type: str = "",
    object_id: str = "",
    job_id: int | None = None,
    sandbox_id: int | None = None,
    deployment_run_id: int | None = None,
    endpoint_id: int | None = None,
    node_id: int | None = None,
    message: str = "普通验证消息",
) -> dict[str, Any]:
    return {
        "event_id": event_id, "project_id": project_id, "scope": scope, "occurred_at": occurred_at,
        "category": category, "task_id": task_id, "attempt_id": attempt_id, "severity": severity,
        "outcome": outcome, "source": source, "error_code": error_code, "trace_id": trace_id,
        "request_id": request_id, "stage": stage, "actor_id": actor_id, "initiator_user_id": initiator_user_id,
        "event_type": event_type, "action": action, "object_type": object_type, "object_id": object_id,
        "job_id": job_id, "sandbox_id": sandbox_id, "deployment_run_id": deployment_run_id,
        "endpoint_id": endpoint_id, "node_id": node_id, "message": message,
    }


def _spec_to_orm(spec: dict[str, Any], uid: int) -> DiagnosticEvent:
    pid = spec["project_id"]
    return DiagnosticEvent(
        event_id=spec["event_id"], schema_version="1.0", category=spec["category"], origin="edge_fixture",
        source=spec["source"], source_seq=0, occurred_at=spec["occurred_at"], observed_at=utcnow(),
        project_id=pid, project_scope_key=(f"project:{pid}" if pid else "system"), scope=spec["scope"],
        actor_type="user" if spec["actor_id"] else "service", actor_id=spec["actor_id"],
        initiator_user_id=spec["initiator_user_id"], username="edge_user" if spec["actor_id"] else "",
        task_id=spec["task_id"], attempt_id=spec["attempt_id"], job_id=spec["job_id"], job_attempt_no=None,
        sandbox_id=spec["sandbox_id"], deployment_run_id=spec["deployment_run_id"], check_run_id=None,
        endpoint_id=spec["endpoint_id"], node_id=spec["node_id"], trace_id=spec["trace_id"],
        request_id=spec["request_id"], span_id="", operation_id="", stage=spec["stage"],
        event_type=spec["event_type"], action=spec["action"],
        severity=spec["severity"], outcome=spec["outcome"], error_code=spec["error_code"],
        message=spec["message"], duration_ms=120, object_type=spec["object_type"], object_id=spec["object_id"],
        attributes={"bench_uid": uid}, evidence_refs=[], redaction_version="1", integrity_status="VERIFIED",
    )


def test_d34_joint_filter_expected_fixture_exact_match(client, identities):
    u_eng_id = identities["users"]["eng"]
    u_two_id = identities["users"]["delivery"]
    h = identities["headers"]["eng"]
    from_iso = "2026-12-20T12:00:00.250Z"
    to_iso = "2026-12-20T13:00:00.750Z"
    f_dt = _parse_iso_utc(from_iso)
    t_dt = _parse_iso_utc(to_iso)
    assert f_dt is not None and t_dt is not None

    with SessionLocal() as s:
        pa = Project(key=f"d34a-{uuid.uuid4().hex[:8]}", name="D34项目A")
        pb = Project(key=f"d34b-{uuid.uuid4().hex[:8]}", name="D34项目B")
        s.add_all([pa, pb])
        s.flush()
        s.add_all([
            ProjectMember(project_id=pa.id, user_id=u_eng_id, role="engineer"),
            ProjectMember(project_id=pa.id, user_id=u_two_id, role="delivery"),
        ])
        t1 = ValidationTask(project_id=pa.id, created_by=u_eng_id, title="D34任务1", request_key=uuid.uuid4().hex[:20], draft={})
        t2 = ValidationTask(project_id=pa.id, created_by=u_eng_id, title="D34任务2", request_key=uuid.uuid4().hex[:20], draft={})
        tb = ValidationTask(project_id=pb.id, created_by=u_eng_id, title="D34他项目任务", request_key=uuid.uuid4().hex[:20], draft={})
        s.add_all([t1, t2, tb])
        s.flush()
        a1 = ValidationAttempt(task_id=t1.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={})
        a2 = ValidationAttempt(task_id=t1.id, revision=2, request_key=uuid.uuid4().hex[:20], binding={})
        a3 = ValidationAttempt(task_id=t2.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={})
        ab = ValidationAttempt(task_id=tb.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={})
        s.add_all([a1, a2, a3, ab])
        s.flush()
        pa_id, pb_id = pa.id, pb.id
        t1_id, t2_id, tb_id = t1.id, t2.id, tb.id
        a1_id, a2_id, a3_id, ab_id = a1.id, a2.id, a3.id, ab.id

        cats = ["timeline", "audit", "runtime"]
        sev_pool = ["INFO", "ERROR", "WARNING", "CRITICAL", "DEBUG"]
        out_pool = ["SUCCEEDED", "FAILED", "STARTED", "BLOCKED", "DENIED", "CANCELLED", "SKIPPED", "UNKNOWN"]
        src_pool = ["worker", "api", "gateway", "orchestrator", "host-agent"]
        specs: list[dict[str, Any]] = []

        def add_spec(**kw):
            idx = len(specs)
            defaults = dict(
                event_id=f"ev-{idx:03d}-{uuid.uuid4().hex[:16]}", project_id=pa_id, scope="project",
                occurred_at=f_dt + dt.timedelta(seconds=45 + idx * 31, milliseconds=(idx * 17) % 900),
                category=cats[idx % 3], severity=sev_pool[idx % 5], outcome=out_pool[idx % 8],
                source=src_pool[idx % 5], task_id=t1_id if idx % 2 == 0 else t2_id,
                attempt_id=(a1_id if idx % 4 == 0 else (a2_id if idx % 4 == 2 else (a3_id if idx % 4 == 1 else None))),
                job_id=None, sandbox_id=None, deployment_run_id=None, endpoint_id=None, node_id=None,
                request_id="", object_id="", object_type="", error_code="", action="", event_type="stage.transition",
                stage=["deploy", "checks", "precheck", ""][idx % 4],
                actor_id=(str(u_eng_id) if idx % 3 == 0 else (str(u_two_id) if idx % 3 == 1 else "svc-worker")),
                initiator_user_id=(u_eng_id if idx % 4 == 0 else (u_two_id if idx % 4 == 1 else None)),
                trace_id=("a" * 32 if idx % 5 == 0 else ("b" * 32 if idx % 7 == 0 else "")),
                message=f"步骤进度 #{idx} stage_run",
            )
            defaults.update(kw)
            specs.append(defaults)

        # 毫秒级 UTC 边界行
        add_spec(occurred_at=f_dt - dt.timedelta(microseconds=1), message="BEFORE_FROM_1US")          # 0 排除
        add_spec(occurred_at=f_dt, message="AT_FROM_EXACT_MS alpha-boundary")                          # 1 包含
        add_spec(occurred_at=f_dt + dt.timedelta(microseconds=1), message="AFTER_FROM_1US")            # 2 包含
        add_spec(occurred_at=t_dt - dt.timedelta(milliseconds=1), message="BEFORE_TO_1MS")             # 3 包含
        add_spec(occurred_at=t_dt, message="AT_TO_EXACT_EXCLUDED")                                     # 4 排除
        add_spec(occurred_at=t_dt + dt.timedelta(milliseconds=1), message="AFTER_TO_EXCLUDED")         # 5 排除
        # 他项目与 system/legacy scope 干扰行（属性刻意命中常用过滤）
        add_spec(project_id=pb_id, occurred_at=f_dt + dt.timedelta(minutes=5), task_id=tb_id, attempt_id=ab_id,
                 severity="ERROR", outcome="FAILED", error_code="E_ALPHA",
                 message="100%_literal OTHER_PROJECT_DECOY")                                          # 6 排除
        add_spec(project_id=None, scope="system", occurred_at=f_dt + dt.timedelta(minutes=6),
                 category="audit", event_type="auth.login", action="auth.login", severity="ERROR", outcome="FAILED",
                 error_code="E_ALPHA", message="SYSTEM_SCOPE_DECOY 100%_literal")                       # 7 排除
        add_spec(project_id=None, scope="legacy", occurred_at=f_dt + dt.timedelta(minutes=7),
                 category="audit", event_type="auth.login", action="auth.login", message="LEGACY_SCOPE_DECOY")  # 8 排除
        add_spec(occurred_at=f_dt + dt.timedelta(minutes=8), severity="INFO", outcome="UNKNOWN", task_id=None,
                 attempt_id=None, message="TASK_NULL_IN_WINDOW")                                        # 9 包含

        # 20 条完全相同微秒时间戳事件（object_id=EQTS_GROUP 便于精确抽取）
        eq_ts = dt.datetime(2026, 12, 20, 12, 30, 0, 123000, tzinfo=UTC)
        eq_ids = []
        for i in range(20):
            eid = f"eqts-{i:03d}-fixed"
            eq_ids.append(eid)
            add_spec(
                event_id=eid, occurred_at=eq_ts, object_id="EQTS_GROUP", category="timeline",
                task_id=t1_id if i % 2 == 0 else t2_id, attempt_id=a1_id if i % 3 == 0 else (a2_id if i % 3 == 1 else None),
                severity=sev_pool[i % 5], outcome=out_pool[i % 8], source=src_pool[i % 5],
                message=(f"eq-tag 100%_literal 等时戳样本 {i}" if i % 2 == 0 else f"eq-tag 普通等时戳 {i}"),
            )

        # 填满至 74 行精确人工属性数据集
        special_msgs = [
            "消息含 100%_literal 字面量", "干扰项 100Xliteral 不应被通配匹配", "50%_off 促销样式文本",
            "50aboff 非字面干扰", "百分比 100%_literal 再次出现",
        ]
        while len(specs) < 65:
            i = len(specs)
            add_spec(
                severity=sev_pool[i % 5], outcome=out_pool[(i + 3) % 8], source=src_pool[i % 5],
                error_code=("E_ALPHA" if i % 6 == 0 else ("E_BETA_100%" if i % 11 == 0 else "")),
                event_type=("deployment.step.finished" if i % 3 == 0 else ("validation.draft_save" if i % 3 == 1 else "api.error")),
                action=("custom.action.bind" if i % 13 == 0 else ""),
                object_id=f"obj-{i % 7}",
                message=special_msgs[i % len(special_msgs)] + f" seq{i}",
            )
        # 剩余至 74：再补 5 条他项目、4 条 system/legacy（共 74 行）
        while len(specs) < 70:
            add_spec(project_id=pb_id, task_id=tb_id, attempt_id=ab_id, severity="ERROR", outcome="FAILED",
                     error_code="E_ALPHA", message=f"OTHER_PROJ_EXTRA_{len(specs)} 100%_literal")
        while len(specs) < 74:
            is_sys = len(specs) % 2 == 0
            add_spec(project_id=None, scope="system" if is_sys else "legacy", category="audit",
                     event_type="auth.login_failed" if is_sys else "auth.login", outcome="DENIED", severity="WARNING",
                     error_code="E_ALPHA", message=f"GLOBAL_SCOPE_DECOY_{len(specs)}")

        s.add_all([_spec_to_orm(sp, u_eng_id) for sp in specs])
        s.commit()

    url = f"/api/v1/projects/{pa_id}/diagnostics/events"
    summary_url = f"/api/v1/projects/{pa_id}/diagnostics/summary"
    base_win = {"from": from_iso, "to": to_iso}
    now_utc = utcnow()

    def fetch_all(params: dict[str, Any], limit: int = 23) -> tuple[list[str], list[dict[str, Any]]]:
        ids: list[str] = []
        bodies: list[dict[str, Any]] = []
        cursor = None
        for _ in range(50):
            p = dict(params)
            p["limit"] = limit
            if cursor:
                p["cursor"] = cursor
            r = client.get(url, params=p, headers=h)
            assert r.status_code == 200, f"{params} -> {r.status_code}: {r.text[:300]}"
            body = r.json()
            bodies.append(body)
            ids.extend(it["event_id"] for it in body["items"])
            cursor = body["next_cursor"]
            if not cursor:
                break
        return ids, bodies

    combos: list[tuple[str, dict[str, Any]]] = [
        ("window_only_all", {}),
        ("task_sev_out_multi", {"task_id": t1_id, "severity": "ERROR,WARNING", "outcome": "FAILED,BLOCKED,DENIED"}),
        ("attempt_cat_source", {"attempt_id": a1_id, "category": "timeline", "source": "worker"}),
        ("cat_audit_user_outcome", {"category": "audit", "user_id": u_eng_id, "outcome": "SUCCEEDED,UNKNOWN"}),
        ("user_id_second_user", {"user_id": u_two_id, "outcome": "SUCCEEDED,FAILED,STARTED,BLOCKED,UNKNOWN"}),
        ("error_code_exact_sev", {"error_code": "E_ALPHA", "severity": "ERROR"}),
        ("trace_stage", {"trace_id": "a" * 32, "stage": "deploy"}),
        ("q_literal_percent_under", {"q": "100%_literal"}),
        ("q_literal_50pct", {"q": "50%_off"}),
        ("q_error_code_pct", {"q": "E_BETA_100%"}),
        ("only_failures_sources", {"only_failures": True, "sources": "api,worker"}),
        ("task2_attempt3_outcomes", {"task_id": t2_id, "attempt_id": a3_id, "outcome": "DENIED,CANCELLED,SKIPPED,UNKNOWN"}),
        ("subwindow_levels_sources", {
            "from": "2026-12-20T12:10:00.125Z", "to": "2026-12-20T12:50:00.875Z",
            "levels": "INFO,CRITICAL", "sources": "gateway,orchestrator",
        }),
        ("actor_id_numeric_and_str", {"actor_id": str(u_eng_id), "outcome": "UNKNOWN,STARTED,SUCCEEDED"}),
        ("actor_id_service_str", {"actor_id": "svc-worker", "severity": "INFO,DEBUG"}),
        ("event_type_csv_action", {"event_type": "deployment.step.finished,api.error", "severity": "INFO,ERROR,WARNING"}),
        ("action_or_event_type", {"action": "custom.action.bind"}),
        ("object_id_equal_ts_subset", {"object_id": "EQTS_GROUP", "category": "timeline", "severity": "ERROR,INFO"}),
        ("from_only_no_to", {"from": "2026-12-20T12:20:00.000Z"}),
        ("task_only_no_time_window", {"task_id": t1_id}),
    ]

    combo_results = []
    for name, extra in combos:
        params = {**base_win, **extra}
        if name in ("from_only_no_to", "task_only_no_time_window"):
            params = dict(extra)
        exp_ids = _pure_expected_ids(specs, project_id=pa_id, params=params, now_utc=now_utc)
        got_ids, bodies = fetch_all(params, limit=7)
        assert len(got_ids) == len(set(got_ids)), f"{name}: 跨页出现重复 event_id"
        assert got_ids == exp_ids, (
            f"{name}: 联合过滤结果与独立预期不一致 missing={sorted(set(exp_ids) - set(got_ids))[:5]} "
            f"extra={sorted(set(got_ids) - set(exp_ids))[:5]} order_match={got_ids == exp_ids}"
        )
        hws = {b["coverage"]["high_watermark_id"] for b in bodies}
        assert len(hws) == 1, f"{name}: 分页过程高水位漂移 {hws}"

        # 聚合分母一致核对（对固定显式窗口组合）
        if "from" in params and "to" in params:
            sr = client.get(summary_url, params=params, headers=h)
            assert sr.status_code == 200, sr.text
            sbody = sr.json()
            assert sbody["total_events"] == len(exp_ids) == sbody["denominators"]["event_count"], (
                f"{name}: summary total_events={sbody['total_events']} 预期 {len(exp_ids)}"
            )
            assert sum(b["count"] for b in sbody["buckets"]) == sbody["total_events"]
            assert sum(sbody["by_severity"].values()) == sbody["total_events"]
        combo_results.append({"name": name, "expected_count": len(exp_ids), "exact_order_match": True})

    # 精确边界与通配符字面断言
    all_ids, _ = fetch_all(base_win, limit=50)
    all_set = set(all_ids)
    for idx in (1, 2, 3, 9):
        assert specs[idx]["event_id"] in all_set, f"边界内行 idx={idx} 被漏掉"
    for idx in (0, 4, 5, 6, 7, 8):
        assert specs[idx]["event_id"] not in all_set, f"窗口外/越权 scope 行 idx={idx} 被错误包含"

    lit_ids, _ = fetch_all({**base_win, "q": "100%_literal"}, limit=50)
    decoy_id = next(sp["event_id"] for sp in specs if "干扰项 100Xliteral" in sp["message"])
    assert decoy_id not in lit_ids, "% 或 _ 被当作 SQL LIKE 通配符匹配了非字面行"
    decoy50_id = next(sp["event_id"] for sp in specs if "50aboff" in sp["message"])
    lit50_ids, _ = fetch_all({**base_win, "q": "50%_off"}, limit=50)
    assert lit50_ids and decoy50_id not in lit50_ids

    # 非 UTC 时区 (+08:00 / -05:00) 等价 UTC，无时区按 UTC 且 assumed_utc=True
    r_cn = client.get(url, params={"from": "2026-12-20T20:00:00.250+08:00", "to": "2026-12-20T21:00:00.750+08:00", "limit": 200}, headers=h)
    assert r_cn.status_code == 200 and r_cn.json()["coverage"]["assumed_utc"] is False
    assert r_cn.json()["coverage"]["timezone"] == "UTC"
    assert {x["event_id"] for x in r_cn.json()["items"]} == all_set
    assert [x["event_id"] for x in r_cn.json()["items"]] == all_ids

    r_neg = client.get(url, params={"from": "2026-12-20T07:00:00.250-05:00", "to": "2026-12-20T08:00:00.750-05:00", "limit": 200}, headers=h)
    assert r_neg.status_code == 200 and {x["event_id"] for x in r_neg.json()["items"]} == all_set

    r_naive = client.get(url, params={"from": "2026-12-20T12:00:00.250", "to": "2026-12-20T13:00:00.750", "limit": 200}, headers=h)
    assert r_naive.status_code == 200 and r_naive.json()["coverage"]["assumed_utc"] is True
    assert {x["event_id"] for x in r_naive.json()["items"]} == all_set

    # 非法时间范围：from >= to / 超 30 天 / q 超 7 天（无 task_id）→ 422
    assert client.get(url, params={"from": to_iso, "to": from_iso}, headers=h).status_code == 422
    r_q7 = client.get(url, params={"q": "eq-tag", "from": "2026-12-12T00:00:00Z", "to": "2026-12-20T13:00:00Z"}, headers=h)
    assert r_q7.status_code == 422 and r_q7.json()["error_code"] == "INVALID_TIME_RANGE"

    # 严格翻 5 页：无重复、无遗漏，且覆盖等时戳行
    win_exp = _pure_expected_ids(specs, project_id=pa_id, params={**base_win, "category": "timeline"}, now_utc=now_utc)
    n_win = len(win_exp)
    assert n_win >= 5
    page_limit = next(lim for lim in range(1, n_win + 1) if 4 * lim < n_win <= 5 * lim)
    cursor = None
    five_pages_ids: list[str] = []
    pages_used = 0
    for page_no in range(1, 6):
        p: dict[str, Any] = {**base_win, "category": "timeline", "limit": page_limit}
        if cursor:
            p["cursor"] = cursor
        resp = client.get(url, params=p, headers=h)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["items"], f"第 {page_no} 页为空（预期恰好 5 页非空）"
        five_pages_ids.extend(it["event_id"] for it in body["items"])
        pages_used += 1
        cursor = body["next_cursor"]
        if page_no < 5:
            assert cursor, f"第 {page_no} 页后游标提前终止（总页数不足 5）"
    assert cursor is None, "第 5 页后仍存在多余第 6 页"
    assert pages_used == 5
    assert len(five_pages_ids) == n_win and len(set(five_pages_ids)) == n_win
    assert five_pages_ids == win_exp, "5 页翻页集合或顺序与预期不一致"

    # 20 条完全等时戳纯 tie-break 翻页（limit=6 跨 4 页）
    eq_exp = sorted(eq_ids, reverse=True)
    cursor = None
    eq_seen: list[str] = []
    eq_pages = 0
    while True:
        p_eq: dict[str, Any] = {**base_win, "object_id": "EQTS_GROUP", "limit": 6}
        if cursor:
            p_eq["cursor"] = cursor
        rb = client.get(url, params=p_eq, headers=h)
        assert rb.status_code == 200
        jb = rb.json()
        eq_seen.extend(it["event_id"] for it in jb["items"])
        eq_pages += 1
        cursor = jb["next_cursor"]
        if not cursor:
            break
    assert eq_pages == 4 and len(eq_seen) == 20 and eq_seen == eq_exp

    # 他项目查询仅返回他项目行（同一工程师账号无越权）
    with SessionLocal() as s:
        s.add(ProjectMember(project_id=pb_id, user_id=u_eng_id, role="engineer"))
        s.commit()
    rb_proj = client.get(f"/api/v1/projects/{pb_id}/diagnostics/events", params={**base_win, "limit": 200}, headers=h)
    assert rb_proj.status_code == 200
    pb_items = rb_proj.json()["items"]
    assert pb_items and all(it["project_id"] == pb_id for it in pb_items)
    assert not ({it["event_id"] for it in pb_items} & all_set)

    _EDGE_METRICS["d34"] = {
        "fixture_rows_total": len(specs),
        "project_a_window_rows": len(all_ids),
        "equal_timestamp_rows": len(eq_ids),
        "combos_verified": len(combo_results),
        "combo_details": combo_results,
        "strict_five_page_count": n_win,
        "strict_five_page_limit": page_limit,
        "timezone_and_naive_equivalence": "PASS",
        "literal_percent_underscore": "PASS",
    }


# ---------------------------------------------------------------------------
# D35 / D36 / D37：导出边界 fixture 与辅助函数
# ---------------------------------------------------------------------------
def _build_export_fixture(identities: dict[str, Any]) -> dict[str, Any]:
    """创建两个真实项目、两个 attempt、真实 Run/Step/LogFile、审计与事件（带唯一标记）。"""
    suffix = uuid.uuid4().hex[:8]
    eng_id = identities["users"]["eng"]
    adm_id = identities["users"]["plat_admin"]
    with SessionLocal() as s:
        p1 = Project(key=f"expa-{suffix}", name="导出边界项目A")
        p2 = Project(key=f"expb-{suffix}", name="导出边界项目B")
        s.add_all([p1, p2])
        s.flush()
        s.add_all([
            ProjectMember(project_id=p1.id, user_id=eng_id, role="engineer"),
            ProjectMember(project_id=p2.id, user_id=identities["users"]["both_eng"], role="engineer"),
            ProjectMember(project_id=p1.id, user_id=identities["users"]["both_eng"], role="engineer"),
            ProjectMember(project_id=p1.id, user_id=identities["users"]["delivery"], role="delivery"),
            ProjectMember(project_id=p1.id, user_id=identities["users"]["viewer"], role="viewer"),
            ProjectMember(project_id=p1.id, user_id=identities["users"]["proj_admin_nonplat"], role="admin"),
        ])

        prod = Product(project_id=p1.id, name="边界验证产品")
        s.add(prod)
        s.flush()
        pv = ProductVersion(product_id=prod.id, version="4.1.0")
        s.add(pv)
        s.flush()
        art = Artifact(project_id=p1.id, product_version_id=pv.id, name="pkg.tar.gz", kind="tar", sha256="a" * 64)
        rec = DeploymentRecipe(project_id=p1.id, product_version_id=pv.id, name="标准部署", mode="docker", version=1,
                               state="published", spec={"steps": ["install"]})
        os_img = OSImage(project_id=p1.id, name="kylin-edge", arch="x86_64", os_version="V10",
                         path="images/kylin-edge.qcow2", sha256="b" * 64, verified=True)
        s.add_all([art, rec, os_img])
        s.flush()
        tmpl = SandboxTemplate(project_id=p1.id, os_image_id=os_img.id, name="tmpl-edge", version=1)
        s.add(tmpl)
        s.flush()
        sb = Sandbox(project_id=p1.id, name="sb-edge-1", state="STOPPED", backend="kvm", template_id=tmpl.id)
        s.add(sb)
        s.flush()

        t1 = ValidationTask(project_id=p1.id, created_by=eng_id, title="边界主任务", request_key=uuid.uuid4().hex[:20],
                            revision=2, draft={"note": "boundary-main"})
        t_other = ValidationTask(project_id=p1.id, created_by=eng_id, title="同项目无关任务", request_key=uuid.uuid4().hex[:20], draft={})
        t_p2 = ValidationTask(project_id=p2.id, created_by=identities["users"]["both_eng"], title="项目B任务", request_key=uuid.uuid4().hex[:20], draft={})
        s.add_all([t1, t_other, t_p2])
        s.flush()
        a1 = ValidationAttempt(task_id=t1.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={"rev": 1},
                               aggregate_state="FAILED", current_stage="deploy", sandbox_id=sb.id)
        a2 = ValidationAttempt(task_id=t1.id, revision=2, request_key=uuid.uuid4().hex[:20], binding={"rev": 2},
                               aggregate_state="SUCCEEDED", current_stage="endpoints")
        a_other = ValidationAttempt(task_id=t_other.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={}, aggregate_state="SUCCEEDED")
        a_p2 = ValidationAttempt(task_id=t_p2.id, revision=1, request_key=uuid.uuid4().hex[:20], binding={}, aggregate_state="SUCCEEDED")
        s.add_all([a1, a2, a_other, a_p2])
        s.flush()

        j1 = Job(project_id=p1.id, type="deployment.execute", status="FAILED",
                 context={"task_id": t1.id, "attempt_id": a1.id}, created_by=eng_id)
        s.add(j1)
        s.flush()
        run1 = DeploymentRun(project_id=p1.id, sandbox_id=sb.id, product_version_id=pv.id, artifact_id=art.id,
                             recipe_id=rec.id, mode="docker", state="FAILED", job_id=j1.id, artifact_sha256="c" * 64)
        s.add(run1)
        s.flush()
        a1.deployment_run_id = run1.id
        a1.deployment_job_id = j1.id

        # 步骤日志：step_ok 存在，step_missing 先真实写入物理文件，commit 后再删除磁盘文件
        step_ok_rel = f"logs/p{p1.id}/deployment/r{run1.id}-ok-{suffix}.log"
        step_miss_rel = f"logs/p{p1.id}/deployment/r{run1.id}-miss-{suffix}.log"
        storage.write_bytes(step_ok_rel, b"step prepare ok EDGE_OK_STEP_LOG_LINE\n")
        storage.write_bytes(step_miss_rel, b"to be deleted physically\n")
        st_ok = DeploymentStep(run_id=run1.id, seq=1, name="prepare", status="SUCCEEDED", exit_code=0,
                               log_path=step_ok_rel, command="echo ok")
        st_miss = DeploymentStep(run_id=run1.id, seq=2, name="install_missing_log", status="FAILED", exit_code=23,
                                 log_path=step_miss_rel, command="install --verbose")
        s.add_all([st_ok, st_miss])
        s.flush()
        lg_miss = LogFile(project_id=p1.id, name="step2.log", path=step_miss_rel, kind="deployment", source="guest",
                          task_id=t1.id, attempt_id=a1.id, deployment_run_id=run1.id, job_id=j1.id,
                          state="AVAILABLE", size_bytes=26)
        s.add(lg_miss)
        s.commit()
        # 物理删除被引用的步骤日志文件（保留 DB 中 DeploymentStep 与 LogFile 引用）
        storage.delete(step_miss_rel)
        assert not storage.object_path(step_miss_rel).exists()

        # 事件：两个 attempt、仅 attempt 关联、task 级（attempt_id NULL）、无关 task、他项目、system
        emit_event("deployment.step.finished", "T1_A1_TIMELINE_MARK_7f", session=s, project_id=p1.id, task_id=t1.id,
                   attempt_id=a1.id, job_id=j1.id, category="timeline", outcome="FAILED", severity="ERROR",
                   error_code="DEP_FAIL_EDGE", source="worker")
        emit_event("stage.transition", "T1_A1_SECOND_MARK_7f", session=s, project_id=p1.id, task_id=t1.id,
                   attempt_id=a1.id, category="timeline", outcome="STARTED", severity="INFO", source="orchestrator")
        emit_event("deployment.step.finished", "T1_A2_TIMELINE_MARK_7f", session=s, project_id=p1.id, task_id=t1.id,
                   attempt_id=a2.id, category="timeline", outcome="SUCCEEDED", severity="INFO", source="worker")
        emit_event("stage.transition", "T1_TASK_LEVEL_NULL_ATT_MARK_7f", session=s, project_id=p1.id, task_id=t1.id,
                   attempt_id=None, category="timeline", outcome="SUCCEEDED", severity="INFO", source="api")
        emit_event("deployment.step.finished", "ATTEMPT_ONLY_A1_MARK_7f", session=s, project_id=p1.id, task_id=None,
                   attempt_id=a1.id, category="timeline", outcome="SUCCEEDED", source="worker")
        emit_event("validation.draft_save", "OTHER_TASK_UNIQUE_MARKER_XYZ", session=s, project_id=p1.id,
                   task_id=t_other.id, attempt_id=a_other.id, category="timeline", outcome="SUCCEEDED", source="api")
        emit_event("deployment.step.finished", "PROJECT_B_SECRET_MARKER_XYZ", session=s, project_id=p2.id,
                   task_id=t_p2.id, attempt_id=a_p2.id, category="timeline", outcome="FAILED", severity="ERROR", source="worker")
        emit_event("api.error", "API_RUNTIME_EDGE_MARK_7f", session=s, project_id=p1.id, task_id=t1.id,
                   category="runtime", source="api", severity="WARNING", outcome="UNKNOWN")
        emit_event("service.started", "SYSTEM_SCOPE_EVENT_CANARY_XYZ", session=s, project_id=None, scope="system",
                   category="timeline", source="api", outcome="SUCCEEDED")

        record_audit(s, action="validation.bind", user=s.get(User, eng_id), project_id=p1.id, task_id=t1.id,
                     attempt_id=a1.id, object_type="validation_task", object_id=str(t1.id),
                     detail={"mark": "AUDIT_T1_A1_MARK_7f"})
        record_audit(s, action="validation.bind", user=s.get(User, eng_id), project_id=p1.id, task_id=t1.id,
                     attempt_id=a2.id, object_type="validation_task", object_id=str(t1.id),
                     detail={"mark": "AUDIT_T1_A2_MARK_7f"})
        record_audit(s, action="validation.create", user=s.get(User, eng_id), project_id=p1.id, task_id=t_other.id,
                     detail={"mark": "OTHER_TASK_AUDIT_MARK_XYZ"})
        record_audit(s, action="auth.login", user=s.get(User, eng_id), project_id=p1.id, scope="project",
                     task_id=t1.id, detail={"mark": "AUTH_PREFIX_TASK_CANARY_XYZ"})
        record_audit(s, action="project.member_add", user=s.get(User, eng_id), project_id=p1.id, scope="project",
                     task_id=t1.id, detail={"mark": "MEMBER_PREFIX_TASK_CANARY_XYZ"})
        record_audit(s, action="retention.policy_change", user=s.get(User, adm_id), project_id=None, scope="system",
                     detail={"mark": "SYSTEM_AUDIT_CANARY_XYZ"})
        s.commit()

    return {
        "p1": p1.id, "p2": p2.id, "t1": t1.id, "t_other": t_other.id, "t_p2": t_p2.id,
        "a1": a1.id, "a2": a2.id, "a_other": a_other.id, "a_p2": a_p2.id,
        "run": run1.id, "step_ok": st_ok.id, "step_miss": st_miss.id,
        "step_ok_rel": step_ok_rel, "step_miss_rel": step_miss_rel, "log_miss_id": lg_miss.id,
        "eng_id": eng_id, "adm_id": adm_id, "miss_step_name": "install_missing_log",
    }


@pytest.fixture()
def edge_export_env(identities) -> dict[str, Any]:
    with SessionLocal() as s:
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
            state="CANCELLED", cancel_requested=True,
        ))
        s.commit()
    return _build_export_fixture(identities)


def _run_export_handler(export_id: str, job_id: int | None) -> dict[str, Any]:
    job_obj = None
    if job_id is not None:
        with SessionLocal() as s:
            job_obj = s.get(Job, job_id)
    return handle_diagnostic_export({"export_id": export_id}, job_obj)


def _export_zip_path(export_id: str) -> Path:
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, export_id)
        assert row is not None, f"导出记录不存在 {export_id}"
        assert row.state == "SUCCEEDED", f"导出未成功 state={row.state} error={row.error}"
        return storage.object_path(row.file_path)


def _verify_zip_offline(zp: Path, expect_sha: str = "", write_report: Path | None = None) -> dict[str, Any]:
    cmd = [sys.executable, str(VERIFIER), str(zp)]
    if expect_sha:
        cmd.extend(["--expect-sha256", expect_sha])
    if write_report is not None:
        cmd.extend(["--write-report", str(write_report)])
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=120)
    report: dict[str, Any] = {}
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        report = {"raw_stdout": proc.stdout[-2000:]}
    _EDGE_METRICS["verifier_runs"].append({
        "zip_name": zp.name, "exit_code": proc.returncode, "ok": report.get("ok"),
    })
    assert proc.returncode == 0, f"离线验证器非零退出 ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    assert report.get("ok") is True, report
    return report


def _read_zip(zp: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    with zipfile.ZipFile(zp, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        contents = {n: zf.read(n) for n in zf.namelist() if not n.endswith("/")}
    return manifest, contents


def _jsonl_of(contents: dict[str, bytes], name: str) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in contents.get(name, b"").decode("utf-8").splitlines() if ln.strip()]


def _assert_event_schema_rows(rows: list[dict[str, Any]]) -> None:
    for r in rows:
        jsonschema.validate(instance=r, schema=EVENT_SCHEMA)


def test_d35_task_two_attempts_attempt_filter_and_mid_export_freeze(client, identities, edge_export_env, monkeypatch):
    e = edge_export_env
    base = f"/api/v1/projects/{e['p1']}"
    h_eng = identities["headers"]["eng"]

    # 1. 默认任务导出：包含两个 attempt，排除同项目其他 task / 其他项目 / 系统事件
    # （fixture 故意在 run1 挂了缺失日志供 D37 降级测试使用；本步选 audit/timeline 类别验证完整导出状态）
    r_def = client.post(
        f"{base}/diagnostics/exports",
        json={"mode": "task", "task_id": e["t1"], "categories": ["audit", "timeline"]}, headers=h_eng,
    )
    assert r_def.status_code == 202, r_def.text
    exp_def, job_def = r_def.json()["export_id"], r_def.json()["job_id"]
    res_def = _run_export_handler(exp_def, job_def)
    assert res_def["state"] == "SUCCEEDED"
    zp_def = _export_zip_path(exp_def)
    with SessionLocal() as s:
        sha_def = s.get(DiagnosticExport, exp_def).file_sha256
    ver_def = _verify_zip_offline(zp_def, sha_def, write_report=EVIDENCE_DIR / "verifier-d35-default.json")
    m_def, c_def = _read_zip(zp_def)

    assert m_def["task_ids"] == [e["t1"]] and set(m_def["attempt_ids"]) == {e["a1"], e["a2"]}
    assert m_def["integrity_status"] == "VERIFIED" and m_def["missing_ranges"] == []
    tl_def = _jsonl_of(c_def, "events/timeline.jsonl")
    au_def = _jsonl_of(c_def, "events/audit.jsonl")
    _assert_event_schema_rows(tl_def)
    _assert_event_schema_rows(au_def)
    tl_text = json.dumps(tl_def, ensure_ascii=False)
    au_text = json.dumps(au_def, ensure_ascii=False)
    for must in ("T1_A1_TIMELINE_MARK_7f", "T1_A2_TIMELINE_MARK_7f", "T1_TASK_LEVEL_NULL_ATT_MARK_7f", "ATTEMPT_ONLY_A1_MARK_7f"):
        assert must in tl_text, f"默认 task 导出缺少合法事件: {must}"
    assert "AUDIT_T1_A1_MARK_7f" in au_text and "AUDIT_T1_A2_MARK_7f" in au_text
    all_text_def = "\n".join(v.decode("utf-8", errors="replace") for v in c_def.values())
    for forbidden in (
        "OTHER_TASK_UNIQUE_MARKER_XYZ", "OTHER_TASK_AUDIT_MARK_XYZ", "PROJECT_B_SECRET_MARKER_XYZ",
        "SYSTEM_SCOPE_EVENT_CANARY_XYZ", "SYSTEM_AUDIT_CANARY_XYZ",
    ):
        assert forbidden not in all_text_def, f"导出包混入越界数据: {forbidden}"

    # 高水位核对
    h_diag = m_def["high_watermark"]["diag_max_id"]
    h_audit = m_def["high_watermark"]["audit_max_id"]
    tl_eids = [r["event_id"] for r in tl_def]
    with SessionLocal() as s:
        db_ids = s.scalars(select(DiagnosticEvent.id).where(DiagnosticEvent.event_id.in_(tl_eids))).all()
    assert db_ids and all(i <= h_diag for i in db_ids), "导出的时间线事件存在超过冻结高水位的行"
    assert au_def and all(r["audit_id"] <= h_audit for r in au_def)
    assert "observed_cutoff" in c_def["README.md"].decode("utf-8") and "高水位" in c_def["README.md"].decode("utf-8")
    assert "task" in m_def["consistency_note"] and m_def["cutoffs"]["task_relation_scope_only"] is True
    # 因果链上下文与结果文件
    tctx = json.loads(c_def["context/task.json"])
    assert {a["id"] for a in tctx["attempts"]} == {e["a1"], e["a2"]}
    assert "context/versions.json" in c_def and "results/checks.json" in c_def and "results/report-summary.json" in c_def
    assert ver_def["files_declared"] == ver_def["files_checked"]

    # HTTP 真实下载校验
    dl = client.get(f"{base}/diagnostics/exports/{exp_def}/download", headers=h_eng)
    assert dl.status_code == 200 and hashlib.sha256(dl.content).hexdigest() == dl.headers["x-export-sha256"] == sha_def

    # 2. 指定 attempt_ids=[a1]：排除 attempt_id=a2 的事件与审计
    r_a1 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a1"]]}, headers=h_eng)
    assert r_a1.status_code == 202, r_a1.text
    exp_a1, job_a1 = r_a1.json()["export_id"], r_a1.json()["job_id"]
    _run_export_handler(exp_a1, job_a1)
    zp_a1 = _export_zip_path(exp_a1)
    _verify_zip_offline(zp_a1)
    m_a1, c_a1 = _read_zip(zp_a1)
    assert m_a1["attempt_ids"] == [e["a1"]]
    tl_a1_text = json.dumps(_jsonl_of(c_a1, "events/timeline.jsonl"), ensure_ascii=False)
    au_a1_text = json.dumps(_jsonl_of(c_a1, "events/audit.jsonl"), ensure_ascii=False)
    assert "T1_A1_TIMELINE_MARK_7f" in tl_a1_text and "AUDIT_T1_A1_MARK_7f" in au_a1_text
    assert "T1_A2_TIMELINE_MARK_7f" not in tl_a1_text, "指定 attempt_ids=[a1] 时混入了 a2 时间线事件"
    assert "AUDIT_T1_A2_MARK_7f" not in au_a1_text, "指定 attempt_ids=[a1] 时混入了 a2 审计"
    assert [a["id"] for a in json.loads(c_a1["context/task.json"])["attempts"]] == [e["a1"]]

    # 不属于该 task 的 attempt_id 显式请求 → 404
    r_bad_att = client.post(
        f"{base}/diagnostics/exports",
        json={"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a_other"]]}, headers=h_eng,
    )
    assert r_bad_att.status_code == 404

    # 3. 导出进行中晚到事件冻结测试：hook 在后台处理生成中途写入晚到事件
    r_frz = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=h_eng)
    assert r_frz.status_code == 202, r_frz.text
    exp_frz, job_frz = r_frz.json()["export_id"], r_frz.json()["job_id"]
    late_written: dict[str, Any] = {}

    orig_fetch_diag = export_mod._fetch_diag_rows
    injected = {"done": False}

    def hooked_fetch_diag(*args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            with SessionLocal() as s2:
                ev_late = emit_event(
                    "deployment.step.finished", "LATE_DURING_EXPORT_TIMELINE_MARK_9z", session=s2,
                    project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"], category="timeline",
                    outcome="SUCCEEDED", source="worker",
                )
                au_late = record_audit(
                    s2, action="validation.bind", project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"],
                    object_type="validation_task", object_id=str(e["t1"]),
                    detail={"mark": "LATE_DURING_EXPORT_AUDIT_MARK_9z"},
                )
                s2.commit()
                late_written["event_id"] = ev_late["event_id"]
                late_written["audit_db_id"] = au_late.id
        return orig_fetch_diag(*args, **kwargs)

    monkeypatch.setattr(export_mod, "_fetch_diag_rows", hooked_fetch_diag)
    res_frz = _run_export_handler(exp_frz, job_frz)
    assert res_frz["state"] == "SUCCEEDED"
    assert injected["done"] is True and late_written
    zp_frz = _export_zip_path(exp_frz)
    _verify_zip_offline(zp_frz)
    m_frz, c_frz = _read_zip(zp_frz)
    frz_tl_text = json.dumps(_jsonl_of(c_frz, "events/timeline.jsonl"), ensure_ascii=False)
    frz_au_text = json.dumps(_jsonl_of(c_frz, "events/audit.jsonl"), ensure_ascii=False)
    assert "LATE_DURING_EXPORT_TIMELINE_MARK_9z" not in frz_tl_text, "冻结后晚到时间线事件混入 events/timeline.jsonl"
    assert "LATE_DURING_EXPORT_AUDIT_MARK_9z" not in frz_au_text, "冻结后晚到审计混入 events/audit.jsonl"
    assert late_written["event_id"] not in {r["event_id"] for r in _jsonl_of(c_frz, "events/timeline.jsonl")}
    assert all(r["audit_id"] < late_written["audit_db_id"] for r in _jsonl_of(c_frz, "events/audit.jsonl"))
    assert m_frz["high_watermark"]["diag_max_id"] > 0 and m_frz["high_watermark"]["observed_cutoff"]
    assert "不会进入本包" in m_frz["consistency_note"] or "不纳入本包" in c_frz["README.md"].decode("utf-8")

    # 确认晚到事件确实落库（只是被导出高水位正确排除）
    with SessionLocal() as s:
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(
            DiagnosticEvent.event_id == late_written["event_id"],
            DiagnosticEvent.id > m_frz["high_watermark"]["diag_max_id"],
        )) == 1

    _EDGE_METRICS["export_cases"].append({
        "case": "D35_task_attempt_and_mid_export_freeze",
        "default_timeline_rows": len(tl_def), "default_audit_rows": len(au_def),
        "attempt_a1_timeline_rows": len(_jsonl_of(c_a1, "events/timeline.jsonl")),
        "freeze_late_rows_excluded": 2, "result": "PASS",
    })


def test_d36_time_export_and_roles_cross_project_acl(client, identities, edge_export_env):
    e = edge_export_env
    base_p1 = f"/api/v1/projects/{e['p1']}"
    base_p2 = f"/api/v1/projects/{e['p2']}"
    h_eng = identities["headers"]["eng"]
    h_del = identities["headers"]["delivery"]
    h_view = identities["headers"]["viewer"]
    h_admin = identities["headers"]["plat_admin"]
    h_proj_admin_nonplat = identities["headers"]["proj_admin_nonplat"]
    h_both = identities["headers"]["both_eng"]
    h_stranger = identities["headers"]["stranger"]

    # --- D36 时间窗导出：半开区间 + 类别/级别/来源过滤 + 项目隔离 ---
    now = utcnow()
    w_from = now - dt.timedelta(hours=2)
    w_to = now - dt.timedelta(minutes=20)  # 远早于 observed_cutoff (now - 2s)
    in_ids = [f"time-in-{uuid.uuid4().hex[:10]}" for _ in range(3)]
    with SessionLocal() as s:
        s.add_all([
            DiagnosticEvent(event_id=in_ids[0], schema_version="1.0", category="timeline", origin="edge", source="worker",
                            occurred_at=w_from, observed_at=now, project_id=e["p1"], project_scope_key=f"project:{e['p1']}",
                            scope="project", actor_type="service", event_type="stage.transition", severity="ERROR",
                            outcome="FAILED", message="TIME_EXACT_FROM_WORKER_ERROR"),
            DiagnosticEvent(event_id=in_ids[1], schema_version="1.0", category="timeline", origin="edge", source="worker",
                            occurred_at=w_to - dt.timedelta(milliseconds=1), observed_at=now, project_id=e["p1"],
                            project_scope_key=f"project:{e['p1']}", scope="project", actor_type="service",
                            event_type="stage.transition", severity="ERROR", outcome="FAILED", message="TIME_BEFORE_TO_WORKER_ERROR"),
            DiagnosticEvent(event_id=in_ids[2], schema_version="1.0", category="timeline", origin="edge", source="worker",
                            occurred_at=w_from + dt.timedelta(minutes=10), observed_at=now, project_id=e["p1"],
                            project_scope_key=f"project:{e['p1']}", scope="project", actor_type="service",
                            event_type="stage.transition", severity="ERROR", outcome="FAILED", message="TIME_MID_WORKER_ERROR"),
            # 以下应被过滤条件排除
            DiagnosticEvent(event_id=f"to-exact-{uuid.uuid4().hex[:8]}", schema_version="1.0", category="timeline", origin="edge",
                            source="worker", occurred_at=w_to, observed_at=now, project_id=e["p1"], scope="project",
                            actor_type="service", event_type="stage.transition", severity="ERROR", outcome="FAILED", message="TIME_AT_TO_EXCLUDED"),
            DiagnosticEvent(event_id=f"sev-info-{uuid.uuid4().hex[:8]}", schema_version="1.0", category="timeline", origin="edge",
                            source="worker", occurred_at=w_from + dt.timedelta(minutes=5), observed_at=now, project_id=e["p1"],
                            scope="project", actor_type="service", event_type="stage.transition", severity="INFO",
                            outcome="SUCCEEDED", message="TIME_INFO_SEVERITY_EXCLUDED"),
            DiagnosticEvent(event_id=f"src-api-{uuid.uuid4().hex[:8]}", schema_version="1.0", category="timeline", origin="edge",
                            source="api", occurred_at=w_from + dt.timedelta(minutes=6), observed_at=now, project_id=e["p1"],
                            scope="project", actor_type="service", event_type="stage.transition", severity="ERROR",
                            outcome="FAILED", message="TIME_SOURCE_API_EXCLUDED"),
            DiagnosticEvent(event_id=f"p2-in-{uuid.uuid4().hex[:8]}", schema_version="1.0", category="timeline", origin="edge",
                            source="worker", occurred_at=w_from + dt.timedelta(minutes=7), observed_at=now, project_id=e["p2"],
                            scope="project", actor_type="service", event_type="stage.transition", severity="ERROR",
                            outcome="FAILED", message="TIME_OTHER_PROJECT_EXCLUDED"),
        ])
        s.commit()

    body_time = {
        "mode": "time", "from": w_from.isoformat(), "to": w_to.isoformat(),
        "categories": ["timeline"], "severity": ["ERROR"], "sources": ["worker"], "timezone": "Asia/Shanghai",
    }
    rt = client.post(f"{base_p1}/diagnostics/exports", json=body_time, headers=h_eng)
    assert rt.status_code == 202, rt.text
    exp_t, job_t = rt.json()["export_id"], rt.json()["job_id"]
    _run_export_handler(exp_t, job_t)
    zp_t = _export_zip_path(exp_t)
    _verify_zip_offline(zp_t)
    m_t, c_t = _read_zip(zp_t)
    tl_t = _jsonl_of(c_t, "events/timeline.jsonl")
    assert {r["event_id"] for r in tl_t} == set(in_ids), [r["message"] for r in tl_t]
    assert "context/query.json" in c_t and "context/task.json" not in c_t
    q_ctx = json.loads(c_t["context/query.json"])
    assert q_ctx["project_id"] == e["p1"] and q_ctx["timezone"] == "Asia/Shanghai"
    assert m_t["from"] == w_from.isoformat().replace("+00:00", "Z")

    # --- 角色范围：delivery 审计受限 vs engineer 完整审计 ---
    r_del = client.post(f"{base_p1}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=h_del)
    assert r_del.status_code == 202, r_del.text
    exp_del, job_del = r_del.json()["export_id"], r_del.json()["job_id"]
    _run_export_handler(exp_del, job_del)
    zp_del = _export_zip_path(exp_del)
    _verify_zip_offline(zp_del)
    m_del, c_del = _read_zip(zp_del)
    au_del = _jsonl_of(c_del, "events/audit.jsonl")
    au_del_text = json.dumps(au_del, ensure_ascii=False)
    assert "AUDIT_T1_A1_MARK_7f" in au_del_text, "delivery 应能看到本任务合法审计子集"
    for forbidden in ("AUTH_PREFIX_TASK_CANARY_XYZ", "MEMBER_PREFIX_TASK_CANARY_XYZ", "SYSTEM_AUDIT_CANARY_XYZ"):
        assert forbidden not in au_del_text, f"delivery 导出审计越权包含: {forbidden}"
    assert all(not r["event_type"].startswith(("auth.", "security.", "project.member", "user.", "retention.")) for r in au_del)
    assert m_del["per_source_coverage"]["audit"]["permission_filtered_subset"] is True
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_del}/download", headers=h_del).status_code == 200

    # engineer 同 task 导出包含 auth.login 任务审计（engineer 有 audit.read）
    r_eng = client.post(f"{base_p1}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"]}, headers=h_eng)
    exp_eng, job_eng = r_eng.json()["export_id"], r_eng.json()["job_id"]
    _run_export_handler(exp_eng, job_eng)
    zp_eng = _export_zip_path(exp_eng)
    _, c_eng = _read_zip(zp_eng)
    au_eng_text = json.dumps(_jsonl_of(c_eng, "events/audit.jsonl"), ensure_ascii=False)
    assert "AUTH_PREFIX_TASK_CANARY_XYZ" in au_eng_text

    # --- viewer：创建导出 403、同项目下载他人导出 403 ---
    rv_create = client.post(f"{base_p1}/diagnostics/exports", json={"mode": "time"}, headers=h_view)
    assert rv_create.status_code == 403 and rv_create.json()["error_code"] == "FORBIDDEN"
    assert client.post(f"{base_p1}/diagnostics/exports/{exp_eng}/cancel", headers=h_view).status_code == 403
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}/download", headers=h_view).status_code == 403

    # --- 平台非 admin（含项目内 role='admin' 的账号）创建/下载 system export → 403 ---
    r_sys = client.post("/api/v1/system/diagnostics/exports", json={
        "mode": "time", "from": (now - dt.timedelta(hours=1)).isoformat(), "to": (now - dt.timedelta(minutes=5)).isoformat(),
    }, headers=h_admin)
    assert r_sys.status_code == 202, r_sys.text
    exp_sys, job_sys = r_sys.json()["export_id"], r_sys.json()["job_id"]
    _run_export_handler(exp_sys, job_sys)
    assert client.get(f"/api/v1/system/diagnostics/exports/{exp_sys}/download", headers=h_admin).status_code == 200

    for nonplat_h in (h_eng, h_del, h_view, h_proj_admin_nonplat):
        rc_sys = client.post("/api/v1/system/diagnostics/exports", json={"mode": "time"}, headers=nonplat_h)
        assert rc_sys.status_code == 403 and rc_sys.json()["error_code"] == "FORBIDDEN"
        assert client.get(f"/api/v1/system/diagnostics/exports/{exp_sys}/download", headers=nonplat_h).status_code == 403
        assert client.get(f"/api/v1/system/diagnostics/exports/{exp_sys}", headers=nonplat_h).status_code == 403
    # 系统导出 ID 在项目路由上猜测 → 404（不泄露系统导出存在性）
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_sys}", headers=h_admin).status_code == 404
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_sys}/download", headers=h_eng).status_code == 404

    # --- 跨项目猜 export_id：404 而非 403（即便用户同时属于两个项目、路径 project_id 不匹配也 404） ---
    r_p2 = client.post(f"{base_p2}/diagnostics/exports", json={"mode": "task", "task_id": e["t_p2"]}, headers=h_both)
    assert r_p2.status_code == 202, r_p2.text
    exp_p2, job_p2 = r_p2.json()["export_id"], r_p2.json()["job_id"]
    _run_export_handler(exp_p2, job_p2)
    assert client.get(f"{base_p2}/diagnostics/exports/{exp_p2}/download", headers=h_both).status_code == 200

    for wrong_base in (base_p1,):
        for hdr in (h_eng, h_both, h_admin):
            r_get = client.get(f"{wrong_base}/diagnostics/exports/{exp_p2}", headers=hdr)
            r_dl = client.get(f"{wrong_base}/diagnostics/exports/{exp_p2}/download", headers=hdr)
            assert r_get.status_code == 404 and r_dl.status_code == 404, (r_get.status_code, r_dl.status_code)
            assert r_get.json()["error_code"] == "NOT_FOUND" and r_dl.json()["error_code"] == "NOT_FOUND"
            assert "导出" not in r_get.text or "不存在" in r_get.text

    # 非 P1 成员 stranger 直接猜 P1 路径下真实 export_id → 404（不泄露存在性）
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}", headers=h_stranger).status_code == 404
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}/download", headers=h_stranger).status_code == 404
    assert client.post(f"{base_p1}/diagnostics/exports/{exp_eng}/cancel", headers=h_stranger).status_code == 404

    # 生成后权限撤销（engineer 被降为 viewer）→ 下载 403、详情 403
    with SessionLocal() as s:
        mem = s.scalar(select(ProjectMember).where(ProjectMember.project_id == e["p1"], ProjectMember.user_id == e["eng_id"]))
        orig_role = mem.role
        mem.role = "viewer"
        s.commit()
    try:
        assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}/download", headers=h_eng).status_code == 403
        assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}", headers=h_eng).status_code == 403
    finally:
        with SessionLocal() as s:
            mem = s.scalar(select(ProjectMember).where(ProjectMember.project_id == e["p1"], ProjectMember.user_id == e["eng_id"]))
            mem.role = orig_role
            s.commit()
    assert client.get(f"{base_p1}/diagnostics/exports/{exp_eng}/download", headers=h_eng).status_code == 200

    # 清理未完成的系统/其他导出配额占用
    with SessionLocal() as s:
        s.execute(update(DiagnosticExport).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING"))).values(
            state="CANCELLED", cancel_requested=True,
        ))
        s.commit()

    _EDGE_METRICS["export_cases"].append({
        "case": "D36_time_and_roles_cross_project_acl",
        "time_export_exact_rows": len(tl_t), "delivery_audit_rows": len(au_del),
        "viewer_denied_403": True, "nonplat_system_403": True, "cross_project_guess_404": True, "result": "PASS",
    })


def test_d37_degraded_missing_log_tamper_and_expiry(client, identities, edge_export_env):
    e = edge_export_env
    base = f"/api/v1/projects/{e['p1']}"
    h_eng = identities["headers"]["eng"]

    # 1. 缺失步骤日志物理文件（fixture 已从磁盘真实删除，DB 引用仍在）→ DEGRADED + missing_ranges + 离线验证 0
    r = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "detail": "standard"}, headers=h_eng)
    assert r.status_code == 202, r.text
    exp_id, job_id = r.json()["export_id"], r.json()["job_id"]
    res = _run_export_handler(exp_id, job_id)
    assert res["state"] == "SUCCEEDED" and res["integrity_status"] == "DEGRADED", res
    zp = _export_zip_path(exp_id)
    with SessionLocal() as s:
        row = s.get(DiagnosticExport, exp_id)
        assert row.coverage["integrity_status"] == "DEGRADED"
        sha = row.file_sha256
    report = _verify_zip_offline(zp, sha, write_report=EVIDENCE_DIR / "verifier-d37-degraded.json")
    assert report["ok"] is True
    m, c = _read_zip(zp)
    assert m["integrity_status"] == "DEGRADED"
    assert m["missing_ranges"], "缺失物理日志必须记录非空 missing_ranges"
    miss_entries = [mr for mr in m["missing_ranges"] if mr.get("reason") == "log_file_missing"]
    assert miss_entries and any(mr.get("step_id") == e["step_miss"] for mr in miss_entries), m["missing_ranges"]
    readme = c["README.md"].decode("utf-8")
    assert "DEGRADED" in readme and "log_file_missing" in readme and "缺失" in readme
    ok_logs = [n for n in c if n.startswith("logs/deployment/") and f"-step1-s{e['step_ok']}" in n]
    assert len(ok_logs) == 1 and "EDGE_OK_STEP_LOG_LINE" in c[ok_logs[0]].decode("utf-8")
    assert not any(f"-step2-s{e['step_miss']}" in n for n in c if n.startswith("logs/deployment/"))

    # 2. 篡改 ZIP 任意一个字节 → 下载 409 EVIDENCE_INCOMPLETE；离线验证器对篡改包退出码非 0
    # 另建一个独立导出用于篡改测试，避免与缺失降级断言混淆
    r2 = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a2"]]}, headers=h_eng)
    assert r2.status_code == 202, r2.text
    exp_t2, job_t2 = r2.json()["export_id"], r2.json()["job_id"]
    # a2 单独导出也可能因 run1 关联？a2.deployment_run_id 为 None，默认仅 task_exp a1 有 run；检查完整性按实际断言即可
    _run_export_handler(exp_t2, job_t2)
    zp2 = _export_zip_path(exp_t2)
    orig_bytes = zp2.read_bytes()
    tampered = bytearray(orig_bytes)
    tampered[len(tampered) // 2] ^= 0xFF
    zp2.write_bytes(bytes(tampered))

    dl_t = client.get(f"{base}/diagnostics/exports/{exp_t2}/download", headers=h_eng)
    assert dl_t.status_code == 409 and dl_t.json()["error_code"] == "EVIDENCE_INCOMPLETE", (dl_t.status_code, dl_t.text)
    proc_t = subprocess.run([sys.executable, str(VERIFIER), str(zp2)], capture_output=True, text=True, cwd=str(ROOT), timeout=60)
    assert proc_t.returncode != 0, "篡改后的 ZIP 不应通过离线验证器"

    # 3. expires_at 改为过去时间 → 下载 410 EXPORT_EXPIRED，状态 EXPIRED，物理文件被清理
    r3 = client.post(f"{base}/diagnostics/exports", json={"mode": "time", "from": (utcnow() - dt.timedelta(hours=3)).isoformat(),
                                                           "to": (utcnow() - dt.timedelta(hours=2)).isoformat()}, headers=h_eng)
    assert r3.status_code == 202, r3.text
    exp_t3, job_t3 = r3.json()["export_id"], r3.json()["job_id"]
    _run_export_handler(exp_t3, job_t3)
    zp3 = _export_zip_path(exp_t3)
    assert zp3.is_file()
    with SessionLocal() as s:
        row3 = s.get(DiagnosticExport, exp_t3)
        row3.expires_at = utcnow() - dt.timedelta(seconds=30)
        s.commit()
    dl_e = client.get(f"{base}/diagnostics/exports/{exp_t3}/download", headers=h_eng)
    assert dl_e.status_code == 410 and dl_e.json()["error_code"] == "EXPORT_EXPIRED", (dl_e.status_code, dl_e.text)
    with SessionLocal() as s:
        assert s.get(DiagnosticExport, exp_t3).state == "EXPIRED"
    assert not zp3.exists(), "过期下载拒绝后物理 ZIP 文件应被清理"

    # expire_due_exports 服务函数一致性（retention.py 实际函数名已核实）
    from app.diagnostics.retention import expire_due_exports

    r4 = client.post(f"{base}/diagnostics/exports", json={"mode": "time", "from": (utcnow() - dt.timedelta(hours=5)).isoformat(),
                                                           "to": (utcnow() - dt.timedelta(hours=4)).isoformat()}, headers=h_eng)
    exp_t4 = r4.json()["export_id"]
    _run_export_handler(exp_t4, r4.json()["job_id"])
    zp4 = _export_zip_path(exp_t4)
    with SessionLocal() as s:
        s.get(DiagnosticExport, exp_t4).expires_at = utcnow() - dt.timedelta(minutes=5)
        s.commit()
    with SessionLocal() as s:
        st_exp = expire_due_exports(s, now=utcnow())
        s.commit()
        assert st_exp["expired"] >= 1
        assert s.get(DiagnosticExport, exp_t4).state == "EXPIRED"
    assert not zp4.exists()
    assert client.get(f"{base}/diagnostics/exports/{exp_t4}/download", headers=h_eng).status_code == 410

    _EDGE_METRICS["export_cases"].append({
        "case": "D37_degraded_tamper_expiry",
        "degraded_missing_ranges": len(m["missing_ranges"]),
        "tamper_download_status": dl_t.status_code,
        "tamper_offline_verifier_exit": proc_t.returncode,
        "expired_download_status": dl_e.status_code,
        "expired_file_removed": not zp3.exists() and not zp4.exists(),
        "result": "PASS",
    })


def test_d37_csv_formula_injection_four_prefixes_and_secret_canary(client, identities, edge_export_env):
    e = edge_export_env
    base = f"/api/v1/projects/{e['p1']}"
    h_eng = identities["headers"]["eng"]

    formula_cases = [
        ("=SUM(1+1)", "="), ("+2+2", "+"), ("-1-1", "-"), ("@SUM(A1)", "@"),
        ("=cmd|' /C calc'!A0", "="), ("+cmd", "+"), ("-cmd", "-"), ("@cmd", "@"),
        ("  =2+2", "="), (" =+1", "="), ("+ 1", "+"), ("- 2", "-"), ("  @SUM(1)", "@"),
        ("\t=cmd", "="), ("\t+1", "+"), ("\t-1", "-"), ("\t@A1", "@"),
    ]
    canary_pwd = "CanaryPwd" + secrets.token_hex(8)
    canary_bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    err_formula_cases = [("=HYPERLINK(\"http://x\")", "="), ("+99", "+"), ("-99", "-"), ("@A1", "@")]

    with SessionLocal() as s:
        eng_u = s.get(User, e["eng_id"])
        created_meta = []
        for idx, (val, pfx) in enumerate(formula_cases):
            au = record_audit(
                s, action="validation.bind", user=eng_u, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"],
                object_type="formula_case", object_id=val, stage="deploy",
                detail={"idx": idx, "note": f"普通说明 {idx}", "password": canary_pwd},
            )
            created_meta.append((au.event_id, "object_id", pfx))
        for idx, (val, pfx) in enumerate(err_formula_cases):
            au = record_audit(
                s, action="deployment.create", user=eng_u, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"],
                object_type="err_formula", object_id=f"ec{idx}", error_code=val, stage="deploy",
                detail={"idx": idx},
            )
            created_meta.append((au.event_id, "error_code", pfx))
        # detail.message 中的秘密 canary（序列化进 message 列与 JSONL，验证脱敏不落明文）
        au_sec = record_audit(
            s, action="deployment.create", user=eng_u, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"],
            object_type="secret_test", object_id="sec1",
            detail={"message": f"failed auth header {canary_bearer} password={canary_pwd}"},
        )
        emit_event("deployment.step.finished", f"auth failed Bearer {canary_bearer} password={canary_pwd}",
                   session=s, project_id=e["p1"], task_id=e["t1"], attempt_id=e["a1"], category="timeline",
                   outcome="FAILED", severity="ERROR")
        s.commit()

    r = client.post(f"{base}/diagnostics/exports", json={"mode": "task", "task_id": e["t1"], "attempt_ids": [e["a1"]]}, headers=h_eng)
    assert r.status_code == 202, r.text
    exp_id, job_id = r.json()["export_id"], r.json()["job_id"]
    res = _run_export_handler(exp_id, job_id)
    assert res["state"] == "SUCCEEDED"
    zp = _export_zip_path(exp_id)
    _verify_zip_offline(zp, write_report=EVIDENCE_DIR / "verifier-d37-csv-canary.json")
    m, c = _read_zip(zp)

    csv_raw = c["events/audit.csv"]
    assert csv_raw.startswith(b"\xef\xbb\xbf"), "CSV 必须带 UTF-8 BOM"
    rows = list(csv.reader(io.StringIO(csv_raw.decode("utf-8-sig"))))
    header, data_rows = rows[0], rows[1:]
    eid_col = header.index("event_id")
    by_eid = {row[eid_col]: row for row in data_rows}

    checked_cells = 0
    for eid, col_name, expected_char in created_meta:
        assert eid in by_eid, f"导出 CSV 缺少审计行 {eid}"
        cell = by_eid[eid][header.index(col_name)]
        assert cell.startswith("'"), f"CSV 公式注入未加 ' 前缀: col={col_name} cell={cell!r}"
        assert cell[1:].lstrip(" \t").startswith(expected_char), f"CSV 前缀内容被意外改变: {cell!r}"
        checked_cells += 1

    # 全表所有解析后单元格均不得以公式触发符（或前导空白后公式触发符）开头
    for r_idx, row in enumerate(data_rows):
        assert len(row) == len(header)
        for c_idx, cell in enumerate(row):
            assert not cell.startswith(("=", "+", "-", "@", "\t", "\r")), (
                f"CSV ({r_idx},{c_idx}) 未防护公式单元格: {cell!r}"
            )
            assert not cell.lstrip(" \t").startswith(("=", "+", "-", "@")), (
                f"CSV ({r_idx},{c_idx}) 前导空白后公式未防护: {cell!r}"
            )

    # 全包无明文凭据 canary（JSONL/CSV/MD/日志/JSON）
    all_text = "\n".join(v.decode("utf-8", errors="replace") for v in c.values())
    assert canary_pwd not in all_text, "包内泄露明文密码 canary"
    assert "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c" not in all_text, "包内泄露明文 JWT canary"
    assert canary_bearer not in all_text, "包内泄露完整 Bearer token"
    assert m["integrity_status"] == res["integrity_status"]
    sec_row = by_eid.get(au_sec.event_id)
    assert sec_row is not None, "秘密测试审计行未导出（脱敏不应误删关联事件）"
    assert "<redacted>" in sec_row[header.index("message")], "秘密值未替换为脱敏占位符"

    _EDGE_METRICS["export_cases"].append({
        "case": "D37_csv_formula_and_canary",
        "formula_cells_verified": checked_cells,
        "csv_data_rows": len(data_rows),
        "plaintext_canary_leaks": 0,
        "result": "PASS",
    })
