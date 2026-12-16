"""P1-06 资源预留并发准入 + P1-07 SSE 事件流实机证据。

并发：两个 Worker 同时领取沙箱创建任务，准入必须保证节点资源不被超额预留（宁可拒绝，不可超卖）。
SSE ：真实 HTTP 事件流消费（text/event-stream），校验事件序号单调、终态收到 end、错误令牌被拒绝。

用法（backend 目录下）：..\\.venv\\Scripts\\python.exe ..\\scripts\\p1\\reservation_sse_evidence.py <证据目录>
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p1-06-reserve-sse")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

CONCURRENCY = 4
STRESS_TEMPLATE = {"name": "stress-2c3g", "backend": "kvm", "vcpu": 2, "memory_mb": 3000, "disk_gb": 8}


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def login(client: httpx.Client) -> tuple[str, int]:
    resp = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    resp.raise_for_status()
    token = resp.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    return token, pid


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def consume_sse(token: str, job_id: int, timeout: float = 90) -> dict:
    events: list[dict] = []
    end_event: dict | None = None
    url = f"{API}/jobs/{job_id}/stream"
    deadline = time.time() + timeout
    with httpx.Client(timeout=None) as client:
        with client.stream("GET", url, headers={"Authorization": f"Bearer {token}"}) as resp:
            if resp.status_code != 200:
                return {"status": resp.status_code, "events": [], "end": None}
            buffer = ""
            for chunk in resp.iter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    name, data = "message", ""
                    for line in block.splitlines():
                        if line.startswith("event: "):
                            name = line[7:].strip()
                        elif line.startswith("data: "):
                            data += line[6:]
                    if name == "job-event" and data:
                        events.append(json.loads(data))
                    elif name == "end":
                        end_event = json.loads(data) if data else {}
                        return {"status": 200, "events": events, "end": end_event}
                if time.time() > deadline:
                    break
    return {"status": 200, "events": events, "end": end_event}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} 证据目录={EVID}")
    client = httpx.Client(timeout=180)
    token, pid = login(client)
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == "lab-node-1")
    node = client.post(f"{API}/execution-nodes/{node['id']}/sync").json()
    limits = node["capabilities"].get("limits", {})
    max_vcpu = int(limits.get("max_vcpu") or 0)
    max_mem = int(limits.get("max_memory_mb") or 0)
    save("node-limits.json", {"max_vcpu": max_vcpu, "max_memory_mb": max_mem})
    log(f"节点限额 max_vcpu={max_vcpu} max_memory_mb={max_mem}")

    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next(i for i in images if i["name"] == "ubuntu-22.04-amd64" and i["verified"])
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    stress = next((t for t in templates if t["name"] == STRESS_TEMPLATE["name"]), None)
    if stress is None:
        stress = client.post(
            f"{API}/projects/{pid}/sandbox-templates",
            json={
                **STRESS_TEMPLATE,
                "os_image_id": image["id"],
                "cpu_features": {"arch": "x86_64", "features": []},
                "network": {"mode": "isolated"},
                "init": {"packages": []},
                "tags": ["stress"],
            },
        ).json()
        log(f"创建压测模板 id={stress['id']} vcpu={stress['vcpu']} mem={stress['memory_mb']}")
    else:
        log(f"复用压测模板 id={stress['id']}")

    allowed = max(1, max_mem // stress["memory_mb"])
    stamp = time.strftime("%H%M%S")
    reqs = [
        {"name": f"reserve-{stamp}-{i}", "template_id": stress["id"], "ttl_hours": 1} for i in range(CONCURRENCY)
    ]
    created: list[dict] = []

    def submit(payload: dict) -> dict:
        with httpx.Client(timeout=60) as local:
            local.headers.update({"Authorization": f"Bearer {token}"})
            resp = local.post(f"{API}/projects/{pid}/sandboxes", json=payload)
            body = resp.json() if resp.content else {}
            return {"status": resp.status_code, "body": body, "name": payload["name"]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        futures = [pool.submit(submit, payload) for payload in reqs]
        created = [f.result() for f in futures]
    save("concurrent-create.json", created)
    log(f"并发提交 {CONCURRENCY} 个创建请求，HTTP 状态={[c['status'] for c in created]}")

    jobs: dict[int, dict] = {}
    for item in created:
        if item["status"] != 202:
            continue
        job_id = item["body"]["job_id"]
        jobs[job_id] = wait_job(client, job_id)
    save("jobs.json", jobs)
    statuses = {jid: job["status"] for jid, job in jobs.items()}
    log(f"Job 终态={statuses}")

    sandboxes = client.get(f"{API}/projects/{pid}/sandboxes", params={"page_size": 50}).json()["items"]
    mine = [s for s in sandboxes if s["name"].startswith(f"reserve-{stamp}-")]
    save("sandboxes.json", mine)
    running = [s for s in mine if s["state"] == "RUNNING"]
    resources = client.get(f"{API}/projects/{pid}/resources").json()
    reserved = next((r for r in resources["reservations"] if r["state"] == "RESERVED"), {"vcpu": 0, "memory_mb": 0, "count": 0})
    save("resources.json", resources)
    log(
        f"本批：RUNNING={len(running)} 预留合计 vcpu={reserved['vcpu']} mem={reserved['memory_mb']} "
        f"（限额 {max_vcpu}/{max_mem}，按内存最多允许 {allowed} 个）"
    )

    capacity_failed = [
        job for job in jobs.values() if job["status"] == "FAILED" and str((job.get("error") or {}).get("error_code")) == "CAPACITY_EXCEEDED"
    ]
    overcommit = reserved["vcpu"] > max_vcpu or reserved["memory_mb"] > max_mem
    # 清理本批成功创建的沙箱（每个 Job 对应一个沙箱，按名称匹配）
    cleanup = []
    for sbx in running:
        resp = client.delete(f"{API}/projects/{pid}/sandboxes/{sbx['id']}")
        if resp.status_code < 400:
            cleanup.append(wait_job(client, resp.json()["job_id"], timeout=300)["status"])
    save("cleanup.json", cleanup)
    log(f"清理结果={cleanup}")

    # ---- SSE 事件流 -------------------------------------------------------
    reap = client.post(f"{API}/system/reap")
    reap.raise_for_status()
    reap_job_id = reap.json()["job_id"]
    stream = consume_sse(token, reap_job_id, timeout=120)
    save("sse-stream.json", stream)
    seqs = [e["seq"] for e in stream["events"]]
    log(f"SSE 事件数={len(seqs)} seq={seqs} end={stream['end']}")

    bad = httpx.get(f"{API}/jobs/{reap_job_id}/stream", params={"token": "broken"}, timeout=30)
    save("sse-bad-token.json", {"status": bad.status_code, "body": bad.text[:300]})
    log(f"错误令牌 SSE -> {bad.status_code}")

    checks = {
        "concurrent_requests_accepted": all(c["status"] == 202 for c in created),
        "reservations_within_limits": not overcommit,
        "admission_limited_to_capacity": len(running) <= allowed,
        "excess_rejected_with_capacity_error": len(capacity_failed) >= max(0, len(jobs) - allowed),
        "cleanup_all_deleted": cleanup and all(s == "SUCCEEDED" for s in cleanup),
        "sse_stream_received_events": len(stream["events"]) >= 1,
        "sse_seq_monotonic": seqs == sorted(seqs) and len(seqs) == len(set(seqs)),
        "sse_end_event_received": stream["end"] is not None and stream["end"].get("status") in {
            "SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT", "NEEDS_MANUAL_RECOVERY"
        },
        "sse_rejects_bad_token": bad.status_code in (401, 403),
    }
    result = {
        "checks": checks,
        "passed": all(checks.values()),
        "detail": {
            "max_vcpu": max_vcpu,
            "max_memory_mb": max_mem,
            "allowed_by_memory": allowed,
            "running": len(running),
            "reserved": reserved,
            "job_statuses": statuses,
        },
    }
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
