from __future__ import annotations

import datetime as dt
import logging
import secrets
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.diagnostics.emit import build_event_row, deterministic_event_id
from app.models import (
    DeploymentRun, Job, JobAttempt, JobEvent, Sandbox, SandboxOperation,
    ValidationAttempt, ValidationTask, utcnow,
)
from app.observability import context_snapshot
from app.redaction import redact_text, redact_value
from sqlalchemy.dialects.postgresql import insert as pg_insert

logger = logging.getLogger("app.jobs")

ACTIVE_STATUSES = ("CLAIMED", "RUNNING")
# 有不可回滚的 Guest 内副作用：失败后不自动重跑，避免在脏现场上产生错误结论。
NON_RETRYABLE_TYPES = {"deployment.execute", "sandbox.create", "sandbox.reset", "sandbox.start", "image.validate",
                       "validation.orchestrate"}


def _now() -> dt.datetime:
    return utcnow()


def build_job_context(payload: dict[str, Any] | None = None, *, created_by: int | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """持久化可信关联上下文（只取服务端 ContextVar 与显式可信来源，不原样信任外部 payload 伪造关联）。"""
    snap = context_snapshot()
    ctx: dict[str, Any] = {
        "trace_id": snap.get("trace_id") or "",
        "root_trace_id": snap.get("root_trace_id") or snap.get("trace_id") or "",
        "request_id": snap.get("request_id") or "",
        "initiator_user_id": snap.get("initiator_user_id") or created_by,
        "operation_id": snap.get("operation_id") or ("op-" + secrets.token_hex(10)),
        "source": snap.get("source") or "api",
    }
    for key in ("task_id", "attempt_id"):
        if snap.get(key) is not None:
            ctx[key] = snap[key]
    if isinstance(extra, dict):
        for key in ("trace_id", "root_trace_id", "request_id", "initiator_user_id", "operation_id", "task_id", "attempt_id", "stage", "sandbox_id"):
            if extra.get(key) is not None and extra.get(key) != "":
                ctx[key] = extra[key]
    if payload:
        # payload 由服务端代码构造；若显式包含这些业务主键则作为候选并需在读取侧验证归属
        for key in ("task_id", "attempt_id", "sandbox_id", "deployment_run_id"):
            if key not in ctx and isinstance(payload.get(key), int):
                ctx[key] = payload[key]
    if not ctx["root_trace_id"] and ctx["trace_id"]:
        ctx["root_trace_id"] = ctx["trace_id"]
    ctx = {k: v for k, v in ctx.items() if v is not None and v != ""}
    return ctx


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
    context: dict[str, Any] | None = None,
) -> tuple[Job, bool]:
    """创建任务；相同幂等键返回既有任务。

    使用 SAVEPOINT (`begin_nested`) 隔离唯一约束竞争，不再 `session.rollback()` 抹掉调用方未提交事务。
    """
    settings = get_settings()
    lookup_key = idempotency_key
    if lookup_key:
        import hashlib

        digest = hashlib.sha256(f"{project_id}:{type}:{lookup_key}".encode()).hexdigest()
        lookup_key = f"p{project_id}:{digest}"
        existing = session.scalar(select(Job).where(Job.idempotency_key == lookup_key))
        if existing is not None:
            return existing, False
    job_context = build_job_context(payload, created_by=created_by, extra=context)
    job = Job(
        project_id=project_id,
        type=type,
        payload=payload or {},
        context=job_context,
        created_by=created_by,
        idempotency_key=lookup_key,
        timeout_seconds=timeout_seconds or 3600,
        priority=priority,
        max_attempts=max_attempts or settings.job_max_attempts,
        status="QUEUED",
        event_seq=0,
    )
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
            append_event(session, job, "queued", "任务已入队")
    except IntegrityError:
        if not lookup_key:
            raise
        session.expire_all()
        existing = session.scalar(select(Job).where(Job.idempotency_key == lookup_key))
        if existing is None:
            raise
        return existing, False
    return job, True


def _job_outcome(event_type: str, payload: dict[str, Any]) -> tuple[str, str, str]:
    stage_state = str(payload.get("state") or payload.get("status") or "").upper()
    et = event_type.lower()
    error_code = str(payload.get("error_code") or "")[:96]
    if stage_state == "TIMED_OUT" or et == "timed_out":
        return "FAILED", "ERROR", error_code or "TIMED_OUT"
    mapping = {
        "SUCCEEDED": ("SUCCEEDED", "INFO"),
        "COMPLETED": ("SUCCEEDED", "INFO"),
        "FAILED": ("FAILED", "ERROR"),
        "BLOCKED": ("BLOCKED", "WARNING"),
        "DENIED": ("DENIED", "WARNING"),
        "CANCELLED": ("CANCELLED", "WARNING"),
        "SKIPPED": ("SKIPPED", "INFO"),
        "RUNNING": ("STARTED", "INFO"),
        "QUEUED": ("STARTED", "INFO"),
        "WAITING_MANUAL": ("STARTED", "INFO"),
        "NEEDS_MANUAL_RECOVERY": ("BLOCKED", "WARNING"),
    }
    if stage_state in mapping:
        o, s = mapping[stage_state]
        return o, s, error_code
    if et in {"succeeded", "job_finished_success"}:
        return "SUCCEEDED", "INFO", error_code
    if et in {"failed", "job_error", "error"} or "error_code" in payload and payload.get("error_code"):
        return "FAILED", "ERROR", error_code
    if et in {"cancelled", "canceled"}:
        return "CANCELLED", "WARNING", error_code
    if et in {"queued", "claimed", "running", "stage_started", "sandbox_stage_started", "stage", "retry"}:
        return "STARTED", "INFO", error_code
    return "UNKNOWN", "INFO", error_code


def _resolve_job_links(session: Session, job: Job) -> dict[str, Any]:
    cached = getattr(job, "_diag_link_cache", None)
    if cached is not None:
        return cached
    ctx = job.context or {}
    links: dict[str, Any] = {
        "task_id": ctx.get("task_id"), "attempt_id": ctx.get("attempt_id"),
        "sandbox_id": ctx.get("sandbox_id"), "deployment_run_id": ctx.get("deployment_run_id"),
    }
    # 交叉验证关联确实属于 job.project_id，禁止 payload 伪造跨项目关联
    if links["task_id"] is not None:
        ok = session.scalar(select(ValidationTask.id).where(
            ValidationTask.id == links["task_id"], ValidationTask.project_id == job.project_id
        ))
        if not ok:
            links["task_id"] = None
            links["attempt_id"] = None
    if links["attempt_id"] is not None:
        aid = session.scalar(select(ValidationAttempt.id).join(
            ValidationTask, ValidationTask.id == ValidationAttempt.task_id
        ).where(
            ValidationAttempt.id == links["attempt_id"],
            ValidationTask.project_id == job.project_id,
            ValidationAttempt.task_id == (links["task_id"] or ValidationAttempt.task_id),
        ))
        if aid:
            if links["task_id"] is None:
                links["task_id"] = session.scalar(select(ValidationAttempt.task_id).where(ValidationAttempt.id == aid))
        else:
            links["attempt_id"] = None
    if links["attempt_id"] is None:
        row = session.execute(select(ValidationAttempt.id, ValidationAttempt.task_id).join(
            ValidationTask, ValidationTask.id == ValidationAttempt.task_id
        ).where(
            ValidationTask.project_id == job.project_id,
            (ValidationAttempt.sandbox_job_id == job.id) | (ValidationAttempt.deployment_job_id == job.id),
        ).limit(1)).first()
        if row:
            links["attempt_id"], links["task_id"] = row[0], row[1]
    if links["attempt_id"] is None and job.type == "validation.orchestrate":
        raw_aid = (job.payload or {}).get("attempt_id")
        if isinstance(raw_aid, int):
            row = session.execute(select(ValidationAttempt.id, ValidationAttempt.task_id).join(
                ValidationTask, ValidationTask.id == ValidationAttempt.task_id
            ).where(ValidationAttempt.id == raw_aid, ValidationTask.project_id == job.project_id).limit(1)).first()
            if row:
                links["attempt_id"], links["task_id"] = row[0], row[1]
    if links["sandbox_id"] is not None:
        ok = session.scalar(select(Sandbox.id).where(Sandbox.id == links["sandbox_id"], Sandbox.project_id == job.project_id))
        if not ok:
            links["sandbox_id"] = None
    if links["deployment_run_id"] is not None:
        ok = session.scalar(select(DeploymentRun.id).where(
            DeploymentRun.id == links["deployment_run_id"], DeploymentRun.project_id == job.project_id
        ))
        if not ok:
            links["deployment_run_id"] = None
    links["job_attempt_no"] = job.attempts or None
    job._diag_link_cache = links  # type: ignore[attr-defined]
    return links


def append_event(session: Session, job: Job, event_type: str, message: str = "", payload: dict | None = None) -> JobEvent:
    now = utcnow()
    seq = session.scalar(
        text("UPDATE jobs SET event_seq = COALESCE(event_seq, 0) + 1 WHERE id = :id RETURNING event_seq"),
        {"id": job.id},
    )
    job.event_seq = int(seq or ((job.event_seq or 0) + 1))
    safe_payload = redact_value(payload or {})
    if not isinstance(safe_payload, dict):
        safe_payload = {"value": safe_payload}
    safe_message = redact_text(message or "", max_length=2000)
    outcome, severity, error_code = _job_outcome(event_type, safe_payload)
    event = JobEvent(
        job_id=job.id,
        seq=job.event_seq,
        type=str(event_type)[:32],
        message=safe_message,
        payload=safe_payload,
        event_id=deterministic_event_id(f"vvp:job_event:{job.id}:{job.event_seq}"),
        severity=severity,
        outcome=outcome,
        error_code=error_code,
        occurred_at=now,
    )
    session.add(event)

    links = _resolve_job_links(session, job)
    stage_name = str(safe_payload.get("stage") or job.stage or "")[:48]
    proj_row = build_event_row(
        event_id=event.event_id,
        category="timeline",
        origin="job_event",
        source="worker",
        source_seq=job.event_seq,
        occurred_at=now,
        project_id=job.project_id,
        task_id=links["task_id"],
        attempt_id=links["attempt_id"],
        job_id=job.id,
        job_attempt_no=links["job_attempt_no"],
        sandbox_id=links["sandbox_id"],
        deployment_run_id=links["deployment_run_id"],
        stage=stage_name,
        event_type=f"job.{event.type}" if not str(event.type).startswith("stage") else "stage.transition",
        severity=severity,
        outcome=outcome,
        error_code=error_code,
        message=safe_message or f"job.{event.type}",
        object_type="job",
        object_id=str(job.id),
        attributes={"job_type": job.type, "event": event.type, **{k: v for k, v in safe_payload.items() if k in ("state", "stage", "attempt", "job_attempt_no", "probe_status")}},
    )
    from app.models import DiagnosticEvent

    if session.get_bind().dialect.name == "postgresql":
        stmt = pg_insert(DiagnosticEvent).values(**proj_row).on_conflict_do_nothing(index_elements=["event_id"])
        session.execute(stmt)
    else:
        session.add(DiagnosticEvent(**proj_row))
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
        append_event(session, job, "lease_recovered", message, {"status": job.status, "error_code": "LEASE_EXPIRED", "retryable": not unsafe})
    session.commit()
    if jobs:
        logger.warning("jobs.leases_recovered", extra={"status": "RECOVERED", "event": "lease_recovered"})
    return len(jobs)
