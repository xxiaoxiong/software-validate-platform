"""P7-04 资源与并发实测（1/2/4 并发创建 + 限额拒绝）。

真实并发创建 KVM Guest，记录每个任务耗时、整体墙钟时间、节点内存峰值、
数据库预留合计是否超限，并测试 8vCPU/8192MiB 配额下的拒绝路径。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\concurrency_capacity.py [证据目录]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ["VVP_ADMIN_PASSWORD"]
NODE_ID = int(os.environ.get("VVP_NODE_ID", "2"))
CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-04-concurrency")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def sh(cmd: list[str], timeout: int = 120) -> dict[str, Any]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except subprocess.TimeoutExpired:
        return {"code": -1, "stdout": "", "stderr": "timeout"}


def login() -> httpx.Client:
    client = httpx.Client(timeout=120, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    if resp.status_code != 200:
        raise RuntimeError(f"登录失败 {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def node_stats() -> dict[str, Any]:
    """节点容器内存/CPU 与域数量（真实 Docker 统计，非估算）。"""
    stats = sh(["docker", "stats", CONTAINER, "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}"])
    usage, cpu = (stats["stdout"].strip().split("|") + [""])[:2] if stats["stdout"] else ("", "")
    domains = sh(["docker", "exec", CONTAINER, "bash", "-lc", "virsh list --all --name | grep -c . || true"])
    return {
        "mem_usage": usage.strip(),
        "cpu_percent": cpu.strip(),
        "domain_count": int(domains["stdout"].strip() or 0) if domains["stdout"].strip().isdigit() else None,
    }


def mem_to_mib(text: str) -> float:
    match = re.match(r"([\d.]+)\s*([KMGT]?i?B)", text.strip(), re.IGNORECASE)
    if not match:
        return -1.0
    value = float(match.group(1))
    unit = match.group(2).lower()
    factors = {"b": 1 / 1048576, "kb": 1 / 1024, "kib": 1 / 1024, "mb": 1, "mib": 1, "gb": 1024, "gib": 1024, "tb": 1048576, "tib": 1048576}
    return value * factors.get(unit, 1)


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        resp = client.get(f"{API}/jobs/{job_id}")
        if resp.status_code == 200:
            job = resp.json()
            if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
                return job
        time.sleep(2)
    return job


def create_template(client: httpx.Client, vcpu: int, memory_mb: int, disk_gb: int, label: str) -> int:
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/sandbox-templates",
        json={
            "name": f"p7-conc-{label}-{STAMP}",
            "os_image_id": int(os.environ["VVP_IMAGE_ID"]),
            "backend": "kvm",
            "vcpu": vcpu,
            "memory_mb": memory_mb,
            "disk_gb": disk_gb,
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"创建模板失败 {resp.status_code}: {resp.text[:400]}")
    return int(resp.json()["id"])


def delete_sandbox(client: httpx.Client, sandbox_id: int) -> str:
    resp = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    if resp.status_code not in {200, 202}:
        return f"HTTP_{resp.status_code}"
    job = wait_job(client, int(resp.json().get("job_id") or 0), timeout=300)
    state = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json().get("state")
    return f"{job.get('status')}/{state}"


def run_round(client: httpx.Client, template_id: int, concurrency: int) -> dict[str, Any]:
    log(f"=== 并发 {concurrency}：提交 {concurrency} 个创建任务 ===")
    baseline = node_stats()
    started = time.time()
    submitted: list[dict[str, Any]] = []
    for index in range(concurrency):
        resp = client.post(
            f"{API}/projects/{PROJECT_ID}/sandboxes",
            json={"name": f"p7-conc{concurrency}-{index}-{STAMP}", "template_id": template_id, "ttl_hours": 1},
        )
        payload = resp.json() if resp.status_code < 400 else {}
        submitted.append(
            {
                "index": index,
                "http_status": resp.status_code,
                "sandbox_id": payload.get("sandbox", {}).get("id"),
                "job_id": payload.get("job_id"),
                "error": None if resp.status_code < 400 else payload,
            }
        )
    peak_mib = mem_to_mib(baseline["mem_usage"])
    jobs: list[dict[str, Any]] = []
    for item in submitted:
        if not item["job_id"]:
            continue
        job = wait_job(client, int(item["job_id"]), timeout=1200)
        jobs.append(job)
        stats = node_stats()
        peak_mib = max(peak_mib, mem_to_mib(stats["mem_usage"]))
    wall = time.time() - started
    created = [
        item
        for item in submitted
        if item["job_id"] and any(j["id"] == item["job_id"] and j["status"] == "SUCCEEDED" for j in jobs)
    ]
    durations = []
    for job in jobs:
        if job.get("started_at") and job.get("finished_at"):
            try:
                began = datetime.fromisoformat(str(job["started_at"]).replace("Z", "+00:00"))
                ended = datetime.fromisoformat(str(job["finished_at"]).replace("Z", "+00:00"))
                durations.append(round((ended - began).total_seconds(), 1))
            except ValueError:
                pass
    state_after = node_stats()
    resources = client.get(f"{API}/projects/{PROJECT_ID}/resources").json()
    result = {
        "concurrency": concurrency,
        "template_id": template_id,
        "baseline": baseline,
        "after": state_after,
        "wall_seconds": round(wall, 1),
        "job_durations_seconds": durations,
        "peak_mem_mib": round(peak_mib, 1) if peak_mib > 0 else None,
        "submitted": submitted,
        "jobs": [{k: job.get(k) for k in ("id", "status", "attempts", "error")} for job in jobs],
        "created_count": len(created),
        "resources": resources,
    }
    save(f"round-{concurrency}.json", result)
    log(
        f"并发 {concurrency}：成功 {len(created)}/{concurrency}，墙钟 {result['wall_seconds']}s，"
        f"单任务 {durations}s，峰值内存 {result['peak_mem_mib']}MiB，域数 {state_after['domain_count']}"
    )
    check(f"concurrency_{concurrency}_all_succeeded", len(created) == concurrency and all(j["status"] == "SUCCEEDED" for j in jobs))
    check(
        f"concurrency_{concurrency}_domains_present",
        state_after["domain_count"] is not None and state_after["domain_count"] >= concurrency,
        str(state_after["domain_count"]),
    )
    # 清理
    for item in created:
        outcome = delete_sandbox(client, int(item["sandbox_id"]))
        item["delete_outcome"] = outcome
    cleaned = node_stats()
    result["cleanup"] = {"after": cleaned, "sandbox_delete": [item.get("delete_outcome") for item in created]}
    save(f"round-{concurrency}.json", result)
    check(
        f"concurrency_{concurrency}_cleanup",
        all(str(item.get("delete_outcome", "")).endswith("DELETED") for item in created),
        str(result["cleanup"]["sandbox_delete"]),
    )
    return result


def run_quota_rejection(client: httpx.Client, template_id: int) -> None:
    log("=== 限额拒绝：2vCPU/2048MiB × 5（配额 8vCPU/8192MiB）===")
    submitted = []
    for index in range(5):
        resp = client.post(
            f"{API}/projects/{PROJECT_ID}/sandboxes",
            json={"name": f"p7-quota-{index}-{STAMP}", "template_id": template_id, "ttl_hours": 1},
        )
        payload = resp.json() if resp.status_code < 400 else {}
        submitted.append(
            {
                "index": index,
                "http_status": resp.status_code,
                "sandbox_id": payload.get("sandbox", {}).get("id"),
                "job_id": payload.get("job_id"),
                "error": None if resp.status_code < 400 else payload,
            }
        )
    rejected = [item for item in submitted if item["http_status"] == 409]
    accepted = [item for item in submitted if item["job_id"]]
    jobs = [wait_job(client, int(item["job_id"]), timeout=1200) for item in accepted]
    failed_capacity = [
        job for job in jobs if job.get("status") == "FAILED" and "CAPACITY_EXCEEDED" in json.dumps(job.get("error") or {}, ensure_ascii=False)
    ]
    save(
        "quota-rejection.json",
        {
            "submitted": submitted,
            "jobs": [{k: j.get(k) for k in ("id", "status", "error")} for j in jobs],
            "http_rejected": len(rejected),
            "job_rejected": len(failed_capacity),
        },
    )
    check("quota_rejection_happens", bool(rejected or failed_capacity), f"http={len(rejected)} job={len(failed_capacity)}")
    check(
        "quota_rejection_reason",
        all("CAPACITY" in json.dumps(item["error"], ensure_ascii=False) for item in rejected)
        and all("CAPACITY_EXCEEDED" in json.dumps(job.get("error") or {}, ensure_ascii=False) for job in failed_capacity)
        and bool(rejected or failed_capacity),
        str([job.get("error", {}).get("message") for job in failed_capacity])[:300],
    )
    succeeded = [job for job in jobs if job["status"] == "SUCCEEDED"]
    check("quota_admits_within_limit", len(succeeded) <= 4, f"succeeded={len(succeeded)}")
    for item in accepted:
        if item["sandbox_id"]:
            cleanup = delete_sandbox(client, int(item["sandbox_id"]))
            item["delete_outcome"] = cleanup
    save(
        "quota-rejection.json",
        {
            "submitted": submitted,
            "jobs": [{k: j.get(k) for k in ("id", "status", "error")} for j in jobs],
            "http_rejected": len(rejected),
            "job_rejected": len(failed_capacity),
        },
    )


def main() -> int:
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-04 开始，证据目录={EVID}")
    client = login()
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["id"] == NODE_ID)
    note = json.dumps(node.get("capabilities") or {}, ensure_ascii=False)
    limit_match = re.search(r'"max_domains":\s*(\d+)', note)
    save("node.json", {k: v for k, v in node.items() if k != "capabilities"} | {"max_domains": limit_match.group(1) if limit_match else None})

    template_1c1g = create_template(client, 1, 1024, 8, "1c1g")
    template_2c2g = create_template(client, 2, 2048, 8, "2c2g")
    save("templates.json", {"1c1g": template_1c1g, "2c2g": template_2c2g})

    try:
        only = [item.strip() for item in os.environ.get("VVP_P7_ONLY", "").split(",") if item.strip()]
        rounds = [("round_1", lambda: run_round(client, template_1c1g, 1)), ("round_2", lambda: run_round(client, template_1c1g, 2)), ("round_4", lambda: run_round(client, template_1c1g, 4)), ("quota", lambda: run_quota_rejection(client, template_2c2g))]
        for name, fn in rounds:
            if only and name not in only:
                continue
            fn()
    finally:
        after = node_stats()
        save("final-state.json", {"node": after})

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-04",
        "status": "PASS" if total and not only and passed == total else "FAIL",
        "started_at": started, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {"node": "本轮指定的 Linux 容器节点", "container": CONTAINER},
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    FINDINGS.append("ARM64 TCG 并发未测：单实例启动见 P0-04，并发 TCG 在共享开发机风险高，标记 BLOCKED。")
    FINDINGS.append("节点内存峰值取 docker stats 采样（每任务完成时采样一次），不是秒级监控峰值；生产环境应以 Prometheus 采集。")
    save("result.json", result)
    log(f"P7-04 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
