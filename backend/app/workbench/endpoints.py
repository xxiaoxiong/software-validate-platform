"""应用入口（ApplicationEndpoint）：稳定非秘密 origin_key、声明、分层真实探测、中继绑定与撤销（ADR-0002）。"""
from __future__ import annotations

import base64
import datetime as dt
import re
import secrets
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.errors import ApiError
from app.models import (
    AccessSession,
    AccessTicket,
    ApplicationEndpoint,
    DeploymentRun,
    ExecutionNode,
    PreviewSession,
    Sandbox,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.sandbox.guest import GuestConnector
from app.security import new_token, open_secret, seal_secret, token_hash
from app.workbench.planning import DENIED_ENDPOINT_PORTS
from app.workbench.state_contract import (
    aggregate_endpoint_stage,
    endpoint_health_flags,
    transition_stage_row,
)

SSH_LISTEN_RE = re.compile(r"(?:0\.0\.0\.0|\*|\[::\]|127\.0\.0\.1|\[::1\]|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|\[[0-9a-f:]+\]):(\d+)")
ORIGIN_KEY_RE = re.compile(r"^[a-f0-9]{20}$")
REDIRECT_AUTH_CODES = {401, 403, 301, 302, 307, 308}


def endpoint_to_dict(endpoint: ApplicationEndpoint) -> dict[str, Any]:
    flags = endpoint_health_flags(endpoint)
    return {
        "id": endpoint.id,
        "project_id": endpoint.project_id,
        "attempt_id": endpoint.attempt_id,
        "sandbox_id": endpoint.sandbox_id,
        "deployment_run_id": endpoint.deployment_run_id,
        "name": endpoint.name,
        "protocol": endpoint.protocol,
        "guest_host": endpoint.guest_host,
        "port": endpoint.port,
        "path": endpoint.path,
        "source": endpoint.source,
        "probe_status": endpoint.probe_status,
        "probe_detail": endpoint.probe_detail or {},
        "access_state": endpoint.access_state,
        "origin_key": endpoint.origin_key,
        "entry_kind": endpoint.entry_kind or "web",
        "non_web": endpoint.entry_kind == "non_web",
        "required": bool(endpoint.required) if endpoint.required is not None else True,
        "expect_status": list(endpoint.expect_status or []),
        "health_path": endpoint.health_path or "",
        "tls_server_name": endpoint.tls_server_name or "",
        "last_probe_at": endpoint.last_probe_at.isoformat() if endpoint.last_probe_at else None,
        "entry_revision": int(endpoint.entry_revision or 1),
        "entry_ready": flags["entry_ready"],
        "can_access": flags["can_access"],
        "created_at": endpoint.created_at.isoformat() if endpoint.created_at else None,
    }


def validate_declared_endpoint(port: int, path: str, protocol: str = "http") -> tuple[int, str, str]:
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ApiError("INVALID_ENDPOINT", "端口无效", status_code=422) from None
    if not 1 <= port <= 65535:
        raise ApiError("INVALID_ENDPOINT", "端口超出范围", status_code=422)
    if port in DENIED_ENDPOINT_PORTS:
        raise ApiError("ENDPOINT_PORT_DENIED", f"端口 {port} 属于管理/数据库端口，不允许作为应用入口暴露", status_code=422)
    protocol = (protocol or "http").lower()
    if protocol not in {"http", "https"}:
        raise ApiError("INVALID_ENDPOINT", "仅支持 http/https 应用入口", status_code=422)
    path = (path or "/").strip() or "/"
    if not path.startswith("/") or len(path) > 256 or any(ch.isspace() or ord(ch) < 32 for ch in path) or "?" in path:
        raise ApiError("INVALID_ENDPOINT", "入口路径无效（需以 / 开头且不含空白字符或查询串）", status_code=422)
    return port, path, protocol


def normalize_expect_status(raw: Any) -> list[int]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("INVALID_ENDPOINT", "expect_status 必须是 HTTP 状态码整数数组", status_code=422)
    out: list[int] = []
    for item in raw:
        if type(item) is not int or not 100 <= item <= 599:
            raise ApiError("INVALID_ENDPOINT", f"非法期望状态码: {item!r}（需 100–599 整数）", status_code=422)
        if item not in out:
            out.append(item)
    if len(out) > 20:
        raise ApiError("INVALID_ENDPOINT", "expect_status 最多 20 个状态码", status_code=422)
    return out


def ensure_origin_key(endpoint: ApplicationEndpoint) -> str:
    if endpoint.origin_key and ORIGIN_KEY_RE.fullmatch(endpoint.origin_key):
        return endpoint.origin_key
    endpoint.origin_key = secrets.token_hex(10)
    return endpoint.origin_key


def create_endpoint(
    session: Session, *, project_id: int, user: User, attempt: ValidationAttempt | None, sandbox_id: int | None,
    deployment_run_id: int | None, name: str, port: int, protocol: str = "http", path: str = "/",
    guest_host: str = "127.0.0.1", source: str = "declared",
    required: bool = True, entry_kind: str = "web", expect_status: list[int] | None = None,
    health_path: str = "", tls_server_name: str = "",
) -> ApplicationEndpoint:
    port, path, protocol = validate_declared_endpoint(port, path, protocol)
    entry_kind = entry_kind if entry_kind in {"web", "non_web"} else "web"
    expect_list = normalize_expect_status(expect_status)
    health_path = (health_path or "").strip()[:256]
    if health_path and not health_path.startswith("/"):
        raise ApiError("INVALID_ENDPOINT", "health_path 必须以 / 开头", status_code=422)
    tls_server_name = (tls_server_name or "").strip()[:128]
    name = (name or f"应用 {port}").strip()[:80] or f"应用 {port}"
    if sandbox_id is not None:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None or sandbox.project_id != project_id:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    if attempt is not None:
        tsk = session.get(ValidationTask, attempt.task_id) if attempt.task_id else None
        if tsk is None or tsk.project_id != project_id:
            raise ApiError("NOT_FOUND", "验证尝试不存在或不属于当前项目", status_code=404)
    conditions = [
        ApplicationEndpoint.project_id == project_id,
        ApplicationEndpoint.port == port,
        ApplicationEndpoint.path == path,
    ]
    if sandbox_id is not None:
        conditions.append(ApplicationEndpoint.sandbox_id == sandbox_id)
    else:
        conditions.append(ApplicationEndpoint.attempt_id == (attempt.id if attempt else None))
        conditions.append(ApplicationEndpoint.sandbox_id.is_(None))
    existing = session.scalars(
        select(ApplicationEndpoint).where(*conditions).order_by(ApplicationEndpoint.id).limit(1)
    ).first()
    if existing is not None:
        ensure_origin_key(existing)
        return existing

    origin_key = secrets.token_hex(10)
    endpoint = ApplicationEndpoint(
        project_id=project_id, attempt_id=attempt.id if attempt else None, sandbox_id=sandbox_id,
        deployment_run_id=deployment_run_id, name=name, protocol=protocol, guest_host=guest_host or "127.0.0.1",
        port=port, path=path, source=source, probe_status="UNKNOWN", probe_detail={}, access_state="pending",
        origin_key=origin_key, entry_kind=entry_kind, required=bool(required), expect_status=expect_list,
        health_path=health_path, tls_server_name=tls_server_name, entry_revision=1, created_by=user.id if user else None,
    )
    session.add(endpoint)
    session.flush()
    # 若关联部署已存在（非首次编排过程），新增入口属于入口配置变更
    run_id = deployment_run_id or (attempt.deployment_run_id if attempt else None)
    if run_id:
        mark_entry_config_changed(session, endpoint, user, run_id=run_id)
    return endpoint


def _origin_public_url(label: str, endpoint: ApplicationEndpoint, settings) -> tuple[str, str]:
    domain = settings.app_access_domain.strip().strip(".")
    base = settings.app_access_public_base.strip()
    host = f"{label}.{domain}"
    if base:
        parsed = urlsplit(base)
        scheme = parsed.scheme or "http"
        port = parsed.port
        netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
        prefix = parsed.path.rstrip("/")
    else:
        scheme, netloc, prefix = "http", f"{host}:8090", ""
    clean_path = endpoint.path if endpoint.path and endpoint.path.startswith("/") else "/" + (endpoint.path or "")
    return f"{scheme}://{netloc}{prefix}{clean_path}", netloc


def origin_root_url(endpoint: ApplicationEndpoint, settings=None) -> str:
    settings = settings or get_settings()
    domain = settings.app_access_domain.strip().strip(".")
    base = settings.app_access_public_base.strip()
    host = f"{ensure_origin_key(endpoint)}.{domain}"
    if base:
        parsed = urlsplit(base)
        scheme = parsed.scheme or "http"
        port = parsed.port
        netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
        prefix = parsed.path.rstrip("/")
    else:
        scheme, netloc, prefix = "http", f"{host}:8090", ""
    return f"{scheme}://{netloc}{prefix}"


def stable_origin_url(endpoint: ApplicationEndpoint, *, path: str | None = None, settings=None) -> str:
    settings = settings or get_settings()
    clean = (path if path is not None else endpoint.path) or "/"
    if not clean.startswith("/"):
        clean = "/" + clean
    return f"{origin_root_url(endpoint, settings)}{clean}"


def _plain_token(preview: PreviewSession | None) -> str:
    if preview is None or not preview.token_sealed:
        return ""
    try:
        token = open_secret(preview.token_sealed)
    except Exception:
        return ""
    return token if token_hash(token) == preview.token_hash else ""


def build_preview_url(preview: PreviewSession, *, path: str = "/", settings=None) -> str:
    settings = settings or get_settings()
    clean_path = (path or "/").strip() or "/"
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    if preview.access_mode == "origin":
        base = settings.app_access_public_base.strip()
        parsed = urlsplit(base) if base else None
        scheme = (parsed.scheme if parsed and parsed.scheme else "http")
        prefix = parsed.path.rstrip("/") if parsed else ""
        netloc = preview.app_host
        if not netloc:
            domain = settings.app_access_domain.strip().strip(".")
            label = preview.origin_key or ""
            if not label or not domain:
                return ""
            host = f"{label}.{domain}"
            port = parsed.port if parsed else None
            netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port or 8090}"
            if parsed is None:
                netloc = f"{host}:8090"
        return f"{scheme}://{netloc}{prefix}{clean_path}"
    token = _plain_token(preview)
    if not token:
        return ""
    return f"{settings.preview_public_base.rstrip('/')}/p/{token}{clean_path}"


def endpoint_with_access(session: Session, endpoint: ApplicationEndpoint, user: User | None = None) -> dict[str, Any]:
    data = endpoint_to_dict(endpoint)
    settings = get_settings()
    now = utcnow()
    sandbox = session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    sandbox_running = sandbox is not None and sandbox.state == "RUNNING"
    flags = endpoint_health_flags(endpoint, sandbox.state if sandbox else None)
    previews = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id,
    ).order_by(PreviewSession.created_at.desc(), PreviewSession.id.desc())).all())
    active_previews = [p for p in previews if p.state == "ACTIVE" and p.revoked_at is None and (p.expires_at is None or p.expires_at > now)]

    mode = "origin" if settings.app_access_domain.strip() else "path"
    if mode == "origin":
        stable_url: str | None = stable_origin_url(endpoint, settings=settings)
        warnings: list[str] = []
        control_host = urlsplit(settings.preview_public_base or "").hostname or ""
        domain = settings.app_access_domain.strip().strip(".")
        if control_host and domain.endswith(control_host):
            warnings.append("应用访问域与控制面共享可注册域；请确保使用 host-only Cookie 并生产隔离域")
    else:
        first_active = active_previews[0] if active_previews else None
        stable_url = build_preview_url(first_active, path=endpoint.path or "/", settings=settings) if first_active else None
        warnings = ["当前未配置独立应用访问域，使用路径预览：Cookie 登录、绝对路径资源、固定域名跳转可能不可用"]

    authorized = False
    session_exp_iso: str | None = None
    if user is not None and mode == "origin" and sandbox_running:
        srow = session.scalars(select(AccessSession).where(
            AccessSession.endpoint_id == endpoint.id,
            AccessSession.user_id == user.id,
            AccessSession.revoked_at.is_(None),
            AccessSession.expires_at > now,
        ).order_by(AccessSession.expires_at.desc()).limit(1)).first()
        if srow is not None:
            authorized = True
            session_exp_iso = srow.expires_at.isoformat()

    access_state = endpoint.access_state or "pending"
    if mode == "origin":
        if access_state == "revoked" or not active_previews:
            if access_state != "revoked":
                access_state = "expired" if (previews and endpoint.access_state == "active") else ("pending" if access_state == "pending" else access_state)
        else:
            access_state = "active"
        if not sandbox_running and access_state == "active":
            access_state = "expired"
    data["entry_ready"] = flags["entry_ready"]
    data["can_access"] = bool(flags["can_access"] and sandbox_running and access_state == "active")
    data["access_state"] = access_state
    data["access"] = {
        "configured_mode": mode,
        "url": stable_url,
        "mode": mode,
        "expires_at": session_exp_iso or (active_previews[0].expires_at.isoformat() if active_previews and active_previews[0].expires_at else None),
        "session_expires_at": session_exp_iso,
        "authorized": authorized,
        "warnings": warnings,
        "preview_id": active_previews[0].id if active_previews else None,
        "origin_stable": mode == "origin",
        "origin_key": endpoint.origin_key if mode == "origin" else None,
        "active_sessions": [
            {"id": p.id, "mode": p.access_mode, "url": (stable_origin_url(endpoint, path=endpoint.path, settings=settings) if p.access_mode == "origin" else None),
             "expires_at": p.expires_at.isoformat() if p.expires_at else None}
            for p in active_previews[:3]
        ],
    }
    return data


def ensure_relay_binding(
    session: Session, endpoint: ApplicationEndpoint, user: User | None, *, ttl_seconds: int | None = None,
) -> tuple[PreviewSession, dict[str, Any]]:
    """为端点建立/复用 ACTIVE PreviewSession 中继绑定与 origin URL 路由（不 commit，由调用方控制事务）。"""
    sandbox = session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    if sandbox is None or sandbox.project_id != endpoint.project_id:
        if endpoint.attempt_id:
            attempt = session.get(ValidationAttempt, endpoint.attempt_id)
            sandbox = session.get(Sandbox, attempt.sandbox_id) if attempt and attempt.sandbox_id else None
    if sandbox is None:
        raise ApiError("NO_SANDBOX", "应用入口尚未绑定验证环境", status_code=409)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "验证环境未运行，无法打开应用", status_code=409)
    endpoint = session.get(ApplicationEndpoint, endpoint.id, with_for_update=True, populate_existing=True)
    ensure_origin_key(endpoint)
    settings = get_settings()
    from app.sandbox.service import allocate_preview_relay_port, finish_preview_relay

    now = utcnow()
    ttl = int(ttl_seconds or settings.app_access_ttl_seconds)
    session_expires_at = now + dt.timedelta(seconds=ttl)
    if sandbox.expires_at is not None and sandbox.expires_at < session_expires_at:
        session_expires_at = sandbox.expires_at
    mode = "origin" if settings.app_access_domain.strip() else "path"

    rows = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id,
        PreviewSession.sandbox_id == sandbox.id,
    ).order_by(PreviewSession.created_at.desc(), PreviewSession.id.desc()).with_for_update()).all())
    matching_mode = [r for r in rows if (r.access_mode or "path") == mode]
    active = [r for r in matching_mode if r.state == "ACTIVE"]
    preview = active[0] if active else (matching_mode[0] if matching_mode else None)
    reused = preview is not None and preview.state == "ACTIVE"

    node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
    if node is None:
        raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
    from app.sandbox.agent_client import HostAgentClient

    relay_port = preview.relay_port if preview is not None and preview.relay_port else allocate_preview_relay_port(session)
    HostAgentClient(node).add_relays(sandbox.domain_name, [{"guest_port": endpoint.port, "host_port": relay_port}])

    plain = _plain_token(preview) if preview is not None and reused else ""
    if not plain:
        plain = new_token(24)

    if mode == "origin":
        _, app_host = _origin_public_url(endpoint.origin_key, endpoint, settings)
        warnings: list[str] = []
        control_host = urlsplit(settings.preview_public_base or "").hostname or ""
        if control_host and settings.app_access_domain.strip().strip(".").endswith(control_host):
            warnings.append("应用访问域与控制面共享可注册域，请确认使用 host-only Cookie 隔离")
        if endpoint.probe_status != "REACHABLE":
            warnings.append(f"该入口当前探测状态为 {endpoint.probe_status}（尚未确认健康可达），打开后如异常请先重新探测")
    else:
        app_host = ""
        warnings = ["当前未配置独立应用访问域，使用路径预览：Cookie 登录、绝对路径资源、固定域名跳转可能不可用"]

    if preview is None:
        preview = PreviewSession(project_id=endpoint.project_id, sandbox_id=sandbox.id)
        session.add(preview)
    preview.port = endpoint.port
    preview.relay_port = relay_port
    preview.scheme = endpoint.protocol
    preview.state = "ACTIVE"
    preview.allow_websocket = True
    preview.access_mode = mode
    preview.endpoint_id = endpoint.id
    preview.token_hash = token_hash(plain)
    preview.token_sealed = seal_secret(plain)
    preview.app_host = app_host
    preview.origin_key = endpoint.origin_key if mode == "origin" else ""
    preview.expires_at = sandbox.expires_at if mode == "origin" else session_expires_at
    preview.revoked_at = None
    if not preview.created_by and user is not None:
        preview.created_by = user.id
    session.flush()

    for stale in rows:
        if stale.id == preview.id:
            continue
        if stale.state in {"ACTIVE", "REVOKING"}:
            stale.state = "REVOKING"
            stale.revoked_at = now
            try:
                finish_preview_relay(session, stale)
            except ApiError:
                pass
        stale.token_sealed = ""

    endpoint.access_state = "active"
    session.flush()
    return preview, {
        "mode": mode, "reused": reused, "warnings": warnings,
        "session_expires_at": session_expires_at, "preview_expires_at": preview.expires_at,
        "app_host": app_host, "plain_internal": plain,
    }


def issue_access(
    session: Session, endpoint: ApplicationEndpoint, user: User, *, ttl_seconds: int | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """开启入口中继绑定并返回固定非秘密 origin URL（不含任何 bearer/token；一次性票据由 access_session 生成）。"""
    preview, meta = ensure_relay_binding(session, endpoint, user, ttl_seconds=ttl_seconds)
    mode = meta["mode"]
    if mode == "origin":
        url = stable_origin_url(endpoint, settings=get_settings())
    else:
        url = build_preview_url(preview, path=endpoint.path or "/", settings=get_settings())
    session_exp_iso = meta["session_expires_at"].isoformat()
    record_audit(
        session, action="endpoint.access_issue", user=user, project_id=endpoint.project_id,
        object_type="application_endpoint", object_id=endpoint.id,
        detail={"mode": mode, "preview_id": preview.id, "port": endpoint.port, "origin_key": endpoint.origin_key or "",
                "expires_at": session_exp_iso, "reused": meta["reused"]},
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return {
        "endpoint_id": endpoint.id, "preview_id": preview.id, "url": url, "mode": mode,
        "expires_at": session_exp_iso, "session_expires_at": session_exp_iso,
        "port": endpoint.port, "path": endpoint.path, "app_host": meta["app_host"],
        "origin_key": endpoint.origin_key if mode == "origin" else "",
        "warnings": meta["warnings"], "reused": meta["reused"], "origin_stable": mode == "origin",
        "isolation": {"independent_origin": mode == "origin", "platform_credentials_forwarded": False,
                      "cookie_passthrough": mode == "origin"},
    }


def revoke_endpoint_access(
    session: Session, endpoint: ApplicationEndpoint, user: User | None, *, scope: str = "all",
    commit: bool = True,
) -> int:
    """撤销入口访问：默认撤销所有用户会话与分享；scope='mine' 只注销当前用户会话。"""
    now = utcnow()
    sessions_q = select(AccessSession).where(AccessSession.endpoint_id == endpoint.id, AccessSession.revoked_at.is_(None))
    if scope == "mine" and user is not None:
        sessions_q = sessions_q.where(AccessSession.user_id == user.id)
    sessions = list(session.scalars(sessions_q.with_for_update()).all())
    for s in sessions:
        s.revoked_at = now

    previews_revoked = 0
    if scope != "mine":
        tickets = list(session.scalars(select(AccessTicket).where(
            AccessTicket.endpoint_id == endpoint.id, AccessTicket.revoked_at.is_(None)).with_for_update()).all())
        for t in tickets:
            t.revoked_at = now
        all_previews = list(session.scalars(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint.id)).all())
        for item in all_previews:
            item.token_sealed = ""
        previews = [item for item in all_previews if item.state in {"ACTIVE", "REVOKING"}]
        from app.sandbox.service import finish_preview_relay

        for preview in previews:
            preview.state = "REVOKING"
            preview.revoked_at = now
            try:
                finish_preview_relay(session, preview)
                preview.state = "REVOKED"
            except ApiError:
                pass
            previews_revoked += 1
        endpoint.access_state = "revoked"
    record_audit(
        session, action="endpoint.access_revoke", user=user, project_id=endpoint.project_id,
        object_type="application_endpoint", object_id=endpoint.id,
        detail={"revoked": previews_revoked, "revoked_sessions": len(sessions), "scope": scope},
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return previews_revoked + len(sessions)


def mark_entry_config_changed(
    session: Session, endpoint: ApplicationEndpoint, user: User | None, *, reason: str = "entry_config_changed",
    run_id: int | None = None,
) -> None:
    """入口增删改配置后递增 run.entry_config_revision，并使当前已签代次进入 NEEDS_REVIEW（不碰历史 Report）。"""
    from app.execution.recheck import invalidate_current_signoff

    target_run_id = run_id or endpoint.deployment_run_id
    if target_run_id is None and endpoint.attempt_id:
        att = session.get(ValidationAttempt, endpoint.attempt_id)
        target_run_id = att.deployment_run_id if att else None
    if not target_run_id:
        return
    run = session.get(DeploymentRun, target_run_id, with_for_update=True)
    if run is None or run.project_id != endpoint.project_id:
        return
    run.entry_config_revision = int(run.entry_config_revision or 1) + 1
    run.updated_at = utcnow()
    invalidated = invalidate_current_signoff(session, run, reason, actor=user)
    attempt_ids = session.scalars(select(ValidationAttempt.id).where(
        ValidationAttempt.deployment_run_id == run.id)).all()
    for aid in attempt_ids:
        att_row = session.get(ValidationAttempt, aid, with_for_update=True)
        if att_row is not None:
            att_row.state_revision = int(att_row.state_revision or 1) + 1
            att_row.last_transition_at = utcnow()
    emit_event_safe = {
        "run_id": run.id, "endpoint_id": endpoint.id, "entry_config_revision": int(run.entry_config_revision or 1),
        "invalidated_signoff": bool(invalidated), "reason": reason,
    }
    from app.diagnostics.emit import emit_event

    emit_event(
        "endpoint.update", f"应用入口配置变更：{reason}",
        session=session, category="timeline", source="api", origin="domain", outcome="SUCCEEDED",
        project_id=endpoint.project_id, endpoint_id=endpoint.id, deployment_run_id=run.id,
        object_type="application_endpoint", object_id=str(endpoint.id),
        dedupe_key=f"entry-config-changed:{endpoint.id}:{run.id}:{run.entry_config_revision}",
        attributes=emit_event_safe,
    )
    session.flush()


def _listening_addresses(connector: GuestConnector, port: int) -> tuple[bool, list[str], str]:
    result = connector.exec("(ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) | awk '{print $4}' | grep -E ':" + str(port) + "$' | head -10", timeout=30)
    addresses = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return bool(addresses), addresses, result.stderr[:300]


def _is_loopback_only(addresses: list[str]) -> bool:
    def loopback(addr: str) -> bool:
        host = addr.rsplit(":", 1)[0].strip("[]").split("%", 1)[0]
        return host in {"127.0.0.1", "::1", "localhost"}
    return bool(addresses) and all(loopback(addr) for addr in addresses)


def _curl_status_cmd(
    endpoint: ApplicationEndpoint, target_path: str, settings, *, ca_guest_path: str = "",
) -> tuple[str, str]:
    port = endpoint.port
    proto = endpoint.protocol
    clean = target_path if target_path.startswith("/") else "/" + target_path
    tls_name = (endpoint.tls_server_name or "").strip()
    host_for_url = "127.0.0.1"
    extra_opts = ""
    if proto == "https":
        if tls_name and tls_name not in {"127.0.0.1", "localhost"}:
            host_for_url = tls_name
            extra_opts += f" --connect-to {tls_name}:{port}:127.0.0.1:{port}"
        if ca_guest_path:
            extra_opts += f" --cacert {ca_guest_path}"
    url = f"{proto}://{host_for_url}:{port}{clean}"
    cmd = f"curl -s -o /dev/null -w '%{{http_code}}' --max-time 8{extra_opts} '{url}'"
    return cmd, url


def probe_endpoint(session: Session, endpoint: ApplicationEndpoint) -> dict[str, Any]:
    started = time.monotonic()
    settings = get_settings()
    now = utcnow()
    sandbox = session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    if sandbox is None or sandbox.project_id != endpoint.project_id or sandbox.state != "RUNNING":
        state = sandbox.state if sandbox is not None else "MISSING"
        detail = {
            "checked_at": now.isoformat(), "http_status": None, "health_state": "UNKNOWN",
            "health": {"state": "UNKNOWN", "http_status": None}, "entry_ready": False,
            "layers": [{"layer": "sandbox", "status": "FAIL", "detail": f"验证环境未运行（当前状态：{state}）"}],
            "next_step": "先启动验证环境，待状态变为运行中后再探测或开启应用",
        }
        endpoint.probe_status = "SANDBOX_NOT_RUNNING"
        endpoint.probe_detail = detail
        endpoint.last_probe_at = now
        session.flush()
        return detail

    from app.sandbox.service import _ssh_connector

    status = "UNKNOWN"
    next_step = ""
    error_code = ""
    try:
        connector = _ssh_connector(session, sandbox)
        detail = None
    except Exception as exc:  # noqa: BLE001 - SSH 连接错误需映射为探测分层结果，绝不冒泡成 500
        connector = None
        err_msg = str(getattr(exc, "message", "") or exc)[:400]
        err_code = str(getattr(exc, "error_code", "") or type(exc).__name__)
        detail = {
            "checked_at": now.isoformat(), "http_status": None, "health_state": "FAIL",
            "health": {"state": "FAIL", "http_status": None}, "entry_ready": False,
            "layers": [
                {"layer": "ssh", "status": "FAIL", "detail": f"SSH 通道不可用：{err_msg}"},
                {"layer": "sandbox", "status": "PASS", "detail": "沙箱处于运行状态（数据库状态）"},
            ] + [{"layer": name, "status": "SKIP", "detail": "SSH 通道不可用，后续层未探测"} for name in ("guest_listen", "guest_http", "health", "relay", "gateway")],
            "next_step": f"Guest SSH 通道异常（{err_code}）：检查执行节点与 Guest SSH 通道，待 sshd 就绪后重新探测",
        }
        endpoint.probe_status = "GATEWAY_ERROR"
        endpoint.probe_detail = detail
        endpoint.last_probe_at = now
        session.flush()
        return detail

    try:
        listening, addresses, stderr = _listening_addresses(connector, endpoint.port)
        layers: list[dict[str, Any]] = [
            {"layer": "sandbox", "status": "PASS", "detail": f"验证环境运行中（{sandbox.backend}，复现门禁 {sandbox.repro_status}）"},
        ]
        loopback_only = False
        if not listening:
            layers.append({"layer": "guest_listen", "status": "FAIL",
                           "detail": f"Guest 未监听端口 {endpoint.port}" + (f"（{stderr}）" if stderr else "")})
            next_step = "应用服务可能未启动或监听端口不同：在终端查看进程与日志，确认服务监听端口"
            status = "NOT_LISTENING"
        else:
            loopback_only = _is_loopback_only(addresses)
            layers.append({"layer": "guest_listen", "status": "WARN" if loopback_only else "PASS",
                           "detail": f"监听地址：{', '.join(addresses[:4])}" + ("（仅回环地址，Guest 外无法经中继访问）" if loopback_only else "")})
            if loopback_only:
                next_step = "服务只监听 127.0.0.1：改为监听 0.0.0.0 或服务配置的对外地址后重新探测"

        # 准备自定义 CA（仅 https 且配置 CA bundle 时）：把 CA 公钥证书写到 Guest 临时文件供 curl --cacert 使用（绝不 -k）
        ca_guest_path = ""
        prefix_cmd = ""
        if endpoint.protocol == "https" and settings.app_upstream_ca_bundle:
            ca_file = Path(settings.app_upstream_ca_bundle)
            if ca_file.is_file():
                try:
                    raw_ca = ca_file.read_bytes()
                    if len(raw_ca) <= 256 * 1024:
                        digest8 = hashlib_sha256_short(raw_ca)
                        ca_guest_path = f"/tmp/.vvp-probe-ca-{digest8}.pem"
                        b64 = base64.b64encode(raw_ca).decode("ascii")
                        prefix_cmd = f"printf '%s' '{b64}' | base64 -d > {ca_guest_path} && "
                except OSError:
                    ca_guest_path = ""

        main_path = endpoint.path or "/"
        curl_cmd, url = _curl_status_cmd(endpoint, main_path, settings, ca_guest_path=ca_guest_path)
        http = connector.exec(prefix_cmd + curl_cmd if prefix_cmd else curl_cmd, timeout=20)
        code = http.stdout.strip()[-3:] if http.stdout else ""
        code_int = int(code) if code.isdigit() and code != "000" else None
        http_ok = http.exit_code == 0 and code_int is not None

        # guest_http：只代表“收到 HTTP 响应”；500/404 也算收到响应，但绝不算健康
        if http_ok and code_int is not None:
            layers.append({"layer": "guest_http", "status": "PASS", "http_status": code_int,
                           "detail": f"Guest 本地访问 {url} 返回 HTTP {code_int}"})
        else:
            layers.append({"layer": "guest_http", "status": "FAIL", "http_status": None,
                           "detail": f"Guest 本地访问 {url} 返回 {code or '无响应'}（exit={http.exit_code}）"})
            if http.exit_code == 60 and endpoint.protocol == "https":
                error_code = "UPSTREAM_TLS_UNTRUSTED"
            if status not in {"NOT_LISTENING"} and status == "UNKNOWN":
                status = "UNREACHABLE"
            if not next_step and status != "NOT_LISTENING":
                next_step = "端口已监听但 HTTP 未返回有效状态码：检查应用健康状态、路径与协议" + (
                    "；HTTPS 证书链校验失败（UPSTREAM_TLS_UNTRUSTED），请配置受信 CA（VVP_APP_UPSTREAM_CA_BUNDLE）" if error_code == "UPSTREAM_TLS_UNTRUSTED" else ""
                )
        if not http_ok and status == "UNKNOWN":
            status = "NOT_LISTENING" if not listening else "UNREACHABLE"

        # health 层：优先 health_path，其次 expect_status，默认 2xx；未显式声明时认证/跳转码标 AUTH_OR_REDIRECT
        h_code = code_int
        if listening and http_ok and endpoint.health_path and endpoint.health_path != main_path:
            h_cmd, h_url = _curl_status_cmd(endpoint, endpoint.health_path, settings, ca_guest_path=ca_guest_path)
            h_http = connector.exec(prefix_cmd + h_cmd if prefix_cmd else h_cmd, timeout=20)
            h_txt = (h_http.stdout or "").strip()[-3:]
            h_code = int(h_txt) if h_http.exit_code == 0 and h_txt.isdigit() and h_txt != "000" else None

        expect = [int(x) for x in (endpoint.expect_status or []) if isinstance(x, int)]
        health_state = "UNKNOWN"
        health_layer_status = "PENDING"
        ok_h = False
        if not listening or h_code is None:
            health_state, health_layer_status, ok_h = "FAIL", "FAIL", False
        else:
            if expect:
                ok_h = h_code in expect
            elif endpoint.health_path:
                ok_h = 200 <= h_code < 300
            else:
                ok_h = 200 <= h_code < 300
            if ok_h:
                health_state, health_layer_status = "PASS", "PASS"
            elif not expect and h_code in REDIRECT_AUTH_CODES:
                health_state, health_layer_status = "AUTH_OR_REDIRECT", "WARN"
            else:
                health_state, health_layer_status = "HTTP_UNHEALTHY", "FAIL"
        layers.append({
            "layer": "health", "status": health_layer_status, "http_status": h_code, "health_state": health_state,
            "detail": (
                f"健康判定 {health_state}（HTTP {h_code}，期望 {expect or '200–299'}"
                + (f"，health_path={endpoint.health_path}" if endpoint.health_path else "") + "）"
            ),
        })

        if listening and http_ok and not loopback_only and ok_h:
            status = "REACHABLE"
            next_step = ""
        elif listening and http_ok and not loopback_only and health_state == "AUTH_OR_REDIRECT":
            status = "AUTH_OR_REDIRECT"
            next_step = "服务返回认证或重定向响应：不能把跳转当健康；如为预期登录入口协议请配置 expect_status 或 health_path 后复探"
        elif listening and http_ok and not loopback_only and health_state == "HTTP_UNHEALTHY":
            status = "HTTP_UNHEALTHY"
            next_step = f"应用返回非健康 HTTP 状态码 {h_code}（404/500 等不满足健康条件），请在「终端」查看应用日志修复后重新探测"
        elif not listening:
            status = "NOT_LISTENING"
        elif not http_ok and status != "GATEWAY_ERROR":
            status = "UNREACHABLE"
        elif loopback_only:
            status = "LISTEN_LOCAL_ONLY"

        # 中继层：已开启访问的端点实测 TCP 可达；未开启中继 PENDING
        preview = session.scalar(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint.id, PreviewSession.state == "ACTIVE",
        ).order_by(PreviewSession.created_at.desc()).limit(1))
        if preview is not None and preview.relay_port and status in {"REACHABLE", "LISTEN_LOCAL_ONLY"}:
            relay_host = (sandbox.gateway_config or {}).get("preview_host") or settings.preview_backend_host
            try:
                with socket.create_connection((relay_host, preview.relay_port), timeout=3):
                    layers.append({"layer": "relay", "status": "PASS", "detail": f"中继 {relay_host}:{preview.relay_port} 可达"})
            except OSError as exc:
                layers.append({"layer": "relay", "status": "FAIL", "detail": f"中继不可达：{exc}"})
                status = "GATEWAY_ERROR"
                next_step = "中继端口不可达：重新签发访问地址或检查执行节点 relay 与网络"
        elif preview is not None and preview.relay_port:
            layers.append({"layer": "relay", "status": "SKIP", "detail": "入口 HTTP 尚未健康，中继连通结果不作为就绪依据"})
        else:
            layers.append({"layer": "relay", "status": "PENDING", "detail": "尚未开启中继绑定（打开应用/签发授权后建立中继）"})

        layers.append({"layer": "gateway", "status": "PENDING", "detail": "独立源网关经 app_proxy 按会话 Cookie 逐请求鉴权转发"})
        layers.append({"layer": "browser", "status": "UNVERIFIED", "detail": "浏览器实际打开与业务登录结果需在用户会话中观察验证"})
    except Exception as exc:  # noqa: BLE001 - 沙箱重启后 sshd 尚未就绪/exec 断连：返回可诊断分层而非 500
        err_msg = str(getattr(exc, "message", "") or exc)[:400]
        err_code = str(getattr(exc, "error_code", "") or type(exc).__name__)
        detail = {
            "checked_at": now.isoformat(), "http_status": None, "health_state": "FAIL",
            "health": {"state": "FAIL", "http_status": None}, "entry_ready": False,
            "layers": [
                {"layer": "ssh", "status": "FAIL", "detail": f"Guest SSH 执行通道失败：{err_msg}"},
                {"layer": "sandbox", "status": "PASS", "detail": "沙箱处于运行状态"},
            ] + [{"layer": name, "status": "SKIP", "detail": "SSH 通道中断，后续层未完成探测"} for name in ("guest_listen", "guest_http", "health", "relay", "gateway")],
            "next_step": f"Guest SSH 通道不可用（{err_code}）：沙箱可能刚重启 sshd 尚未就绪，请稍后重新探测或查看终端",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
        endpoint.probe_status = "GATEWAY_ERROR"
        endpoint.probe_detail = detail
        endpoint.last_probe_at = now
        session.flush()
        return detail
    finally:
        if connector is not None:
            try:
                connector.close()
            except Exception:
                pass

    detail = {
        "checked_at": now.isoformat(),
        "http_status": code_int,
        "health": {"state": health_state, "http_status": h_code},
        "health_state": health_state,
        "entry_ready": status == "REACHABLE" and health_state == "PASS",
        "layers": layers,
        "next_step": next_step,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    if error_code:
        detail["error_code"] = error_code
    endpoint.probe_status = status
    endpoint.probe_detail = detail
    endpoint.last_probe_at = now
    session.flush()
    return detail


def hashlib_sha256_short(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()[:16]


def sync_endpoints_stage(session: Session, attempt: ValidationAttempt, task: ValidationTask, user: User | None = None) -> str:
    """按当前入口表重新聚合并更新 endpoints StageOperation 与 attempt 聚合投影。"""
    from app.models import StageOperation

    binding = attempt.binding or {}
    draft = task.draft or {}
    non_web = bool(binding.get("non_web", draft.get("non_web", False)))
    policy = "none" if non_web else (binding.get("endpoint_policy") or draft.get("endpoint_policy") or "required")
    cond = ApplicationEndpoint.attempt_id == attempt.id
    if attempt.sandbox_id:
        from sqlalchemy import or_

        cond = or_(cond, ApplicationEndpoint.sandbox_id == attempt.sandbox_id)
    eps = list(session.scalars(select(ApplicationEndpoint).where(cond).order_by(ApplicationEndpoint.id)).all())
    web_eps = [e for e in eps if (e.entry_kind or "web") != "non_web"]
    summaries = [{
        "endpoint_id": e.id, "name": e.name, "port": e.port, "path": e.path, "probe_status": e.probe_status,
        "required": bool(e.required), "access_ready": e.access_state == "active",
        "entry_ready": endpoint_health_flags(e)["entry_ready"],
    } for e in web_eps]
    stage_state, counters, error, hint = aggregate_endpoint_stage(
        web_eps, policy=policy, non_web=policy == "none", probe_summaries=summaries
    )
    st_row = session.scalar(select(StageOperation).where(
        StageOperation.attempt_id == attempt.id, StageOperation.stage == "endpoints").with_for_update())
    if st_row is not None and st_row.state != "CANCELLED":
        transition_stage_row(
            session, st_row, stage_state, allow_recheck=True, counters=counters, error=error, hint=hint, task_id=task.id,
        )
    return stage_state


def suggest_endpoints(session: Session, sandbox: Sandbox) -> list[dict[str, Any]]:
    """从 Guest 实际监听端口发现候选入口（只推荐，不自动暴露）。"""
    from app.sandbox.service import _ssh_connector

    connector = _ssh_connector(session, sandbox)
    try:
        result = connector.exec(
            "( (sudo -n ss -lntp 2>/dev/null || ss -lntp 2>/dev/null || ss -lntp 2>/dev/null) | head -80 )", timeout=30)
    finally:
        connector.close()
    candidates: list[dict[str, Any]] = []
    seen: set[int] = set()
    for line in result.stdout.splitlines():
        match = SSH_LISTEN_RE.search(line)
        if not match:
            continue
        port = int(match.group(1))
        if port in seen or port in DENIED_ENDPOINT_PORTS or port == 22:
            continue
        seen.add(port)
        process = ""
        parts = line.split()
        if len(parts) >= 6:
            process = parts[-1][:120]
        candidates.append({"port": port, "protocol": "http", "path": "/", "name": f"监听端口 {port}",
                           "process": process, "source": "discovered", "address": line.split()[3] if len(line.split()) > 3 else ""})
    return candidates[:12]


# 避免外部脚本/工具误把批量停用 SQL 误用到非本模块路径（保留 SQLAlchemy update 引用）
__all__ = [
    "endpoint_to_dict", "validate_declared_endpoint", "normalize_expect_status", "ensure_origin_key",
    "create_endpoint", "origin_root_url", "stable_origin_url", "build_preview_url", "endpoint_with_access",
    "ensure_relay_binding", "issue_access", "revoke_endpoint_access", "mark_entry_config_changed",
    "probe_endpoint", "sync_endpoints_stage", "suggest_endpoints", "ORIGIN_KEY_RE",
]
