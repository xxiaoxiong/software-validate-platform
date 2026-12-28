"""审计与全链路诊断中心 HTTP API（契约见 specs/contracts/api-contract.md 第 4 节）。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.deps import CurrentUser, DbSession, ensure_project_capability, ensure_system_capability, project_role
from app.diagnostics.catalog import catalog_list
from app.diagnostics.export import (
    cancel_export, create_export_with_status, download_export, get_export_detail,
    list_exports, preview_export_estimate,
)
from app.diagnostics.logs import read_log_segment
from app.diagnostics.query import (
    check_category_acl, query_events, query_summary, get_event_detail, stream_initial_batch,
    stream_poll_batch, task_diagnostics,
)
from app.diagnostics.retention import load_policy, run_retention_cycle, self_diagnosis, update_policy

router = APIRouter(tags=["diagnostics"])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


def _event_filter_params(
    category: str = Query(default="all", max_length=16),
    from_: str | None = Query(default=None, alias="from", max_length=64),
    to: str | None = Query(default=None, max_length=64),
    task_id: int | None = Query(default=None, gt=0),
    attempt_id: int | None = Query(default=None, gt=0),
    job_id: int | None = Query(default=None, gt=0),
    job_attempt_no: int | None = Query(default=None, gt=0),
    stage: str | None = Query(default=None, max_length=48),
    severity: str | None = Query(default=None, max_length=120),
    levels: str | None = Query(default=None, max_length=120),
    outcome: str | None = Query(default=None, max_length=160),
    actor_id: str | None = Query(default=None, max_length=64),
    user_id: int | None = Query(default=None, gt=0),
    source: str | None = Query(default=None, max_length=160),
    sources: str | None = Query(default=None, max_length=200),
    error_code: str | None = Query(default=None, max_length=96),
    trace_id: str | None = Query(default=None, max_length=64),
    request_id: str | None = Query(default=None, max_length=64),
    operation_id: str | None = Query(default=None, max_length=64),
    sandbox_id: int | None = Query(default=None, gt=0),
    deployment_run_id: int | None = Query(default=None, gt=0),
    check_run_id: int | None = Query(default=None, gt=0),
    endpoint_id: int | None = Query(default=None, gt=0),
    node_id: int | None = Query(default=None, gt=0),
    object_type: str | None = Query(default=None, max_length=64),
    object_id: str | None = Query(default=None, max_length=64),
    action: str | None = Query(default=None, max_length=96),
    event_type: str | None = Query(default=None, max_length=96),
    q: str | None = Query(default=None, max_length=120),
    only_failures: bool = Query(default=False),
) -> dict[str, Any]:
    raw = {
        "category": category, "from_at": from_, "to_at": to, "task_id": task_id,
        "attempt_id": attempt_id, "job_id": job_id, "job_attempt_no": job_attempt_no,
        "stage": stage, "severity": severity, "levels": levels, "outcome": outcome,
        "actor_id": actor_id, "user_id": user_id, "source": source, "sources": sources,
        "error_code": error_code, "trace_id": trace_id, "request_id": request_id,
        "operation_id": operation_id, "sandbox_id": sandbox_id, "deployment_run_id": deployment_run_id,
        "check_run_id": check_run_id, "endpoint_id": endpoint_id, "node_id": node_id,
        "object_type": object_type, "object_id": object_id, "action": action, "event_type": event_type,
        "q": q,
    }
    out = {k: v for k, v in raw.items() if v is not None}
    if only_failures:
        out["only_failures"] = True
    return out


FilterParams = Annotated[dict[str, Any], Depends(_event_filter_params)]


def items_non_empty(res: dict[str, Any]) -> bool:
    return bool(res.get("items"))


# ---------------------------------------------------------------------------
# 项目范围查询 / 聚合 / 详情 / 日志 / SSE
# ---------------------------------------------------------------------------
@router.get("/projects/{project_id}/diagnostics/event-catalog")
def project_event_catalog(project_id: int, response: Response, user: CurrentUser, session: DbSession) -> list[dict[str, Any]]:
    ensure_project_capability(session, user, project_id, "diagnostic.read")
    _no_store(response)
    return catalog_list()


@router.get("/projects/{project_id}/diagnostics/events")
def project_events(
    project_id: int, response: Response, user: CurrentUser, session: DbSession, params: FilterParams,
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    _no_store(response)
    return query_events(session, user, project_id=project_id, is_system=False, cursor=cursor, limit=limit, **params)


@router.get("/projects/{project_id}/diagnostics/events/{event_id}")
def project_event_detail(
    project_id: int, event_id: str, response: Response, user: CurrentUser, session: DbSession,
) -> dict[str, Any]:
    _no_store(response)
    return get_event_detail(session, user, project_id=project_id, event_id=event_id, is_system=False)


@router.get("/projects/{project_id}/diagnostics/summary")
def project_summary(project_id: int, response: Response, user: CurrentUser, session: DbSession, params: FilterParams) -> dict[str, Any]:
    _no_store(response)
    return query_summary(session, user, project_id=project_id, is_system=False, **params)


@router.get("/projects/{project_id}/validation-tasks/{task_id}/diagnostics")
def project_task_diagnostics(
    project_id: int, task_id: int, response: Response, user: CurrentUser, session: DbSession,
    attempt_id: int | None = Query(default=None, gt=0),
) -> dict[str, Any]:
    _no_store(response)
    return task_diagnostics(session, user, project_id=project_id, task_id=task_id, attempt_id=attempt_id)


@router.get("/projects/{project_id}/diagnostics/logs/{log_id}")
def project_log_segment(
    project_id: int, log_id: int, response: Response, user: CurrentUser, session: DbSession,
    offset: int | None = Query(default=None, ge=0),
    limit_bytes: int = Query(default=65536),
    tail: bool = Query(default=False),
    end_offset: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    _no_store(response)
    return read_log_segment(
        session, user, project_id, log_id, offset=offset, limit_bytes=limit_bytes,
        tail=tail, end_offset=end_offset, is_system=False,
    )


@router.get("/projects/{project_id}/diagnostics/stream")
async def project_stream(
    project_id: int, request: Request, user: CurrentUser, session: DbSession, params: FilterParams,
    limit: int = Query(default=50, ge=1, le=100),
    max_ticks: int | None = Query(default=None, ge=0, le=5),
) -> StreamingResponse:
    ensure_project_capability(session, user, project_id, "diagnostic.read")
    role = project_role(session, user, project_id)
    check_category_acl(role, str(params.get("category") or "all"), project_id=project_id, user=user)
    user_id = user.id
    session.close()

    async def gen():
        init = await run_in_threadpool(stream_initial_batch, user_id, project_id, False, {**params, "limit": limit})
        if init.get("stop"):
            err_code = init.get("error_code")
            if err_code:
                yield f"event: error\ndata: {json.dumps({'error_code': err_code}, ensure_ascii=False)}\n\n"
            return
        sent_ids = list(init.get("sent_event_ids") or [])
        for item in init.get("items") or []:
            yield f"event: diagnostic\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        last_obs = init.get("last_observed_at")
        last_id = int(init.get("last_id") or 0)
        h0 = last_id
        if max_ticks is not None and max_ticks <= 0:
            return
        started = time.monotonic()
        last_keepalive = started
        poll_count = 0
        try:
            while time.monotonic() - started < 30.0:
                if max_ticks is not None and poll_count >= max_ticks:
                    break
                if await request.is_disconnected():
                    break
                await asyncio.sleep(1.0)
                if await request.is_disconnected():
                    break
                res = await run_in_threadpool(
                    stream_poll_batch, user_id, project_id, False, params,
                    last_observed_at=last_obs, last_id=last_id, sent_event_ids=sent_ids, h0=h0,
                )
                poll_count += 1
                if res.get("stop"):
                    return
                last_obs = res.get("last_observed_at") or last_obs
                last_id = int(res.get("last_id") or last_id)
                sent_ids = list(res.get("sent_event_ids") or sent_ids)
                items = res.get("items") or []
                for item in items:
                    yield f"event: diagnostic\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                now = time.monotonic()
                if items:
                    last_keepalive = now
                elif now - last_keepalive >= 10.0:
                    yield ": keepalive\n\n"
                    last_keepalive = now
        except (asyncio.CancelledError, GeneratorExit):
            return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# 项目范围导出（预览 / 创建 / 列表 / 详情 / 取消 / 下载）
# ---------------------------------------------------------------------------
def _export_created_payload(export: Any, job: Any, *, duplicate: bool) -> dict[str, Any]:
    hw = export.high_watermark or {}
    cov = export.coverage or {}
    return {
        "export_id": export.id,
        "job_id": export.job_id or (job.id if job else None),
        "state": export.state,
        "progress": export.progress,
        "expires_at": export.expires_at.isoformat().replace("+00:00", "Z") if export.expires_at else None,
        "estimated_bytes": export.estimated_bytes,
        "estimated_records": (cov.get("estimate") or {}).get("estimated_records"),
        "scope": export.scope,
        "mode": export.mode,
        "task_id": export.task_id,
        "attempt_ids": list(export.attempt_ids or []),
        "detail": export.detail,
        "from_at": export.from_at.isoformat().replace("+00:00", "Z") if export.from_at else None,
        "to_at": export.to_at.isoformat().replace("+00:00", "Z") if export.to_at else None,
        "high_watermark": {
            k: hw.get(k)
            for k in ("diag_max_id", "audit_max_id", "job_event_max_id", "observed_cutoff", "db_now", "effective_to")
        },
        "duplicate": duplicate,
    }


@router.post("/projects/{project_id}/diagnostics/exports")
def create_project_export(
    project_id: int, response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
    idem_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    _no_store(response)
    body = dict(payload or {})
    if idem_header and not body.get("idempotency_key"):
        body["idempotency_key"] = idem_header
    export, job, created = create_export_with_status(
        session, user, project_id=project_id, payload=body, is_system=False,
    )
    response.status_code = 202 if created else 200
    return _export_created_payload(export, job, duplicate=not created)


@router.post("/projects/{project_id}/diagnostics/exports/preview")
def preview_project_export(
    project_id: int, response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    _no_store(response)
    return preview_export_estimate(session, user, project_id, payload or {}, is_system=False)


@router.get("/projects/{project_id}/diagnostics/exports")
def list_project_exports(
    project_id: int, response: Response, user: CurrentUser, session: DbSession,
    state: str = Query(default="", max_length=80), state_filter: str = Query(default="", max_length=80),
    page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    _no_store(response)
    return list_exports(
        session, user, project_id=project_id, is_system=False,
        state_filter=state_filter or state, page=page, page_size=page_size,
    )


@router.get("/projects/{project_id}/diagnostics/exports/{export_id}")
def get_project_export(
    project_id: int, export_id: str, response: Response, user: CurrentUser, session: DbSession,
) -> dict[str, Any]:
    _no_store(response)
    return get_export_detail(session, user, export_id, project_id=project_id, is_system=False)


@router.get("/projects/{project_id}/diagnostics/exports/{export_id}/download")
def download_project_export(
    project_id: int, export_id: str, user: CurrentUser, session: DbSession,
) -> FileResponse:
    path, filename, sha256 = download_export(
        session, user, export_id, is_system=False, project_id=project_id,
    )
    return FileResponse(
        path, media_type="application/zip", filename=filename,
        headers={"Cache-Control": "private, no-store", "X-Export-SHA256": sha256},
    )


@router.post("/projects/{project_id}/diagnostics/exports/{export_id}/cancel")
def cancel_project_export(
    project_id: int, export_id: str, response: Response, user: CurrentUser, session: DbSession,
) -> dict[str, Any]:
    _no_store(response)
    row = cancel_export(session, user, export_id, project_id=project_id, is_system=False)
    return {
        "export_id": row.id, "state": row.state, "cancel_requested": row.cancel_requested,
        "progress": row.progress, "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


# ---------------------------------------------------------------------------
# 系统范围（仅平台管理员 user.role == 'admin'，独立能力校验）
# ---------------------------------------------------------------------------
@router.get("/system/diagnostics/events")
def system_events(
    response: Response, user: CurrentUser, session: DbSession, params: FilterParams,
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
    scope: str | None = Query(default=None, max_length=24),
) -> dict[str, Any]:
    _no_store(response)
    return query_events(
        session, user, is_system=True, cursor=cursor, limit=limit,
        scope_filter=scope, **params,
    )


@router.get("/system/diagnostics/events/{event_id}")
def system_event_detail(
    event_id: str, response: Response, user: CurrentUser, session: DbSession,
    scope: str | None = Query(default=None, max_length=24),
) -> dict[str, Any]:
    _no_store(response)
    return get_event_detail(session, user, project_id=None, event_id=event_id, is_system=True, scope_filter=scope)


@router.get("/system/diagnostics/summary")
def system_summary(
    response: Response, user: CurrentUser, session: DbSession, params: FilterParams,
    scope: str | None = Query(default=None, max_length=24),
) -> dict[str, Any]:
    _no_store(response)
    return query_summary(session, user, is_system=True, scope_filter=scope, **params)


@router.get("/system/diagnostics/logs/{log_id}")
def system_log_segment(
    log_id: int, response: Response, user: CurrentUser, session: DbSession,
    offset: int | None = Query(default=None, ge=0), limit_bytes: int = Query(default=65536),
    tail: bool = Query(default=False), end_offset: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    _no_store(response)
    return read_log_segment(
        session, user, None, log_id, offset=offset, limit_bytes=limit_bytes,
        tail=tail, end_offset=end_offset, is_system=True,
    )


@router.get("/system/diagnostics/stream")
async def system_stream(
    request: Request, response: Response, user: CurrentUser, session: DbSession, params: FilterParams,
    limit: int = Query(default=50, ge=1, le=100),
    max_ticks: int | None = Query(default=None, ge=0, le=5),
) -> StreamingResponse:
    ensure_system_capability(user, "diagnostic.read_system")
    _no_store(response)
    user_id = user.id
    session.close()

    async def gen():
        init = await run_in_threadpool(stream_initial_batch, user_id, None, True, {**params, "limit": limit})
        if init.get("stop"):
            err_code = init.get("error_code")
            if err_code:
                yield f"event: error\ndata: {json.dumps({'error_code': err_code}, ensure_ascii=False)}\n\n"
            return
        sent_ids = list(init.get("sent_event_ids") or [])
        for item in init.get("items") or []:
            yield f"event: diagnostic\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        last_obs = init.get("last_observed_at")
        last_id = int(init.get("last_id") or 0)
        h0 = last_id
        if max_ticks is not None and max_ticks <= 0:
            return
        started = time.monotonic()
        last_keepalive = started
        poll_count = 0
        try:
            while time.monotonic() - started < 30.0:
                if max_ticks is not None and poll_count >= max_ticks:
                    break
                if await request.is_disconnected():
                    break
                await asyncio.sleep(1.0)
                if await request.is_disconnected():
                    break
                res = await run_in_threadpool(
                    stream_poll_batch, user_id, None, True, params,
                    last_observed_at=last_obs, last_id=last_id, sent_event_ids=sent_ids, h0=h0,
                )
                poll_count += 1
                if res.get("stop"):
                    return
                last_obs = res.get("last_observed_at") or last_obs
                last_id = int(res.get("last_id") or last_id)
                sent_ids = list(res.get("sent_event_ids") or sent_ids)
                for item in res.get("items") or []:
                    yield f"event: diagnostic\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                now = time.monotonic()
                if items_non_empty(res):
                    last_keepalive = now
                elif now - last_keepalive >= 10.0:
                    yield ": keepalive\n\n"
                    last_keepalive = now
        except (asyncio.CancelledError, GeneratorExit):
            return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/system/diagnostics/self-check")
def system_self_check(response: Response, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    _no_store(response)
    return self_diagnosis(session, user)


@router.post("/system/diagnostics/exports")
def create_system_export(
    response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
    idem_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    _no_store(response)
    body = dict(payload or {})
    if idem_header and not body.get("idempotency_key"):
        body["idempotency_key"] = idem_header
    body["scope"] = "system"
    export, job, created = create_export_with_status(
        session, user, project_id=None, payload=body, is_system=True,
    )
    response.status_code = 202 if created else 200
    return _export_created_payload(export, job, duplicate=not created)


@router.post("/system/diagnostics/exports/preview")
def preview_system_export(
    response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    _no_store(response)
    return preview_export_estimate(session, user, None, payload or {}, is_system=True)


@router.get("/system/diagnostics/exports")
def list_system_exports(
    response: Response, user: CurrentUser, session: DbSession,
    state: str = Query(default="", max_length=80), state_filter: str = Query(default="", max_length=80),
    page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    _no_store(response)
    return list_exports(
        session, user, project_id=None, is_system=True,
        state_filter=state_filter or state, page=page, page_size=page_size,
    )


@router.get("/system/diagnostics/exports/{export_id}")
def get_system_export(
    export_id: str, response: Response, user: CurrentUser, session: DbSession,
) -> dict[str, Any]:
    _no_store(response)
    return get_export_detail(session, user, export_id, is_system=True)


@router.get("/system/diagnostics/exports/{export_id}/download")
def download_system_export(
    export_id: str, user: CurrentUser, session: DbSession,
) -> FileResponse:
    path, filename, sha256 = download_export(session, user, export_id, is_system=True)
    return FileResponse(
        path, media_type="application/zip", filename=filename,
        headers={"Cache-Control": "private, no-store", "X-Export-SHA256": sha256},
    )


@router.post("/system/diagnostics/exports/{export_id}/cancel")
def cancel_system_export(
    export_id: str, response: Response, user: CurrentUser, session: DbSession,
) -> dict[str, Any]:
    _no_store(response)
    row = cancel_export(session, user, export_id, is_system=True)
    return {
        "export_id": row.id, "state": row.state, "cancel_requested": row.cancel_requested,
        "progress": row.progress, "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.get("/system/audit-policy")
def get_audit_policy(response: Response, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    ensure_system_capability(user, "retention.manage")
    _no_store(response)
    return {**load_policy(session), "effective": "next_gc_for_deletion_policy"}


@router.put("/system/audit-policy")
def put_audit_policy(
    response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    ensure_system_capability(user, "retention.manage")
    _no_store(response)
    current, previous = update_policy(session, user, payload or {})
    session.commit()
    return {**current, "previous": previous, "effective": "next_gc_for_deletion_policy"}


@router.post("/system/audit-policy/cleanup")
def cleanup_audit_policy(
    response: Response, user: CurrentUser, session: DbSession,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    from app.errors import ApiError

    ensure_system_capability(user, "retention.manage")
    _no_store(response)
    body = payload or {}
    if body.get("confirm") is not True:
        raise ApiError("INVALID_REQUEST", "审计保留清理需显式 confirm=true 二次确认", status_code=422)
    before_days = body.get("before_days")
    if before_days is not None and (isinstance(before_days, bool) or not isinstance(before_days, int) or before_days < 1):
        raise ApiError("INVALID_REQUEST", "before_days 必须为 >=1 的整数", status_code=422)
    return run_retention_cycle(session, triggered_by=user, cleanup_audit=True, audit_before_days=before_days)
