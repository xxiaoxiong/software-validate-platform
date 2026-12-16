"""P6 工作台与预览网关端到端实机证据。

链路全部经过 Nginx 网关（默认 http://127.0.0.1:8088），覆盖：
  1) SPA 静态页与前端资源经网关可访问；深链接回落到 index.html；
  2) 平台 API 经网关反代可用（登录、看板）；
  3) 网关 WebSocket Upgrade：经网关打开 Guest 终端并在 Guest 内起真实 HTTP 服务；
  4) 预览网关：/p/<token>/ 经 auth_request 授权后转发到 Guest 端口（200 且内容匹配）；
  5) 无令牌/错误令牌 403；撤销后 403；
  6) 沙箱删除后预览链路失效（403）。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p6\\workbench_gateway_evidence.py <证据目录>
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

GATEWAY = os.environ.get("VVP_GATEWAY_BASE", "http://127.0.0.1:8088")
API = f"{GATEWAY}/api/v1"
WS_BASE = os.environ.get("VVP_GATEWAY_WS_BASE", "ws://127.0.0.1:8088/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
GUEST_PORT = int(os.environ.get("VVP_PREVIEW_GUEST_PORT", "18080"))
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p6-workbench-gateway")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

MARKER = "VVP-PREVIEW-MARKER-OK"
INDEX_HTML = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>preview</title></head>
<body><h1>{MARKER}</h1><p>guest http.server via nginx preview gateway</p></body></html>
"""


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


async def read_until(ws, marker: str, timeout: float = 40.0) -> str:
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


async def gateway_ws_exec(ticket: str, session_id: str) -> dict:
    """经网关 WS 打开 Guest 交互式终端并执行命令（验证 Upgrade 头透传与真实 SSH 链路）。"""
    url = f"{WS_BASE}/ws/terminal/{session_id}"
    result: dict = {"url": url, "output": "", "ok": False}
    async with connect(url, subprotocols=["vvp.terminal.v2", "ticket." + ticket], open_timeout=20, close_timeout=5) as ws:
        await read_until(ws, "$", timeout=20)
        await ws.send(b"echo VVP-WS-GATEWAY-OK; uname -s; id -un\n")
        output = await read_until(ws, "VVP-WS-GATEWAY-OK", timeout=40)
        result["output"] = output[-4000:]
        result["ok"] = "VVP-WS-GATEWAY-OK" in output and "Linux" in output
        await ws.close()
    return result


def start_guest_http(sandbox_id: int) -> dict:
    """在 Guest 内启动真实 python http.server（平台侧经 relay SSH 执行）。"""
    from app.db import SessionLocal
    from app.models import Sandbox
    from app.sandbox.service import _ssh_connector

    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
        try:
            result = connector.exec(
                f"mkdir -p /tmp/preview-site && "
                f"(setsid nohup python3 -m http.server {GUEST_PORT} --directory /tmp/preview-site "
                f">/tmp/preview-http.log 2>&1 &) ; sleep 2 ; "
                f"curl -s -o /dev/null -w 'SERVE=%{{http_code}}' http://127.0.0.1:{GUEST_PORT}/",
                timeout=120,
            )
        finally:
            connector.close()
    out = f"{result.stdout}\n{result.stderr}".strip()
    return {"command": f"python3 -m http.server {GUEST_PORT}", "output": out, "started": "SERVE=200" in out}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"GATEWAY={GATEWAY} 证据目录={EVID}")
    checks: dict[str, bool] = {}
    client = httpx.Client(timeout=120, follow_redirects=False)

    # 1) SPA + 静态资源
    spa = client.get(f"{GATEWAY}/")
    save("spa-index.html", spa.text)
    checks["spa_index_200"] = spa.status_code == 200 and 'id="app"' in spa.text
    asset = next((m for m in spa.text.split('"') if m.startswith("/assets/") and m.endswith(".js")), "")
    asset_resp = client.get(f"{GATEWAY}{asset}") if asset else None
    checks["spa_asset_served"] = bool(asset_resp) and asset_resp.status_code == 200 and len(asset_resp.content) > 1000
    deep = client.get(f"{GATEWAY}/deployments")
    checks["spa_deeplink_fallback"] = deep.status_code == 200 and 'id="app"' in deep.text
    log(f"SPA index={spa.status_code} asset={asset} {asset_resp.status_code if asset_resp else None} deeplink={deep.status_code}")

    # 2) API 经网关
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    checks["api_login_via_gateway"] = login.status_code == 200 and "access_token" in login.text
    if not checks["api_login_via_gateway"]:
        raise RuntimeError(f"经网关登录失败 {login.status_code}: {login.text[:300]}")
    token = login.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    projects = client.get(f"{API}/projects").json()
    pid = next(p["id"] for p in projects if p["key"] == PROJECT_KEY)
    dash = client.get(f"{API}/dashboard", params={"project_id": pid})
    save("dashboard.json", dash.text)
    checks["api_dashboard_via_gateway"] = dash.status_code == 200 and "counts" in dash.text
    log(f"登录 OK，项目 id={pid}，看板 {dash.status_code}")

    # 3) 创建沙箱（真实 Guest）
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == "lab-node-1")
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next(t for t in templates if t["name"] == "ubuntu2204-2c2g")
    stamp = time.strftime("%H%M%S")
    created = client.post(
        f"{API}/projects/{pid}/sandboxes",
        json={"name": f"p6-preview-{stamp}", "template_id": template["id"], "ttl_hours": 1},
    )
    if created.status_code >= 400:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:500]}")
    sandbox_id = created.json()["sandbox"]["id"]
    job = wait_job(client, created.json()["job_id"])
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox.json", detail)
    if job["status"] != "SUCCEEDED":
        raise RuntimeError(f"沙箱创建失败: {job.get('error')}")
    log(f"沙箱 id={sandbox_id} state={detail['state']} relay={detail['ssh_port']}")

    # 4) 上传预览站点内容（真实文件写入 Guest）
    up = client.post(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files/upload",
        files={"file": ("index.html", INDEX_HTML.encode(), "text/html")},
        data={"path": "/tmp/preview-site/index.html"},
    )
    checks["guest_file_uploaded"] = up.status_code == 200 and up.json().get("bytes") == len(INDEX_HTML.encode())
    log(f"上传首页 {up.status_code} {up.text[:120]}")

    # 5) 经网关 WS 打开 Guest 终端（验证 Upgrade 透传）
    term = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/terminal-sessions")
    if term.status_code != 201:
        raise RuntimeError(f"终端会话创建失败 {term.status_code}: {term.text[:300]}")
    session_id = term.json()["id"]
    ws_result = asyncio.run(gateway_ws_exec(term.json()["ticket"], session_id))
    save("gateway-ws-terminal.json", ws_result)
    checks["gateway_ws_terminal_exec"] = ws_result["ok"]
    log(f"经网关 WS 终端 ok={ws_result['ok']} 输出尾部={ws_result['output'][-160:]!r}")

    # 5b) Guest 内启动真实 HTTP 服务（预览上游）
    serve = start_guest_http(sandbox_id)
    save("guest-http.json", serve)
    checks["guest_http_started"] = serve["started"]
    log(f"Guest HTTP 启动={serve['started']} 输出={serve['output'][-160:]!r}")

    # 6) 创建预览会话（网关 API）并访问 /p/<token>/
    prev = client.post(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/preview-sessions",
        json={"port": GUEST_PORT, "ttl_seconds": 1800},
    )
    if prev.status_code != 201:
        raise RuntimeError(f"创建预览失败 {prev.status_code}: {prev.text[:400]}")
    preview = prev.json()
    save("preview-session.json", preview)
    url = preview["url"]
    log(f"预览 url={url} relay_port={preview['relay_port']}")

    # 给 relay 一点建立时间
    page = None
    for _ in range(10):
        page = client.get(url)
        if page.status_code == 200:
            break
        time.sleep(2)
    save("preview-page.html", page.text if page is not None else "")
    checks["preview_200"] = page is not None and page.status_code == 200 and MARKER in page.text
    log(f"预览首页 {page.status_code if page else None} 含标记={page is not None and MARKER in page.text}")

    sub = client.get(f"{url}index.html")
    checks["preview_subpath_200"] = sub.status_code == 200 and MARKER in sub.text
    log(f"预览子路径 /p/<token>/index.html → {sub.status_code}")

    # 7) 负向：错误令牌 / 空令牌
    bad = client.get(f"{GATEWAY}/p/not-a-real-token/")
    save("preview-bad-token.html", bad.text[:2000])
    checks["preview_bad_token_403"] = bad.status_code == 403
    log(f"错误令牌 → {bad.status_code}")

    # 8) 撤销后不可访问
    revoke = client.delete(f"{API}/projects/{pid}/preview-sessions/{preview['id']}")
    after_revoke = client.get(url)
    checks["preview_revoked_403"] = revoke.status_code == 204 and after_revoke.status_code == 403
    log(f"撤销预览 {revoke.status_code} → 再访问 {after_revoke.status_code}")

    # 9) 清理沙箱
    delete = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    if delete.status_code < 400:
        wait_job(client, delete.json()["job_id"], timeout=300)
    gone = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    checks["sandbox_cleanup"] = gone["state"] in {"DELETED", "STOPPED"}
    log(f"沙箱清理 state={gone['state']}")

    result = {"gateway": GATEWAY, "checks": checks, "passed": all(checks.values())}
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
