"""独立源应用会话兑换与流式反向代理（ADR-0002 / A06–A08 / D15–D17）。

- 8090 网关把所有应用源流量转发到本模块（保留 Host 与 X-Original-URI）；
- 每次 HTTP/SSE/WS 请求均实时校验 AccessSession、用户/成员角色、沙箱 RUNNING、share 票据撤销/到期；
- 剥离 vvp_app_session、平台 JWT、X-VVP-* 与内部票据头，保留业务 Cookie（如 sid）与业务自定义头；
- HTTPS 上游强制证书链与 SNI 校验（ssl.create_default_context + VVP_APP_UPSTREAM_CA_BUNDLE），绝不 verify=False；
- 撤销后 ≤2s 主动结束 SSE 流并以 1008 关闭已建立 WebSocket。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import ssl
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import websockets
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.models import ApplicationEndpoint, PreviewSession, Sandbox
from app.security import decode_access_token
from app.workbench.access_session import (
    SESSION_COOKIE_NAME,
    check_session_still_valid,
    expected_host_netloc,
    redeem_ticket_response,
    validate_session_cookie,
)
from app.workbench.endpoints import ORIGIN_KEY_RE, origin_root_url

logger = logging.getLogger("app.gateway")
gw_logger = logging.getLogger("app.gateway")

HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]
HEX32_RE = re.compile(r"^[a-f0-9]{32}$")
STATIC_EXT_RE = re.compile(r"\.(?:js|mjs|css|map|png|jpg|jpeg|gif|svg|ico|webp|woff|woff2|ttf|eot|wasm|txt)$", re.I)

HOP_BY_HOP_REQ = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "proxy-connection",
})
HOP_BY_HOP_RESP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "proxy-connection", "content-length", "x-accel-redirect",
})
INTERNAL_STRIP_REQ = frozenset({
    "host", "cookie", "authorization", "x-preview-token", "x-read-ticket", "x-original-uri",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
    "traceparent", "tracestate",
})

router = APIRouter(tags=["app-access"])


def _req_id(request_or_ws: Any) -> str:
    state = getattr(request_or_ws, "state", None)
    return str(getattr(state, "request_id", "") or "") if state is not None else ""


def _legacy_host(label: str) -> bool:
    return bool(HEX32_RE.fullmatch(label))


def _label_from_host(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return ""
    hostname = h.split(":", 1)[0]
    return hostname.split(".", 1)[0] if hostname else ""


def _resolve_endpoint_by_host(session, host_header: str) -> tuple[ApplicationEndpoint | None, str | None]:
    label = _label_from_host(host_header)
    if _legacy_host(label):
        return None, "legacy_token_host"
    if not label or not ORIGIN_KEY_RE.fullmatch(label):
        return None, "invalid_origin_host"
    endpoint = session.scalar(select(ApplicationEndpoint).where(ApplicationEndpoint.origin_key == label))
    if endpoint is None:
        return None, "endpoint_not_found"
    expected = expected_host_netloc(endpoint).lower()
    actual = (host_header or "").strip().lower()
    if actual != expected:
        return None, "host_mismatch"
    return endpoint, None


def _is_html_navigation(headers: Any, path: str) -> bool:
    accept = str(headers.get("accept") or "").lower()
    if "text/html" not in accept:
        return False
    if path.startswith("/api/") or STATIC_EXT_RE.search(path):
        return False
    return True


def _control_plane_auth_url(endpoint_id: int, project_id: int, return_uri: str) -> str:
    settings = get_settings()
    base = (settings.web_public_base or "").strip().rstrip("/") or "http://127.0.0.1:8088"
    sp = urlsplit(return_uri)
    clean_path = sp.path if sp.path.startswith("/") else "/" + sp.path
    clean_q = ""
    if sp.query:
        pairs = [
            part for part in sp.query.split("&")
            if part and part.split("=", 1)[0].lower() not in {"ticket", "token", "share", "access_token"}
        ]
        clean_q = ("?" + "&".join(pairs)) if pairs else ""
    clean_return = clean_path + clean_q
    return (
        f"{base}/app-auth?endpoint_id={int(endpoint_id)}&project_id={int(project_id)}"
        f"&return={quote(clean_return, safe='')}"
    )


def _unauthorized_json(message: str, request_id: str = "") -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"error_code": "UNAUTHORIZED", "message": message, "details": {}, "request_id": request_id},
        headers={"Cache-Control": "no-store"},
    )


def _is_platform_jwt(auth_header: str) -> bool:
    val = (auth_header or "").strip()
    if not val.lower().startswith("bearer "):
        return False
    token = val.split(" ", 1)[1].strip()
    if not token:
        return False
    try:
        decode_access_token(token)
        return True
    except Exception:
        return False


def _filtered_cookie(cookie_header: str) -> str:
    kept: list[str] = []
    for part in (cookie_header or "").split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        name = piece.split("=", 1)[0].strip()
        if name in {SESSION_COOKIE_NAME, "vvp_preview"}:
            continue
        kept.append(piece)
    return "; ".join(kept)


def _build_upstream_headers(headers: Any, *, host_header: str, forwarded_proto: str, client_ip: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in headers.items():
        lk = key.lower()
        if lk in HOP_BY_HOP_REQ or lk in INTERNAL_STRIP_REQ or lk.startswith("x-vvp-") or lk.startswith("sec-websocket"):
            continue
        if lk == "authorization" and _is_platform_jwt(value):
            continue
        if lk == "content-length":
            # 交由 httpx 依据流式请求体计算或保留一致长度（保留显式 Content-Length 由 httpx 处理）
            out[key] = value
            continue
        out[key] = value
    ck = _filtered_cookie(str(headers.get("cookie") or ""))
    if ck:
        out["Cookie"] = ck
    out["Host"] = host_header
    out["X-Forwarded-Proto"] = forwarded_proto or "http"
    out["X-Forwarded-Host"] = host_header
    if client_ip:
        out["X-Forwarded-For"] = client_ip
    return out


def _ssl_context_and_sni(protocol: str, tls_server_name: str) -> tuple[ssl.SSLContext | None, str]:
    if (protocol or "http").lower() != "https":
        return None, ""
    settings = get_settings()
    ca_bundle = (settings.app_upstream_ca_bundle or "").strip() or None
    ctx = ssl.create_default_context(cafile=ca_bundle)
    sni = (tls_server_name or "").strip() or "127.0.0.1"
    return ctx, sni


def _is_tls_verify_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 8:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
        txt = str(cur).lower()
        if any(marker in txt for marker in ("certificate_verify_failed", "certificate verify failed", "self-signed certificate", "self signed certificate", "unable to get local issuer")):
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _rewrite_location(
    location: str, *, guest_host: str, guest_port: int, relay_host: str, relay_port: int, scheme: str, host_header: str
) -> str:
    if not location:
        return location
    if not (location.startswith("http://") or location.startswith("https://")):
        return location
    try:
        u = urlsplit(location)
    except ValueError:
        return location
    internal_hosts = {relay_host.lower(), "127.0.0.1", "localhost", (guest_host or "").lower(), "0.0.0.0"}
    internal_ports = {relay_port, int(guest_port or 0)}
    if (u.hostname or "").lower() in internal_hosts and (u.port is None or u.port in internal_ports):
        clean_path = u.path or "/"
        q = f"?{u.query}" if u.query else ""
        return f"{scheme}://{host_header}{clean_path}{q}"
    return location


def _client_ip(headers: Any, fallback: str) -> str:
    fwd = str(headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
    real = str(headers.get("x-real-ip") or "").strip()
    return (fwd or real or fallback or "")[:64]


def _original_path_query(request: Request) -> tuple[str, str]:
    orig = request.headers.get("x-original-uri") or ""
    if orig:
        sp = urlsplit(orig)
        path = sp.path or "/"
        query = sp.query or ""
    else:
        path = request.url.path or "/"
        if path == "/__app_proxy":
            path = "/"
        elif path.startswith("/__app_proxy/"):
            path = path[len("/__app_proxy"):] or "/"
        query = request.url.query or ""
    if not path.startswith("/"):
        path = "/" + path
    return path, query


async def _handle_ticket_redemption(request: Request) -> Any:
    ticket_plain = request.query_params.get("ticket", "")
    host_header = request.headers.get("host", "")
    ip = _client_ip(request.headers, request.client.host if request.client else "")
    with SessionLocal() as db:
        try:
            resp = redeem_ticket_response(db, ticket_plain, host=host_header, ip=ip, user_agent=request.headers.get("user-agent", ""))
        except ApiError as exc:
            db.rollback()
            return JSONResponse(
                status_code=exc.status_code,
                content={"error_code": exc.error_code, "message": exc.message, "details": exc.details, "request_id": _req_id(request)},
                headers={"Cache-Control": "no-store"},
            )
    # 绝对 URL 兑换请求（直接访问 /__vvp_session）302 Location 为相对路径，浏览器留在原 origin
    return resp


@router.api_route("/__vvp_session", methods=["GET", "POST"])
async def session_ticket_endpoint(request: Request) -> Any:
    return await _handle_ticket_redemption(request)


async def _proxy_http(request: Request) -> Any:
    started = time.monotonic()
    host_header = request.headers.get("host", "")
    label = _label_from_host(host_header)
    if _legacy_host(label):
        return PlainTextResponse("旧版含令牌预览地址已停用，请回到验证工作台重新打开应用。\n", status_code=403)

    path_only, query = _original_path_query(request)
    if (path_only == "/__vvp_session" or (request.query_params.get("ticket") and path_only in {"/", path_only})) and request.query_params.get("ticket"):
        return await _handle_ticket_redemption(request)

    with SessionLocal() as db:
        endpoint, err = _resolve_endpoint_by_host(db, host_header)
        if endpoint is None:
            status = 403 if err in {"host_mismatch", "legacy_token_host"} else 404
            return JSONResponse(
                status_code=status,
                content={"error_code": "NOT_FOUND" if status == 404 else "ACCESS_DENIED",
                         "message": "应用访问地址无效", "request_id": _req_id(request)},
                headers={"Cache-Control": "no-store"},
            )
        endpoint_id = endpoint.id
        cookie_header = request.headers.get("cookie", "")
        auth_res = validate_session_cookie(
            db, cookie_header, expected_host=host_header, expected_endpoint_id=endpoint.id, touch=False,
        )
        if not auth_res.ok:
            has_cookie = f"{SESSION_COOKIE_NAME}=" in cookie_header
            if has_cookie:
                return _unauthorized_json("应用访问会话无效、已过期或已被撤销", _req_id(request))
            if _is_html_navigation(request.headers, path_only):
                return RedirectResponse(
                    url=_control_plane_auth_url(endpoint.id, endpoint.project_id, path_only + (f"?{query}" if query else "")),
                    status_code=302, headers={"Cache-Control": "no-store"},
                )
            return _unauthorized_json("请先通过验证工作台授权后访问应用", _req_id(request))

        cookie_value = _session_cookie_value_from_header(cookie_header)
        preview = db.scalar(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint.id, PreviewSession.state == "ACTIVE",
        ).order_by(PreviewSession.created_at.desc()).limit(1))
        sandbox = db.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
        if sandbox is None and preview is not None:
            sandbox = db.get(Sandbox, preview.sandbox_id)
        if preview is None or sandbox is None or not preview.relay_port or sandbox.state != "RUNNING":
            return JSONResponse(
                status_code=502,
                content={"error_code": "UPSTREAM_UNREACHABLE", "message": "应用中继尚未建立或沙箱未运行", "request_id": _req_id(request)},
                headers={"Cache-Control": "no-store"},
            )
        relay_host = (sandbox.gateway_config or {}).get("preview_host") or get_settings().preview_backend_host
        relay_port = int(preview.relay_port)
        scheme = (endpoint.protocol or "http").lower()
        if scheme not in {"http", "https"}:
            scheme = "http"
        proto = scheme
        tls_name = endpoint.tls_server_name or ""
        guest_host = endpoint.guest_host or "127.0.0.1"
        guest_port = int(endpoint.port or 0)
        origin_scheme = urlsplit(origin_root_url(endpoint)).scheme or "http"

    raw_cookie_val = cookie_value
    ssl_ctx, sni = _ssl_context_and_sni(proto, tls_name)

    upstream_url = f"{proto}://{relay_host}:{relay_port}{path_only}" + (f"?{query}" if query else "")
    fwd_proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    fwd_headers = _build_upstream_headers(
        request.headers, host_header=host_header, forwarded_proto=fwd_proto,
        client_ip=_client_ip(request.headers, request.client.host if request.client else ""),
    )
    timeout = httpx.Timeout(connect=10.0, read=300.0, write=120.0, pool=15.0)
    client = httpx.AsyncClient(verify=ssl_ctx if ssl_ctx is not None else True, timeout=timeout, follow_redirects=False, trust_env=False)
    try:
        raw_len = request.headers.get("content-length")
        req_body: Any
        fwd_headers.pop("Content-Length", None)
        fwd_headers.pop("content-length", None)
        if raw_len is None or (raw_len.isdigit() and int(raw_len) <= 8 * 1024 * 1024):
            # 小请求与无 Content-Length 请求统一读为 bytes：避免对空 GET 发送 chunked 终止帧，
            # 上游 HTTP/1.0 服务（不解 chunked）带未读字节关连接触发 TCP RST 造成间歇 ReadError。
            req_body = await request.body()
        else:
            req_body = request.stream()
        req = client.build_request(request.method, upstream_url, headers=fwd_headers, content=req_body)
        if sni:
            req.extensions["sni_hostname"] = sni
        upstream_resp = await client.send(req, stream=True)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await client.aclose()
        tls_err = _is_tls_verify_error(exc)
        code = "UPSTREAM_TLS_UNTRUSTED" if tls_err else "UPSTREAM_UNREACHABLE"
        msg = (
            "上游 HTTPS 证书链校验失败（未受信 CA 或证书主机名/SAN 不匹配），平台拒绝静默放行"
            if tls_err else f"无法连接应用上游服务（{type(exc).__name__}）"
        )
        gw_logger.warning("gateway.request", extra={"endpoint_id": endpoint_id, "status": 502, "error_code": code})
        return JSONResponse(
            status_code=502,
            content={"error_code": code, "message": msg, "details": {}, "request_id": _req_id(request)},
            headers={"Cache-Control": "no-store"},
        )

    resp_headers_pairs: list[tuple[bytes, bytes]] = []
    has_cache_control = False
    for k, v in upstream_resp.headers.multi_items():
        lk = k.lower()
        if lk in HOP_BY_HOP_RESP:
            continue
        if lk == "location":
            v = _rewrite_location(
                v, guest_host=guest_host, guest_port=guest_port, relay_host=relay_host, relay_port=relay_port,
                scheme=origin_scheme, host_header=host_header,
            )
        if lk == "cache-control":
            has_cache_control = True
        resp_headers_pairs.append((lk.encode("latin-1"), str(v).encode("latin-1")))
    if not has_cache_control:
        resp_headers_pairs.append((b"cache-control", b"private, no-store"))
    resp_headers_pairs.append((b"vary", b"Cookie"))

    duration_ms_holder: list[int] = [0]

    async def body_gen():
        try:
            aiter = upstream_resp.aiter_raw().__aiter__()
            watch_task = asyncio.create_task(_watch_session_revocation(raw_cookie_val, endpoint_id))
            try:
                while True:
                    next_task = asyncio.create_task(aiter.__anext__())
                    done, _pending = await asyncio.wait({next_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
                    if watch_task in done and not next_task.done():
                        next_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                            await next_task
                        break
                    if watch_task in done and next_task.done():
                        watch_task = asyncio.create_task(_watch_session_revocation(raw_cookie_val, endpoint_id))
                    try:
                        chunk = next_task.result()
                    except StopAsyncIteration:
                        break
                    if chunk:
                        yield chunk
            finally:
                if not watch_task.done():
                    watch_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await watch_task
        finally:
            with contextlib.suppress(Exception):
                await upstream_resp.aclose()
            with contextlib.suppress(Exception):
                await client.aclose()
            duration_ms_holder[0] = int((time.monotonic() - started) * 1000)
            gw_logger.info(
                "gateway.request",
                extra={"endpoint_id": endpoint_id, "method": request.method, "status": upstream_resp.status_code,
                       "duration_ms": duration_ms_holder[0], "status_label": f"HTTP_{upstream_resp.status_code}"},
            )

    response = StreamingResponse(body_gen(), status_code=upstream_resp.status_code, media_type=None)
    response.raw_headers = resp_headers_pairs
    return response


async def _watch_session_revocation(cookie_value: str, endpoint_id: int) -> None:
    while True:
        await asyncio.sleep(1.2)
        valid = await asyncio.to_thread(check_session_still_valid, cookie_value, endpoint_id)
        if not valid:
            return


def _session_cookie_value_from_header(cookie_header: str) -> str:
    from app.workbench.access_session import _parse_cookie_value

    return _parse_cookie_value(cookie_header, SESSION_COOKIE_NAME)


@router.api_route("/__app_proxy", methods=HTTP_METHODS)
async def app_proxy_root(request: Request) -> Any:
    return await _proxy_http(request)


@router.api_route("/__app_proxy/{sub_path:path}", methods=HTTP_METHODS)
async def app_proxy_subpath(request: Request, sub_path: str) -> Any:
    return await _proxy_http(request)


def _ws_original_path_query(websocket: WebSocket) -> tuple[str, str]:
    orig = websocket.headers.get("x-original-uri") or ""
    if orig:
        sp = urlsplit(orig)
        return (sp.path or "/"), (sp.query or "")
    path = websocket.url.path or "/"
    if path == "/__app_proxy":
        path = "/"
    elif path.startswith("/__app_proxy/"):
        path = path[len("/__app_proxy"):] or "/"
    return (path if path.startswith("/") else "/" + path), (websocket.url.query or "")


async def _proxy_websocket(websocket: WebSocket) -> None:
    host_header = websocket.headers.get("host", "")
    label = _label_from_host(host_header)
    if _legacy_host(label) or not label or not ORIGIN_KEY_RE.fullmatch(label):
        with contextlib.suppress(Exception):
            await websocket.close(code=1008, reason="invalid application origin")
        return

    cookie_header = websocket.headers.get("cookie", "")
    raw_cookie_val = _session_cookie_value_from_header(cookie_header)
    with SessionLocal() as db:
        endpoint, err = _resolve_endpoint_by_host(db, host_header)
        if endpoint is None:
            with contextlib.suppress(Exception):
                await websocket.close(code=1008, reason="origin endpoint not found")
            return
        auth_res = validate_session_cookie(
            db, cookie_header, expected_host=host_header, expected_endpoint_id=endpoint.id,
        )
        if not auth_res.ok:
            with contextlib.suppress(Exception):
                await websocket.close(code=1008, reason="session unauthorized or revoked")
            return
        preview = db.scalar(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint.id, PreviewSession.state == "ACTIVE",
        ).order_by(PreviewSession.created_at.desc()).limit(1))
        sandbox = db.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
        if preview is None or sandbox is None or not preview.relay_port or sandbox.state != "RUNNING":
            with contextlib.suppress(Exception):
                await websocket.close(code=1011, reason="upstream relay unavailable")
            return
        relay_host = (sandbox.gateway_config or {}).get("preview_host") or get_settings().preview_backend_host
        relay_port = int(preview.relay_port)
        proto = (endpoint.protocol or "http").lower()
        tls_name = endpoint.tls_server_name or ""
        endpoint_id = endpoint.id

    orig_path, orig_query = _ws_original_path_query(websocket)
    ws_scheme = "wss" if proto == "https" else "ws"
    upstream_uri = f"{ws_scheme}://{relay_host}:{relay_port}{orig_path}" + (f"?{orig_query}" if orig_query else "")
    ssl_ctx, sni = _ssl_context_and_sni(proto, tls_name)

    ws_headers: list[tuple[str, str]] = []
    for k, v in websocket.headers.items():
        lk = k.lower()
        if lk in HOP_BY_HOP_REQ or lk in INTERNAL_STRIP_REQ or lk.startswith("x-vvp-") or lk.startswith("sec-websocket"):
            continue
        if lk == "origin" or lk.startswith("x-"):
            continue
        ws_headers.append((k, v))
    ck = _filtered_cookie(cookie_header)
    if ck:
        ws_headers.append(("Cookie", ck))

    subprotocols: list[str] = []
    raw_sub = websocket.headers.get("sec-websocket-protocol") or ""
    if raw_sub:
        subprotocols = [p.strip() for p in raw_sub.split(",") if p.strip()][:10]

    connect_kwargs: dict[str, Any] = {
        "additional_headers": ws_headers,
        "subprotocols": subprotocols or None,
        "proxy": None,
        "open_timeout": 15,
        "max_size": None,
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    if ws_scheme == "wss":
        connect_kwargs["ssl"] = ssl_ctx
        connect_kwargs["server_hostname"] = sni or "127.0.0.1"

    try:
        upstream = await websockets.connect(upstream_uri, **connect_kwargs)
    except Exception as exc:
        logger.warning(f"app_proxy.ws_upstream_failed {type(exc).__name__}: {str(exc)[:300]}", extra={"error_code": "UPSTREAM_UNREACHABLE", "endpoint_id": endpoint_id})
        with contextlib.suppress(Exception):
            await websocket.close(code=1011, reason="upstream websocket connect failed")
        return

    try:
        await websocket.accept(subprotocol=upstream.subprotocol)
    except Exception:
        with contextlib.suppress(Exception):
            await upstream.close()
        return

    async def client_to_upstream() -> None:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("text") is not None:
                await upstream.send(msg["text"])
            elif msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])

    async def upstream_to_client() -> None:
        async for message in upstream:
            if isinstance(message, str):
                await websocket.send_text(message)
            else:
                await websocket.send_bytes(message)

    async def watch_revoke() -> bool:
        while True:
            await asyncio.sleep(1.2)
            valid = await asyncio.to_thread(check_session_still_valid, raw_cookie_val, endpoint_id)
            if not valid:
                return True

    tasks = [
        asyncio.create_task(client_to_upstream()),
        asyncio.create_task(upstream_to_client()),
        asyncio.create_task(watch_revoke()),
    ]
    revoked_by_policy = False
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[2] in done:
            revoked_by_policy = True
        for t in pending:
            t.cancel()
        for t in done:
            if t is not tasks[2]:
                with contextlib.suppress(Exception):
                    exc = t.exception()
                    del exc
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await upstream.close()
        with contextlib.suppress(Exception):
            await websocket.close(code=1008 if revoked_by_policy else 1000, reason="session revoked" if revoked_by_policy else "closed")


@router.websocket("/__app_proxy")
async def app_proxy_ws_root(websocket: WebSocket) -> None:
    await _proxy_websocket(websocket)


@router.websocket("/__app_proxy/{sub_path:path}")
async def app_proxy_ws_subpath(websocket: WebSocket, sub_path: str) -> None:
    await _proxy_websocket(websocket)


# --- 独立源兜底门控：仅接管应用源 Host；非应用源 Host 交还主路由表精确匹配（含运行时后注册路由） ---
class _AppOriginProxyGate:
    def __init__(self, fastapi_app: Any) -> None:
        self.fastapi_app = fastapi_app
        self.mount_route: Any = None

    @staticmethod
    def _is_app_origin_host(host: str) -> bool:
        label = _label_from_host(host)
        if ORIGIN_KEY_RE.fullmatch(label) or _legacy_host(label):
            return True
        settings = get_settings()
        domain = (settings.app_access_domain or "").strip().strip(".").lower()
        hostname = (host.split(":", 1)[0] if host else "").lower().rstrip(".")
        return bool(domain and (hostname.endswith("." + domain) or hostname == domain))

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        stype = scope.get("type")
        if stype in {"http", "websocket"}:
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            if self._is_app_origin_host(headers.get("host", "")):
                from starlette.requests import Request
                from starlette.websockets import WebSocket as StarletteWebSocket

                if stype == "http":
                    req = Request(scope, receive=receive, send=send)
                    resp = await _proxy_http(req)
                    await resp(scope, receive, send)
                else:
                    ws = StarletteWebSocket(scope, receive=receive, send=send)
                    await _proxy_websocket(ws)
                return
        await self._fallback_to_main_router(scope, receive, send)

    async def _fallback_to_main_router(self, scope: dict, receive: Any, send: Any) -> None:
        from starlette.routing import Match
        from starlette.websockets import WebSocket as StarletteWebSocket

        for route in self.fastapi_app.router.routes:
            if route is self.mount_route:
                continue
            match, child_scope = route.matches(scope)
            if match == Match.FULL:
                scope.update(child_scope)
                await route.handle(scope, receive, send)
                return
        if scope.get("type") == "websocket":
            ws = StarletteWebSocket(scope, receive=receive, send=send)
            await ws.close(code=1000)
            return
        await JSONResponse({"detail": "Not Found"}, status_code=404)(scope, receive, send)


def install_catch_all(fastapi_app: Any) -> None:
    from starlette.routing import Mount

    gate = _AppOriginProxyGate(fastapi_app)
    mount = Mount("/", app=gate, name="app_origin_proxy_gate")
    gate.mount_route = mount
    fastapi_app.router.routes.append(mount)
