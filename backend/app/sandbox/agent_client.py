"""Host Agent 客户端（P4-02）。

后端不持有 libvirt 权限，只通过受限 Agent 的 HTTP-over-UnixSocket/TCP 接口执行类型化操作。
协议与 `agents/host-agent/` 实现严格对齐：只传登记值（镜像名、CPU 基线名、端口池内端口），
不传绝对路径、不传 libvirt XML、不传任意命令。
"""
from __future__ import annotations

import json
import secrets
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.errors import ApiError
from app.models import ExecutionNode


class AgentError(ApiError):
    def __init__(self, message: str, *, details: Any | None = None, status_code: int = 502) -> None:
        super().__init__("AGENT_ERROR", message, status_code=status_code, details=details)


def new_operation_id() -> str:
    return "op-" + secrets.token_hex(12)


class HostAgentClient:
    def __init__(self, node: ExecutionNode) -> None:
        self.node = node
        self.settings = get_settings()
        self.base_url, self._transport = self._build_transport(node.endpoint)

    def _build_transport(self, endpoint: str) -> tuple[str, httpx.BaseTransport | None]:
        if endpoint.startswith("unix://"):
            path = endpoint[len("unix://") :]
            return "http://agent", httpx.HTTPTransport(uds=path)
        if endpoint.startswith("tcp://"):
            # tcp://host:port 是"跨机访问 Agent"的登记写法，实际协议为 HTTP + Bearer token
            return "http://" + endpoint[len("tcp://") :].rstrip("/"), httpx.HTTPTransport()
        parsed = urlparse(endpoint)
        if parsed.scheme in {"http", "https"}:
            return endpoint.rstrip("/"), httpx.HTTPTransport()
        raise ApiError("INVALID_NODE", f"不支持的 Agent 地址: {endpoint}", status_code=400)

    @property
    def token(self) -> str:
        # 节点 Agent 的 Bearer token 由节点侧生成；平台加密后落库，此处解密使用。
        caps = self.node.capabilities or {}
        sealed = caps.get("agent_token_sealed")
        if sealed:
            from app.security import open_secret

            return open_secret(str(sealed))
        if self.node.endpoint.startswith("unix://"):
            return ""
        raise AgentError("执行节点缺少 Agent 令牌配置", status_code=409)

    def call(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        caller: str = "vvp-worker",
        operation_id: str = "",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        import time

        from app.observability import context_snapshot

        ctx = context_snapshot()
        effective_op = operation_id or str(ctx.get("operation_id") or "")[:80]
        headers = {"Content-Type": "application/json", "X-VVP-Caller": caller}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if effective_op:
            headers["X-VVP-Operation-Id"] = effective_op
        if ctx.get("trace_id"):
            headers["X-Trace-ID"] = str(ctx["trace_id"])[:64]
        transport = self._transport
        started = time.monotonic()
        project_id = ctx.get("project_id")
        try:
            with httpx.Client(transport=transport, base_url=self.base_url, timeout=timeout or self.settings.agent_timeout_seconds) as client:
                try:
                    response = client.request(method, path, json=payload, headers=headers)
                except httpx.HTTPError as exc:
                    duration_ms = int((time.monotonic() - started) * 1000)
                    self._emit_rpc_event(path, method, 0, duration_ms, effective_op, "FAILED", "AGENT_UNREACHABLE", project_id)
                    raise AgentError(f"无法连接执行节点 {self.node.name}: {exc}") from exc
        except ApiError:
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        if response.status_code >= 400:
            try:
                body = response.json()
            except json.JSONDecodeError:
                body = {"message": response.text[:500]}
            safe_body = body if isinstance(body, dict) else {"message": str(body)[:200]}
            self._emit_rpc_event(path, method, response.status_code, duration_ms, effective_op, "FAILED", str(safe_body.get("code") or safe_body.get("error_code") or "AGENT_ERROR")[:64], project_id)
            raise AgentError(
                f"Agent 操作失败: {str(safe_body.get('message', response.text[:200]))[:500]}",
                details={"status": response.status_code, "body": safe_body},
                status_code=502,
            )
        if method.upper() != "GET" or path not in {"/v1/ping", "/v1/node"}:
            self._emit_rpc_event(path, method, response.status_code, duration_ms, effective_op, "SUCCEEDED", "", project_id)
        return response.json()

    def _emit_rpc_event(self, path: str, method: str, status_code: int, duration_ms: int, operation_id: str, outcome: str, error_code: str, project_id: int | None) -> None:
        try:
            from app.diagnostics.emit import emit_event

            emit_event(
                "agent.rpc.request",
                f"执行节点 RPC {method} {path}",
                source="host-agent",
                origin="agent_rpc",
                outcome=outcome,
                severity="ERROR" if outcome == "FAILED" else "INFO",
                error_code=error_code,
                node_id=self.node.id,
                project_id=project_id,
                operation_id=operation_id,
                duration_ms=duration_ms,
                object_type="execution_node",
                object_id=str(self.node.id),
                attributes={"method": method, "rpc_path": path, "http_status": status_code},
            )
        except Exception:
            pass

    # --- 只读 -------------------------------------------------------------
    def ping(self) -> dict[str, Any]:
        return self.call("GET", "/v1/ping")

    def node_info(self) -> dict[str, Any]:
        return self.call("GET", "/v1/node")

    def capabilities(self) -> dict[str, Any]:
        return self.call("GET", "/v1/capabilities")

    def images(self) -> dict[str, Any]:
        return self.call("GET", "/v1/images")

    def verify_image(self, name: str, expected_sha256: str) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v1/images/verify",
            {"operation_id": new_operation_id(), "name": name, "expected_sha256": expected_sha256},
        )

    def list_domains(self) -> dict[str, Any]:
        return self.call("GET", "/v1/domains")

    def inspect_domain(self, name: str) -> dict[str, Any]:
        return self.call("GET", f"/v1/domains/{name}")

    def serial_tail(self, name: str, tail: int = 200) -> dict[str, Any]:
        return self.call("GET", f"/v1/domains/{name}/serial?tail={int(tail)}")

    def wait_ip(self, name: str, timeout: int = 240) -> dict[str, Any]:
        return self.call("GET", f"/v1/domains/{name}/wait-ip?timeout={int(timeout)}")

    # --- 生命周期 ---------------------------------------------------------
    def create_domain(self, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        operation_id = str(params.get("operation_id") or new_operation_id())
        payload = dict(params)
        payload["operation_id"] = operation_id
        return self.call("POST", "/v1/domains", payload, operation_id=operation_id, timeout=timeout)

    def start_domain(self, name: str, *, timeout: float | None = None) -> dict[str, Any]:
        # start 会等待 Guest 拿 IP（TCG 约 150s），必须用长超时。
        return self.call("POST", f"/v1/domains/{name}/start", timeout=timeout)

    def stop_domain(self, name: str, *, force: bool = False) -> dict[str, Any]:
        return self.call("POST", f"/v1/domains/{name}/stop?force={'true' if force else 'false'}")

    def reset_domain(self, name: str, *, timeout: float | None = None) -> dict[str, Any]:
        # reset 会重建 overlay 并等待 IP（Agent 侧最多 300s）。
        return self.call("POST", f"/v1/domains/{name}/reset", timeout=timeout)

    def revoke_domain_egress(self, name: str, sandbox_identity: str) -> dict[str, Any]:
        return self.call("POST", f"/v1/domains/{name}/revoke-egress", {"sandbox_id": sandbox_identity}, timeout=75)

    def delete_domain(self, name: str) -> dict[str, Any]:
        return self.call("DELETE", f"/v1/domains/{name}")

    # --- 快照 -------------------------------------------------------------
    def snapshot_domain(self, name: str, snapshot_name: str, description: str = "") -> dict[str, Any]:
        return self.call(
            "POST",
            f"/v1/domains/{name}/snapshot",
            {"operation_id": new_operation_id(), "snapshot_name": snapshot_name, "description": description},
        )

    def restore_domain(self, name: str, snapshot_name: str) -> dict[str, Any]:
        return self.call(
            "POST", f"/v1/domains/{name}/restore", {"operation_id": new_operation_id(), "snapshot_name": snapshot_name}
        )

    # --- 预览 relay -------------------------------------------------------
    def add_relays(self, name: str, relays: list[dict[str, int]]) -> dict[str, Any]:
        return self.call(
            "POST",
            f"/v1/domains/{name}/relays",
            {"operation_id": new_operation_id(), "add": relays, "remove_ports": []},
        )

    def remove_relays(self, name: str, host_ports: list[int], *, timeout: float | None = None) -> dict[str, Any]:
        return self.call(
            "POST",
            f"/v1/domains/{name}/relays",
            {"operation_id": new_operation_id(), "add": [], "remove_ports": host_ports},
            timeout=timeout,
        )

    def reconcile(self) -> dict[str, Any]:
        return self.call("POST", "/v1/reconcile")
