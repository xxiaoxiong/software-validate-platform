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
from app.security import new_token, token_hash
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
    existing = session.scalar(select(ApplicationEndpoint).where(
        ApplicationEndpoint.project_id == project_id,
        ApplicationEndpoint.attempt_id == (attempt.id if attempt else None),
        ApplicationEndpoint.sandbox_id == sandbox_id,
        ApplicationEndpoint.port == port,
        ApplicationEndpoint.path == path,
    ))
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


def issue_access(
    session: Session, endpoint: ApplicationEndpoint, user: User, *, ttl_seconds: int | None = None,
) -> dict[str, Any]:
    """为端点签发短时授权访问地址。每次调用生成新凭据，不把秘密长期保存在浏览器或数据库明文。"""
    sandbox = session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    if sandbox is None or sandbox.project_id != endpoint.project_id:
        if endpoint.attempt_id:
            attempt = session.get(ValidationAttempt, endpoint.attempt_id)
            sandbox = session.get(Sandbox, attempt.sandbox_id) if attempt and attempt.sandbox_id else None
    if sandbox is None:
        raise ApiError("NO_SANDBOX", "应用入口尚未绑定验证环境", status_code=409)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "验证环境未运行，无法打开应用", status_code=409)
    settings = get_settings()
    from app.sandbox.service import allocate_preview_relay_port, finish_preview_relay

    ttl = ttl_seconds or settings.app_access_ttl_seconds
    expires_at = utcnow() + dt.timedelta(seconds=ttl)
    mode = "origin" if settings.app_access_domain.strip() else "path"
    # 同一端点复用同一 relay（避免每次打开都新增宿主端口）；只轮换访问凭据，旧链接立即失效。
    active = list(session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id, PreviewSession.sandbox_id == sandbox.id,
        PreviewSession.state == "ACTIVE", PreviewSession.relay_port > 0).order_by(PreviewSession.created_at.desc())))
    preview = active[0] if active else None
    for stale in active[1:]:
        stale.state = "REVOKING"
        stale.revoked_at = utcnow()
        try:
            finish_preview_relay(session, stale)
        except ApiError:
            pass
    if preview is None:
        relay_port = allocate_preview_relay_port(session)
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if node is None:
            raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
        from app.sandbox.agent_client import HostAgentClient

        HostAgentClient(node).add_relays(sandbox.domain_name, [{"guest_port": endpoint.port, "host_port": relay_port}])
        preview = PreviewSession(
            project_id=endpoint.project_id, sandbox_id=sandbox.id, port=endpoint.port, relay_port=relay_port,
            scheme=endpoint.protocol, state="ACTIVE", allow_websocket=True, access_mode=mode, endpoint_id=endpoint.id,
            created_by=user.id, expires_at=expires_at,
        )
        session.add(preview)
    else:
        preview.port = endpoint.port
        preview.scheme = endpoint.protocol
        preview.access_mode = mode
        preview.state = "ACTIVE"
        preview.revoked_at = None
        preview.expires_at = expires_at
        preview.created_by = user.id
    if mode == "origin":
        label = secrets.token_hex(16)
        preview.token_hash = token_hash(label)
        url, app_host = _origin_public_url(label, endpoint, settings)
        preview.app_host = app_host
        warnings = []
        control_host = urlsplit(settings.preview_public_base or "").hostname or ""
        if control_host and settings.app_access_domain.strip().endswith(control_host):
            warnings.append("应用访问域与控制面共享可注册域，存在 Cookie Domain 扩大风险；请为应用访问配置独立域")
    else:
        token = new_token(24)
        preview.token_hash = token_hash(token)
        preview.app_host = ""
        base = settings.preview_public_base.rstrip("/")
        path = endpoint.path if endpoint.path.startswith("/") else "/" + endpoint.path
        url = f"{base}/p/{token}{path}"
        app_host = ""
        warnings = ["当前未配置独立应用访问域，使用路径预览：Cookie 登录、绝对路径资源、固定域名跳转可能不可用"]
    session.flush()
    endpoint.access_state = "active"
    record_audit(session, action="endpoint.access_issue", user=user, project_id=endpoint.project_id,
                 object_type="application_endpoint", object_id=endpoint.id,
                 detail={"mode": mode, "preview_id": preview.id, "port": endpoint.port, "expires_at": expires_at.isoformat()})
    session.commit()
    return {
        "endpoint_id": endpoint.id, "preview_id": preview.id, "url": url, "mode": mode,
        "expires_at": expires_at.isoformat(), "port": endpoint.port, "path": endpoint.path,
        "app_host": app_host, "warnings": warnings,
        "isolation": {"independent_origin": mode == "origin", "platform_credentials_forwarded": False,
                      "cookie_passthrough": mode == "origin"},
    }


def revoke_endpoint_access(session: Session, endpoint: ApplicationEndpoint, user: User) -> int:
    previews = session.scalars(select(PreviewSession).where(
        PreviewSession.endpoint_id == endpoint.id, PreviewSession.state.in_(("ACTIVE", "REVOKING")))).all()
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
        detail = {"checked_at": utcnow().isoformat(), "layers": [
            {"layer": "sandbox", "status": "FAIL", "detail": "验证环境未运行或不存在"}],
            "next_step": "启动或重新创建验证环境后再探测"}
        endpoint.probe_status = "UNREACHABLE"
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
