from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import DeploymentRun, Job, JobAttempt, JobEvent, Sandbox, SandboxOperation, utcnow

logger = logging.getLogger("app.jobs")

ACTIVE_STATUSES = ("CLAIMED", "RUNNING")
# 有不可回滚的 Guest 内副作用：失败后不自动重跑，避免在脏现场上产生错误结论。
NON_RETRYABLE_TYPES = {"deployment.execute", "sandbox.create", "sandbox.reset", "sandbox.start", "image.validate",
                       "validation.orchestrate"}


def _now() -> dt.datetime:
    return utcnow()


def enqueue(
    session: Session,
    *,
    project_id: int,
    type: str,
    payload: dict[str, Any] | None = None,
    created_by: int | None = None,
    idempotency_key: str | None = None,
    timeout_seconds: int | None = None,
    priority: int = 100,
    max_attempts: int | None = None,
) -> tuple[Job, bool]:
    """创建任务；相同幂等键返回既有任务，避免重复副作用。"""
    settings = get_settings()
    if idempotency_key:
        import hashlib

        digest = hashlib.sha256(f"{project_id}:{type}:{idempotency_key}".encode()).hexdigest()
        idempotency_key = f"p{project_id}:{digest}"
        existing = session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    job = Job(
        project_id=project_id,
        type=type,
        payload=payload or {},
        created_by=created_by,
        idempotency_key=idempotency_key,
        timeout_seconds=timeout_seconds or 3600,
        priority=priority,
        max_attempts=max_attempts or settings.job_max_attempts,
        status="QUEUED",
        event_seq=0,
    )
    session.add(job)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        existing = session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is None:
            raise
        return existing, False
    append_event(session, job, "queued", "任务已入队")
    return job, True


def append_event(session: Session, job: Job, event_type: str, message: str = "", payload: dict | None = None) -> JobEvent:
    job.event_seq += 1
    event = JobEvent(
        job_id=job.id,
        seq=job.event_seq,
        type=event_type,
        message=message[:2000],
        payload=payload or {},
    )
    session.add(event)
    return event


def claim_next(session: Session, worker_id: str) -> Job | None:
    """短事务领取任务：FOR UPDATE SKIP LOCKED，避免多 Worker 争抢。"""
    settings = get_settings()
    stmt = text(
        """
        WITH candidate AS (
            SELECT id FROM jobs
            WHERE status = 'QUEUED'
            ORDER BY priority ASC, created_at ASC
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        UPDATE jobs SET status = 'CLAIMED',
                        lease_owner = :worker,
                        lease_expires_at = now() + make_interval(secs => :lease),
                        heartbeat_at = now(),
                        attempts = attempts + 1,
                        fencing_token = fencing_token + 1,
                        started_at = COALESCE(started_at, now()),
                        updated_at = now()
        WHERE id IN (SELECT id FROM candidate)
        RETURNING id
        """
    )
    row = session.execute(stmt, {"worker": worker_id, "lease": settings.job_lease_seconds}).first()
    if row is None:
        session.rollback()
        return None
    job_id = row[0]
    job = session.get(Job, job_id, populate_existing=True)
    assert job is not None
    session.add(
        JobAttempt(
            job_id=job.id,
            attempt_no=job.attempts,
            worker_id=worker_id,
            fencing_token=job.fencing_token,
            status="RUNNING",
        )
    )
    append_event(session, job, "claimed", f"Worker {worker_id} 领取任务（尝试 {job.attempts}）")
    session.commit()
    logger.info(
        "job.claimed",
        extra={"job_type": job.type, "worker_id": worker_id, "status": "CLAIMED", "job_id": job.id},
    )
    return job


def heartbeat(session: Session, job: Job, *, fencing_token: int, stage: str = "", progress: int | None = None) -> bool:
    """续租；fencing token 不匹配说明租约已被他人接管，返回 False。"""
    settings = get_settings()
    values: dict[str, Any] = {
        "heartbeat_at": _now(),
        "lease_expires_at": _now() + dt.timedelta(seconds=settings.job_lease_seconds),
        "updated_at": _now(),
    }
    if stage:
        values["stage"] = stage
    if progress is not None:
        values["progress"] = max(0, min(100, progress))
    result = session.execute(
        update(Job)
        .where(
            Job.id == job.id,
            Job.fencing_token == fencing_token,
            Job.lease_expires_at > _now(),
            Job.status.in_(("CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
        )
        .values(**values)
    )
    session.commit()
    return result.rowcount == 1


def start_running(session: Session, job: Job, fencing_token: int, stage: str = "") -> bool:
    result = session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == fencing_token, Job.status == "CLAIMED", Job.lease_expires_at > _now())
        .values(status="RUNNING", stage=stage, heartbeat_at=_now())
    )
    session.commit()
    return result.rowcount == 1


def is_cancel_requested(session: Session, job_id: int) -> bool:
    session.expire_all()
    flag = session.scalar(select(Job.cancel_requested).where(Job.id == job_id))
    return bool(flag)


def finish(
    session: Session,
    job: Job,
    *,
    fencing_token: int,
    status: str,
    result: dict | None = None,
    error: dict | None = None,
    stage: str = "",
) -> bool:
    values: dict[str, Any] = {
        "status": status,
        "finished_at": _now(),
        "lease_expires_at": None,
        "updated_at": _now(),
    }
    if result is not None:
        values["result"] = result
    if error is not None:
        values["error"] = error
    if stage:
        values["stage"] = stage
    if status == "SUCCEEDED":
        values["progress"] = 100
    eligible = (*ACTIVE_STATUSES, "CANCEL_REQUESTED") if status in {"CANCELLED", "NEEDS_MANUAL_RECOVERY"} else ACTIVE_STATUSES
    res = session.execute(
        update(Job).where(Job.id == job.id, Job.fencing_token == fencing_token,
                          Job.status.in_(eligible),
                          Job.lease_expires_at > _now()).values(**values)
    )
    if res.rowcount != 1:
        session.rollback()
        return False
    session.execute(
        update(JobAttempt)
        .where(JobAttempt.job_id == job.id, JobAttempt.fencing_token == fencing_token)
        .values(status=status, finished_at=_now(), error=error or {})
    )
    append_event(session, job, status.lower(), (error or {}).get("message", "") if error else "任务完成", result or {})
    session.commit()
    logger.info("job.finished", extra={"job_type": job.type, "status": status, "job_id": job.id})
    return True


def requeue_after_failure(
    session: Session, job: Job, *, fencing_token: int, error: dict, backoff_seconds: int = 5
) -> bool:
    """失败重试：仅当未达上限且错误可重试时回到 QUEUED（不保证外部副作用 exactly-once）。

    部署执行类任务不在 Guest 内盲目重跑：失败必须保留现场，由人工确认后在新干净 overlay 上重试。
    """
    if job.type in NON_RETRYABLE_TYPES:
        return finish(session, job, fencing_token=fencing_token, status="FAILED", error=error)
    if job.attempts >= job.max_attempts:
        return finish(session, job, fencing_token=fencing_token, status="FAILED", error=error)
    res = session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == fencing_token,
               Job.status.in_(ACTIVE_STATUSES), Job.lease_expires_at > _now())
        .values(
            status="QUEUED",
            lease_owner="",
            lease_expires_at=None,
            error=error,
            updated_at=_now(),
        )
    )
    if res.rowcount != 1:
        session.rollback()
        return False
    session.execute(update(JobAttempt).where(JobAttempt.job_id == job.id, JobAttempt.fencing_token == fencing_token)
                    .values(status="FAILED", finished_at=_now(), error=error))
    append_event(session, job, "retry", error.get("message", "任务失败，准备重试"), {"attempt": job.attempts})
    session.commit()
    logger.warning("job.requeued", extra={"job_type": job.type, "status": "QUEUED", "job_id": job.id})
    return True


def recover_expired_leases(session: Session) -> int:
    """并发回收立即废止旧令牌，副作用未确认的任务留待对账。"""
    now = _now()
    jobs = session.scalars(
        select(Job).where(
            Job.status.in_(("CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
            Job.lease_expires_at < now,
        ).with_for_update(skip_locked=True)
    ).all()
    for job in jobs:
        old_token = job.fencing_token
        unsafe = job.type in NON_RETRYABLE_TYPES and job.status != "CLAIMED"
        if unsafe or (not job.cancel_requested and job.attempts >= job.max_attempts):
            job.status = "NEEDS_MANUAL_RECOVERY"
            message = "租约过期，需核对真实副作用与实例状态，禁止自动重放"
        elif job.cancel_requested:
            job.status = "CANCELLED"
            message = "取消期间租约到期"
        else:
            job.status = "QUEUED"
            message = "租约过期，可重试操作重新排队"
        job.fencing_token += 1
        job.lease_owner = ""
        job.lease_expires_at = None
        job.updated_at = now
        job.finished_at = None if job.status == "QUEUED" else now
        job.error = {"error_code": "LEASE_EXPIRED", "message": message}
        if job.type == "deployment.execute" and job.status != "QUEUED":
            session.execute(
                update(DeploymentRun).where(
                    DeploymentRun.job_id == job.id, DeploymentRun.state.in_(("QUEUED", "RUNNING"))
                ).values(state="UNKNOWN" if unsafe else job.status, finished_at=now)
            )
        if job.type == "sandbox.create" and job.status != "QUEUED" and type(sandbox_id := job.payload.get("sandbox_id")) is int:
            sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
            if (sandbox and sandbox.project_id == job.project_id
                    and sandbox.state in {"CREATING", "RUNNING", "ERROR"} and sandbox.cleanup_status != "DONE"):
                sandbox.state = "ERROR"
                sandbox.repro_status = "UNVERIFIED"
                sandbox.detail = {**(sandbox.detail or {}), "last_error": message}
                if unsafe:
                    # The Agent may still be completing the request. Retain reservations until explicit cleanup.
                    sandbox.cleanup_status = "NONE"
                    sandbox.detail = {**sandbox.detail, "creation_recovery_job_id": job.id}
                session.execute(update(SandboxOperation).where(
                    SandboxOperation.sandbox_id == sandbox.id, SandboxOperation.op_type == "create",
                    SandboxOperation.state == "RUNNING",
                ).values(state="FAILED", finished_at=now, error=message))
        session.execute(
            update(JobAttempt).where(JobAttempt.job_id == job.id, JobAttempt.fencing_token == old_token)
            .values(status="LEASE_EXPIRED", finished_at=now, error=job.error)
        )
        append_event(session, job, "lease_recovered", message, {"status": job.status})
    session.commit()
    if jobs:
        logger.warning("jobs.leases_recovered", extra={"status": "RECOVERED", "event": "lease_recovered"})
    return len(jobs)
