from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, not_, select
from starlette.concurrency import run_in_threadpool

from app.access_tickets import consume_read_ticket
from app.audit import record_audit
from app.deps import ADMIN_ONLY_JOBS, CurrentUser, DbSession, ensure_job_access, ensure_project_access
from app.db import SessionLocal
from app.errors import ApiError
from app.models import DeploymentRun, Job, JobAttempt, JobEvent, ReadTicket, Sandbox, User, utcnow
from app.redaction import redact_text, redact_value

router = APIRouter(tags=["jobs"])

TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}


def _guard_system_export_job(job: Job, user: User) -> None:
    """系统范围导出借用队列 project_id 仅作技术载体，非平台 admin 不可经业务 Job 接口查看。"""
    if job.type == "diagnostic.export" and (job.context or {}).get("export_scope") == "system" and user.role != "admin":
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)


def _event_item(row: JobEvent) -> dict[str, Any]:
    return {
        "seq": row.seq,
        "type": row.type,
        "message": redact_text(row.message or ""),
        "payload": redact_value(row.payload or {}),
        "created_at": row.created_at.isoformat(),
    }


def job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "project_id": job.project_id,
        "type": job.type,
        **({"source": "scheduled" if job.payload.get("scheduled") else "manual"} if job.type == "node.reconcile" else {}),
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "cancel_requested": job.cancel_requested,
        "timeout_seconds": job.timeout_seconds,
        "result": redact_value(job.result or {}),
        "error": redact_value(job.error or {}),
        "context": redact_value(job.context or {}),
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "event_seq": job.event_seq,
    }


@router.get("/projects/{project_id}/jobs")
def list_jobs(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    status: str | None = None,
    job_type: str | None = Query(default=None, max_length=80),
    job_id: int | None = Query(default=None, gt=0, le=2147483647),
    sort: str = Query(default="newest", pattern="^(newest|oldest)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id)
    filters = [
        Job.project_id == project_id,
        not_(and_(Job.type == "diagnostic.export", Job.context.contains({"export_scope": "system"}))),
    ]
    if user.role != "admin":
        filters.append(Job.type.not_in(ADMIN_ONLY_JOBS))
    if status:
        filters.append(Job.status == status)
    if job_type:
        filters.append(Job.type == job_type)
    if job_id:
        filters.append(Job.id == job_id)
    total = session.scalar(select(func.count(Job.id)).where(*filters)) or 0
    order = Job.id.asc() if sort == "oldest" else Job.id.desc()
    rows = session.scalars(select(Job).where(*filters).order_by(order).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [job_to_dict(j) for j in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/projects/{project_id}/jobs/{job_id}")
def get_project_job(project_id: int, job_id: int, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    job = session.get(Job, job_id)
    if job is None or job.project_id != project_id:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_job_access(session, user, job)
    _guard_system_export_job(job, user)
    return job_to_dict(job)


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    job = session.get(Job, job_id)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_job_access(session, user, job)
    _guard_system_export_job(job, user)
    return job_to_dict(job)


@router.get("/jobs/{job_id}/events")
def list_events(
    job_id: int,
    user: CurrentUser,
    session: DbSession,
    last_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    job = session.get(Job, job_id)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_job_access(session, user, job)
    _guard_system_export_job(job, user)
    rows = session.scalars(
        select(JobEvent)
        .where(JobEvent.job_id == job_id, JobEvent.seq > last_seq)
        .order_by(JobEvent.seq)
        .limit(limit)
    ).all()
    return {
        "items": [_event_item(e) for e in rows],
        "job_status": job.status,
        "last_seq": rows[-1].seq if rows else last_seq,
    }


def _stream_event_batch(job_id: int, user_id: int, seq: int, ticket_id: str | None = None):
    with SessionLocal() as session:
        user = session.get(User, user_id)
        if user is None or not user.is_active:
            raise ApiError("UNAUTHORIZED", "账号不存在或已禁用", status_code=401)
        job = session.get(Job, job_id)
        if job is None:
            raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
        ensure_job_access(session, user, job)
        _guard_system_export_job(job, user)
        if ticket_id:
            ticket = session.get(ReadTicket, ticket_id)
            if ticket is None or ticket.revoked_at is not None:
                raise ApiError("READ_TICKET_INVALID", "事件票据已撤销", status_code=401)
        rows = session.scalars(select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.seq > seq)
                               .order_by(JobEvent.seq).limit(200)).all()
        return job.status, [_event_item(row) for row in rows]


@router.get("/jobs/{job_id}/stream")
async def stream_events(
    job_id: int,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    last_seq: int = Query(default=0, ge=0),
) -> StreamingResponse:
    job = session.get(Job, job_id)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_job_access(session, user, job)
    _guard_system_export_job(job, user)
    ticket = consume_read_ticket(request, session, user, "job.stream", job.project_id, job_id)
    user_id = user.id
    session.close()

    async def generator():
        seq = last_seq
        idle = 0
        duration = min(90, (ticket.expires_at - utcnow()).total_seconds()) if ticket else 90
        until = time.monotonic() + duration
        while time.monotonic() < until:
            if await request.is_disconnected():
                return
            try:
                status, events = await run_in_threadpool(_stream_event_batch, job_id, user_id, seq, ticket.id if ticket else None)
            except ApiError as exc:
                yield "event: error\ndata: " + json.dumps({"error_code": exc.error_code}) + "\n\n"
                return
            for event in events:
                seq = event["seq"]
                yield f"id: {seq}\nevent: job-event\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            if status in TERMINAL and not events:
                yield f"event: end\ndata: {json.dumps({'status': status, 'last_seq': seq})}\n\n"
                return
            if not events:
                idle += 1
                if idle % 15 == 0:
                    yield ": heartbeat\n\n"
            else:
                idle = 0
            await asyncio.sleep(1.0)
        yield f"event: reconnect\ndata: {json.dumps({'last_seq': seq})}\n\n"

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    job = session.get(Job, job_id, with_for_update=True)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_job_access(session, user, job, "delivery")
    if job.status in TERMINAL:
        raise ApiError("INVALID_STATE", f"任务已处于终态 {job.status}", status_code=409)
    job.cancel_requested = True
    if job.status == "QUEUED" or (job.type == "sandbox.create" and job.status == "CLAIMED"):
        job.status = "CANCELLED"
        job.finished_at = utcnow()
        job.lease_expires_at = None
        if job.attempts:
            attempt = session.scalar(select(JobAttempt).where(JobAttempt.job_id == job.id, JobAttempt.fencing_token == job.fencing_token))
            if attempt and attempt.status == "RUNNING":
                attempt.status = "CANCELLED"
                attempt.finished_at = job.finished_at
        if job.type == "sandbox.create" and job.payload.get("sandbox_id"):
            sandbox = session.get(Sandbox, job.payload["sandbox_id"], with_for_update=True)
            if (sandbox and sandbox.project_id == job.project_id and sandbox.state == "CREATING"
                    and not sandbox.domain_name and not sandbox.node_id):
                sandbox.state = "DELETED"
                sandbox.cleanup_status = "DONE"
        if job.type == "deployment.execute":
            run = session.scalar(select(DeploymentRun).where(DeploymentRun.job_id == job.id).with_for_update())
            if run and run.state == "QUEUED":
                run.state = "CANCELLED"
                run.finished_at = job.finished_at
    else:
        job.status = "CANCEL_REQUESTED"
    from app.jobs.queue import append_event

    append_event(session, job, "cancel_requested", "用户请求取消任务")
    record_audit(session, action="job.cancel", user=user, project_id=job.project_id, object_type="job", object_id=job.id)
    session.commit()
    return job_to_dict(job)
