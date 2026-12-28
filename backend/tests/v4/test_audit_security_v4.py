"""D32/D38/D40/G21 安全审计、脱敏 canary、spool 故障恢复、策略与系统自诊断（DIAG 专属测试）。"""
from __future__ import annotations

import json
import secrets
import uuid

import pytest
from sqlalchemy import func, select

import app.db as db_module
from app.audit import audit_writer, record_audit, record_audit_independent, replay_audit_spool
from app.config import get_settings
from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.diagnostics.retention import POLICY_DEFAULTS
from app.models import (
    AccessSession, ApplicationEndpoint, AuditLog, DiagnosticEvent, Job, JobEvent, LogFile,
    PreviewSession, Project, ProjectMember, Sandbox, User,
)
from app.security import create_access_token, hash_password
from app.storage.local import storage


def _create_user(role: str = "engineer", *, password: str = "InitPass-12345", active: bool = True) -> tuple[int, str]:
    uname = f"u-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as s:
        u = User(username=uname, role=role, is_active=active, password_hash=hash_password(password))
        s.add(u)
        s.commit()
        return u.id, uname


def _headers_for(user_id: int, username: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id=user_id, username=username, role=role)}"}


def _create_project(key_prefix: str = "sec") -> int:
    with SessionLocal() as s:
        p = Project(key=f"{key_prefix}-{uuid.uuid4().hex[:10]}", name="安全审计测试项目")
        s.add(p)
        s.commit()
        return p.id


def test_d32_login_success_failure_disabled_logout_password_audits(client):
    canary_password = "WrongSecret-Canary-9911223344"
    uid, uname = _create_user("delivery", password="CorrectPass-12345")

    # 成功登录 → auth.login
    ok = client.post("/api/v1/auth/login", json={"username": uname, "password": "CorrectPass-12345"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_token"]
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "auth.login", AuditLog.username == uname)) >= 1

    # 密码错误（含 canary 密码）→ 401 + 独立审计 auth.login_failed（回滚后仍存在）
    bad = client.post("/api/v1/auth/login", json={"username": uname, "password": canary_password})
    assert bad.status_code == 401
    assert bad.json()["error_code"] == "INVALID_CREDENTIALS"
    # 不存在用户 → 401 + auth.login_failed
    ghost_name = f"ghost-{uuid.uuid4().hex[:8]}"
    ghost = client.post("/api/v1/auth/login", json={"username": ghost_name, "password": canary_password})
    assert ghost.status_code == 401

    with SessionLocal() as s:
        failed_rows = list(s.scalars(
            select(AuditLog).where(AuditLog.action == "auth.login_failed", AuditLog.outcome == "DENIED").order_by(AuditLog.id.desc()).limit(20)
        ).all())
        usernames_hit = {r.username for r in failed_rows}
        assert uname in usernames_hit and ghost_name in usernames_hit
        for r in failed_rows:
            assert r.error_code == "INVALID_CREDENTIALS"
            assert canary_password not in json.dumps(r.detail, ensure_ascii=False)
            assert canary_password not in json.dumps(r.attributes or {}, ensure_ascii=False)
        # 同步投影到统一读模型
        proj_cnt = s.scalar(
            select(func.count(DiagnosticEvent.id)).where(
                DiagnosticEvent.category == "audit", DiagnosticEvent.event_type == "auth.login_failed", DiagnosticEvent.outcome == "DENIED"
            )
        )
        assert int(proj_cnt or 0) >= 2

    # 禁用账号 → 403 ACCOUNT_DISABLED + auth.account_disabled 审计
    with SessionLocal() as s:
        s.get(User, uid).is_active = False
        s.commit()
    dis = client.post("/api/v1/auth/login", json={"username": uname, "password": "CorrectPass-12345"})
    assert dis.status_code == 403
    assert dis.json()["error_code"] == "ACCOUNT_DISABLED"
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "auth.account_disabled", AuditLog.username == uname, AuditLog.outcome == "DENIED"
        )) >= 1
        s.get(User, uid).is_active = True
        s.commit()

    # 改密旧密码错误 → 400 原错误保持 + auth.password_change_failed 独立审计
    relog = client.post("/api/v1/auth/login", json={"username": uname, "password": "CorrectPass-12345"}).json()
    h = {"Authorization": f"Bearer {relog['access_token']}"}
    chg_bad = client.post("/api/v1/auth/password", json={"old_password": canary_password, "new_password": "NewPass-99999"}, headers=h)
    assert chg_bad.status_code == 400 and chg_bad.json()["error_code"] == "INVALID_CREDENTIALS"
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "auth.password_change_failed", AuditLog.object_id == str(uid), AuditLog.outcome == "DENIED"
        )) >= 1

    # AccessSession 撤销验证（构造最小 FK 链）
    pid = _create_project("sess")
    with SessionLocal() as s:
        sb = Sandbox(project_id=pid, name="sess-sb", state="RUNNING")
        s.add(sb)
        s.flush()
        ep = ApplicationEndpoint(project_id=pid, sandbox_id=sb.id, name="web", port=8080)
        s.add(ep)
        s.flush()
        pv = PreviewSession(project_id=pid, sandbox_id=sb.id, port=8080, token_hash="a" * 64, state="ACTIVE")
        s.add(pv)
        s.flush()
        from app.models import utcnow
        import datetime as dt

        acs = AccessSession(
            project_id=pid, endpoint_id=ep.id, sandbox_id=sb.id, preview_id=pv.id, user_id=uid,
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex, expires_at=utcnow() + dt.timedelta(hours=1),
        )
        s.add(acs)
        s.commit()
        acs_id = acs.id

    out = client.post("/api/v1/auth/logout", headers=h)
    assert out.status_code == 200 and out.json() == {"ok": True}
    with SessionLocal() as s:
        assert s.get(AccessSession, acs_id).revoked_at is not None
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "auth.logout", AuditLog.user_id == uid)) >= 1


def test_d32_require_admin_denied_writes_security_audit(client):
    uid, uname = _create_user("delivery")
    h = _headers_for(uid, uname, "delivery")
    r = client.get("/api/v1/users", headers=h)
    assert r.status_code == 403
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "security.access_denied", AuditLog.user_id == uid,
            AuditLog.outcome == "DENIED",
        )) >= 1


def test_d32_transaction_rollback_vs_independent_and_non_atomic_commit():
    pid = _create_project("tx")
    marker = f"rollback-{uuid.uuid4().hex}"
    sess = SessionLocal()
    try:
        record_audit(sess, action="validation.bind", user=None, project_id=pid, object_type="tx", object_id=marker, detail={"m": marker})
        emit_event("stage.transition", "回滚测试事件", session=sess, project_id=pid, object_id=marker, outcome="SUCCEEDED", dedupe_key=marker)
        sess.flush()
        # 模拟业务失败回滚：同事务成功审计与投影一并回滚，不留假成功
        sess.rollback()
        with SessionLocal() as check:
            assert check.scalar(select(func.count(AuditLog.id)).where(AuditLog.object_id == marker)) == 0
            assert check.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.object_id == marker)) == 0
    finally:
        sess.close()

    # 失败审计走独立事务 + spool，主业务回滚不丢
    fail_event = record_audit_independent(
        action="security.access_denied", project_id=pid, object_type="tx", object_id=marker + "-fail",
        detail={"reason": "simulated_failure"}, outcome="DENIED", error_code="ACCESS_DENIED",
    )
    with SessionLocal() as check:
        assert check.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == fail_event.event_id)) == 1
    replay_audit_spool(500)


def test_d38_canary_redaction_across_db_api_job_sse_logs(client):
    pid = _create_project("canary")
    uid, uname = _create_user("engineer")
    with SessionLocal() as s:
        s.add(ProjectMember(project_id=pid, user_id=uid, role="engineer"))
        s.commit()

    token_canary = secrets.token_urlsafe(32)
    canaries = [
        token_canary,
        "DbPassCanary987654",
        "UrlTokenCanary123456789",
        "SessionCookieCanary123456",
        "PrivateKeyBodyCanaryABCDEFG123456",
    ]
    pem = "-----BEGIN RSA PRIVATE KEY-----\nPrivateKeyBodyCanaryABCDEFG123456\n-----END RSA PRIVATE KEY-----"
    jwt_s = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6ImNhbmFyeSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    dirty_text = (
        f"前缀正常文本 Authorization: Bearer {token_canary} "
        f"password=SuperSecretPass999 postgresql://dbuser:DbPassCanary987654@db.internal:5432/appdb "
        f"https://example.internal/cb?token=UrlTokenCanary123456789 "
        f"{pem} {jwt_s} \x1b[31mANSI_ERR_CANARY_KEEP_ME\x1b[0m\r\nInjected: true "
    )
    cookie_line = "Cookie: session=SessionCookieCanary123456"

    log_bytes = (dirty_text + "\n" + cookie_line + "\n普通部署日志行 BUILD_OK_MARKER exit_code=17\n").encode("utf-8")
    log_rel = f"logs/p{pid}/deployment/test-{uuid.uuid4().hex[:8]}.log"
    _, log_sha = storage.write_bytes(log_rel, log_bytes)

    with SessionLocal() as s:
        audit_row = record_audit(
            s, action="deployment.create", project_id=pid, object_type="deployment", object_id="42",
            detail={
                "raw": dirty_text, "cookie_header": cookie_line, "access_token": token_canary,
                "password": "SuperSecretPass999", "note": "=HYPERLINK(\"http://x\",\"y\")",
                "trace_id": "b" * 32, "error_code": "CANARY_ERR_42",
            },
            outcome="FAILED", severity="ERROR", error_code="CANARY_ERR_42", trace_id="b" * 32, task_id=None,
        )
        audit_id = audit_row.id
        audit_eid = audit_row.event_id

        ev_row_data = emit_event(
            "deployment.step.finished", dirty_text, session=s, project_id=pid, category="timeline",
            outcome="FAILED", severity="ERROR", error_code="CANARY_STEP_17", stage="deploy",
            trace_id="c" * 32, duration_ms=1200, attributes={"exception": dirty_text, "exit_code": 17, "token": token_canary},
            evidence_refs=["step:42"],
        )
        rt_row_data = emit_event(
            "api.error", dirty_text, session=s, project_id=pid, category="runtime",
            outcome="FAILED", severity="ERROR", error_code="CANARY_RT_ERR", source="api",
        )
        job = Job(
            project_id=pid, type="deployment.execute", status="FAILED",
            result={"summary": dirty_text, "token": token_canary},
            error={"error_code": "CANARY_JOB_ERR", "message": dirty_text, "authorization": f"Bearer {token_canary}"},
            event_seq=1,
        )
        s.add(job)
        s.flush()
        je = JobEvent(
            job_id=job.id, seq=1, type="error", message=dirty_text,
            payload={"output": dirty_text, "password": "SuperSecretPass999"}, event_id=str(uuid.uuid4()),
            severity="ERROR", outcome="FAILED", error_code="CANARY_JOB_ERR",
        )
        lg = LogFile(project_id=pid, name="step1.log", path=log_rel, kind="deployment", size_bytes=len(log_bytes), sha256=log_sha, state="AVAILABLE")
        s.add_all([je, lg])
        s.commit()
        job_id, log_id, ev_eid = job.id, lg.id, ev_row_data["event_id"]
        _ = rt_row_data

    # DB 内 AuditLog / DiagnosticEvent 已无 canary
    with SessionLocal() as s:
        ar = s.get(AuditLog, audit_id)
        blob = json.dumps(ar.detail, ensure_ascii=False)
        for c in canaries + [jwt_s]:
            assert c not in blob
        assert ar.error_code == "CANARY_ERR_42" and ar.trace_id == "b" * 32

    h = _headers_for(uid, uname, "engineer")
    base = f"/api/v1/projects/{pid}"

    # 事件列表与详情（完整 detail 不截断 200 字符，但 canary 零泄漏、关联字段保留）
    lst = client.get(f"{base}/diagnostics/events", params={"category": "all", "limit": 100}, headers=h)
    assert lst.status_code == 200, lst.text
    lst_text = json.dumps(lst.json(), ensure_ascii=False)
    for c in canaries:
        assert c not in lst_text

    det = client.get(f"{base}/diagnostics/events/{ev_eid}", headers=h)
    assert det.status_code == 200, det.text
    det_body = det.json()
    for c in canaries:
        assert c not in json.dumps(det_body, ensure_ascii=False)
    assert det_body["error_code"] == "CANARY_STEP_17"
    assert det_body["trace_id"] == "c" * 32
    assert det_body["duration_ms"] == 1200
    assert det_body["attributes"]["exit_code"] == 17

    a_det = client.get(f"{base}/diagnostics/events/{audit_eid}", headers=h)
    assert a_det.status_code == 200
    assert len(json.dumps(a_det.json()["attributes"].get("detail"), ensure_ascii=False)) > 150
    for c in canaries:
        assert c not in json.dumps(a_det.json(), ensure_ascii=False)

    # Job 详情/列表/事件与 Job SSE 脱敏
    j_res = client.get(f"/api/v1/jobs/{job_id}", headers=h)
    assert j_res.status_code == 200
    for c in canaries:
        assert c not in json.dumps(j_res.json(), ensure_ascii=False)
    assert j_res.json()["error"]["error_code"] == "CANARY_JOB_ERR"

    je_res = client.get(f"/api/v1/jobs/{job_id}/events", headers=h)
    assert je_res.status_code == 200
    for c in canaries:
        assert c not in json.dumps(je_res.json(), ensure_ascii=False)

    sse_job = client.get(f"/api/v1/jobs/{job_id}/stream", headers=h)
    assert sse_job.status_code == 200
    for c in canaries:
        assert c not in sse_job.text

    sse_diag = client.get(f"{base}/diagnostics/stream", params={"category": "timeline", "max_ticks": 0}, headers=h)
    assert sse_diag.status_code == 200
    assert "text/event-stream" in sse_diag.headers["content-type"]
    for c in canaries:
        assert c not in sse_diag.text

    # 受控 LogFile 分段读取二次脱敏
    lg_res = client.get(f"{base}/diagnostics/logs/{log_id}", params={"offset": 0, "limit_bytes": 262144}, headers=h)
    assert lg_res.status_code == 200, lg_res.text
    lg_body = lg_res.json()
    for c in canaries:
        assert c not in lg_body["text"]
    assert "BUILD_OK_MARKER" in lg_body["text"] and "exit_code=17" in lg_body["text"]
    assert lg_body["next_offset"] == len(log_bytes)


def test_d40_spool_fault_replay_idempotency_and_fail_closed(monkeypatch, tmp_path):
    from sqlalchemy.exc import OperationalError

    spool_dir = tmp_path / "isolated-spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(audit_writer, "_spool_dir", lambda: spool_dir)

    real_session_local = db_module.SessionLocal
    secret_pw = "SpoolDbPass-Canary-77889900"

    def broken_session_local(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("simulated postgres unavailable"))

    event_id_holder = {}
    monkeypatch.setattr(db_module, "SessionLocal", broken_session_local)
    try:
        entry = record_audit_independent(
            action="auth.login_failed", username="spooltester", project_id=None, scope="system",
            detail={"password": secret_pw, "reason": "db_outage_test"},
            outcome="DENIED", error_code="INVALID_CREDENTIALS",
        )
        event_id_holder["id"] = entry.event_id
    finally:
        monkeypatch.setattr(db_module, "SessionLocal", real_session_local)

    pending = list(spool_dir.glob("pending-*.jsonl"))
    assert pending, "DB 不可用时应保留本地 spool 文件"
    raw = pending[0].read_text(encoding="utf-8")
    assert len(raw.strip()) > 0
    assert event_id_holder["id"] in raw
    assert secret_pw not in raw, "spool 文件本身也必须已脱敏，不含密码明文"

    # 恢复 DB 后重放 → 成功入库且幂等
    r1 = replay_audit_spool(100)
    assert r1["replayed"] >= 1
    with SessionLocal() as s:
        cnt1 = int(s.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == event_id_holder["id"])) or 0)
        assert cnt1 == 1
    r2 = replay_audit_spool(100)
    assert r2["replayed"] == 0
    with SessionLocal() as s:
        assert int(s.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == event_id_holder["id"])) or 0) == 1

    # spool 磁盘配额耗尽 → 失败关闭（抛 503 AUDIT_UNAVAILABLE，绝不静默丢安全审计）
    settings = get_settings()
    old_max = settings.audit_spool_max_bytes
    try:
        settings.audit_spool_max_bytes = 1
        with pytest.raises(Exception) as excinfo:
            record_audit_independent(
                action="security.access_denied", detail={"note": "tiny quota test"},
                outcome="DENIED", error_code="ACCESS_DENIED",
            )
        assert getattr(excinfo.value, "error_code", "") == "AUDIT_UNAVAILABLE"
    finally:
        settings.audit_spool_max_bytes = old_max


def test_g21_self_check_permissions_and_degraded_signals(client, auth):
    ok = client.get("/api/v1/system/diagnostics/self-check", headers=auth)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    for key in ("sources", "linkage", "spool", "exports", "disk", "workers", "agents", "versions", "time", "log_module_available", "by_category"):
        assert key in body
    assert body["log_module_available"] is True
    assert isinstance(body["audit_hash_chain"]["intact"], bool)
    assert body["status"] in {"healthy", "degraded"}

    uid, uname = _create_user("engineer")
    eh = _headers_for(uid, uname, "engineer")
    denied = client.get("/api/v1/system/diagnostics/self-check", headers=eh)
    assert denied.status_code == 403

    # 模拟索引队列 dropped 指标 → degraded + 告警
    import app.diagnostics.retention as ret_mod

    orig_metrics = ret_mod.index_metrics
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(ret_mod, "index_metrics", lambda: {"enqueued": 5, "dropped": 7, "indexed": 1, "failed": 0, "queue_depth": 2})
        deg = client.get("/api/v1/system/diagnostics/self-check", headers=auth).json()
        assert deg["status"] == "degraded"
        assert "diag_index_dropped_nonzero" in deg["warnings"]
        assert deg["dropped"] == 7
    finally:
        monkeypatch.setattr(ret_mod, "index_metrics", orig_metrics)
        monkeypatch.undo()

    # 模拟真实未同步 spool 行（假 event_id 不在 DB）→ spool 积压告警可见；测试后清理文件
    spool_dir = get_settings().storage_path / "audit-spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    fake_eid = str(uuid.uuid4())
    sp_file = spool_dir / f"pending-20990101-{uuid.uuid4().hex[:6]}.jsonl"
    sp_file.write_text(json.dumps({"sha256": "0" * 64, "payload": {"event_id": fake_eid, "action": "test.synthetic_spool"}}) + "\n", encoding="utf-8")
    try:
        sp_body = client.get("/api/v1/system/diagnostics/self-check", headers=auth).json()
        assert sp_body["spool"]["pending_unsynced_records"] >= 1
        assert "audit_spool_pending_unsynced" in sp_body["warnings"]
    finally:
        sp_file.unlink(missing_ok=True)


def test_audit_policy_update_acl_ranges_and_audit(client, auth):
    uid, uname = _create_user("engineer")
    eh = _headers_for(uid, uname, "engineer")
    assert client.get("/api/v1/system/audit-policy", headers=eh).status_code == 403
    assert client.put("/api/v1/system/audit-policy", json={"audit_days": 200}, headers=eh).status_code == 403

    r0 = client.get("/api/v1/system/audit-policy", headers=auth)
    assert r0.status_code == 200 and r0.json()["audit_days"] == POLICY_DEFAULTS["audit_days"]

    bad1 = client.put("/api/v1/system/audit-policy", json={"audit_days": 5}, headers=auth)
    assert bad1.status_code == 422
    bad2 = client.put("/api/v1/system/audit-policy", json={"pseudonymize_ip": "yes"}, headers=auth)
    assert bad2.status_code == 422
    bad3 = client.put("/api/v1/system/audit-policy", json={"unknown_knob": 1}, headers=auth)
    assert bad3.status_code == 422

    prev_days = r0.json()["audit_days"]
    r1 = client.put("/api/v1/system/audit-policy", json={"audit_days": 210, "export_max_concurrent": 2}, headers=auth)
    assert r1.status_code == 200, r1.text
    assert r1.json()["audit_days"] == 210
    assert r1.json()["effective"].startswith("next_gc")
    with SessionLocal() as s:
        row = s.scalar(select(AuditLog).where(AuditLog.action == "retention.policy_change").order_by(AuditLog.id.desc()).limit(1))
        assert row is not None
        assert row.detail["previous"]["audit_days"] == prev_days
        assert row.detail["current"]["audit_days"] == 210

    # 还原默认策略，避免影响其他测试
    client.put("/api/v1/system/audit-policy", json={"audit_days": prev_days}, headers=auth)
