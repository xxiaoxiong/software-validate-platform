"""D42 审计防篡改、FK SET NULL 归属保持、受控保留清理、签验证据保护与 Agent 摘要客户端测试。"""
from __future__ import annotations

import datetime as dt
import uuid

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.audit import record_audit
from app.db import SessionLocal
from app.diagnostics.agent_logs import fetch_agent_log_summary
from app.diagnostics.emit import emit_event
from app.diagnostics.logs import read_log_segment
from app.diagnostics.query import legacy_audit_logs, query_events, rebuild_projection
from app.diagnostics.retention import run_retention_cycle, run_retention_job
from app.errors import ApiError
from app.models import (
    AcceptanceSignoff, Artifact, AuditLog, DeploymentRecipe, DeploymentRun, DiagnosticEvent,
    ExecutionNode, LogFile, Product, ProductVersion, Project, Sandbox, User, utcnow,
)
from app.security import seal_secret
from app.storage.local import storage

UTC = dt.timezone.utc


def _make_run(s, pid: int) -> DeploymentRun:
    p = Product(project_id=pid, name="GC 产品")
    s.add(p)
    s.flush()
    pv = ProductVersion(product_id=p.id, version="1.0")
    s.add(pv)
    s.flush()
    art = Artifact(project_id=pid, name="pkg", kind="binary", product_version_id=pv.id)
    rec = DeploymentRecipe(project_id=pid, product_version_id=pv.id, name="r", mode="native", spec={})
    sb = Sandbox(project_id=pid, name=f"sb-{uuid.uuid4().hex[:6]}", state="STOPPED")
    s.add_all([pv, art, rec, sb])
    s.flush()
    run = DeploymentRun(project_id=pid, sandbox_id=sb.id, product_version_id=pv.id, artifact_id=art.id, recipe_id=rec.id, mode="native")
    s.add(run)
    s.flush()
    return run


def test_d42_audit_append_only_triggers_and_project_setnull_orphan(client, auth):
    with SessionLocal() as s:
        p = Project(key=f"delp-{uuid.uuid4().hex[:8]}", name="将被删除的项目")
        s.add(p)
        s.commit()
        pid = p.id
        a = record_audit(s, action="project.update", project_id=pid, object_type="project", object_id=str(pid), detail={"secret_test": "不可篡改内容", "pad": "x" * 50})
        s.commit()
        aid, orig_detail = a.id, dict(a.detail)
        a_scope = a.scope
        assert a_scope == "project"

        # 1. ORM 删除被守卫拒绝
        with pytest.raises(RuntimeError):
            s.delete(s.get(AuditLog, aid))
            s.flush()
        s.rollback()

        # 2. 原始 SQL DELETE 无 GUC 被 DB 触发器拒绝
        with pytest.raises(SQLAlchemyError):
            s.execute(text("DELETE FROM audit_logs WHERE id = :aid"), {"aid": aid})
        s.rollback()

        # 3. 原始 SQL UPDATE 被 DB 触发器拒绝
        with pytest.raises(SQLAlchemyError):
            s.execute(text("UPDATE audit_logs SET detail = '{\"forged\": true}'::jsonb WHERE id = :aid"), {"aid": aid})
        s.rollback()

        assert s.get(AuditLog, aid).detail == orig_detail

        # 4. 删除项目 → FK ON DELETE SET NULL：project_id 变 NULL 但 scope 与 project_scope_key 不洗白
        s.delete(s.get(Project, pid))
        s.commit()

    with SessionLocal() as s:
        row = s.get(AuditLog, aid)
        assert row is not None and row.project_id is None
        assert row.scope == "project", "项目删除后 scope 必须保持原 project，不能变成 system 或 legacy 混入全局"
        assert f"project:{pid}:" in row.project_scope_key
        # 普通 legacy 接口与项目查询、默认系统查询都不返回孤儿审计
        assert legacy_audit_logs(s, project_id=pid)["total"] == 0

        u = User(username=f"pa-{uuid.uuid4().hex[:8]}", role="admin", password_hash="x" * 60)
        s.add(u)
        s.commit()
        sys_events = query_events(s, u, is_system=True, from_at=utcnow() - dt.timedelta(days=1), to_at=utcnow() + dt.timedelta(minutes=1), limit=200)
        assert all(it["audit_id"] != aid for it in sys_events["items"])

    # 平台管理员显式 scope=orphan 可检索历史孤儿审计（可审计追踪）
    orphan_api = client.get("/api/v1/system/diagnostics/events", params={"scope": "orphan", "from": (utcnow() - dt.timedelta(days=1)).isoformat(), "to": (utcnow() + dt.timedelta(minutes=5)).isoformat(), "limit": 200}, headers=auth)
    assert orphan_api.status_code == 200
    # 源表 AuditLog.project_id 已 SET NULL，投影保留历史 project_id/scope='project' 快照且不串入任何在库项目或系统审计
    assert any(
        it["audit_id"] == aid and it["scope"] == "project" and f"project:{pid}:" in it.get("project_scope_key", "")
        for it in orphan_api.json()["items"]
    )


def test_d42_periodic_never_deletes_audit_and_explicit_controlled_cleanup(client, auth):
    now = utcnow()
    old_ts = now - dt.timedelta(days=400)
    with SessionLocal() as s:
        old_rows = [
            AuditLog(project_id=None, scope="system", username="sys", action="security.access_denied", created_at=old_ts, detail={"old": i}, outcome="DENIED")
            for i in range(3)
        ]
        recent = AuditLog(project_id=None, scope="system", username="sys", action="security.access_denied", created_at=now - dt.timedelta(days=5), detail={"recent": True}, outcome="DENIED")
        s.add_all([*old_rows, recent])
        s.commit()
        old_ids = [r.id for r in old_rows]
        recent_id = recent.id

    # 先补齐投影，验证受控清理同步删投影
    rebuild_projection()
    with SessionLocal() as s:
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.category == "audit", DiagnosticEvent.audit_id.in_(old_ids))) == 3

    # 周期自动 GC 绝不物理删除 audit（只统计 deferred）
    stats_auto = run_retention_cycle(cleanup_audit=False)
    assert stats_auto["audit_rows_deleted"] == 0
    assert stats_auto["audit_expired_deferred"] >= 3
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.id.in_(old_ids))) == 3

    # API 二次确认与权限
    assert client.post("/api/v1/system/audit-policy/cleanup", json={"confirm": False}, headers=auth).status_code == 422

    resp = client.post("/api/v1/system/audit-policy/cleanup", json={"confirm": True}, headers=auth)
    assert resp.status_code == 200, resp.text
    st = resp.json()
    assert st["cleanup_audit_performed"] is True and st["audit_rows_deleted"] >= 3
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.id.in_(old_ids))) == 0
        assert s.get(AuditLog, recent_id) is not None, "保留期内的新审计绝不能被误删"
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.category == "audit", DiagnosticEvent.audit_id.in_(old_ids))) == 0
        cl = s.scalar(select(AuditLog).where(AuditLog.action == "retention.cleanup").order_by(AuditLog.id.desc()).limit(1))
        assert cl is not None and cl.detail["deleted_audit_rows"] >= 3 and cl.outcome == "SUCCEEDED"

    # run_retention_job 签名与 confirm 控制（before_days 自定义）
    with SessionLocal() as s:
        r40 = AuditLog(project_id=None, scope="system", action="contract.publish", username="t", created_at=now - dt.timedelta(days=40), detail={"k": 40})
        r3 = AuditLog(project_id=None, scope="system", action="contract.publish", username="t", created_at=now - dt.timedelta(days=3), detail={"k": 3})
        s.add_all([r40, r3])
        s.commit()
        r40_id, r3_id = r40.id, r3.id
        from app.models import Job

        j = Job(project_id=session_project_id(s), type="audit.retention", created_by=None)
        s.add(j)
        s.commit()
        # confirm=False 不删审计
        res_noconf = run_retention_job({"confirm": False, "before_days": 10}, j)
        assert res_noconf["audit_rows_deleted"] == 0
        assert s.get(AuditLog, r40_id) is not None
        # confirm=True + before_days=10 只删 >10 天的
        res_yes = run_retention_job({"confirm": True, "before_days": 10}, j)
        assert res_yes["audit_rows_deleted"] >= 1
    with SessionLocal() as s:
        assert s.get(AuditLog, r40_id) is None
        assert s.get(AuditLog, r3_id) is not None


def session_project_id(s) -> int:
    pid = s.scalar(select(Project.id).limit(1))
    if pid is not None:
        return pid
    p = Project(key=f"jp-{uuid.uuid4().hex[:8]}", name="job 归属项目")
    s.add(p)
    s.flush()
    return p.id


def test_d42_runtime_gc_protects_active_protected_and_signoff(client, auth):
    now = utcnow()
    with SessionLocal() as s:
        pid = session_project_id(s)
        run = _make_run(s, pid)
        run.signoff_state = "SIGNED"
        sg = AcceptanceSignoff(project_id=pid, deployment_run_id=run.id, generation=1, binding_fingerprint="f" * 64, signed_at=now - dt.timedelta(days=1))
        s.add(sg)

        rel_active = f"logs/runtime/api/test-active-{uuid.uuid4().hex[:6]}.jsonl"
        rel_old = f"logs/runtime/api/test-old-{uuid.uuid4().hex[:6]}.jsonl"
        rel_prot = f"logs/runtime/api/test-prot-{uuid.uuid4().hex[:6]}.jsonl"
        storage.write_bytes(rel_active, b'{"level":"INFO","message":"active"}\n')
        storage.write_bytes(rel_old, b'{"level":"INFO","message":"old sealed"}\n')
        storage.write_bytes(rel_prot, b'{"level":"INFO","message":"protected"}\n')

        lg_active = LogFile(project_id=None, kind="runtime_segment", source="api", path=rel_active, state="ACTIVE", retention_class="runtime", protected=False, ended_at=None)
        lg_old = LogFile(project_id=None, kind="runtime_segment", source="api", path=rel_old, state="AVAILABLE", retention_class="runtime", protected=False, ended_at=now - dt.timedelta(days=60))
        lg_prot = LogFile(project_id=None, kind="runtime_segment", source="api", path=rel_prot, state="AVAILABLE", retention_class="runtime", protected=True, ended_at=now - dt.timedelta(days=60))
        s.add_all([lg_active, lg_old, lg_prot])
        s.flush()

        # 超期 runtime 事件 vs 普通超期 timeline vs 签验保护超期 timeline
        emit_event("api.error", "OLD_RUNTIME_DELETE_ME", session=s, project_id=None, scope="system", category="runtime", occurred_at=now - dt.timedelta(days=60), event_id="gc-rt-old-1")
        emit_event("stage.transition", "OLD_PLAIN_TIMELINE_DELETE_ME", session=s, project_id=pid, scope="project", category="timeline", occurred_at=now - dt.timedelta(days=200), event_id="gc-tl-plain-1")
        emit_event("stage.transition", "OLD_SIGNED_TIMELINE_PROTECT_ME", session=s, project_id=pid, scope="project", category="timeline", deployment_run_id=run.id, occurred_at=now - dt.timedelta(days=200), event_id="gc-tl-prot-1")
        s.commit()
        ids = (lg_active.id, lg_old.id, lg_prot.id)

    st = run_retention_cycle(cleanup_audit=False)
    assert st["runtime_segments_expired"] >= 1 and st["runtime_events_deleted"] >= 1

    with SessionLocal() as s:
        a, o, p = (s.get(LogFile, i) for i in ids)
        assert a.state == "ACTIVE" and storage.object_path(a.path).is_file(), "活动写入段绝不能被清理"
        assert o.state == "EXPIRED" and not storage.object_path(o.path).is_file(), "过期封存段应删物理文件并标记 EXPIRED"
        assert p.state == "AVAILABLE" and storage.object_path(p.path).is_file(), "protected=True 的段绝不能被清理"

        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.event_id == "gc-rt-old-1")) == 0
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.event_id == "gc-tl-plain-1")) == 0
        assert s.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.event_id == "gc-tl-prot-1")) == 1, "签验证据时间线必须保留"

        # 过期 LogFile 读取返回 410 LOG_EXPIRED
        admin_u = User(username=f"pa-{uuid.uuid4().hex[:8]}", role="admin", password_hash="x" * 60)
        s.add(admin_u)
        s.commit()
        with pytest.raises(ApiError) as exc_log:
            read_log_segment(s, admin_u, None, o.id, is_system=True)
        assert exc_log.value.status_code == 410 and exc_log.value.error_code == "LOG_EXPIRED"

        # 清理本测试创建的 protected 文件（不遗留测试大文件，保留索引行不影响后续测试）
        storage.delete(p.path)


def test_host_agent_summary_python_client(monkeypatch):
    import app.diagnostics.agent_logs as ag

    token_plain = "AgentBearerToken-abcdefghijklmnop-123456"
    node = ExecutionNode(
        name=f"mock-agent-{uuid.uuid4().hex[:6]}", endpoint="tcp://agent.internal:9000",
        capabilities={"agent_token_sealed": seal_secret(token_plain)}, status="ONLINE",
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["query"] = dict(request.url.params)
        seen["auth"] = request.headers.get("authorization")
        seen["caller"] = request.headers.get("x-vvp-caller")
        return httpx.Response(200, json={
            "entries": [{"id": 3, "path": "/v1/domains", "operation_id": "op-12345678", "status_code": 200}],
            "next_since_id": 3, "latest_id": 3, "gap": False, "dropped_count": 0,
        })

    monkeypatch.setattr(ag, "_build_transport", lambda endpoint: ("http://agent", httpx.MockTransport(handler)))
    res = fetch_agent_log_summary(node, since_id=2, limit=500, timeout=2.0)
    assert res["available"] is True and len(res["entries"]) == 1 and res["node_id"] == node.id
    assert seen["path"] == "/v1/logs/summary" and seen["query"]["since_id"] == "2" and seen["query"]["limit"] == "200"
    assert seen["auth"] == f"Bearer {token_plain}" and seen["caller"] == "vvp-backend"

    # 401 响应 → 不抛异常，返回 available=False 供 coverage 展示
    def unauthorized_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"code": "UNAUTHORIZED"})

    monkeypatch.setattr(ag, "_build_transport", lambda endpoint: ("http://agent", httpx.MockTransport(unauthorized_handler)))
    bad = fetch_agent_log_summary(node)
    assert bad["available"] is False and bad["error_code"] == "UNAUTHORIZED"

    # 节点掉线 ConnectError → available=False，不阻断导出/自诊断
    def down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(ag, "_build_transport", lambda endpoint: ("http://agent", httpx.MockTransport(down_handler)))
    down = fetch_agent_log_summary(node)
    assert down["available"] is False and down["error_code"]
