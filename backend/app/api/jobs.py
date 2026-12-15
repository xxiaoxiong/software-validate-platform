from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.db import SessionLocal
from app.errors import ApiError
from app.models import DeploymentRun, Job, JobEvent, Sandbox, utcnow
from app.security import decode_access_token
from app.models import User

router = APIRouter(tags=["jobs"])

TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}


def job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "project_id": job.project_id,
        "type": job.type,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "cancel_requested": job.cancel_requested,
        "timeout_seconds": job.timeout_seconds,
        "result": job.result or {},
        "error": job.error or {},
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
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id)
    stmt = select(Job).where(Job.project_id == project_id)
    count_stmt = select(func.count(Job.id)).where(Job.project_id == project_id)
    if status:
        stmt = stmt.where(Job.status == status)
        count_stmt = count_stmt.where(Job.status == status)
    total = session.scalar(count_stmt) or 0
    rows = session.scalars(stmt.order_by(Job.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [job_to_dict(j) for j in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    job = session.get(Job, job_id)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_project_access(session, user, job.project_id)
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
    ensure_project_access(session, user, job.project_id)
    rows = session.scalars(
        select(JobEvent)
        .where(JobEvent.job_id == job_id, JobEvent.seq > last_seq)
        .order_by(JobEvent.seq)
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "seq": e.seq,
                "type": e.type,
                "message": e.message,
                "payload": e.payload or {},
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ],
        "job_status": job.status,
        "last_seq": rows[-1].seq if rows else last_seq,
    }


def _authenticate_sse(token: str) -> User:
    try:
        payload = decode_access_token(token)
    except Exception as exc:
        raise ApiError("UNAUTHORIZED", f"访问令牌无效: {exc}", status_code=401) from exc
    session = SessionLocal()
    try:
        user = session.get(User, int(payload["sub"]))
        if user is None or not user.is_active:
            raise ApiError("UNAUTHORIZED", "账号不存在或已禁用", status_code=401)
        session.expunge(user)
        return user
    finally:
        session.close()


@router.get("/jobs/{job_id}/stream")
async def stream_events(
    job_id: int,
    request: Request,
    token: str = Query(..., description="SSE 无法携带 Header，使用访问令牌"),
    last_seq: int = Query(default=0, ge=0),
) -> StreamingResponse:
    user = _authenticate_sse(token)

    async def generator():
        seq = last_seq
        idle = 0.0
        while True:
            if await request.is_disconnected():
                break
            with SessionLocal() as session:
                job = session.get(Job, job_id)
                if job is None:
                    yield "event: error\ndata: " + json.dumps({"error_code": "NOT_FOUND"}) + "\n\n"
                    break
                if job.project_id not in _project_ids(session, user):
                    yield "event: error\ndata: " + json.dumps({"error_code": "FORBIDDEN"}) + "\n\n"
                    break
                rows = session.scalars(
                    select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.seq > seq).order_by(JobEvent.seq).limit(200)
                ).all()
                status = job.status
            for e in rows:
                seq = e.seq
                data = {"seq": e.seq, "type": e.type, "message": e.message, "payload": e.payload or {}}
                yield f"event: job-event\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            if status in TERMINAL and not rows:
                yield f"event: end\ndata: {json.dumps({'status': status, 'last_seq': seq})}\n\n"
                break
            if not rows:
                idle += 1.0
                if idle % 15 == 0:
                    yield ": heartbeat\n\n"
            else:
                idle = 0.0
            await asyncio.sleep(1.0)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


def _project_ids(session, user: User) -> set[int]:
    from app.models import Project, ProjectMember

    if user.role == "admin":
        return set(session.scalars(select(Project.id)).all())
    return set(session.scalars(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)).all())


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    job = session.get(Job, job_id, with_for_update=True)
    if job is None:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)
    ensure_project_access(session, user, job.project_id, "delivery")
    if job.status in TERMINAL:
        raise ApiError("INVALID_STATE", f"任务已处于终态 {job.status}", status_code=409)
    job.cancel_requested = True
    if job.status == "QUEUED":
        job.status = "CANCELLED"
        job.finished_at = utcnow()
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
