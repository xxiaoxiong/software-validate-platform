#!/usr/bin/env python3
"""动效性能基准同源静态+反代+持续 SSE 夹具服务（仅用于本机测试）。

- 提供 `--dist` 目录真实构建前端与 SPA fallback；
- `/version` 及非夹具 `/api/` 请求透明代理到真实 `--upstream`（默认 http://127.0.0.1:19288）；
- 基准固定夹具端点在同源直接服务：
  - POST /api/v1/projects/1/read-tickets（object_id==990001）返回测试票据（其余代理真实后端）；
  - GET  /api/v1/projects/1/deployment-runs/900001 返回固定 RUNNING run；
  - GET  /api/v1/jobs/990001/events 返回空增量（防 followEvents 干扰）；
  - GET  /api/v1/jobs/990001/stream 单 HTTP 连接持续输出 SSE `job-event`（默认 250 行/秒，实时 flush）；
  - GET  /api/v1/projects/1/diagnostics/stream 输出纯 keep-alive 注释行（不触发业务 onEvent 覆盖列表夹具）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import time
from pathlib import Path

import aiohttp
from aiohttp import web

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length"}


def make_run_body() -> bytes:
    return json.dumps({
        "id": 900001, "project_id": 1, "name": "motion-sim-run", "state": "RUNNING", "mode": "script",
        "job_id": 990001, "sandbox_id": None, "deployment_id": 77,
        "steps": [{"id": 90001, "seq": 1, "name": "compose-up", "status": "RUNNING", "kind": "shell",
                   "run_as": "vvp", "exit_code": None, "has_log": False, "duration_seconds": None}],
        "check_runs": [], "result": {}, "drift": None, "created_at": "2026-12-29T08:00:00Z",
    }).encode("utf-8")


async def proxy_request(request: web.Request) -> web.StreamResponse:
    app = request.app
    upstream = app["upstream"]
    session: aiohttp.ClientSession = app["session"]
    body = await request.read()
    url = upstream + str(request.rel_url)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    async with session.request(request.method, url, data=body if body else None, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as resp:
        raw = await resp.read()
        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in HOP_BY_HOP and k.lower() != "content-encoding"}
        # 解压已由 aiohttp 自动完成，移除 content-encoding 避免浏览器二次解压
        out_headers["Content-Type"] = resp.headers.get("Content-Type", "application/json")
        return web.Response(status=resp.status, body=raw, headers=out_headers)


async def read_tickets_handler(request: web.Request) -> web.StreamResponse:
    raw = await request.read()
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        data = {}
    if request.method == "POST" and int(data.get("object_id") or 0) == 990001:
        return web.json_response({"ticket": "motion-fixture-ticket-990001", "expires_at": "2099-01-01T00:00:00Z"})
    # 非本夹具对象走通用反代（重新读取原始 body）
    return await forward_raw(request, raw)


async def forward_raw(request: web.Request, raw: bytes) -> web.StreamResponse:
    app = request.app
    session: aiohttp.ClientSession = app["session"]
    url = app["upstream"] + str(request.rel_url)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    async with session.request(request.method, url, data=raw if raw else None, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as resp:
        body = await resp.read()
        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in HOP_BY_HOP and k.lower() != "content-encoding"}
        out_headers["Content-Type"] = resp.headers.get("Content-Type", "application/json")
        return web.Response(status=resp.status, body=body, headers=out_headers)


async def run_detail_handler(request: web.Request) -> web.StreamResponse:
    if request.method == "GET":
        return web.Response(status=200, content_type="application/json", body=make_run_body())
    return await proxy_request(request)


async def job_events_json_handler(request: web.Request) -> web.StreamResponse:
    return web.json_response({"items": [], "last_seq": 0, "job_status": "RUNNING"})


async def job_stream_handler(request: web.Request) -> web.StreamResponse:
    rate = float(request.app["stream_rate"])
    resp = web.StreamResponse(status=200, headers={
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Access-Control-Allow-Origin": "*",
    })
    await resp.prepare(request)
    seq = int(request.query.get("last_seq", "0") or "0")
    seq += 1
    started_ev = {"seq": seq, "type": "step_started", "message": "compose-up", "payload": {"step_seq": 1}}
    await resp.write(f"event: job-event\ndata: {json.dumps(started_ev)}\n\n".encode("utf-8"))
    interval = 1.0 / rate if rate > 0 else 0.004
    last_tick = time.monotonic()
    batch_lines = 0
    try:
        while not request.transport.is_closing():
            seq += 1
            txt = f"[{seq}] 容器编排确定性实时负载样本：bridge attached / mount ok / healthcheck pending / replica ready · 固定夹具行\n"
            ev = {"seq": seq, "type": "step_output", "message": "compose-up", "payload": {"step_seq": 1, "stdout": txt}}
            await resp.write(f"event: job-event\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
            batch_lines += 1
            if batch_lines >= 20:
                batch_lines = 0
                now = time.monotonic()
                expected = 20 * interval
                elapsed = now - last_tick
                last_tick = now
                if expected - elapsed > 0:
                    await asyncio.sleep(expected - elapsed)
            else:
                await asyncio.sleep(0)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        pass
    return resp


async def diagnostics_stream_keepalive_handler(request: web.Request) -> web.StreamResponse:
    resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
    await resp.prepare(request)
    try:
        for _ in range(120):
            await resp.write(b": keepalive\n\n")
            await asyncio.sleep(1.0)
            if request.transport.is_closing():
                break
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        pass
    return resp


async def static_handler(request: web.Request) -> web.StreamResponse:
    dist: Path = request.app["dist"]
    rel = request.path.lstrip("/")
    target = (dist / rel).resolve() if rel else (dist / "index.html")
    if not str(target).startswith(str(dist.resolve())) or not target.is_file():
        target = dist / "index.html"
    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    if target.suffix == ".js":
        ctype = "application/javascript"
    cache = "no-store" if target.name in ("index.html", "build-stamp.json") else "public, max-age=3600"
    return web.FileResponse(target, headers={"Content-Type": ctype, "Cache-Control": cache})


async def version_handler(request: web.Request) -> web.StreamResponse:
    return await proxy_request(request)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--dist", required=True)
    ap.add_argument("--upstream", default="http://127.0.0.1:19288")
    ap.add_argument("--stream-rate", type=float, default=250.0)
    args = ap.parse_args()

    app = web.Application(client_max_size=1024 * 1024 * 1024)
    app["dist"] = Path(args.dist).resolve()
    app["upstream"] = args.upstream.rstrip("/")
    app["stream_rate"] = args.stream_rate

    async def on_startup(a):
        a["session"] = aiohttp.ClientSession()

    async def on_cleanup(a):
        await a["session"].close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    app.router.add_route("*", "/version", version_handler)
    app.router.add_route("*", "/api/v1/projects/1/read-tickets", read_tickets_handler)
    app.router.add_route("*", "/api/v1/projects/1/deployment-runs/900001", run_detail_handler)
    app.router.add_route("*", "/api/v1/jobs/990001/events", job_events_json_handler)
    app.router.add_route("*", "/api/v1/jobs/990001/stream", job_stream_handler)
    app.router.add_route("*", "/api/v1/projects/1/diagnostics/stream", diagnostics_stream_keepalive_handler)
    app.router.add_route("*", "/api/{tail:.*}", proxy_request)
    app.router.add_get("/{tail:.*}", static_handler)

    print(f"motion proxy on 127.0.0.1:{args.port} serving {app['dist']} -> {app['upstream']}", flush=True)
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
