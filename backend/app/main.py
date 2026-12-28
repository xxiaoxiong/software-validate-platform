from __future__ import annotations

import datetime as dt
import json
import logging
import os
import platform
import re
import secrets
import shutil
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select, text

from app.api import admin, app_proxy, auth, compatibility, deployment, diagnostics, endpoints_v4, environment, guest_uploads, jobs, knowledge, products, projects, read_tickets, sandbox, validation, workbench
from app.config import get_settings
from app.db import SessionLocal, engine
from app.errors import install_error_handlers
from app.models import ExecutionNode, Job, Sandbox, WorkerHeartbeat, utcnow
from app.observability import (
    StorageObjectMetrics,
    bind_context,
    reset_tokens,
    setup_logging,
)
from app.redaction import REDACTION_VERSION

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

_CLIENT_REQ_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TRACEPARENT_RE = re.compile(r"^00-([0-9a-fA-F]{32})-([0-9a-fA-F]{16})-([0-9a-fA-F]{2})$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def _safe_route_path(request: Request) -> str:
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    if template:
        return str(template)[:200]
    raw = request.url.path or "/"
    raw = re.sub(r"/p/[A-Za-z0-9_-]+", "/p/<redacted>", raw)
    if "__vvp_session" in raw:
        return "/__vvp_session"
    return raw[:200]


def _extract_error_code(response) -> str:  # noqa: ANN001
    body = getattr(response, "body", None)
    if isinstance(body, (bytes, bytearray)) and 0 < len(body) < 65536:
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("error_code"):
                return str(data["error_code"])[:96]
        except (ValueError, UnicodeDecodeError):
            return ""
    return ""


def _parse_trace_context(request: Request) -> tuple[str, str, str]:
    tp = request.headers.get("traceparent", "").strip()
    m = _TRACEPARENT_RE.fullmatch(tp)
    if m and m.group(1) != "0" * 32:
        return m.group(1).lower(), m.group(2).lower(), secrets.token_hex(8)
    xt = request.headers.get("x-trace-id", "").strip()
    if _HEX32_RE.fullmatch(xt) and xt.lower() != "0" * 32:
        return xt.lower(), "", secrets.token_hex(8)
    return secrets.token_hex(16), "", secrets.token_hex(8)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    storage_objects = StorageObjectMetrics()
    settings.validated_secret()
    setup_logging("api")
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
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
        # 服务端可信 request_id：绝不直接信任外部头作为主关联键（G04）
        request_id = uuid.uuid4().hex
        raw_client_req = request.headers.get("x-request-id", "").strip()
        client_request_id = raw_client_req if _CLIENT_REQ_RE.fullmatch(raw_client_req) else ""
        trace_id, parent_span, span_id = _parse_trace_context(request)
        ip = request.client.host if request.client else ""
        user_agent = request.headers.get("user-agent", "")[:160]
        request.state.request_id = request_id
        request.state.trace_id = trace_id
        request.state.client_request_id = client_request_id
        tokens = bind_context(
            request_id=request_id,
            client_request_id=client_request_id,
            trace_id=trace_id,
            root_trace_id=trace_id,
            span_id=span_id,
            ip=ip,
            user_agent=user_agent,
            source="api",
        )
        started = time.monotonic()
        response = None
        try:
            response = await call_next(request)
        finally:
            duration_ms = int((time.monotonic() - started) * 1000)
            status = response.status_code if response is not None else 500
            route_path = _safe_route_path(request)
            outcome = "SUCCEEDED" if status < 400 else ("DENIED" if status in {401, 403} else "FAILED")
            error_code = _extract_error_code(response) if response is not None else "INTERNAL_ERROR"
            if not error_code and status >= 400:
                error_code = f"HTTP_{status}"
            level_extra = {
                "method": request.method,
                "path": route_path,
                "status": status,
                "duration_ms": duration_ms,
                "outcome": outcome,
            }
            if error_code:
                level_extra["error_code"] = error_code
            if status >= 500:
                logger.error("http.request", extra=level_extra)
            elif status >= 400:
                logger.warning("http.request", extra=level_extra)
            else:
                logger.info("http.request", extra=level_extra)
            reset_tokens(tokens)

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Trace-ID"] = trace_id
        # 所有 /api/ 业务接口及诊断/审计路由即使抛出 401/403/404 ApiError 也默认禁止缓存；
        # 路由显式声明的 Cache-Control（如 private, no-store）保持不变（D20/D39 缓存防泄露）。
        req_path = request.url.path
        if (req_path.startswith("/api/") or "/diagnostics" in req_path or "/audit" in req_path) and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    install_error_handlers(app)

    for module in (auth, projects, jobs, environment, products, compatibility, sandbox, guest_uploads, deployment, admin, knowledge,
                   validation, read_tickets, workbench, diagnostics, endpoints_v4):
        app.include_router(module.router, prefix="/api/v1")
    # 应用独立源内部兑换与流式代理路由（路径自带 /__vvp_session、/__app_proxy）
    app.include_router(app_proxy.router)

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    @app.get("/version")
    def version() -> dict:
        commit = settings.build_commit or os.environ.get("VVP_COMMIT_SHA", "")
        alembic_rev = None
        try:
            with SessionLocal() as session:
                alembic_rev = session.scalar(text("SELECT version_num FROM alembic_version"))
        except Exception:
            alembic_rev = None
        return {
            "app": settings.app_name,
            "version": settings.app_version,
            "commit": commit,
            "build_id": settings.build_id or os.environ.get("VVP_BUILD_ID", ""),
            "service": settings.service_name,
            "platform": platform.platform(),
            "python": platform.python_version(),
            "alembic_revision": alembic_rev,
            "state_contract_version": 1,
            "diagnostic_schema_version": "1.0",
            "redaction_version": REDACTION_VERSION,
            "time_utc": utcnow().isoformat().replace("+00:00", "Z"),
        }

    @app.get("/readyz")
    def readyz() -> dict:
        from fastapi import HTTPException
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with SessionLocal() as session:
                session.execute(text("SELECT 1"))
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="database_unavailable") from exc
        storage_ok = os.access(get_settings().storage_path, os.W_OK)
        if not storage_ok:
            raise HTTPException(status_code=503, detail="storage_not_writable")
        workers_online = 0
        try:
            with SessionLocal() as session:
                threshold = utcnow() - dt.timedelta(seconds=60)
                workers_online = int(session.scalar(
                    select(func.count(WorkerHeartbeat.worker_id)).where(WorkerHeartbeat.last_seen_at >= threshold)
                ) or 0)
        except SQLAlchemyError:
            workers_online = 0
        return {"status": "ready", "workers_online": workers_online, "alembic": "ok"}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics(background_tasks: BackgroundTasks) -> str:
        from app.observability import index_metrics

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
            try:
                from pathlib import Path as _Path

                spool_dir = _Path(get_settings().storage_path) / "audit-spool"
                pending_files = list(spool_dir.glob("pending-*.jsonl")) if spool_dir.is_dir() else []
                spool_pending_bytes = sum(p.stat().st_size for p in pending_files if p.is_file())
            except OSError:
                spool_pending_bytes = -1
            lines.append(f"vvp_audit_spool_pending_bytes {spool_pending_bytes}")
            lines.append(f"vvp_diag_dropped_total {index_metrics()['dropped']}")
            lines.append(f"vvp_diag_index_queue_depth {index_metrics()['queue_depth']}")
            try:
                from app.models import DiagnosticExport

                backlog = session.scalar(
                    select(func.count(DiagnosticExport.id)).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING")))
                )
                lines.append(f"vvp_diagnostic_export_backlog {int(backlog or 0)}")
            except Exception:
                pass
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
            lines.append("vvp_storage_alert_threshold_bytes {0}".format(settings.disk_alert_free_bytes))
            lines.append("vvp_storage_low_space 1")
            lines.append("vvp_storage_free_ratio -1")
            _warn_low_space(True, -1, settings.disk_alert_free_bytes, error=str(exc))
        return "\n".join(lines) + "\n"

    # 应用独立源原始 URI 兜底门控：最后挂载，非应用源 Host 交还主路由表精确匹配
    app_proxy.install_catch_all(app)

    return app


app = create_app()
