"""应用入口 V4 扩展 API：固定源会话票据、显式分享、会话管理、入口策略与配置 PATCH（ADR-0002 / B12）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.audit import record_access_denied, record_audit
from app.deps import (
    CurrentUser,
    DbSession,
    ensure_project_access,
    ensure_project_capability,
    project_role,
)
from app.errors import ApiError
from app.models import ApplicationEndpoint, ValidationAttempt, ValidationTask
from app.workbench import access_session as access_svc
from app.workbench import endpoints as endpoint_service

router = APIRouter(tags=["application-endpoints-v4"])


class EndpointWithPolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=80)
    port: int = Field(ge=1, le=65535)
    protocol: str = Field(default="http", max_length=8)
    path: str = Field(default="/", max_length=256)
    guest_host: str = Field(default="127.0.0.1", max_length=64)
    attempt_id: int | None = Field(default=None, gt=0)
    sandbox_id: int | None = Field(default=None, gt=0)
    deployment_run_id: int | None = Field(default=None, gt=0)
    required: bool = True
    entry_kind: str = Field(default="web", pattern=r"^(web|non_web)$")
    expect_status: list[int] = Field(default_factory=list, max_length=20)
    health_path: str = Field(default="", max_length=256)
    tls_server_name: str = Field(default="", max_length=128)


class EndpointPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=80)
    protocol: str | None = Field(default=None, max_length=8)
    port: int | None = Field(default=None, ge=1, le=65535)
    path: str | None = Field(default=None, max_length=256)
    guest_host: str | None = Field(default=None, max_length=64)
    expect_status: list[int] | None = Field(default=None, max_length=20)
    health_path: str | None = Field(default=None, max_length=256)
    required: bool | None = None
    entry_kind: str | None = Field(default=None, pattern=r"^(web|non_web)$")
    tls_server_name: str | None = Field(default=None, max_length=128)


class ShareCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ttl_seconds: int = Field(default=3600, ge=60, le=604800)
    label: str = Field(default="", max_length=80)
    max_uses: int | None = Field(default=None, ge=1, le=1000000)


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
    return (fwd or (request.client.host if request.client else ""))[:64]


def _load_endpoint(session: DbSession, project_id: int, endpoint_id: int) -> ApplicationEndpoint:
    endpoint = session.get(ApplicationEndpoint, endpoint_id)
    if endpoint is None or endpoint.project_id != project_id:
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)
    return endpoint


@router.post("/projects/{project_id}/application-endpoints/with-policy", status_code=201)
def create_endpoint_with_policy(project_id: int, payload: EndpointWithPolicyBody, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    attempt = None
    if payload.attempt_id:
        attempt = session.get(ValidationAttempt, payload.attempt_id)
        task = session.get(ValidationTask, attempt.task_id) if attempt else None
        if attempt is None or task is None or task.project_id != project_id or attempt.revision != task.revision:
            raise ApiError("NOT_FOUND", "验证尝试不存在或不是当前尝试", status_code=404)
    sandbox_id = payload.sandbox_id or (attempt.sandbox_id if attempt else None)
    if sandbox_id is None:
        raise ApiError("INVALID_REQUEST", "需要指定运行中的沙箱或验证尝试", status_code=422)
    endpoint = endpoint_service.create_endpoint(
        session, project_id=project_id, user=user, attempt=attempt, sandbox_id=sandbox_id,
        deployment_run_id=payload.deployment_run_id or (attempt.deployment_run_id if attempt else None),
        name=payload.name, port=payload.port, protocol=payload.protocol, path=payload.path,
        guest_host=payload.guest_host, source="declared", required=payload.required,
        entry_kind=payload.entry_kind, expect_status=payload.expect_status,
        health_path=payload.health_path, tls_server_name=payload.tls_server_name,
    )
    record_audit(session, action="endpoint.declare", user=user, project_id=project_id,
                 object_type="application_endpoint", object_id=endpoint.id,
                 detail={"port": endpoint.port, "path": endpoint.path, "entry_kind": endpoint.entry_kind,
                         "required": endpoint.required, "origin_key": endpoint.origin_key or ""})
    session.commit()
    return endpoint_service.endpoint_with_access(session, endpoint, user=user)


@router.patch("/projects/{project_id}/application-endpoints/{endpoint_id}")
def patch_endpoint(project_id: int, endpoint_id: int, payload: EndpointPatchBody, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    endpoint = session.scalar(select(ApplicationEndpoint).where(
        ApplicationEndpoint.id == endpoint_id, ApplicationEndpoint.project_id == project_id).with_for_update())
    if endpoint is None:
        record_access_denied(project_id=project_id, user=user, resource="application_endpoint", cross_project=True)
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)

    cand_port = payload.port if payload.port is not None else endpoint.port
    cand_path = payload.path if payload.path is not None else endpoint.path
    cand_proto = payload.protocol if payload.protocol is not None else endpoint.protocol
    port, path, proto = endpoint_service.validate_declared_endpoint(cand_port, cand_path, cand_proto)
    cand_health = payload.health_path.strip()[:256] if payload.health_path is not None else (endpoint.health_path or "")
    if cand_health and not cand_health.startswith("/"):
        raise ApiError("INVALID_ENDPOINT", "health_path 必须以 / 开头", status_code=422)
    cand_expect = endpoint_service.normalize_expect_status(payload.expect_status) if payload.expect_status is not None else list(endpoint.expect_status or [])
    cand_tls_name = payload.tls_server_name.strip()[:128] if payload.tls_server_name is not None else (endpoint.tls_server_name or "")
    cand_required = payload.required if payload.required is not None else bool(endpoint.required)
    cand_kind = payload.entry_kind if payload.entry_kind is not None else (endpoint.entry_kind or "web")

    config_changes: dict[str, tuple[Any, Any]] = {}
    checks = {
        "port": (endpoint.port, port), "path": (endpoint.path, path), "protocol": (endpoint.protocol, proto),
        "guest_host": (endpoint.guest_host, payload.guest_host if payload.guest_host is not None else endpoint.guest_host),
        "expect_status": (list(endpoint.expect_status or []), cand_expect),
        "health_path": (endpoint.health_path or "", cand_health),
        "required": (bool(endpoint.required), cand_required),
        "entry_kind": (endpoint.entry_kind or "web", cand_kind),
        "tls_server_name": (endpoint.tls_server_name or "", cand_tls_name),
    }
    changed_names = [k for k, (old, new) in checks.items() if old != new]
    for key in changed_names:
        config_changes[key] = checks[key]

    if payload.name is not None and payload.name.strip():
        endpoint.name = payload.name.strip()[:80]
    if changed_names:
        endpoint.port = port
        endpoint.path = path
        endpoint.protocol = proto
        if payload.guest_host is not None:
            endpoint.guest_host = payload.guest_host.strip()[:64] or "127.0.0.1"
        endpoint.expect_status = cand_expect
        endpoint.health_path = cand_health
        endpoint.required = cand_required
        endpoint.entry_kind = cand_kind
        endpoint.tls_server_name = cand_tls_name
        endpoint.entry_revision = int(endpoint.entry_revision or 1) + 1
        endpoint.probe_status = "UNKNOWN"
        endpoint.last_probe_at = None
        endpoint_service.mark_entry_config_changed(session, endpoint, user)

    record_audit(session, action="endpoint.update", user=user, project_id=project_id,
                 object_type="application_endpoint", object_id=endpoint.id,
                 detail={"changed_fields": changed_names, "config_changed": bool(changed_names)})
    session.commit()
    return endpoint_service.endpoint_with_access(session, endpoint, user=user)


@router.post("/projects/{project_id}/application-endpoints/{endpoint_id}/session-ticket")
def create_session_ticket(project_id: int, endpoint_id: int, request: Request, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_capability(session, user, project_id, "endpoint.access")
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.create_session_ticket(session, endpoint, user, ip=_client_ip(request))


@router.get("/projects/{project_id}/application-endpoints/{endpoint_id}/access")
def get_endpoint_access(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_capability(session, user, project_id, "endpoint.access")
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.access_info_for_user(session, endpoint, user)


@router.post("/projects/{project_id}/application-endpoints/{endpoint_id}/shares", status_code=201)
def create_endpoint_share(project_id: int, endpoint_id: int, payload: ShareCreateBody, request: Request, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.create_share(
        session, endpoint, user, ttl_seconds=payload.ttl_seconds, label=payload.label, max_uses=payload.max_uses,
        ip=_client_ip(request),
    )


@router.get("/projects/{project_id}/application-endpoints/{endpoint_id}/shares")
def list_endpoint_shares(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.list_shares(session, endpoint)


@router.delete("/projects/{project_id}/application-endpoints/{endpoint_id}/shares/{share_id}")
def revoke_endpoint_share(project_id: int, endpoint_id: int, share_id: str, request: Request, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.revoke_share(session, endpoint, user, share_id, ip=_client_ip(request))


@router.get("/projects/{project_id}/application-endpoints/{endpoint_id}/access-sessions")
def list_endpoint_access_sessions(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    return access_svc.list_access_sessions(session, endpoint)


@router.post("/projects/{project_id}/application-endpoints/{endpoint_id}/access-sessions/{session_id}/revoke")
def revoke_endpoint_access_session(project_id: int, endpoint_id: int, session_id: str, request: Request, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    endpoint = _load_endpoint(session, project_id, endpoint_id)
    role = project_role(session, user, project_id)
    privileged = role in {"delivery", "engineer", "admin"}
    return access_svc.revoke_access_session(
        session, endpoint, user, session_id, privileged=privileged, ip=_client_ip(request)
    )
