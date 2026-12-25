"""应用入口（ApplicationEndpoint）：声明、分层真实探测、授权访问地址签发。"""
from __future__ import annotations

import datetime as dt
import re
import secrets
import socket
import time
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint,
    ExecutionNode,
    PreviewSession,
    Sandbox,
    User,
    ValidationAttempt,
    utcnow,
)
from app.sandbox.guest import GuestConnector
from app.security import new_token, open_secret, seal_secret, token_hash
from app.workbench.planning import DENIED_ENDPOINT_PORTS

SSH_LISTEN_RE = re.compile(r"(?:0\.0\.0\.0|\*|\[::\]|127\.0\.0\.1|\[::1\]|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|\[[0-9a-f:]+\]):(\d+)")


def endpoint_to_dict(endpoint: ApplicationEndpoint) -> dict[str, Any]:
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
    if not path.startswith("/") or len(path) > 256 or any(ch.isspace() or ord(ch) < 32 for ch in path):
        raise ApiError("INVALID_ENDPOINT", "入口路径无效", status_code=422)
    return port, path, protocol


def create_endpoint(
    session: Session, *, project_id: int, user: User, attempt: ValidationAttempt | None, sandbox_id: int | None,
    deployment_run_id: int | None, name: str, port: int, protocol: str = "http", path: str = "/",
    guest_host: str = "127.0.0.1", source: str = "declared",
) -> ApplicationEndpoint:
    port, path, protocol = validate_declared_endpoint(port, path, protocol)
    name = (name or f"应用 {port}").strip()[:80] or f"应用 {port}"
    if sandbox_id is not None:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None or sandbox.project_id != project_id:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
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
        return existing
    endpoint = ApplicationEndpoint(
        project_id=project_id, attempt_id=attempt.id if attempt else None, sandbox_id=sandbox_id,
        deployment_run_id=deployment_run_id, name=name, protocol=protocol, guest_host=guest_host or "127.0.0.1",
        port=port, path=path, source=source, probe_status="UNKNOWN", probe_detail={}, access_state="pending",
        created_by=user.id,
    )
    session.add(endpoint)
    session.flush()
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
        scheme, port, netloc, prefix = "http", 8090, f"{host}:8090", ""
    path = endpoint.path if endpoint.path.startswith("/") else "/" + endpoint.path
    return f"{scheme}://{netloc}{prefix}{path}", netloc


def _plain_token(preview: PreviewSession | None) -> str:
    if preview is None or not preview.token_sealed:
        return ""
    try:
        token = open_secret(preview.token_sealed)
    except Exception:
        return ""
    return token if token_hash(token) == preview.token_hash else ""


def build_preview_url(preview: PreviewSession, *, path: str = "/", settings=None) -> str:
    token = _plain_token(preview)
    if not token:
        return ""
    settings = settings or get_settings()
    clean_path = (path or "/").strip() or "/"
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    if preview.access_mode == "origin":
        base = settings.app_access_public_base.strip()
        parsed = urlsplit(base) if base else None
        scheme = (parsed.scheme if parsed and parsed.scheme else "http")
        prefix = parsed.path.rstrip("/") if parsed else ""
        domain = settings.app_access_domain.strip().strip(".")
        if preview.app_host:
            netloc = preview.app_host
        else:
            host = f"{token}.{domain}"
            port = parsed.port if parsed else None
            netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port or 8090}"
            if parsed is None:
                netloc = f"{host}:8090"
        return f"{scheme}://{netloc}{prefix}{clean_path}"
    return f"{settings.preview_public_base.rstrip('/')}/p/{token}{clean_path}"


def endpoint_with_access(session: Session, endpoint: ApplicationEndpoint) -> dict[str, Any]:
    data = endpoint_to_dict(endpoint)
    settings = get_settings()
    now = utcnow()
    previews = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id,
        PreviewSession.state == "ACTIVE",
    ).order_by(PreviewSession.created_at.desc())).all())
    active_sessions = []
    current = None
    for p in previews:
        expired = p.expires_at is not None and p.expires_at <= now
        url = "" if expired else build_preview_url(p, path=endpoint.path, settings=settings)
        active_sessions.append({
            "id": p.id, "mode": p.access_mode, "url": url or None,
            "expires_at": p.expires_at.isoformat() if p.expires_at else None,
        })
        if url and current is None:
            current = active_sessions[-1]
    data["access"] = {
        "configured_mode": "origin" if settings.app_access_domain.strip() else "path",
        "url": current["url"] if current else None,
        "mode": current["mode"] if current else None,
        "expires_at": current["expires_at"] if current else None,
        "preview_id": current["id"] if current else None,
        "active_sessions": active_sessions,
    }
    if current:
        data["access_state"] = "active"
    elif endpoint.access_state == "active":
        data["access_state"] = "expired"
    return data


def issue_access(
    session: Session, endpoint: ApplicationEndpoint, user: User, *, ttl_seconds: int | None = None,
) -> dict[str, Any]:
    """签发或复用端点的固定授权访问地址。

    同一应用入口复用同一访问凭据与中继端口，重复打开/复制/刷新不改变 URL；
    仅在首次签发、显式撤销后重新开启或过期后重新开启时生成新凭据。
    """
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
    settings = get_settings()
    from app.sandbox.service import allocate_preview_relay_port, finish_preview_relay

    now = utcnow()
    ttl = ttl_seconds or settings.app_access_ttl_seconds
    if ttl_seconds is not None:
        expires_at = now + dt.timedelta(seconds=ttl_seconds)
    elif sandbox.expires_at is not None and sandbox.expires_at > now + dt.timedelta(seconds=60):
        expires_at = sandbox.expires_at
    else:
        expires_at = now + dt.timedelta(seconds=ttl)
    mode = "origin" if settings.app_access_domain.strip() else "path"

    rows = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id,
        PreviewSession.sandbox_id == sandbox.id,
    ).order_by(PreviewSession.created_at.desc(), PreviewSession.id).with_for_update()).all())
    active = [row for row in rows if row.state == "ACTIVE"]
    reusable = next((row for row in active if row.access_mode == mode and _plain_token(row)
                     and (row.expires_at is None or row.expires_at > now)), None)
    preview = (reusable or (active[0] if active else None)
               or next((row for row in rows if row.state in {"REVOKED", "EXPIRED"}), None))
    reused = reusable is not None
    plain = _plain_token(reusable) if reused else ""
    if not plain:
        plain = secrets.token_hex(16) if mode == "origin" else new_token(24)

    node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
    if node is None:
        raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
    from app.sandbox.agent_client import HostAgentClient

    relay_port = preview.relay_port if preview is not None and preview.relay_port else allocate_preview_relay_port(session)
    HostAgentClient(node).add_relays(sandbox.domain_name, [{"guest_port": endpoint.port, "host_port": relay_port}])

    if mode == "origin":
        _, app_host = _origin_public_url(plain, endpoint, settings)
        warnings = []
        control_host = urlsplit(settings.preview_public_base or "").hostname or ""
        if control_host and settings.app_access_domain.strip().endswith(control_host):
            warnings.append("应用访问域与控制面共享可注册域，存在 Cookie Domain 扩大风险；请为应用访问配置独立域")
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
    preview.expires_at = expires_at
    preview.revoked_at = None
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
        else:
            stale.token_sealed = ""

    url = build_preview_url(preview, path=endpoint.path, settings=settings)
    endpoint.access_state = "active"
    record_audit(session, action="endpoint.access_issue", user=user, project_id=endpoint.project_id,
                 object_type="application_endpoint", object_id=endpoint.id,
                 detail={"mode": mode, "preview_id": preview.id, "port": endpoint.port,
                         "expires_at": expires_at.isoformat(), "reused": reused})
    session.commit()
    return {
        "endpoint_id": endpoint.id, "preview_id": preview.id, "url": url, "mode": mode,
        "expires_at": expires_at.isoformat(), "port": endpoint.port, "path": endpoint.path,
        "app_host": app_host, "warnings": warnings, "reused": reused,
        "isolation": {"independent_origin": mode == "origin", "platform_credentials_forwarded": False,
                      "cookie_passthrough": mode == "origin"},
    }


def revoke_endpoint_access(session: Session, endpoint: ApplicationEndpoint, user: User) -> int:
    all_previews = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id)).all())
    for item in all_previews:
        item.token_sealed = ""
    previews = [item for item in all_previews if item.state in {"ACTIVE", "REVOKING"}]
    from app.sandbox.service import finish_preview_relay

    revoked = 0
    for preview in previews:
        preview.state = "REVOKING"
        preview.revoked_at = utcnow()
        try:
            finish_preview_relay(session, preview)
            preview.state = "REVOKED"
        except ApiError:
            pass
        revoked += 1
    endpoint.access_state = "revoked"
    record_audit(session, action="endpoint.access_revoke", user=user, project_id=endpoint.project_id,
                 object_type="application_endpoint", object_id=endpoint.id, detail={"revoked": revoked})
    session.commit()
    return revoked


def _listening_addresses(connector: GuestConnector, port: int) -> tuple[bool, list[str], str]:
    result = connector.exec("(ss -lnt 2>/dev/null || netstat -lnt 2>/dev/null) | awk '{print $4}' | grep -E ':" + str(port) + "$' | head -10", timeout=30)
    addresses = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return bool(addresses), addresses, result.stderr[:300]


def _is_loopback_only(addresses: list[str]) -> bool:
    def loopback(addr: str) -> bool:
        host = addr.rsplit(":", 1)[0].strip("[]").split("%", 1)[0]
        return host in {"127.0.0.1", "::1", "localhost"}
    return bool(addresses) and all(loopback(addr) for addr in addresses)


def probe_endpoint(session: Session, endpoint: ApplicationEndpoint) -> dict[str, Any]:
    started = time.monotonic()
    layers: list[dict[str, Any]] = []
    sandbox = session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    if sandbox is None or sandbox.project_id != endpoint.project_id or sandbox.state != "RUNNING":
        state = sandbox.state if sandbox is not None else "MISSING"
        detail = {"checked_at": utcnow().isoformat(), "layers": [
            {"layer": "sandbox", "status": "FAIL", "detail": f"验证环境未运行（当前状态：{state}）"}],
            "next_step": "先启动验证环境，待状态变为运行中后再探测或开启应用"}
        endpoint.probe_status = "SANDBOX_NOT_RUNNING"
        endpoint.probe_detail = detail
        return detail
    from app.sandbox.service import _ssh_connector

    status = "UNKNOWN"
    next_step = ""
    try:
        connector = _ssh_connector(session, sandbox)
    except ApiError as exc:
        detail = {"checked_at": utcnow().isoformat(), "layers": [
            {"layer": "ssh", "status": "FAIL", "detail": exc.message}], "next_step": "检查执行节点与 Guest SSH 通道"}
        endpoint.probe_status = "GATEWAY_ERROR"
        endpoint.probe_detail = detail
        return detail
    try:
        listening, addresses, stderr = _listening_addresses(connector, endpoint.port)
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
                status = "LISTEN_LOCAL_ONLY"
                next_step = "服务只监听 127.0.0.1：改为监听 0.0.0.0 或服务配置的对外地址后重新探测"
        # Guest 本地 HTTP 探测（不跳过服务端真实响应）
        url = f"{endpoint.protocol}://127.0.0.1:{endpoint.port}{endpoint.path or '/'}"
        curl_cmd = (
            "curl -s -o /dev/null -w '%{http_code}' --max-time 8"
            + (" -k" if endpoint.protocol == "https" else "")
            + " " + "'" + url.replace("'", "'\\''") + "'"
        )
        http = connector.exec(curl_cmd, timeout=20)
        code = http.stdout.strip()[-3:]
        if http.exit_code == 0 and code.isdigit() and code != "000":
            layers.append({"layer": "guest_http", "status": "PASS", "detail": f"Guest 本地访问 {url} 返回 HTTP {code}"})
            if status in {"UNKNOWN"}:
                status = "REACHABLE"
        else:
            layers.append({"layer": "guest_http", "status": "FAIL",
                           "detail": f"Guest 本地访问 {url} 返回 {code or '无响应'}（exit={http.exit_code}）"})
            if status == "UNKNOWN":
                status = "UNREACHABLE"
            if not next_step:
                next_step = "端口已监听但 HTTP 未返回有效状态码：检查应用健康状态、路径与协议"
        # 中继层：若已签发过访问会话，验证后端到 relay 的 TCP 连通
        preview = session.scalar(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint.id, PreviewSession.state == "ACTIVE").order_by(PreviewSession.created_at.desc()))
        if preview is not None and preview.relay_port:
            host = (sandbox.gateway_config or {}).get("preview_host") or get_settings().preview_backend_host
            try:
                with socket.create_connection((host, preview.relay_port), timeout=3):
                    layers.append({"layer": "relay", "status": "PASS", "detail": f"中继 {host}:{preview.relay_port} 可达"})
            except OSError as exc:
                layers.append({"layer": "relay", "status": "FAIL", "detail": f"中继不可达：{exc}"})
                if status == "REACHABLE":
                    status = "GATEWAY_ERROR"
                next_step = "中继端口不可达：重新签发访问地址或检查执行节点 relay 与网络"
        else:
            layers.append({"layer": "relay", "status": "SKIP", "detail": "尚未签发访问地址；打开应用时再验证中继与网关"})
        layers.append({"layer": "gateway", "status": "SKIP",
                       "detail": "网关与浏览器层需在实际打开应用时验证；请使用授权地址从浏览器访问"})
    finally:
        connector.close()
    detail = {
        "checked_at": utcnow().isoformat(), "layers": layers, "next_step": next_step,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    endpoint.probe_status = status
    endpoint.probe_detail = detail
    return detail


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
