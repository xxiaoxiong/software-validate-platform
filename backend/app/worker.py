from __future__ import annotations

import logging
import os
import threading
import time
import traceback


from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.jobs.node_reconcile import schedule_node_reconciliation
from app.jobs.queue import (
    claim_next,
    finish,
    heartbeat,
    recover_expired_leases,
    start_running,
)
from sqlalchemy import select

from app.models import DeploymentRun, Job, User, ValidationAttempt, ValidationTask, WorkerHeartbeat, utcnow
from app.observability import bind_context, bind_job, clear_context, reset_tokens, set_actor, setup_logging
from app.redaction import redact_text


def _restore_job_context(session, job: Job) -> list:
    """从持久化 job.context 恢复上下文并交叉验证项目归属；失败不跨项目串链。"""
    ctx = dict(job.context or {})
    trace_id = str(ctx.get("trace_id") or "")
    root_trace = str(ctx.get("root_trace_id") or trace_id)
    fields = {
        "trace_id": trace_id,
        "root_trace_id": root_trace,
        "request_id": str(ctx.get("request_id") or ""),
        "operation_id": str(ctx.get("operation_id") or f"job-{job.id}-{job.fencing_token}"),
        "initiator_user_id": ctx.get("initiator_user_id") or job.created_by,
        "source": "worker",
        "job_id": job.id,
        "job_attempt_no": job.attempts,
        "stage": job.stage or "",
    }
    actor_uid = fields["initiator_user_id"]
    fields["user_id"] = actor_uid
    fields["username"] = "system"
    fields["actor_type"] = "service"
    if job.created_by:
        initiator = session.get(User, job.created_by)
        if initiator is not None:
            fields["username"] = initiator.username
            fields["actor_type"] = "service"
    attempt_id = ctx.get("attempt_id")
    task_id = ctx.get("task_id")
    if isinstance(attempt_id, int):
        verified = session.execute(
            select(ValidationAttempt.id, ValidationAttempt.task_id)
            .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
            .where(ValidationAttempt.id == attempt_id, ValidationTask.project_id == job.project_id)
        ).first()
        if verified:
            fields["attempt_id"] = verified[0]
            fields["task_id"] = verified[1]
        else:
            task_id = None
            attempt_id = None
            fields["attributes_link"] = "UNLINKED"
    if fields.get("task_id") and not fields.get("attempt_id") and isinstance(task_id, int):
        ok = session.scalar(select(ValidationTask.id).where(
            ValidationTask.id == task_id, ValidationTask.project_id == job.project_id
        ))
        if ok:
            fields["task_id"] = task_id
    for k in ("sandbox_id",):
        if isinstance(ctx.get(k), int):
            fields[k] = ctx[k]
    if isinstance(ctx.get("sandbox_id"), int):
        fields["sandbox_id"] = ctx["sandbox_id"]
    fields["project_id"] = job.project_id
    tokens = bind_context(**fields)
    set_actor(actor_uid, fields.get("username") or "system", "service")
    return tokens

logger = logging.getLogger("app.worker")

def touch_worker(worker_id: str, *, job_id: int | None = None, stage: str = "idle") -> None:
    """Worker 心跳落库（空闲也更新），/metrics 用它判断 Worker 是否存活。"""
    try:
        with SessionLocal() as session:
            row = session.get(WorkerHeartbeat, worker_id)
            if row is None:
                row = WorkerHeartbeat(worker_id=worker_id)
                session.add(row)
            row.last_seen_at = utcnow()
            row.current_job_id = job_id
            row.current_stage = stage
            row.pid = os.getpid()
            session.commit()
    except Exception:  # 心跳失败不能拖垮 Worker 主循环
        logger.warning("worker.heartbeat_failed", exc_info=True, extra={"worker_id": worker_id})


class Heartbeat(threading.Thread):
    def __init__(self, job_id: int, fencing_token: int, interval: float) -> None:
        super().__init__(daemon=True)
        self.job_id = job_id
        self.fencing_token = fencing_token
        self.interval = interval
        self.stop_event = threading.Event()
        self.lost = False
        self.stage = ""

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            with SessionLocal() as session:
                job = session.get(Job, self.job_id)
                if job is None:
                    self.lost = True
                    return
                ok = heartbeat(session, job, fencing_token=self.fencing_token, stage=self.stage)
                if ok and job.lease_owner:
                    touch_worker(job.lease_owner, job_id=job.id, stage=job.stage)
                if not ok:
                    self.lost = True
                    return

    def stop(self) -> None:
        self.stop_event.set()


def process_job(job: Job) -> None:
    settings = get_settings()
    from app.jobs.handlers import HANDLERS, cancel_sandbox_creation

    handler = HANDLERS.get(job.type)
    payload = job.payload or {}
    raw_sandbox = payload.get("sandbox_id")
    sandbox_id = int(raw_sandbox) if isinstance(raw_sandbox, (int, str)) and str(raw_sandbox).isdigit() else None
    bind_job(job.id, sandbox_id)
    ctx_tokens = []
    with SessionLocal() as ctx_session:
        ctx_tokens = _restore_job_context(ctx_session, job)
    bind_context(job_id=job.id, sandbox_id=sandbox_id, job_attempt_no=job.attempts)
    started = time.time()
    outcome = "UNKNOWN"
    hb = Heartbeat(job.id, job.fencing_token, max(5.0, settings.job_heartbeat_seconds / 2))
    hb.start()
    logger.info("job.started", extra={"job_type": job.type, "stage": job.stage, "worker_id": job.lease_owner})
    try:
        with SessionLocal() as session:
            if not start_running(session, job, job.fencing_token, stage="started"):
                outcome = "NOT_STARTED"
                hb.stop()
                return
        if handler is None:
            raise ApiError("NO_HANDLER", f"未注册的任务类型: {job.type}", status_code=500)
        result = handler(payload, job)
        if hb.lost:
            outcome = "FENCED"
            logger.warning("job.fenced", extra={"job_id": job.id})
            return
        with SessionLocal() as session:
            fresh = session.get(Job, job.id, with_for_update=job.type == "sandbox.create")
            if fresh is None:
                outcome = "MISSING"
                return
            if job.type == "sandbox.create" and fresh.cancel_requested and sandbox_id is not None:
                if (result or {}).get("cleanup_status") != "DONE":
                    session.commit()
                    result = cancel_sandbox_creation(job, sandbox_id)
                    fresh = session.get(Job, job.id, populate_existing=True)
                outcome = "CANCELLED"
                finish(session, fresh, fencing_token=job.fencing_token, status=outcome, result=result,
                       error={"error_code": outcome, "message": "已取消创建并清理资源"})
            elif fresh.started_at and (utcnow() - fresh.started_at).total_seconds() >= fresh.timeout_seconds:
                outcome = "TIMED_OUT"
                finish(session, fresh, fencing_token=job.fencing_token, status=outcome, result=result or {},
                       error={"error_code": outcome, "message": "超过执行时限，需复核实际副作用"})
            elif fresh.cancel_requested:
                outcome = "CANCELLED"
                finish(
                    session,
                    fresh,
                    fencing_token=job.fencing_token,
                    status="CANCELLED",
                    result=result or {},
                    error={"error_code": "CANCELLED", "message": "用户取消"},
                )
            else:
                outcome = "SUCCEEDED"
                finish(session, fresh, fencing_token=job.fencing_token, status="SUCCEEDED", result=result or {})
    except Exception as exc:
        outcome = "FAILED"
        with SessionLocal() as session:
            fresh = session.get(Job, job.id)
            if fresh is None:
                return
            error = {
                "error_code": str(getattr(exc, "error_code", type(exc).__name__))[:96],
                "message": redact_text(str(exc), max_length=2000),
                "trace": redact_text(traceback.format_exc(), max_length=4000),
            }
            logger.error(
                "job.error",
                extra={"job_type": job.type, "error_code": error["error_code"], "stage": job.stage},
                exc_info=True,
            )
            from app.jobs.queue import requeue_after_failure

            deployment_id = payload.get("deployment_run_id")
            run = session.get(DeploymentRun, deployment_id) if job.type == "deployment.execute" and isinstance(deployment_id, int) else None
            if error["error_code"] == "DEPLOYMENT_RECOVERY_REQUIRED" or (run is not None and run.state == "UNKNOWN"):
                outcome = "NEEDS_MANUAL_RECOVERY"
                if isinstance(exc, ApiError) and error["error_code"] == "DEPLOYMENT_RECOVERY_REQUIRED":
                    error["details"] = exc.details
                finish(session, fresh, fencing_token=job.fencing_token, status=outcome, error=error)
            elif job.type == "sandbox.create" and fresh.cancel_requested:
                outcome = "NEEDS_MANUAL_RECOVERY"
                error.update(error_code="SANDBOX_CLEANUP_REQUIRED", message="创建已中止，需要核对实际沙箱与预留是否清理",
                             details={"sandbox_id": sandbox_id, "cause": getattr(exc, "error_code", type(exc).__name__)})
                finish(session, fresh, fencing_token=job.fencing_token, status=outcome, error=error)
            elif fresh.cancel_requested:
                finish(session, fresh, fencing_token=job.fencing_token, status="CANCELLED", error=error)
            elif getattr(exc, "error_code", "") == "TIMED_OUT":
                finish(session, fresh, fencing_token=job.fencing_token, status="TIMED_OUT", error=error)
            else:
                requeue_after_failure(session, fresh, fencing_token=job.fencing_token, error=error)
    finally:
        hb.stop()
        logger.info(
            "job.finished",
            extra={
                "job_type": job.type,
                "stage": outcome,
                "duration_ms": int((time.time() - started) * 1000),
                "status": outcome,
                "worker_id": job.lease_owner,
            },
        )
        touch_worker(job.lease_owner or "unknown", job_id=job.id, stage=outcome)
        clear_context()
        reset_tokens(ctx_tokens)
        bind_context(source="worker")


def run_reaper_once(worker_id: str) -> list[dict]:
    """周期回收：到期沙箱 + `cleanup_status=PENDING/FAILED` 的失败沙箱（释放预留）。

    多 Worker 并发时用 PostgreSQL advisory lock 串行化，避免重复删除任务。
    """
    from app.sandbox.service import reap_expired
    from app.storage.uploads import reap_upload_sessions

    with SessionLocal() as session:
        cleaned = reap_upload_sessions(session)
    if cleaned:
        logger.info("Upload staging cleanup count=%d", cleaned, extra={"worker_id": worker_id})

    with SessionLocal() as session:
        result = reap_expired(session)
    rows = (result or {}).get("results") or []
    if rows:
        ids = [row.get("sandbox_id") for row in rows]
        # 日志格式器只透出固定字段，回收明细写入 message 便于运维检索。
        logger.info(f"worker.reaped count={len(rows)} sandbox_ids={ids}", extra={"worker_id": worker_id})
    return rows


def deregister_worker(worker_id: str) -> None:
    """一次性 Worker 退出时注销心跳。

    否则 `--once` 运行（如回收取证脚本）会在 `worker_heartbeats` 留下永久行，
    `/metrics` 持续输出 `vvp_worker_up{worker_id="..."} 0`，监控会误报“Worker 掉线”。
    """
    try:
        with SessionLocal() as session:
            row = session.get(WorkerHeartbeat, worker_id)
            if row is not None:
                session.delete(row)
                session.commit()
    except Exception:  # 注销失败不影响进程退出
        logger.warning("worker.deregister_failed", exc_info=True, extra={"worker_id": worker_id})


def run_diagnostics_maintenance(worker_id: str = "worker") -> None:
    """周期维护：运行段索引、spool 重放、投影补齐与过期导出/保留清理（失败只记录日志不影响部署主循环）。"""
    from app.audit import replay_audit_spool
    from app.diagnostics.runtime_index import index_runtime_segments
    from app.observability import flush_runtime_index

    try:
        flush_runtime_index(1000)
    except Exception:
        pass
    try:
        with SessionLocal() as session:
            index_runtime_segments(session)
            session.commit()
    except Exception:
        logger.warning("worker.diag_segment_index_failed", exc_info=True, extra={"worker_id": worker_id})
    try:
        replay_audit_spool(500)
    except Exception:
        logger.warning("worker.audit_spool_replay_failed", exc_info=True, extra={"worker_id": worker_id})
    try:
        from app.diagnostics.retention import run_scheduled_retention

        run_scheduled_retention(worker_id=worker_id)
    except ImportError:
        pass
    except Exception:
        logger.warning("worker.retention_failed", exc_info=True, extra={"worker_id": worker_id})
    try:
        from app.workbench.state_contract import reconcile_stuck_attempt_states

        reconcile_stuck_attempt_states()
    except ImportError:
        pass
    except Exception:
        logger.warning("worker.attempt_state_reconcile_failed", exc_info=True, extra={"worker_id": worker_id})


def run_worker(worker_id: str | None = None, *, once: bool = False) -> None:
    settings = get_settings()
    setup_logging("worker")
    worker_id = worker_id or f"worker-{int(time.time())}"
    last_recover = 0.0
    last_beat = 0.0
    last_reap = 0.0
    last_reconcile = 0.0
    last_diag_maint = 0.0
    reconcile_interval = settings.node_reconcile_interval_seconds
    logger.info("worker.started", extra={"worker_id": worker_id, "event": "worker_started"})
    try:
        while True:
            try:
                if time.time() - last_beat > 10:
                    touch_worker(worker_id)
                    last_beat = time.time()
                if time.time() - last_recover > 30:
                    with SessionLocal() as session:
                        recovered = recover_expired_leases(session)
                    last_recover = time.time()
                    if recovered:
                        logger.warning("worker.leases_recovered", extra={"worker_id": worker_id, "status": recovered})
                if time.time() - last_reap > settings.reap_interval_seconds:
                    last_reap = time.time()
                    try:
                        run_reaper_once(worker_id)
                    except Exception:
                        logger.error("worker.reap_error", exc_info=True, extra={"worker_id": worker_id})
                if reconcile_interval > 0 and time.monotonic() - last_reconcile >= min(reconcile_interval, 30):
                    last_reconcile = time.monotonic()
                    with SessionLocal() as session:
                        schedule_node_reconciliation(session, reconcile_interval)
                if time.monotonic() - last_diag_maint >= 30:
                    last_diag_maint = time.monotonic()
                    run_diagnostics_maintenance(worker_id)
                with SessionLocal() as session:
                    job = claim_next(session, worker_id)
                if job is None:
                    if once:
                        return
                    time.sleep(settings.job_poll_seconds)
                    continue
                touch_worker(worker_id, job_id=job.id, stage="claimed")
                process_job(job)
                touch_worker(worker_id)
                if once:
                    return
            except KeyboardInterrupt:
                return
            except Exception:
                logger.error("worker.loop_error", exc_info=True, extra={"worker_id": worker_id})
                time.sleep(2)
    finally:
        if once:
            deregister_worker(worker_id)


if __name__ == "__main__":
    import sys

    run_worker(sys.argv[1] if len(sys.argv) > 1 else None, once="--once" in sys.argv)
