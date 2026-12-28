"""Host Agent 受限内存 RPC 摘要拉取客户端（G10/D44）。

只调用固定路由 `GET /v1/logs/summary`，绝不传文件路径、journalctl 单元或 shell 命令。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.errors import ApiError
from app.models import ExecutionNode
from app.redaction import redact_text, redact_value
from app.sandbox.agent_client import HostAgentClient


def _build_transport(endpoint: str) -> tuple[str, httpx.BaseTransport]:
    if endpoint.startswith("unix://"):
        return "http://agent", httpx.HTTPTransport(uds=endpoint[len("unix://"):])
    if endpoint.startswith("tcp://"):
        return "http://" + endpoint[len("tcp://"):].rstrip("/"), httpx.HTTPTransport()
    parsed = urlparse(endpoint)
    if parsed.scheme in {"http", "https"}:
        return endpoint.rstrip("/"), httpx.HTTPTransport()
    raise ApiError("INVALID_NODE", f"不支持的 Agent 地址: {endpoint}", status_code=400)


def fetch_agent_log_summary(
    node: ExecutionNode,
    since_id: int = 0,
    limit: int = 100,
    timeout: float = 5.0,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """拉取 Agent 自身内存摘要；默认失败返回 available=False 结构供覆盖统计记录而不阻断主流程。"""
    limit = max(1, min(200, int(limit or 100)))
    since_id = max(0, int(since_id or 0))
    try:
        client = HostAgentClient(node)
        token = client.token
    except ApiError as exc:
        if strict:
            raise
        return {"available": False, "node_id": node.id, "error_code": exc.error_code, "message": redact_text(str(exc), max_length=300)}
    try:
        base_url, transport = _build_transport(node.endpoint)
        headers = {
            "X-VVP-Caller": "vvp-backend",
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with httpx.Client(transport=transport, base_url=base_url, timeout=timeout) as http_client:
            resp = http_client.get("/v1/logs/summary", params={"since_id": since_id, "limit": limit}, headers=headers)
        if resp.status_code >= 400:
            code = f"AGENT_HTTP_{resp.status_code}"
            try:
                body = resp.json()
                code = str(body.get("code") or body.get("error_code") or code)[:64]
            except ValueError:
                pass
            if strict:
                raise ApiError(code, "Host Agent 摘要拉取被拒绝", status_code=502, details={"status": resp.status_code})
            return {"available": False, "node_id": node.id, "error_code": code, "http_status": resp.status_code}
        body = resp.json()
        if not isinstance(body, dict) or not isinstance(body.get("entries"), list):
            raise ValueError("unexpected payload")
        clean = redact_value(body)
        clean["available"] = True
        clean["node_id"] = node.id
        return clean
    except (httpx.HTTPError, ValueError, OSError, ApiError) as exc:
        code = getattr(exc, "error_code", "") or "AGENT_SUMMARY_UNAVAILABLE"
        msg = redact_text(str(exc), max_length=300)
        if strict:
            if isinstance(exc, ApiError):
                raise
            raise ApiError("LOG_SOURCE_UNAVAILABLE", f"Host Agent 摘要不可用: {msg}", status_code=503) from exc
        return {"available": False, "node_id": node.id, "error_code": code, "message": msg}
