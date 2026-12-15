from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Job, JobAttempt, JobEvent, utcnow

logger = logging.getLogger("app.jobs")

ACTIVE_STATUSES = ("CLAIMED", "RUNNING")
# 有不可回滚的 Guest 内副作用：失败后不自动重跑，避免在脏现场上产生错误结论。
NON_RETRYABLE_TYPES = {"deployment.execute"}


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
    job = session.get(Job, job_id)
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
            Job.status.in_(("CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
        )
        .values(**values)
    )
    session.commit()
    return result.rowcount == 1


def start_running(session: Session, job: Job, fencing_token: int, stage: str = "") -> bool:
    result = session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == fencing_token, Job.status == "CLAIMED")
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
    res = session.execute(
        update(Job).where(Job.id == job.id, Job.fencing_token == fencing_token).values(**values)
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
        .where(Job.id == job.id, Job.fencing_token == fencing_token)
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
    append_event(session, job, "retry", error.get("message", "任务失败，准备重试"), {"attempt": job.attempts})
    session.commit()
    logger.warning("job.requeued", extra={"job_type": job.type, "status": "QUEUED", "job_id": job.id})
    return True


def recover_expired_leases(session: Session) -> int:
    """回收过期租约：超过租约且无心跳的任务进入人工恢复或重新排队。"""
    now = _now()
    jobs = session.scalars(
        select(Job).where(
            Job.status.in_(("CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at < now,
        )
    ).all()
    recovered = 0
    for job in jobs:
        if job.cancel_requested:
            # 取消请求已经落库但 Worker 在终态前死亡：直接收敛到 CANCELLED，不能永久卡在 CANCEL_REQUESTED。
            job.status = "CANCELLED"
            job.finished_at = now
            job.lease_expires_at = None
            job.error = {"error_code": "CANCELLED", "message": "用户取消（租约到期时回收）"}
            job.updated_at = now
            job.event_seq += 1
            session.add(JobEvent(job_id=job.id, seq=job.event_seq, type="cancelled", message="租约到期回收为 CANCELLED"))
            session.add(
                JobAttempt(
                    job_id=job.id,
                    attempt_no=job.attempts,
                    worker_id=job.lease_owner or "unknown",
                    fencing_token=job.fencing_token,
                    status="CANCELLED",
                )
            )
            recovered += 1
            continue
        if job.attempts >= job.max_attempts:
            job.status = "NEEDS_MANUAL_RECOVERY"
            job.error = {
                "error_code": "LEASE_EXPIRED",
                "message": "Worker 租约过期且已达最大尝试次数，需人工确认真实执行状态",
            }
        else:
            job.status = "QUEUED"
            job.lease_owner = ""
            job.lease_expires_at = None
            job.error = {"error_code": "LEASE_EXPIRED", "message": "Worker 租约过期，任务重新排队"}
        job.updated_at = now
        job.event_seq += 1
        session.add(
            JobEvent(job_id=job.id, seq=job.event_seq, type="lease_recovered", message=job.status)
        )
        session.add(
            JobAttempt(
                job_id=job.id,
                attempt_no=job.attempts,
                worker_id=job.lease_owner or "unknown",
                fencing_token=job.fencing_token,
                status="LEASE_EXPIRED",
            )
        )
        recovered += 1
    session.commit()
    if recovered:
        logger.warning("jobs.leases_recovered", extra={"status": "RECOVERED", "event": "lease_recovered"})
    return recovered
