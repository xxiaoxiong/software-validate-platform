"""P4-09 WebSocket 终端实机联调（前端未建时先用真实 WS 客户端验证）。

链路：API WebSocket → paramiko SSH（relay 端口）→ Guest shell；同时验证无令牌/错令牌被拒绝。

用法（backend 目录下）：..\\.venv\\Scripts\\python.exe ..\\scripts\\p4\\terminal_ws_evidence.py <证据目录>
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
WS_BASE = os.environ.get("VVP_WS_BASE", "ws://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p4-09-terminal-ws")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


async def read_until(ws, marker: str, timeout: float = 30.0) -> str:
    buffer = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            chunk = await asyncio.wait_for(ws.recv(), timeout=max(1.0, deadline - time.time()))
        except asyncio.TimeoutError:
            break
        buffer += chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")
        if marker in buffer:
            break
    return buffer


async def terminal_roundtrip(ticket: str, session_id: str) -> dict:
    url = f"{WS_BASE}/ws/terminal/{session_id}"
    result: dict = {"url": url, "marker_seen": False, "output": "", "close_code": None}
    async with connect(url, subprotocols=["vvp.terminal.v2", "ticket." + ticket], open_timeout=20, close_timeout=5) as ws:
        banner = await read_until(ws, "$", timeout=20)
        await ws.send(b"echo VVP-WS-MARKER-OK; id -un; uname -s\n")
        output = banner + await read_until(ws, "VVP-WS-MARKER-OK", timeout=30)
        result["marker_seen"] = "VVP-WS-MARKER-OK" in output
        result["output"] = output[-4000:]
        await ws.close()
        result["close_code"] = ws.close_code
    return result


async def denied_without_token(session_id: str) -> dict:
    url = f"{WS_BASE}/ws/terminal/{session_id}?token=invalid-token"
    record: dict = {"handshake": "", "close_code": None}
    try:
        async with connect(url, open_timeout=20) as ws:
            record["handshake"] = "accepted"
            try:
                await asyncio.wait_for(ws.recv(), timeout=5)
            except ConnectionClosed as exc:
                record["close_code"] = exc.code
            record["close_code"] = record["close_code"] or ws.close_code
    except Exception as exc:  # 握手阶段被拒绝也属于预期
        record["handshake"] = f"rejected: {type(exc).__name__}: {exc}"
    return record


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} WS={WS_BASE} 证据目录={EVID}")
    client = httpx.Client(timeout=120)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    token = login.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == "lab-node-1")
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next(i for i in images if i["name"] == "ubuntu-22.04-amd64" and i["verified"])
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next(t for t in templates if t["name"] == "ubuntu2204-2c2g")
    log(f"项目 id={pid} 镜像 {image['name']} 模板 {template['name']}")

    stamp = time.strftime("%H%M%S")
    created = client.post(
        f"{API}/projects/{pid}/sandboxes", json={"name": f"ws-term-{stamp}", "template_id": template["id"], "ttl_hours": 1}
    )
    if created.status_code >= 400:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:400]}")
    sandbox_id = created.json()["sandbox"]["id"]
    job = wait_job(client, created.json()["job_id"])
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox.json", detail)
    log(f"沙箱 id={sandbox_id} job={job['status']} state={detail['state']} relay={detail['ssh_port']}")
    if job["status"] != "SUCCEEDED":
        raise RuntimeError(f"沙箱创建失败: {job.get('error')}")

    session = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/terminal-sessions")
    if session.status_code != 201:
        raise RuntimeError(f"创建终端会话失败 {session.status_code}: {session.text[:400]}")
    session_id = session.json()["id"]
    save("terminal-session.json", {key: value for key, value in session.json().items() if key != "ticket"})
    log(f"终端会话 id={session_id}")

    roundtrip = asyncio.run(terminal_roundtrip(session.json()["ticket"], session_id))
    save("ws-roundtrip.json", roundtrip)
    log(f"WS 输出含标记={roundtrip['marker_seen']} close={roundtrip['close_code']} 输出片段={roundtrip['output'][-200:]!r}")

    denied = asyncio.run(denied_without_token(session_id))
    save("ws-denied.json", denied)
    log(f"错误令牌连接：handshake={denied['handshake']} close={denied['close_code']}")

    after = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("terminal-session-after.json", {"session": session_id, "sandbox_state": after["state"]})

    delete = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    if delete.status_code < 400:
        wait_job(client, delete.json()["job_id"], timeout=300)

    checks = {
        "ws_command_executed": roundtrip["marker_seen"],
        "ws_closed_cleanly": roundtrip["close_code"] in (1000, 1005, None),
        "ws_rejects_bad_token": str(denied["close_code"]) == "4401" or "rejected" in denied["handshake"],
    }
    result = {"checks": checks, "passed": all(checks.values())}
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
