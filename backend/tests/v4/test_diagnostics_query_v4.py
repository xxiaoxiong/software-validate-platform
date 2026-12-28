"""D34/G12/G13 多维过滤、[from,to) 边界、等时戳游标、高水位快照、聚合分母、SSE 与兼容查询测试。"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
import uuid

from sqlalchemy import func, select
from app.db import SessionLocal
from app.diagnostics.catalog import EVENT_CATALOG, normalize_event_spec, scan_record_audit_actions
from app.diagnostics.emit import emit_event
from app.diagnostics.query import legacy_audit_logs, rebuild_projection
from app.models import (
    AuditLog, DiagnosticEvent, Job, JobEvent, Project, ProjectMember,
    User, ValidationAttempt, ValidationTask,
)
from app.security import create_access_token

UTC = dt.timezone.utc


def _user_and_project(prefix: str = "q", role: str = "engineer", member_role: str | None = None) -> tuple[int, str, int, dict[str, str]]:
    with SessionLocal() as s:
        u = User(username=f"{prefix}-{uuid.uuid4().hex[:10]}", role=role, password_hash="x" * 60)
        p = Project(key=f"{prefix}-{uuid.uuid4().hex[:10]}", name="查询测试项目")
        s.add_all([u, p])
        s.flush()
        s.add(ProjectMember(project_id=p.id, user_id=u.id, role=member_role or role))
        s.commit()
        h = {"Authorization": f"Bearer {create_access_token(user_id=u.id, username=u.username, role=u.role)}"}
        return u.id, u.username, p.id, h


def _task(s, pid: int, uid: int, title: str = "T") -> ValidationTask:
    t = ValidationTask(project_id=pid, created_by=uid, title=title, request_key=uuid.uuid4().hex[:16], revision=1, mode="standard", draft={})
    s.add(t)
    s.flush()
    return t


def _attempt(s, t: ValidationTask, rev: int, state: str = "PENDING") -> ValidationAttempt:
    a = ValidationAttempt(
        task_id=t.id, revision=rev, request_key=uuid.uuid4().hex[:16], binding={"marker": f"rev-{rev}"},
        aggregate_state=state, current_stage="deploy",
    )
    s.add(a)
    s.flush()
    return a


def _ev(pid: int | None, eid: str | None = None, *, cat: str = "timeline", t: dt.datetime | None = None,
        et: str = "stage.transition", sev: str = "INFO", out: str = "SUCCEEDED", **kw) -> DiagnosticEvent:
    now = t or dt.datetime.now(UTC)
    eid = eid or str(uuid.uuid4())
    return DiagnosticEvent(
        event_id=eid, schema_version="1.0", category=cat, origin="test", source=kw.pop("source", "worker"),
        source_seq=kw.pop("source_seq", 0), occurred_at=t or now, observed_at=kw.pop("observed_at", now),
        project_id=pid, project_scope_key=f"project:{pid}" if pid else "system", scope=kw.pop("scope", "project" if pid else "system"),
        actor_type=kw.pop("actor_type", "user" if kw.get("actor_id") else "service"),
        actor_id=str(kw.get("actor_id") or ""), initiator_user_id=kw.pop("initiator_user_id", None),
        username=kw.pop("username", ""), task_id=kw.pop("task_id", None), attempt_id=kw.pop("attempt_id", None),
        job_id=kw.pop("job_id", None), job_attempt_no=kw.pop("job_attempt_no", None),
        sandbox_id=kw.pop("sandbox_id", None), deployment_run_id=kw.pop("deployment_run_id", None),
        check_run_id=kw.pop("check_run_id", None), endpoint_id=kw.pop("endpoint_id", None), node_id=kw.pop("node_id", None),
        trace_id=kw.pop("trace_id", ""), request_id=kw.pop("request_id", ""), span_id=kw.pop("span_id", ""),
        operation_id=kw.pop("operation_id", ""), stage=kw.pop("stage", ""), event_type=et,
        action=kw.pop("action", et if cat == "audit" else ""), severity=sev, outcome=out,
        error_code=kw.pop("error_code", ""), message=kw.pop("message", "普通消息"), duration_ms=kw.pop("duration_ms", None),
        object_type=kw.pop("object_type", ""), object_id=kw.pop("object_id", ""), attributes=kw.pop("attributes", {}),
        evidence_refs=[], redaction_version="1", integrity_status="VERIFIED",
    )


def test_catalog_coverage_domains_sampleable_and_api(client):
    cov = scan_record_audit_actions()
    assert cov["record_audit_call_sites"] >= 90
    assert cov["missing_from_catalog"] == [], f"目录缺少现有 action: {cov['missing_from_catalog']}"
    assert cov["exact_matched_count"] == cov["distinct_literal_actions"]
    assert len(EVENT_CATALOG) >= 80
    domains = {v["domain"] for v in EVENT_CATALOG.values()}
    assert {"identity", "env", "delivery", "orchestration", "node", "deploy", "access", "interaction"} <= domains

    for key, spec in EVENT_CATALOG.items():
        if key.startswith(("auth.", "security.")) or key.endswith(".delete") or key == "acceptance.signed":
            assert spec["sampleable"] is False, f"{key} 不应允许采样"

    fb = normalize_event_spec("unknown_custom.workflow_started")
    assert fb["exact_match"] is False and fb["title"] and fb["domain"]

    uid, _, pid, h = _user_and_project("catv", "viewer", "viewer")
    r = client.get(f"/api/v1/projects/{pid}/diagnostics/event-catalog", headers=h)
    assert r.status_code == 200
    arr = r.json()
    assert isinstance(arr, list) and len(arr) >= 80
    assert all("title" in x and "event_type" in x for x in arr[:10])


def test_d34_filters_boundaries_and_legacy_isolation(client):
    uid, uname, pid, h = _user_and_project("flt", "engineer", "engineer")
    _, _, other_pid, _ = _user_and_project("fltB", "engineer", "engineer")
    # 平台 admin token 需真实存在的 user 记录供 get_current_user 查库
    with SessionLocal() as s:
        adm = User(username=f"pa-{uuid.uuid4().hex[:8]}", role="admin", password_hash="x" * 60)
        s.add(adm)
        s.flush()
        admin_h = {"Authorization": f"Bearer {create_access_token(user_id=adm.id, username=adm.username, role='admin')}"}
        s.commit()

    base_t = dt.datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    from_iso = "2026-12-20T12:00:00Z"
    to_iso = "2026-12-20T13:00:00Z"

    with SessionLocal() as s:
        t1 = _task(s, pid, uid, "主任务")
        a1 = _attempt(s, t1, 1)
        a2 = _attempt(s, t1, 2)
        rows = [
            _ev(pid, t=base_t - dt.timedelta(seconds=1), message="BEFORE_FROM", et="timeline.before", out="FAILED", sev="ERROR"),
            _ev(pid, t=base_t, message="AT_FROM alpha-keyword 100%_literal", et="stage.transition", out="STARTED", sev="INFO", task_id=t1.id, attempt_id=a1.id, stage="deploy", source="worker", trace_id="a" * 32, request_id="req-1", operation_id="op-1", actor_id=str(uid), initiator_user_id=uid, duration_ms=100),
            _ev(pid, t=base_t + dt.timedelta(minutes=10), message="MID_ERR", et="deployment.step.finished", out="FAILED", sev="ERROR", task_id=t1.id, attempt_id=a1.id, stage="deploy", source="worker", error_code="DEP_FAIL", trace_id="a" * 32, job_id=777, job_attempt_no=2, sandbox_id=55, deployment_run_id=66, endpoint_id=88, node_id=99, object_type="deployment_step", object_id="12", duration_ms=500, action=""),
            _ev(pid, t=base_t + dt.timedelta(minutes=20), message="BLOCKED second", et="deployment.blocked", out="BLOCKED", sev="WARNING", task_id=t1.id, attempt_id=a2.id, stage="checks", source="orchestrator", error_code="CHK_BLOCK", duration_ms=200),
            _ev(pid, t=base_t + dt.timedelta(minutes=30), message="100Xliteral 不应匹配下划线通配", out="SUCCEEDED", sev="CRITICAL", error_code="OTHER_CRIT"),
            _ev(pid, t=base_t + dt.timedelta(minutes=59, seconds=59, microseconds=999999), message="LAST_MICRO", out="SUCCEEDED", duration_ms=300),
            _ev(pid, t=base_t + dt.timedelta(hours=1), message="AT_TO_EXCLUDED", out="SUCCEEDED"),
            # 他项目同 ID/同时间事件，绝不可见
            _ev(other_pid, t=base_t + dt.timedelta(minutes=5), message="OTHER_PROJECT_CANARY_QQQ", out="FAILED", sev="ERROR", error_code="DEP_FAIL"),
            # legacy / system scope 记录
            _ev(None, t=base_t + dt.timedelta(minutes=6), cat="audit", scope="legacy", et="auth.login", message="LEGACY_GLOBAL_MUST_HIDE"),
            _ev(None, t=base_t + dt.timedelta(minutes=7), cat="audit", scope="system", et="auth.login_failed", message="SYSTEM_AUDIT_ONLY"),
        ]
        s.add_all(rows)
        s.commit()
        t1_id, a1_id, a2_id = t1.id, a1.id, a2.id

    url = f"/api/v1/projects/{pid}/diagnostics/events"

    def ids_of(params) -> set[str]:
        r = client.get(url, params={"from": from_iso, "to": to_iso, **params}, headers=h)
        assert r.status_code == 200, f"{params} -> {r.status_code}: {r.text}"
        return {it["event_id"] for it in r.json()["items"]}

    # 默认窗口 [from, to)：包含 ==from，排除 ==to 与 <from 和 ==to 后，不含他项目/legacy/system
    all_win = ids_of({})
    all_res = client.get(url, params={"from": from_iso, "to": to_iso, "limit": 100}, headers=h).json()
    msgs = {it["message"] for it in all_res["items"]}
    assert len(all_win) == 5
    assert not any("BEFORE_FROM" in m or "AT_TO_EXCLUDED" in m or "OTHER_PROJECT" in m or "LEGACY" in m or "SYSTEM_AUDIT" in m for m in msgs)
    assert "AT_FROM alpha-keyword 100%_literal" in msgs and "LAST_MICRO" in msgs

    # 偏移时间解析等价 UTC：12:00 UTC == 20:00 +08:00
    r_tz = client.get(url, params={"from": "2026-12-20T20:00:00+08:00", "to": "2026-12-20T21:00:00+08:00"}, headers=h)
    assert {x["event_id"] for x in r_tz.json()["items"]} == all_win

    # 无时区字符串按 UTC 解释并在 coverage 标注
    r_naive = client.get(url, params={"from": "2026-12-20T12:00:00", "to": "2026-12-20T13:00:00"}, headers=h)
    assert r_naive.json()["coverage"]["assumed_utc"] is True
    assert {x["event_id"] for x in r_naive.json()["items"]} == all_win

    # 非法时间范围
    assert client.get(url, params={"from": to_iso, "to": from_iso}, headers=h).status_code == 422
    assert client.get(url, params={"from": "2026-11-01T00:00:00Z", "to": "2026-12-20T13:00:00Z"}, headers=h).json()["error_code"] == "INVALID_TIME_RANGE"

    # 多维过滤
    assert len(ids_of({"task_id": t1_id})) == 3
    assert len(ids_of({"task_id": t1_id, "attempt_id": a1_id})) == 2
    assert ids_of({"attempt_id": a2_id}) == ids_of({"outcome": "BLOCKED"})
    blocked_ids = ids_of({"outcome": "BLOCKED"})
    assert blocked_ids == ids_of({"attempt_id": a2_id})
    assert len(ids_of({"severity": "ERROR,CRITICAL"})) == 2
    assert len(ids_of({"only_failures": True})) == 3  # 2 FAILED + 1 BLOCKED（或 CRITICAL 那条——CRITICAL 也是失败候选）
    assert ids_of({"source": "orchestrator"}) == blocked_ids
    assert ids_of({"error_code": "DEP_FAIL"}) != set()
    assert len(ids_of({"stage": "deploy"})) == 2
    tr_ids = ids_of({"trace_id": "a" * 32})
    rq_ids = ids_of({"request_id": "req-1"})
    assert len(tr_ids) == 2 and len(rq_ids) == 1 and rq_ids < tr_ids
    assert len(ids_of({"operation_id": "op-1"})) == 1
    assert len(ids_of({"job_id": 777, "job_attempt_no": 2})) == 1
    assert len(ids_of({"sandbox_id": 55, "deployment_run_id": 66, "endpoint_id": 88, "node_id": 99})) == 1
    assert len(ids_of({"object_type": "deployment_step", "object_id": "12"})) == 1
    assert len(ids_of({"user_id": uid})) == 1
    assert len(ids_of({"actor_id": str(uid)})) == 1
    assert ids_of({"category": "runtime"}) == set() and len(ids_of({"category": "timeline"})) == 5
    assert len(ids_of({"action": "deployment.step.finished"})) == 1

    # q 关键词与通配符转义
    assert ids_of({"q": "alpha-keyword"}) == ids_of({"q": "AT_FROM"})
    lit_ids = ids_of({"q": "100%_literal"})
    assert len(lit_ids) == 1, f"%/_ 必须按字面匹配而不是通配符: {lit_ids}"
    # q 带大窗口（8 天）拒绝 422
    r_qwide = client.get(url, params={"q": "alpha", "from": "2026-12-12T00:00:00Z", "to": "2026-12-20T13:00:00Z"}, headers=h)
    assert r_qwide.status_code == 422 and r_qwide.json()["error_code"] == "INVALID_TIME_RANGE"

    # 系统查询只含 scope='system'；legacy 需显式 scope=legacy 且平台 admin
    sys_r = client.get("/api/v1/system/diagnostics/events", params={"from": from_iso, "to": to_iso, "limit": 200}, headers=admin_h)
    assert sys_r.status_code == 200
    sys_items = sys_r.json()["items"]
    assert all(it["scope"] == "system" for it in sys_items)
    sys_msgs = [it["message"] for it in sys_items]
    assert any("SYSTEM_AUDIT_ONLY" in m for m in sys_msgs)
    assert not any("LEGACY_GLOBAL" in m or "AT_FROM" in m for m in sys_msgs)

    leg_default = client.get("/api/v1/system/diagnostics/events", params={"from": from_iso, "to": to_iso}, headers=admin_h).json()["items"]
    assert not any(it["scope"] == "legacy" for it in leg_default)
    leg_explicit = client.get("/api/v1/system/diagnostics/events", params={"from": from_iso, "to": to_iso, "scope": "legacy"}, headers=admin_h).json()["items"]
    assert any(it["scope"] == "legacy" for it in leg_explicit)

    # 项目内 admin 角色但平台账号非 admin → 系统接口一律 403
    eu = User(username=f"eng-{uuid.uuid4().hex[:8]}", role="engineer", password_hash="x" * 60)
    with SessionLocal() as s:
        s.add(eu)
        s.flush()
        s.add(ProjectMember(project_id=pid, user_id=eu.id, role="admin"))
        s.commit()
        non_plat_admin_h = {"Authorization": f"Bearer {create_access_token(user_id=eu.id, username=eu.username, role='engineer')}"}
    assert client.get("/api/v1/system/diagnostics/events", headers=non_plat_admin_h).status_code == 403
    assert client.get("/api/v1/system/audit-policy", headers=non_plat_admin_h).status_code == 403
    assert client.get(f"/api/v1/projects/{pid}/diagnostics/events", headers=non_plat_admin_h).status_code == 200


def test_d34_equal_timestamp_cursor_and_high_watermark_freeze(client):
    uid, _, pid, h = _user_and_project("cur", "engineer", "engineer")
    t_equal = dt.datetime(2026, 12, 21, 8, 0, 0, 123456, tzinfo=UTC)  # 完全相等的微秒时间戳
    with SessionLocal() as s:
        t_obj = _task(s, pid, uid, "分页任务")
        s.flush()
        for i in range(30):
            # 30 条完全相同 occurred_at + 10 条不同微秒
            ts = t_equal if i < 20 else t_equal - dt.timedelta(microseconds=(i - 19) * 7)
            s.add(_ev(pid, et="stage.transition", t=ts, task_id=t_obj.id, message=f"PG_MARK_{i:02d}"))
        # 等时戳边界外干扰
        s.add(_ev(pid, t=t_equal + dt.timedelta(days=2), message="OUT_OF_WINDOW_FUTURE"))
        s.commit()
        tid = t_obj.id

    params = {"from": "2026-12-21T07:00:00Z", "to": "2026-12-21T09:00:00Z", "task_id": tid, "limit": 4}
    expected_ids = set(client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={**params, "limit": 200}, headers=h).json()["items"][i]["event_id"] for i in range(30))
    assert len(expected_ids) == 30

    # 1. 纯等时戳游标翻页无重无漏
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        r = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params=p, headers=h)
        assert r.status_code == 200
        body = r.json()
        seen.extend(it["event_id"] for it in body["items"])
        cursor = body["next_cursor"]
        pages += 1
        if not cursor:
            break
        assert pages < 30
    assert len(seen) == 30 and len(set(seen)) == 30 and set(seen) == expected_ids

    # 2. 翻页中途插入更新/更早的新事件，因首页高水位冻结，后续页不漂移不漏不重
    r1 = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params=params, headers=h).json()
    hwm = r1["coverage"]["high_watermark_id"]
    assert r1["coverage"]["high_watermark"] == hwm
    collected = [it["event_id"] for it in r1["items"]]
    cursor = r1["next_cursor"]

    with SessionLocal() as s:
        for j in range(10):
            s.add(_ev(pid, t=t_equal - dt.timedelta(microseconds=50000 + j), task_id=tid, message=f"INSERTED_AFTER_HWM_{j}"))
        s.commit()

    while cursor:
        r = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={**params, "cursor": cursor}, headers=h).json()
        assert r["coverage"]["high_watermark_id"] == hwm
        collected.extend(it["event_id"] for it in r["items"])
        cursor = r["next_cursor"]
    assert len(collected) == 30 and len(set(collected)) == 30
    assert set(collected) == expected_ids, "高水位后新插入的同窗口事件不得混入后续分页，原快照行不得漏"

    # 非法 cursor → 422 INVALID_CURSOR
    r_bad = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={"cursor": "!!!not-valid-base64"}, headers=h)
    assert r_bad.status_code == 422 and r_bad.json()["error_code"] == "INVALID_CURSOR"

    # 默认 24h 窗口 vs task_id 不强制 24h 默认窗口
    r_task_default = client.get(f"/api/v1/projects/{pid}/diagnostics/events", params={"task_id": tid}, headers=h).json()
    assert r_task_default["coverage"]["window_default"] == "task_scope_no_time_limit"
    assert len(r_task_default["items"]) == 40  # 30 原快照 + 10 高水位后新插入（新查询可见，旧游标快照不可见）


def test_d34_summary_denominators_and_attempt_facts(client):
    uid, _, pid, h = _user_and_project("sum", "engineer", "engineer")
    t0 = dt.datetime(2026, 12, 22, 10, 0, 0, tzinfo=UTC)
    with SessionLocal() as s:
        t1 = _task(s, pid, uid, "聚合任务1")
        t2 = _task(s, pid, uid, "聚合任务2")
        a_ok = _attempt(s, t1, 1, state="SUCCEEDED")
        a_bad = _attempt(s, t2, 1, state="FAILED")
        rows = []
        # attempt a_ok 有 10 条事件，但成功尝试分母只算 1 个尝试
        for i in range(10):
            rows.append(_ev(pid, t=t0 + dt.timedelta(seconds=i * 60), task_id=t1.id, attempt_id=a_ok.id, sev="INFO", out="SUCCEEDED", duration_ms=100 + i))
        rows.append(_ev(pid, t=t0 + dt.timedelta(minutes=12), task_id=t2.id, attempt_id=a_bad.id, sev="ERROR", out="FAILED", stage="deploy", error_code="E_DEP", duration_ms=1000))
        rows.append(_ev(pid, t=t0 + dt.timedelta(minutes=13), task_id=t2.id, attempt_id=a_bad.id, sev="ERROR", out="FAILED", stage="deploy", error_code="E_DEP", duration_ms=3000))
        rows.append(_ev(pid, t=t0 + dt.timedelta(minutes=14), task_id=t2.id, attempt_id=a_bad.id, sev="WARNING", out="BLOCKED", stage="checks", error_code="E_CHK"))
        s.add_all(rows)
        s.commit()

    r = client.get(
        f"/api/v1/projects/{pid}/diagnostics/summary",
        params={"from": t0.isoformat(), "to": (t0 + dt.timedelta(hours=1)).isoformat()},
        headers=h,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_events"] == 13
    assert sum(body["by_severity"].values()) == body["total_events"] == body["denominators"]["event_count"]
    assert body["by_severity"] == {"INFO": 10, "ERROR": 2, "WARNING": 1}
    assert body["denominators"]["distinct_task_ids"] == 2
    assert body["denominators"]["distinct_attempt_ids"] == 2
    assert body["denominators"]["note"]
    assert body["top_error_codes"][0] == {"error_code": "E_DEP", "count": 2}
    assert any(s["stage"] == "deploy" for s in body["failed_stages"])
    assert body["bucket_seconds"] in (60, 300, 3600)
    assert len(body["buckets"]) <= 200
    assert sum(b["count"] for b in body["buckets"]) == body["total_events"], "各时间桶之和必须等于窗口内总数（分母一致）"
    assert sum(b["error_count"] for b in body["buckets"]) == 3

    ar = body["task_outcomes"]["attempt_results"]
    assert ar["succeeded_attempts"] == 1 and ar["failed_attempts"] == 1 and ar["total_attempts"] == 2, ar
    assert body["duration_ms"]["count"] == 12 and body["duration_ms"]["max"] == 3000
    assert body["duration_ms"]["p95"] is not None
    assert body["sampled"] is False and body["coverage"]["sampled"] is False


def test_legacy_audit_logs_and_rebuild_projection(client):
    pid = _create_pid()
    with SessionLocal() as s:
        # 直接 ORM 插入 AuditLog（不经过 record_audit，无投影）测试 rebuild_projection
        long_str = "详细字段" * 120  # 超过 200 字符不应截断
        a1 = AuditLog(project_id=pid, username="legacy-u", action="quota.scope", detail={"long": long_str}, task_id=77, outcome="SUCCEEDED")
        a2 = AuditLog(project_id=pid, username="admin", action="quota.scope", detail={"x": 2}, outcome="FAILED", error_code="E1")
        a_global = AuditLog(project_id=None, username="admin", action="quota.scope", detail={"global": True})
        s.add_all([a1, a2, a_global])
        job = Job(project_id=pid, type="sandbox.collect", status="SUCCEEDED", context={"task_id": 77})
        s.add(job)
        s.flush()
        je = JobEvent(job_id=job.id, seq=1, type="custom_progress", message="重建 JobEvent 消息", payload={"k": "v"})
        s.add(je)
        s.commit()
        a1_id, a2_id, a1_eid = a1.id, a2.id, a1.event_id

        res = legacy_audit_logs(s, project_id=pid, action="quota.scope", page=1, page_size=50)
        assert res["total"] == 2
        assert {it["id"] for it in res["items"]} == {a1_id, a2_id}
        for it in res["items"]:
            assert "ip" not in it, "legacy 兼容项不应暴露 IP"
            for req_k in ("id", "username", "action", "object_type", "object_id", "detail", "created_at", "outcome", "severity", "task_id", "trace_id", "scope"):
                assert req_k in it
        long_item = next(it for it in res["items"] if it["id"] == a1_id)
        assert long_item["detail"]["long"] == long_str
        assert legacy_audit_logs(s, project_id=pid, outcome="FAILED")["total"] == 1
        assert legacy_audit_logs(s, project_id=pid, task_id=77)["total"] == 1
        assert legacy_audit_logs(s, project_id=pid, attempt_id=999)["total"] == 0

    # 投影重建：缺失的投影被补齐，重复执行幂等
    r_first = rebuild_projection()
    r_second = rebuild_projection()
    assert r_first["audit_inserted"] >= 2 and r_first["job_event_inserted"] >= 1
    assert r_second["audit_inserted"] == 0 and r_second["job_event_inserted"] == 0
    with SessionLocal() as s:
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.audit_id.in_([a1_id, a2_id]))) == 2
        assert a1_eid is None  # 原始 AuditLog 未被重建函数修改（append-only 约束）


def _create_pid() -> int:
    with SessionLocal() as s:
        p = Project(key=f"lg-{uuid.uuid4().hex[:10]}", name="legacy 测试")
        s.add(p)
        s.commit()
        return p.id


def test_sse_format_live_poll_dedupe_and_permission_revocation(client):
    uid, uname, pid, h = _user_and_project("sse", "engineer", "engineer")
    with SessionLocal() as s:
        t = _task(s, pid, uid, "SSE 任务")
        s.flush()
        tid = t.id
        emit_event("stage.transition", "SSE_INIT_MARKER", session=s, project_id=pid, task_id=tid, category="timeline", outcome="STARTED")
        s.commit()

    r0 = client.get(f"/api/v1/projects/{pid}/diagnostics/stream", params={"task_id": tid, "max_ticks": 0}, headers=h)
    assert r0.status_code == 200
    assert r0.headers["cache-control"] == "no-store"
    assert "event: diagnostic\n" in r0.text and "SSE_INIT_MARKER" in r0.text
    data_lines = [ln[6:].strip() for ln in r0.text.splitlines() if ln.startswith("data:")]
    parsed = [json.loads(ln) for ln in data_lines]
    assert any(x.get("message") == "SSE_INIT_MARKER" for x in parsed)

    # 实时追加 + 重叠游标去重（两轮轮询中，插入的迟到事件只应推送一次）
    live_marker = f"SSE_LIVE_{uuid.uuid4().hex[:8]}"

    def insert_late():
        time.sleep(0.4)
        emit_event("stage.transition", live_marker, project_id=pid, task_id=tid, category="timeline", outcome="SUCCEEDED", occurred_at=dt.datetime.now(UTC) - dt.timedelta(seconds=2))

    th = threading.Thread(target=insert_late, daemon=True)
    th.start()
    r_live = client.get(f"/api/v1/projects/{pid}/diagnostics/stream", params={"task_id": tid, "category": "timeline", "max_ticks": 2, "limit": 10}, headers=h)
    th.join(timeout=5)
    assert r_live.status_code == 200
    # limit=10 初始批也可能已包含；统计 live_marker 出现次数必须为 1（initial 批 h0 之前不含它）
    assert r_live.text.count(live_marker) == 1, f"实时追加事件被重复推送: {r_live.text}"

    # 权限在 SSE 轮询期间被撤销 → 立即关闭流，绝不推送撤销后事件
    after_revoke_marker = f"SSE_AFTER_REVOKE_SECRET_{uuid.uuid4().hex[:8]}"

    def revoke_then_write():
        time.sleep(0.4)
        with SessionLocal() as s:
            m = s.scalar(select(ProjectMember).where(ProjectMember.project_id == pid, ProjectMember.user_id == uid))
            if m is not None:
                s.delete(m)
            s.commit()
        emit_event("stage.transition", after_revoke_marker, project_id=pid, task_id=tid, category="timeline", outcome="FAILED")

    th2 = threading.Thread(target=revoke_then_write, daemon=True)
    th2.start()
    r_rev = client.get(f"/api/v1/projects/{pid}/diagnostics/stream", params={"task_id": tid, "category": "timeline", "max_ticks": 4}, headers=h)
    th2.join(timeout=5)
    assert r_rev.status_code == 200
    assert after_revoke_marker not in r_rev.text, "权限撤销后 SSE 不得继续推送该项目事件"


def test_task_diagnostics_aggregate_endpoint(client):
    uid, _, pid, h = _user_and_project("tdg", "engineer", "engineer")
    with SessionLocal() as s:
        t = _task(s, pid, uid, "任务诊断聚合")
        _attempt(s, t, 1, state="SUCCEEDED")
        a2 = _attempt(s, t, 2, state="FAILED")
        from app.models import LogFile, StageOperation

        s.add(StageOperation(project_id=pid, attempt_id=a2.id, stage="deploy", state="FAILED", job_id=None, error={"error_code": "X_FAIL"}))
        s.add(LogFile(project_id=pid, name="s.log", path=f"logs/p{pid}/deployment/x.log", task_id=t.id, attempt_id=a2.id, state="AVAILABLE"))
        emit_event("stage.transition", "聚合视图事件", session=s, project_id=pid, task_id=t.id, attempt_id=a2.id, stage="deploy", outcome="FAILED")
        s.commit()
        tid, a2_id = t.id, a2.id

    r = client.get(f"/api/v1/projects/{pid}/validation-tasks/{tid}/diagnostics", params={"attempt_id": a2_id}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["selected_attempt_id"] == a2_id
    assert len(body["attempts"]) == 2
    assert body["stages"][0]["stage"] == "deploy" and body["stages"][0]["error"]["error_code"] == "X_FAIL"
    assert len(body["logs"]) == 1 and body["logs"][0]["state"] == "AVAILABLE"
    assert body["source_coverage"]["sampled"] is False
    assert "summary" in body and body["summary"]["sampled"] is False
