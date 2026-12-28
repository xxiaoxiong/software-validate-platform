"""D39 角色能力矩阵、跨项目猜 ID 404+审计、权限撤销实时/后台/下载生效、系统与项目隔离测试。"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import func, select

from app.audit import record_audit
from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.diagnostics.export import handle_diagnostic_export
from app.errors import ApiError
from app.models import (
    AuditLog, DiagnosticEvent, DiagnosticExport, Job, LogFile, Project, ProjectMember, User,
    ValidationAttempt, ValidationTask, utcnow,
)
from app.security import create_access_token
from app.storage.local import storage

UTC = dt.timezone.utc


def _make_member(s, role: str, mrole: str | None = None, uname_prefix: str = "m") -> User:
    u = User(username=f"{uname_prefix}-{uuid.uuid4().hex[:10]}", role=role, password_hash="x" * 60)
    s.add(u)
    s.flush()
    return u


def _hdr(u: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id=u.id, username=u.username, role=u.role)}"}


@pytest.fixture()
def acl_ctx() -> dict:
    ctx: dict = {}
    with SessionLocal() as s:
        pa = Project(key=f"pa-{uuid.uuid4().hex[:8]}", name="项目A")
        pb = Project(key=f"pb-{uuid.uuid4().hex[:8]}", name="项目B")
        s.add_all([pa, pb])
        s.flush()

        viewer = _make_member(s, "viewer", uname_prefix="vw")
        delivery = _make_member(s, "delivery", uname_prefix="dl")
        engineer = _make_member(s, "engineer", uname_prefix="en")
        engineer_both = _make_member(s, "engineer", uname_prefix="eb")
        stranger = _make_member(s, "engineer", uname_prefix="st")
        plat_admin = _make_member(s, "admin", uname_prefix="pa")

        s.add_all([
            ProjectMember(project_id=pa.id, user_id=viewer.id, role="viewer"),
            ProjectMember(project_id=pa.id, user_id=delivery.id, role="delivery"),
            ProjectMember(project_id=pa.id, user_id=engineer.id, role="engineer"),
            ProjectMember(project_id=pa.id, user_id=engineer_both.id, role="engineer"),
            ProjectMember(project_id=pb.id, user_id=engineer_both.id, role="engineer"),
        ])
        s.flush()

        ta = ValidationTask(project_id=pa.id, created_by=engineer.id, title="A的任务", request_key=uuid.uuid4().hex[:16], revision=1, draft={})
        tb = ValidationTask(project_id=pb.id, created_by=engineer.id, title="B的秘密任务", request_key=uuid.uuid4().hex[:16], revision=1, draft={})
        s.add_all([ta, tb])
        s.flush()
        aa = ValidationAttempt(task_id=ta.id, revision=1, request_key=uuid.uuid4().hex[:16], binding={}, aggregate_state="FAILED")
        ab = ValidationAttempt(task_id=tb.id, revision=1, request_key=uuid.uuid4().hex[:16], binding={}, aggregate_state="SUCCEEDED")
        s.add_all([aa, ab])
        s.flush()

        # PA 审计：安全审计、自身非安全审计、任务审计、前缀敏感但 initiator 是自己的审计
        a_sec = record_audit(s, action="auth.login", user=stranger, project_id=pa.id, scope="project",
                             object_type="user", object_id=str(engineer.id), detail={"detail_long": "X" * 400, "ip_note": "10.66.77.88"},
                             ip="10.66.77.88")
        a_own = record_audit(s, action="validation.draft_save", user=delivery, project_id=pa.id, task_id=None,
                             object_type="task", object_id="5", detail={"draft_note": "delivery 自己的草稿摘要"})
        a_task = record_audit(s, action="validation.bind", user=engineer, project_id=pa.id, task_id=ta.id, attempt_id=aa.id,
                              object_type="validation_task", object_id=str(ta.id), detail={"note": "任务绑定审计"})
        a_member_self = record_audit(s, action="project.member_add", user=delivery, project_id=pa.id,
                                     object_type="project_member", object_id=str(delivery.id), detail={"role": "viewer"})

        # PA 时间线（含内网 IP 字符串）与运行索引
        ev_tl = emit_event("deployment.step.finished", "任务步骤完成 10.20.30.40 连接正常", session=s, project_id=pa.id,
                           task_id=ta.id, attempt_id=aa.id, category="timeline", outcome="SUCCEEDED", source="worker")
        emit_event("api.error", "运行时错误 10.20.30.41", session=s, project_id=pa.id, task_id=ta.id, category="runtime", outcome="FAILED", severity="ERROR", source="api")

        # PB 敏感数据
        b_ev = emit_event("deployment.step.finished", "PROJECT_B_TOP_SECRET_EVENT_MARKER", session=s, project_id=pb.id,
                          task_id=tb.id, attempt_id=ab.id, category="timeline", outcome="SUCCEEDED", attributes={"secret_marker": "B_ONLY_FIELD_MARKER"})
        a_b_audit = record_audit(s, action="acceptance.submit", project_id=pb.id, task_id=tb.id, detail={"b_secret": "B_AUDIT_SECRET_MARKER"})

        # 日志文件
        pa_log_rel = f"logs/p{pa.id}/deployment/a-{uuid.uuid4().hex[:6]}.log"
        storage.write_bytes(pa_log_rel, b"step ok 10.20.30.40\nline2\n")
        pb_log_rel = f"logs/p{pb.id}/deployment/b-{uuid.uuid4().hex[:6]}.log"
        storage.write_bytes(pb_log_rel, b"B_SECRET_LOG_CONTENT\n")
        lg_a = LogFile(project_id=pa.id, name="a.log", path=pa_log_rel, kind="deployment", deployment_run_id=None, task_id=ta.id)
        lg_b = LogFile(project_id=pb.id, name="b.log", path=pb_log_rel, kind="deployment", task_id=tb.id)
        lg_shared = LogFile(project_id=None, name="seg.jsonl", path="logs/runtime/api/test.jsonl", kind="runtime_segment", source="api", state="AVAILABLE")
        s.add_all([lg_a, lg_b, lg_shared])
        s.commit()

        ctx.update({
            "pa": pa.id, "pb": pb.id, "ta": ta.id, "tb": tb.id, "aa": aa.id, "ab": ab.id,
            "viewer": (viewer.id, viewer.username), "delivery": (delivery.id, delivery.username),
            "engineer": (engineer.id, engineer.username), "engineer_both": (engineer_both.id, engineer_both.username),
            "stranger": (stranger.id, stranger.username), "plat_admin": (plat_admin.id, plat_admin.username),
            "viewer_h": _hdr(viewer), "delivery_h": _hdr(delivery), "engineer_h": _hdr(engineer),
            "engineer_both_h": _hdr(engineer_both), "stranger_h": _hdr(stranger), "admin_h": _hdr(plat_admin),
            "pa_audit_sec_eid": s.scalar(select(DiagnosticEvent.event_id).where(DiagnosticEvent.audit_id == a_sec.id)),
            "pa_audit_own_eid": s.scalar(select(DiagnosticEvent.event_id).where(DiagnosticEvent.audit_id == a_own.id)),
            "pa_audit_task_eid": s.scalar(select(DiagnosticEvent.event_id).where(DiagnosticEvent.audit_id == a_task.id)),
            "pa_audit_member_eid": s.scalar(select(DiagnosticEvent.event_id).where(DiagnosticEvent.audit_id == a_member_self.id)),
            "pa_tl_eid": ev_tl["event_id"], "pb_ev_eid": b_ev["event_id"], "pb_audit_eid": s.scalar(select(DiagnosticEvent.event_id).where(DiagnosticEvent.audit_id == a_b_audit.id)),
            "lg_a": lg_a.id, "lg_b": lg_b.id, "lg_shared": lg_shared.id,
        })
    return ctx


def test_viewer_and_delivery_matrix_and_acl_audits(client, acl_ctx):
    c = acl_ctx
    pa_base = f"/api/v1/projects/{c['pa']}"

    # viewer category=all 只返回 timeline；显式 audit/runtime/summary/stream/log 受限
    r_all = client.get(f"{pa_base}/diagnostics/events", params={"category": "all", "limit": 100}, headers=c["viewer_h"])
    assert r_all.status_code == 200
    assert r_all.json()["items"], "viewer 应能看到时间线事件"
    assert all(it["category"] == "timeline" for it in r_all.json()["items"])

    for cat in ("audit", "runtime"):
        r = client.get(f"{pa_base}/diagnostics/events", params={"category": cat}, headers=c["viewer_h"])
        assert r.status_code == 403, f"viewer category={cat} 应 403"
        assert client.get(f"{pa_base}/diagnostics/summary", params={"category": cat}, headers=c["viewer_h"]).status_code == 403
        assert client.get(f"{pa_base}/diagnostics/stream", params={"category": cat, "max_ticks": 0}, headers=c["viewer_h"]).status_code == 403

    # viewer 猜本项目的审计 event_id 详情 → 404 且有拒绝审计
    r_view_audit = client.get(f"{pa_base}/diagnostics/events/{c['pa_audit_sec_eid']}", headers=c["viewer_h"])
    assert r_view_audit.status_code == 404
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "diagnostic.access_denied", AuditLog.object_id == c["pa_audit_sec_eid"], AuditLog.outcome == "DENIED"
        )) >= 1

    r_view_tl = client.get(f"{pa_base}/diagnostics/events/{c['pa_tl_eid']}", headers=c["viewer_h"])
    assert r_view_tl.status_code == 200 and r_view_tl.json()["title"]

    # viewer 读 LogFile（本项目日志 403；跨项目/共享段 404）
    assert client.get(f"{pa_base}/diagnostics/logs/{c['lg_a']}", headers=c["viewer_h"]).status_code == 403
    assert client.get(f"{pa_base}/diagnostics/logs/{c['lg_b']}", headers=c["viewer_h"]).status_code == 404
    assert client.get(f"{pa_base}/diagnostics/logs/{c['lg_shared']}", headers=c["engineer_h"]).status_code == 404

    # viewer 导出 → 403 + security.access_denied 审计
    r_v_exp = client.post(f"{pa_base}/diagnostics/exports", json={"mode": "time"}, headers=c["viewer_h"])
    assert r_v_exp.status_code == 403
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "security.access_denied", AuditLog.user_id == c["viewer"][0], AuditLog.outcome == "DENIED"
        )) >= 1

    # delivery：可看任务审计 + 本人非安全审计，排除 auth./project.member 等安全前缀（即便 initiator 是自己）
    r_d_aud = client.get(f"{pa_base}/diagnostics/events", params={"category": "audit", "limit": 200}, headers=c["delivery_h"])
    assert r_d_aud.status_code == 200, r_d_aud.text
    d_eids = {it["event_id"] for it in r_d_aud.json()["items"]}
    assert c["pa_audit_own_eid"] in d_eids
    assert c["pa_audit_task_eid"] in d_eids
    assert c["pa_audit_sec_eid"] not in d_eids
    assert c["pa_audit_member_eid"] not in d_eids, "即便 initiator 是自己，project.member* 前缀也必须排除"
    for it in r_d_aud.json()["items"]:
        assert not it["event_type"].startswith(("auth.", "security.", "project.member", "user.", "retention."))

    # delivery 读 runtime 和日志可读，但原始 IP 被假名化；engineer 看原文与完整审计
    r_d_rt = client.get(f"{pa_base}/diagnostics/events", params={"category": "runtime"}, headers=c["delivery_h"])
    assert r_d_rt.status_code == 200
    r_d_tl = client.get(f"{pa_base}/diagnostics/events", params={"category": "timeline"}, headers=c["delivery_h"]).json()["items"]
    assert not any("10.20.30.40" in it["message"] for it in r_d_tl), "delivery 消息中 IP 应假名化"

    r_d_log = client.get(f"{pa_base}/diagnostics/logs/{c['lg_a']}", headers=c["delivery_h"])
    assert r_d_log.status_code == 200 and "10.20.30.40" not in r_d_log.json()["text"] and "ip-" in r_d_log.json()["text"]
    r_e_log = client.get(f"{pa_base}/diagnostics/logs/{c['lg_a']}", headers=c["engineer_h"])
    assert r_e_log.status_code == 200 and "10.20.30.40" in r_e_log.json()["text"]

    r_e_aud = client.get(f"{pa_base}/diagnostics/events", params={"category": "audit", "limit": 200}, headers=c["engineer_h"]).json()
    assert c["pa_audit_sec_eid"] in {it["event_id"] for it in r_e_aud["items"]}
    r_e_det = client.get(f"{pa_base}/diagnostics/events/{c['pa_audit_sec_eid']}", headers=c["engineer_h"])
    assert r_e_det.status_code == 200 and len(r_e_det.json()["attributes"]["detail"]["detail_long"]) == 400


def test_cross_project_guesses_return_404_and_deny_audits(client, acl_ctx):
    c = acl_ctx
    pa_base = f"/api/v1/projects/{c['pa']}"

    # engineer_both 同时是两项目成员，但从 PA 路径猜 PB event_id 仍 404
    r = client.get(f"{pa_base}/diagnostics/events/{c['pb_ev_eid']}", headers=c["engineer_both_h"])
    assert r.status_code == 404 and r.json()["error_code"] == "NOT_FOUND"
    assert "PROJECT_B_TOP_SECRET_EVENT_MARKER" not in r.text and "B_ONLY_FIELD_MARKER" not in r.text
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "diagnostic.access_denied", AuditLog.object_id == c["pb_ev_eid"], AuditLog.outcome == "DENIED"
        )) >= 1

    assert client.get(f"{pa_base}/diagnostics/events/{c['pb_audit_eid']}", headers=c["delivery_h"]).status_code == 404
    r_lg = client.get(f"{pa_base}/diagnostics/logs/{c['lg_b']}", headers=c["delivery_h"])
    assert r_lg.status_code == 404 and "B_SECRET_LOG_CONTENT" not in r_lg.text

    # 跨项目 task_id 创建导出 → 404，不生成导出记录
    before_cnt = client.get(f"{pa_base}/diagnostics/exports", headers=c["delivery_h"]).json()["total"]
    r_t = client.post(f"{pa_base}/diagnostics/exports", json={"mode": "task", "task_id": c["tb"]}, headers=c["delivery_h"])
    assert r_t.status_code == 404
    after_cnt = client.get(f"{pa_base}/diagnostics/exports", headers=c["delivery_h"]).json()["total"]
    assert after_cnt == before_cnt

    # 非项目成员访问诊断 → 404 且有 security.access_denied 拒绝审计
    r_st = client.get(f"{pa_base}/diagnostics/events", headers=c["stranger_h"])
    assert r_st.status_code == 404
    with SessionLocal() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "security.access_denied", AuditLog.user_id == c["stranger"][0], AuditLog.outcome == "DENIED"
        )) >= 1


def test_export_permission_revocation_download_and_background(acl_ctx, client):
    c = acl_ctx
    pa_base = f"/api/v1/projects/{c['pa']}"
    with SessionLocal() as s:
        eu = User(username=f"rev-{uuid.uuid4().hex[:8]}", role="engineer", password_hash="x" * 60)
        s.add(eu)
        s.flush()
        s.add(ProjectMember(project_id=c["pa"], user_id=eu.id, role="engineer"))
        s.commit()
        uid, h = eu.id, _hdr(eu)

    # Case A：导出后降权为 viewer → 列表详情/下载 403，后台 handler 拒绝生成 FAILED
    r1 = client.post(f"{pa_base}/diagnostics/exports", json={"mode": "task", "task_id": c["ta"]}, headers=h)
    assert r1.status_code == 202, r1.text
    exp1 = r1.json()["export_id"]
    job1 = r1.json()["job_id"]

    with SessionLocal() as s:
        mrow = s.scalar(select(ProjectMember).where(ProjectMember.project_id == c["pa"], ProjectMember.user_id == uid))
        mrow.role = "viewer"
        s.commit()

    assert client.get(f"{pa_base}/diagnostics/exports/{exp1}", headers=h).status_code == 403
    assert client.get(f"{pa_base}/diagnostics/exports/{exp1}/download", headers=h).status_code == 403
    with SessionLocal() as s:
        job_obj = s.get(Job, job1)
    with pytest.raises(ApiError) as exc1:
        handle_diagnostic_export({"export_id": exp1}, job_obj)
    assert exc1.value.error_code == "ACCESS_DENIED"
    with SessionLocal() as s:
        row1 = s.get(DiagnosticExport, exp1)
        assert row1.state == "FAILED" and row1.error["error_code"] == "ACCESS_DENIED" and not row1.file_path
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "diagnostic.export_denied", AuditLog.object_id == exp1)) >= 1

    # Case B：移出项目后详情/取消/下载 → 404
    with SessionLocal() as s:
        m = s.scalar(select(ProjectMember).where(ProjectMember.project_id == c["pa"], ProjectMember.user_id == uid))
        s.delete(m)
        s.commit()
    # 先创建第二个导出（用另一个未被移出的成员 delivery 创建同项目导出，验证猜 ID/跨权限边界）
    r2 = client.post(f"{pa_base}/diagnostics/exports", json={"mode": "time"}, headers=c["delivery_h"])
    assert r2.status_code == 202, r2.text
    exp2 = r2.json()["export_id"]

    # delivery 降为 viewer 后无法访问 delivery 的导出详情/下载/取消
    assert client.post(f"{pa_base}/diagnostics/exports/{exp2}/cancel", headers=c["viewer_h"]).status_code == 403
    # 被移出的 engineer（uid）请求 → 404
    assert client.get(f"{pa_base}/diagnostics/exports/{exp1}", headers=h).status_code == 404
    assert client.get(f"{pa_base}/diagnostics/exports/{exp1}/download", headers=h).status_code == 404
    assert client.post(f"{pa_base}/diagnostics/exports/{exp1}/cancel", headers=h).status_code == 404

    # 清理取消 exp2 避免占并发配额
    client.post(f"{pa_base}/diagnostics/exports/{exp2}/cancel", headers=c["delivery_h"])


def test_system_scope_isolation_and_system_export_zip(client, acl_ctx):
    c = acl_ctx
    now = utcnow()

    # 创建系统事件与项目事件（时间落在窗口内，提前 30 秒避开 observed_cutoff）
    with SessionLocal() as s:
        emit_event("service.started", "SYSTEM_ONLY_EVENT_MARKER", session=s, project_id=None, scope="system", category="timeline", outcome="SUCCEEDED", occurred_at=now - dt.timedelta(seconds=30))
        emit_event("stage.transition", "PROJECT_PA_SHOULD_NOT_BE_IN_SYSTEM_ZIP", session=s, project_id=c["pa"], scope="project", category="timeline", task_id=c["ta"], outcome="SUCCEEDED", occurred_at=now - dt.timedelta(seconds=29))
        record_audit(s, action="auth.login_failed", user=None, project_id=None, scope="system", detail={"scope_marker": "SYS_AUDIT_IN_ZIP"}, outcome="DENIED")
        # 上一条 record_audit created_at 是当前时刻（晚于 cutoff），补一条显式 created_at 在窗口内的系统审计
        old_a = AuditLog(project_id=None, scope="system", username="sys-op", action="retention.policy_change", detail={"k": "system_old_audit"}, created_at=now - dt.timedelta(seconds=25))
        s.add(old_a)
        s.commit()

    # 项目范围历史与系统范围历史互不混入
    sys_hist = client.get("/api/v1/system/diagnostics/exports", headers=c["admin_h"])
    assert sys_hist.status_code == 200
    assert all(it["scope"] == "system" for it in sys_hist.json()["items"])
    proj_hist = client.get(f"/api/v1/projects/{c['pa']}/diagnostics/exports", headers=c["delivery_h"]).json()
    assert all(it["scope"] == "project" for it in proj_hist["items"])

    f_iso = (now - dt.timedelta(hours=1)).isoformat()
    t_iso = (now - dt.timedelta(seconds=10)).isoformat()
    r = client.post("/api/v1/system/diagnostics/exports", json={"mode": "time", "from": f_iso, "to": t_iso, "timezone": "UTC"}, headers=c["admin_h"])
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["scope"] == "system"
    exp_id, job_id = body["export_id"], body["job_id"]

    # 队列技术 project_id 不污染业务项目 Job 列表，非平台 admin 不能经 Job 详情查看系统导出 Job
    with SessionLocal() as s:
        job_obj = s.get(Job, job_id)
        qpid = job_obj.project_id
    jobs_list = client.get(f"/api/v1/projects/{qpid}/jobs", params={"job_id": job_id}, headers=c["admin_h"]).json()
    assert all(it["id"] != job_id for it in jobs_list["items"])
    if qpid == c["pa"]:
        assert client.get(f"/api/v1/jobs/{job_id}", headers=c["delivery_h"]).status_code == 404

    handle_diagnostic_export({"export_id": exp_id}, job_obj)

    st = client.get(f"/api/v1/system/diagnostics/exports/{exp_id}", headers=c["admin_h"])
    assert st.status_code == 200 and st.json()["state"] == "SUCCEEDED"

    dl = client.get(f"/api/v1/system/diagnostics/exports/{exp_id}/download", headers=c["admin_h"])
    assert dl.status_code == 200
    assert dl.headers["cache-control"] == "private, no-store"
    assert hashlib.sha256(dl.content).hexdigest() == dl.headers["x-export-sha256"]

    zf = zipfile.ZipFile(io.BytesIO(dl.content))
    assert "events/audit.jsonl" in zf.namelist() and "context/versions.json" in zf.namelist()
    audit_lines = [json.loads(ln) for ln in zf.read("events/audit.jsonl").decode("utf-8").splitlines() if ln.strip()]
    assert all(row["scope"] == "system" and row["project_id"] is None for row in audit_lines)
    assert any(row["action"] == "retention.policy_change" for row in audit_lines)
    all_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in zf.namelist())
    assert "PROJECT_PA_SHOULD_NOT_BE_IN_SYSTEM_ZIP" not in all_text

    # 项目导出下载 URL 不能拿系统导出 ID（反之亦然）
    assert client.get(f"/api/v1/projects/{c['pa']}/diagnostics/exports/{exp_id}", headers=c["admin_h"]).status_code == 404
    # 项目 delivery 访问系统下载 → 403（非平台 admin）
    assert client.get(f"/api/v1/system/diagnostics/exports/{exp_id}/download", headers=c["delivery_h"]).status_code == 403
