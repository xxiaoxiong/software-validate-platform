"""主线共享底座 L1 集成测试（真实 PostgreSQL + 事务/触发器/并发竞争/脱敏/故障 spool）。

使用专属库由 conftest 重建，不依赖外部 Worker 进程。
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from app.audit import audit_writer, record_audit, record_audit_independent, replay_audit_spool
from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.main import app
from app.models import (
    AuditLog, DiagnosticEvent, Job, Project, ValidationAttempt, ValidationTask, User,
)
from app.observability import (
    JsonFormatter, bind_context, clear_context, context_snapshot, reset_tokens, trace_id_var,
)
from app.worker import _restore_job_context


def test_audit_append_only_orm_and_db_trigger_immutable():
    token = uuid.uuid4().hex
    with SessionLocal() as session:
        row = record_audit(session, action=f"test.immutable.{token[:8]}", object_type="test", object_id=token, detail={"keep": 1})
        session.commit()
        row_id = row.id
        original_action = row.action

    # ORM 修改审计行被阻止
    with SessionLocal() as session:
        obj = session.get(AuditLog, row_id)
        obj.action = "tampered"
        with pytest.raises(RuntimeError, match="append-only"):
            session.flush()
        session.rollback()

    # 原始 SQL UPDATE/DELETE 被数据库触发器拦截（绕过 ORM 也无法改）
    with SessionLocal() as session:
        with pytest.raises(Exception):
            session.execute(text("UPDATE audit_logs SET action = 'sql_tamper' WHERE id = :i"), {"i": row_id})
            session.flush()
        session.rollback()
    with SessionLocal() as session:
        with pytest.raises(Exception):
            session.execute(text("DELETE FROM audit_logs WHERE id = :i"), {"i": row_id})
            session.flush()
        session.rollback()

    with SessionLocal() as session:
        assert session.get(AuditLog, row_id).action == original_action

    # 受控保留路径在显式 GUC + session flag 下才可删除（不污染后续测试）
    with SessionLocal() as session:
        session.info["allow_audit_retention"] = True
        session.execute(text("SET LOCAL app.allow_audit_retention = 'on'"))
        session.execute(text("DELETE FROM audit_logs WHERE id = :i"), {"i": row_id})
        session.execute(text("DELETE FROM diagnostic_events WHERE event_id IN (SELECT event_id FROM diagnostic_events WHERE audit_id = :i)"), {"i": row_id})
        session.commit()
    with SessionLocal() as session:
        assert session.get(AuditLog, row_id) is None


def test_audit_hash_chain_links_and_verify():
    with SessionLocal() as session:
        base_id = session.scalar(select(func.max(AuditLog.id))) or 0
        for i in range(4):
            record_audit(session, action="test.chain.link", detail={"i": i, "tag": f"chain-{base_id}"})
        session.commit()

    with SessionLocal() as session:
        rows = list(session.scalars(select(AuditLog).where(AuditLog.id > base_id).order_by(AuditLog.id.asc())).all())
        assert len(rows) >= 4
        chained = [r for r in rows if r.row_hash]
        assert len(chained) >= 4
        for prev, cur in zip(chained, chained[1:]):
            assert cur.prev_hash == prev.row_hash, f"哈希链断点: {prev.id} -> {cur.id}"
            assert len(cur.row_hash) == 64

    result = audit_writer.verify_chain(limit=500)
    assert result["intact"] is True, f"哈希链完整性校验失败: {result}"
    assert result["checked"] >= 4

    # 哈希计算对字段篡改敏感（离线纯计算验证，不破坏库内链）
    with SessionLocal() as session:
        sample = session.scalar(select(AuditLog).where(AuditLog.row_hash != "").order_by(AuditLog.id.desc()))
        orig = audit_writer.__class__
        assert orig is not None
        from app.audit import compute_row_hash

        original_hash = compute_row_hash(sample, sample.prev_hash)
        sample.action = sample.action + ".tampered"
        tampered_hash = compute_row_hash(sample, sample.prev_hash)
        session.expire(sample)
        assert original_hash != tampered_hash


def test_independent_security_audit_redacted_and_projectable():
    canary_pwd = "CanarySecret!" + secrets.token_hex(6)
    canary_tok = "tok_live_" + secrets.token_hex(16)
    canary_url = f"https://user:{canary_pwd}@internal.example/api?token={canary_tok}"
    row = record_audit_independent(
        action="auth.login_failed", username="nonexistent_user", project_id=None, scope="system",
        detail={"password": canary_pwd, "authorization": f"Bearer {canary_tok}", "url": canary_url, "note": "\x1b[31m注入\r\n第二行"},
        outcome="DENIED", error_code="INVALID_CREDENTIALS",
    )
    assert row.id and row.event_id and row.row_hash
    with SessionLocal() as session:
        db_row = session.get(AuditLog, row.id)
        raw = json.dumps(db_row.detail, ensure_ascii=False)
        assert canary_pwd not in raw and canary_tok not in raw and "user:" not in raw
        assert "<redacted>" in raw
        assert "\x1b" not in raw
        proj = session.scalar(select(DiagnosticEvent).where(DiagnosticEvent.audit_id == row.id))
        assert proj is not None
        assert proj.category == "audit" and proj.outcome == "DENIED" and proj.scope == "system"
        assert proj.error_code == "INVALID_CREDENTIALS"
        assert proj.event_id == row.event_id

        # scope='system' 不会出现在任何普通项目查询里
        proj_system_count = session.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.scope == "system", DiagnosticEvent.event_id == row.event_id))
        assert proj_system_count == 1


def test_spool_replay_on_db_outage_is_durable_and_idempotent(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    monkeypatch.setattr(settings, "audit_fail_closed", True)
    monkeypatch.setattr(audit_writer, "_maybe_compact_spool_async", lambda: None)

    canary = "spool_canary_" + secrets.token_hex(10)
    real_session_local = SessionLocal

    class BrokenSessionFactory:
        def __call__(self, *args, **kwargs):
            raise OperationalError("simulated outage", params=None, orig=Exception("db down"))

    import app.audit as audit_mod

    monkeypatch.setattr(audit_mod, "SessionLocal", BrokenSessionFactory(), raising=False)

    # record_independent 内部惰性 `from app.db import SessionLocal`，同时替换 app.db.SessionLocal
    import app.db as db_mod

    monkeypatch.setattr(db_mod, "SessionLocal", BrokenSessionFactory())

    entry = record_audit_independent(
        action="security.access_denied", project_id=None, object_type="project", object_id="77",
        detail={"token": canary, "resource": "diagnostic_export"}, error_code="ACCESS_DENIED", outcome="DENIED",
    )
    spool_dir = tmp_path / "audit-spool"
    spool_files = list(spool_dir.glob("pending-*.jsonl"))
    assert len(spool_files) >= 1, "DB 不可用时未写入本地 spool 缓冲文件"
    spool_text = spool_files[0].read_text(encoding="utf-8")
    assert entry.event_id in spool_text
    assert canary not in spool_text, "spool 文件泄露了未脱敏 token"
    assert "<redacted>" in spool_text

    # 恢复数据库后重放 spool → 入库且幂等（重复重放不插第二条）
    monkeypatch.setattr(db_mod, "SessionLocal", real_session_local)
    replay1 = replay_audit_spool(100)
    replay2 = replay_audit_spool(100)
    assert replay1["replayed"] + replay1["skipped_existing"] >= 1
    assert replay2["replayed"] == 0
    with SessionLocal() as session:
        count = session.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == entry.event_id))
        assert count == 1


def test_fail_closed_when_both_spool_and_db_unavailable(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    monkeypatch.setattr(settings, "audit_fail_closed", True)
    monkeypatch.setattr(audit_writer, "_maybe_compact_spool_async", lambda: None)
    import app.db as db_mod

    def fail_spool_open(self, *a, **k):  # noqa: ANN001
        raise OSError("disk full")

    monkeypatch.setattr(type(tmp_path), "open", fail_spool_open)
    monkeypatch.setattr(db_mod, "SessionLocal", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    with pytest.raises(ApiError) as ei:
        record_audit_independent(action="security.access_denied", detail={"x": "secret"})
    assert ei.value.status_code == 503
    assert ei.value.error_code == "AUDIT_UNAVAILABLE"


def test_enqueue_savepoint_does_not_wipe_outer_transaction_on_unique_race():
    """同项目内两个独立 Session 并发同 idempotency_key：后者 INSERT 阻塞在唯一索引，前者提交后后者 SAVEPOINT 回滚冲突但保留外层审计行。"""
    tag = uuid.uuid4().hex[:10]
    s1 = SessionLocal()
    try:
        u = User(username=f"race-u-{tag}", display_name="race", role="engineer", password_hash="x" * 60, is_active=True)
        s1.add(u)
        s1.flush()
        uid = u.id
        p1 = Project(key=f"sp-race-{tag}", name="race", created_by=uid)
        s1.add(p1)
        s1.flush()
        pid1 = p1.id
        job1, created1 = enqueue(s1, project_id=p1.id, type="test.race", payload={"n": 1}, idempotency_key=f"race-{tag}", created_by=uid, max_attempts=1)
        assert created1 is True
        job1_id = job1.id

        barrier = threading.Event()
        outcome: dict = {}

        def second_writer():
            with SessionLocal() as s2:
                outer_marker = record_audit(s2, action="test.outer.marker", detail={"tag": f"outer-{tag}"})
                outer_marker.detail = {"tag": f"outer-{tag}"}
                s2.flush()
                outcome["marker_event_id"] = outer_marker.event_id
                barrier.set()
                time.sleep(0.2)
                j2, created2 = enqueue(s2, project_id=pid1, type="test.race", payload={"n": 2}, idempotency_key=f"race-{tag}", max_attempts=1)
                outcome["created2"] = created2
                outcome["j2_id"] = j2.id
                s2.commit()  # 若 enqueue 错误调用 session.rollback()，外层 outer_marker 将丢失且后续 commit 只剩空事务

        t = threading.Thread(target=second_writer)
        t.start()
        assert barrier.wait(timeout=5)
        time.sleep(0.5)
        s1.commit()
        t.join(timeout=20)
        assert not t.is_alive(), "并发写入者死锁未结束"
        assert outcome.get("created2") is False, f"期望同项目同键并发命中同一 Job，得到 {outcome}"
        assert outcome.get("j2_id") == job1_id
        with SessionLocal() as verify:
            assert verify.get(Project, pid1) is not None
            # 外层审计写入必须随 session2 的事务保留下来（未被 session.rollback() 抹掉）
            outer_count = verify.scalar(select(func.count(AuditLog.id)).where(AuditLog.event_id == outcome["marker_event_id"]))
            assert outer_count == 1, "外层未提交审计被 enqueue 的 session.rollback() 抹除了"
            job_count = verify.scalar(select(func.count(Job.id)).where(Job.id == job1_id))
            assert job_count == 1
    finally:
        s1.close()


def test_context_restore_rejects_cross_project_task_and_resets_cleanly():
    with SessionLocal() as session:
        pa = Project(key=f"ctx-pa-{uuid.uuid4().hex[:6]}", name="A")
        pb = Project(key=f"ctx-pb-{uuid.uuid4().hex[:6]}", name="B")
        session.add_all([pa, pb])
        session.flush()
        u = User(username=f"ctx-user-{uuid.uuid4().hex[:6]}", display_name="ctx", role="engineer", password_hash="x" * 60, is_active=True)
        session.add(u)
        session.flush()
        ta = ValidationTask(project_id=pa.id, title="task A", mode="standard", draft={}, draft_revision=0, created_by=u.id, revision=1, request_key=f"vt-{uuid.uuid4().hex[:12]}")
        session.add(ta)
        session.flush()
        att = ValidationAttempt(task_id=ta.id, revision=1, request_key=f"ctx-{uuid.uuid4().hex[:12]}", binding={})
        session.add(att)
        session.flush()
        # 恶意/异常 job.context 把 A 的 task_id 写到 B 的 Job 上
        job = Job(project_id=pb.id, type="test.ctx", payload={}, status="RUNNING", context={"task_id": ta.id, "attempt_id": att.id, "trace_id": "a" * 32})
        session.add(job)
        session.flush()

        tokens = _restore_job_context(session, job)
        snap = context_snapshot()
        assert snap.get("task_id") != ta.id, "跨项目 task_id 未被拒绝关联"
        assert snap.get("attempt_id") != att.id
        assert snap.get("project_id") == pb.id
        clear_context()
        assert trace_id_var.get() == ""
        reset_tokens(tokens)
        clear_context()

    # bind/reset 正常恢复嵌套值，clear_context 不抛 AttributeError
    outer = bind_context(trace_id="1" * 32, request_id="req-outer")
    inner = bind_context(trace_id="2" * 32, request_id="req-inner")
    assert trace_id_var.get() == "2" * 32
    reset_tokens(inner)
    assert trace_id_var.get() == "1" * 32
    reset_tokens(outer)
    assert context_snapshot().get("trace_id") is None
    clear_context()


def test_json_formatter_redacts_and_keeps_error_code():
    fmt = JsonFormatter()
    canary = "secret-canary-" + secrets.token_hex(8)
    trace_correlation = "abcdef0123456789abcdef0123456789"
    exc = RuntimeError(f"Exception password={canary}")
    msg = (
        f"failed password={canary} token={canary} api_key={canary} "
        f"Authorization: Bearer {canary} url=https://api.example/x?token={canary}&page=2 "
        f"trace_id={trace_correlation}"
    )
    # 故意直接传异常实例（非标准三元组）验证 JsonFormatter 的健壮兼容
    rec = logging.LogRecord("app.test", logging.ERROR, __file__, 1, msg, (), exc)
    rec.error_code = "AUTH_FAILED"
    line = fmt.format(rec)
    data = json.loads(line)
    assert canary not in line
    assert data["error_code"] == "AUTH_FAILED"
    assert data["level"] == "ERROR"
    assert data["redaction_version"] == "1"
    # 关联 ID 不丢失（trace_id 字段与 message 中 trace_id 关联信息）
    assert trace_correlation in data["message"]


def test_trusted_request_id_trace_and_structured_500():
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/healthz", headers={"X-Request-ID": "attacker controlled !@#$", "traceparent": "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"})
        assert r.status_code == 200
        assert len(r.headers["x-request-id"]) == 32 and r.headers["x-request-id"] != "attacker controlled !@#$"
        assert r.headers["x-trace-id"] == "ab" * 16

        v = client.get("/version")
        assert v.status_code == 200
        body = v.json()
        assert body["state_contract_version"] == 1
        assert body["redaction_version"] == "1"

        path = f"/__test_raise_v4_{uuid.uuid4().hex[:6]}"

        @app.get(path)
        def _raise_endpoint():  # noqa: ANN202
            raise RuntimeError("raw internal secret detail that must not leak to browser")

        r500 = client.get(path)
        assert r500.status_code == 500
        data = r500.json()
        assert data["error_code"] == "INTERNAL_ERROR"
        assert data["request_id"] and data["request_id"] == r500.headers["x-request-id"]
        assert "raw internal secret" not in json.dumps(data)


def test_require_admin_records_denial_audit():
    with SessionLocal() as session:
        u = User(username=f"viewer-{uuid.uuid4().hex[:8]}", display_name="v", role="viewer", password_hash="x" * 60, is_active=True)
        session.add(u)
        session.commit()
        uid = u.id
    from app.deps import require_admin

    with SessionLocal() as session:
        user = session.get(User, uid)
        with pytest.raises(ApiError) as ei:
            require_admin(user)
        assert ei.value.status_code == 403
    with SessionLocal() as session:
        denied = session.scalar(select(AuditLog).where(AuditLog.action == "security.access_denied", AuditLog.user_id == uid).order_by(AuditLog.id.desc()))
        assert denied is not None
        assert denied.outcome == "DENIED" and denied.error_code == "ACCESS_DENIED"
