from __future__ import annotations

import logging
import shutil
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select, text

from app.api import admin, auth, compatibility, deployment, environment, guest_uploads, jobs, knowledge, products, projects, read_tickets, sandbox, validation, workbench
from app.config import get_settings
from app.db import SessionLocal, engine
from app.errors import install_error_handlers
from app.models import ExecutionNode, Job, Sandbox, WorkerHeartbeat, utcnow
from app.observability import StorageObjectMetrics, bind_trace, setup_logging

START_TIME = time.time()
logger = logging.getLogger("app.api")
_low_space_state: bool | None = None


def _warn_low_space(low: bool, free_bytes: int, threshold_bytes: int, *, error: str = "") -> None:
    """磁盘告警只在实际进入低水位时写一次日志，避免每次抓取 /metrics 刷屏。"""
    global _low_space_state
    if low and _low_space_state is not True:
        logger.warning(
            "storage.low_space",
            extra={"free_bytes": free_bytes, "threshold_bytes": threshold_bytes, "error": error},
        )
    _low_space_state = low


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    storage_objects = StorageObjectMetrics()
    settings.validated_secret()
    setup_logging()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8088"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        bind_trace(request_id)
        started = time.time()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        logger.info(
            "http.request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": int((time.time() - started) * 1000),
            },
        )
        return response

    install_error_handlers(app)

    for module in (auth, projects, jobs, environment, products, compatibility, sandbox, guest_uploads, deployment, admin, knowledge,
                   validation, read_tickets, workbench):
        app.include_router(module.router, prefix="/api/v1")

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    @app.get("/readyz")
    def readyz() -> dict:
        from fastapi import HTTPException
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with SessionLocal() as session:
                session.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="database_unavailable") from exc
        return {"status": "ready"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics(background_tasks: BackgroundTasks) -> str:
        lines: list[str] = []
        with SessionLocal() as session:
            pool = engine.pool
            lines.append(f"vvp_db_pool_checked_in {getattr(pool, 'checkedin', lambda: -1)()}")
            lines.append(f"vvp_db_pool_checked_out {getattr(pool, 'checkedout', lambda: -1)()}")
            rows = session.execute(select(Job.status, func.count(Job.id)).group_by(Job.status)).all()
            queue_depth = 0
            for status, count in rows:
                lines.append(f'vvp_jobs_total{{status="{status}"}} {count}')
                if status == "QUEUED":
                    queue_depth = count
            lines.append(f'vvp_queue_depth{{status="QUEUED"}} {queue_depth}')
            sandbox_rows = session.execute(
                select(Sandbox.state, func.count(Sandbox.id)).group_by(Sandbox.state)
            ).all()
            for state, count in sandbox_rows:
                lines.append(f'vvp_sandboxes_total{{state="{state}"}} {count}')
            # 任务类型维度：失败计数（含 Guest 启动失败）与阶段耗时（完成任务的 started_at → finished_at）
            type_rows = session.execute(
                select(Job.type, Job.status, func.count(Job.id)).group_by(Job.type, Job.status)
            ).all()
            for job_type, status, count in type_rows:
                lines.append(f'vvp_jobs_by_type_total{{type="{job_type}",status="{status}"}} {count}')
            failure_rows = session.execute(
                select(Job.type, func.count(Job.id))
                .where(Job.status.in_(("FAILED", "NEEDS_MANUAL_RECOVERY", "TIMED_OUT")))
                .group_by(Job.type)
            ).all()
            for job_type, count in failure_rows:
                lines.append(f'vvp_jobs_failed_total{{type="{job_type}"}} {count}')
            duration_rows = session.execute(
                select(
                    Job.type,
                    func.count(Job.id),
                    func.coalesce(func.sum(func.extract("epoch", Job.finished_at - Job.started_at)), 0),
                )
                .where(Job.finished_at.is_not(None), Job.started_at.is_not(None))
                .group_by(Job.type)
            ).all()
            for job_type, count, total in duration_rows:
                lines.append(f'vvp_job_duration_seconds_count{{type="{job_type}"}} {count}')
                lines.append(f'vvp_job_duration_seconds_sum{{type="{job_type}"}} {float(total or 0):.3f}')
            node_rows = session.execute(
                select(ExecutionNode.status, func.count(ExecutionNode.id)).group_by(ExecutionNode.status)
            ).all()
            for status, count in node_rows:
                lines.append(f'vvp_execution_nodes{{status="{status}"}} {count}')
            now = utcnow()
            for heartbeat in session.scalars(select(WorkerHeartbeat)).all():
                age = max(0.0, (now - heartbeat.last_seen_at).total_seconds())
                worker_id = heartbeat.worker_id.replace('"', "")
                lines.append(f'vvp_worker_up{{worker_id="{worker_id}"}} {1 if age < 60 else 0}')
                lines.append(f'vvp_worker_heartbeat_age_seconds{{worker_id="{worker_id}"}} {age:.1f}')
            lines.append(f"vvp_uptime_seconds {int(time.time() - START_TIME)}")
        settings = get_settings()
        storage_path = settings.storage_path
        if storage_objects.due():
            background_tasks.add_task(storage_objects.collect, storage_path)
        sample = storage_objects.sample
        if sample is not None:
            lines.append(f"vvp_storage_objects_bytes {sample[0]}")
            lines.append(f"vvp_storage_objects_sample_timestamp_seconds {sample[1]:.3f}")
        try:
            usage = shutil.disk_usage(storage_path)
            lines.append(f"vvp_storage_volume_used_bytes {usage.used}")
            lines.append(f"vvp_storage_volume_free_bytes {usage.free}")
            lines.append(f"vvp_storage_volume_total_bytes {usage.total}")
            low_space = 1 if usage.free < settings.disk_alert_free_bytes else 0
            lines.append(f"vvp_storage_alert_threshold_bytes {settings.disk_alert_free_bytes}")
            lines.append(f"vvp_storage_low_space {low_space}")
            ratio = usage.free / usage.total if usage.total else 0.0
            lines.append(f"vvp_storage_free_ratio {ratio:.6f}")
            _warn_low_space(low_space == 1, usage.free, settings.disk_alert_free_bytes)
        except OSError as exc:
            lines.append("vvp_storage_volume_free_bytes -1")
            # 无法读取磁盘状态同样按告警处理（未知不等于健康）
            lines.append(f"vvp_storage_alert_threshold_bytes {settings.disk_alert_free_bytes}")
            lines.append("vvp_storage_low_space 1")
            lines.append("vvp_storage_free_ratio -1")
            _warn_low_space(True, -1, settings.disk_alert_free_bytes, error=str(exc))
        return "\n".join(lines) + "\n"

    return app


app = create_app()
