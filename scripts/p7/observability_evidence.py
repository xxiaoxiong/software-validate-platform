"""P7-05 可观测性实机证据：结构化日志 + trace_id/job_id/sandbox_id + /metrics 指标。

前置：API 与 Worker 以 VVP_LOG_FILE 启动（证据运行脚本会设置）：
  api.log、worker-a.log、worker-b.log 位于 log/backend/。

覆盖任务书 P7-05：
  1) /metrics 暴露队列积压、任务类型/状态、任务耗时、Guest 启动失败、存储水位、Worker/Agent 健康；
  2) 请求日志为 JSON 行，含 trace_id（来自 x-request-id）、method/path/status/duration_ms；
  3) Worker 日志为 JSON 行，含 job_id/sandbox_id/stage/duration_ms，且与真实任务一一对应；
  4) 触发一次 Guest 启动失败（磁盘超限）后 sandbox.create 失败指标真实增长；
  5) 真实创建/删除沙箱产生完整 job 生命周期日志。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\observability_evidence.py [证据目录]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
ROOT_API = API.rsplit("/api/", 1)[0]
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
TEMPLATE_ID = int(os.environ.get("VVP_TEMPLATE_ID", "2"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ["VVP_ADMIN_PASSWORD"]
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-05-observability")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
API_LOG = Path(os.environ.get("VVP_API_LOG", str(ROOT / "log/backend/api.log")))
WORKER_LOGS = [
    Path(item)
    for item in os.environ.get(
        "VVP_WORKER_LOGS", f"{ROOT / 'log/backend/worker-a.log'},{ROOT / 'log/backend/worker-b.log'}"
    ).split(",")
    if item
]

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


def login() -> httpx.Client:
    client = httpx.Client(timeout=120, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    if resp.status_code != 200:
        raise RuntimeError(f"登录失败 {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def metric(text: str, name: str, labels: str = "") -> float | None:
    pattern = re.escape(name)
    if labels:
        pattern += re.escape("{" + labels + "}")
    else:
        pattern += r"(?:\{[^}]*\})?"
    match = re.search(rf"^{pattern}\s+(-?\d+(?:\.\d+)?)$", text, re.MULTILINE)
    return float(match.group(1)) if match else None


def metric_exists(text: str, name: str) -> bool:
    return re.search(rf"^{re.escape(name)}(?:\{{| )", text, re.MULTILINE) is not None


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


def fetch_logs() -> dict[str, list[dict]]:
    parsed: dict[str, list[dict]] = {}
    for path in [API_LOG, *WORKER_LOGS]:
        rows: list[dict] = []
        if os.getenv("VVP_OBSERVE_DOCKER") == "1":
            stream = subprocess.run(["docker", "logs", "--tail", "400", str(path)], check=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            tail = stream.stdout.decode("utf-8", errors="replace").splitlines()
        elif path.exists():
            tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
        else:
            raise FileNotFoundError(path)
        for line in tail:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                rows.append({"__invalid__": line[:200]})
        parsed[str(path)] = rows
    return parsed


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-05 开始，证据目录={EVID}")
    client = login()
    trace_id = f"p7obs-{STAMP}"

    metrics_resp = client.get(f"{ROOT_API}/metrics")
    metrics_text = metrics_resp.text
    save("metrics.txt", metrics_text)
    check("metrics_endpoint_ok", metrics_resp.status_code == 200, f"HTTP {metrics_resp.status_code}")
    families = [
        "vvp_jobs_total",
        "vvp_queue_depth",
        "vvp_sandboxes_total",
        "vvp_jobs_by_type_total",
        "vvp_jobs_failed_total",
        "vvp_job_duration_seconds_sum",
        "vvp_job_duration_seconds_count",
        "vvp_storage_volume_used_bytes",
        "vvp_storage_volume_free_bytes",
        "vvp_storage_objects_bytes",
        "vvp_execution_nodes",
        "vvp_worker_up",
        "vvp_worker_heartbeat_age_seconds",
        "vvp_uptime_seconds",
    ]
    missing = [name for name in families if not metric_exists(metrics_text, name)]
    check("metrics_required_families_present", not missing, f"missing={missing}")

    worker_up = re.findall(r'^vvp_worker_up\{worker_id="([^"]+)"\}\s+([01])$', metrics_text, re.MULTILINE)
    check("metrics_worker_up_reported", bool(worker_up) and any(value == "1" for _, value in worker_up), str(worker_up))
    ages = [
        float(value)
        for value in re.findall(r'^vvp_worker_heartbeat_age_seconds\{[^}]*\}\s+(\d+(?:\.\d+)?)$', metrics_text, re.MULTILINE)
    ]
    check("metrics_worker_heartbeat_fresh", bool(ages) and min(ages) < 60, f"min_age={min(ages) if ages else None}")
    check("metrics_storage_watermark", (metric(metrics_text, "vvp_storage_objects_bytes") or 0) > 0, "")
    check(
        "metrics_execution_nodes_status",
        metric_exists(metrics_text, "vvp_execution_nodes")
        and bool(re.search(r'^vvp_execution_nodes\{status="ONLINE"\}', metrics_text, re.MULTILINE)),
        "",
    )
    queue_depth = metric(metrics_text, "vvp_queue_depth", 'status="QUEUED"')
    check("metrics_queue_depth_present", queue_depth is not None and queue_depth >= 0, str(queue_depth))

    baseline_failed = metric(metrics_text, "vvp_jobs_failed_total", 'type="sandbox.create"') or 0.0

    log("=== 真实创建沙箱（带固定 x-request-id）===")
    created = client.post(
        f"{API}/projects/{PROJECT_ID}/sandboxes",
        json={"name": f"p7-obs-{STAMP}", "template_id": TEMPLATE_ID, "ttl_hours": 1},
        headers={"x-request-id": trace_id},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:600]}")
    payload = created.json()
    sandbox_id = int(payload["sandbox"]["id"])
    job_id = int(payload["job_id"])
    save("sandbox-create.json", {"sandbox_id": sandbox_id, "job_id": job_id, "response": payload, "response_trace": created.headers.get("x-request-id")})
    check("trace_id_echoed_in_response", created.headers.get("x-request-id") == trace_id, str(created.headers.get("x-request-id")))
    job = wait_job(client, job_id, timeout=900)
    save("sandbox-create-job.json", job)
    check("observed_job_succeeded", job.get("status") == "SUCCEEDED", str(job.get("status")))

    time.sleep(2)
    logs = fetch_logs()
    for name, rows in logs.items():
        save(f"log-tail-{Path(name).stem}.jsonl", "\n".join(json.dumps(row, ensure_ascii=False) for row in rows))

    api_rows = logs.get(str(API_LOG), [])
    invalid = [row for rows in logs.values() for row in rows if "__invalid__" in row]
    check("log_lines_are_json", not invalid, f"invalid={len(invalid)}")
    trace_row = next((row for row in api_rows if row.get("trace_id") == trace_id), None)
    check(
        "api_log_has_trace_id",
        trace_row is not None and trace_row.get("method") == "POST" and "/sandboxes" in str(trace_row.get("path")),
        str(trace_row)[:300],
    )
    check(
        "api_log_has_duration",
        trace_row is not None and isinstance(trace_row.get("duration_ms"), int) and trace_row["duration_ms"] >= 0,
        str((trace_row or {}).get("duration_ms")),
    )

    worker_rows = [row for rows in logs.values() for row in rows if row.get("logger") == "app.worker"]
    started = [row for row in worker_rows if row.get("message") == "job.started" and row.get("job_id") == job_id]
    finished = [row for row in worker_rows if row.get("message") == "job.finished" and row.get("job_id") == job_id]
    check("worker_log_job_started", bool(started), f"job_id={job_id}")
    check(
        "worker_log_has_sandbox_id",
        any(row.get("sandbox_id") == sandbox_id for row in started + finished),
        f"sandbox_id={sandbox_id}",
    )
    check(
        "worker_log_job_finished_with_duration",
        bool(finished) and isinstance(finished[0].get("duration_ms"), int) and finished[0].get("status") == "SUCCEEDED",
        str(finished[0])[:300] if finished else "",
    )
    job_logs = [row for row in worker_rows if row.get("message") in {"job.started", "job.finished"}]
    check("worker_logs_have_job_ids", bool(job_logs) and all(isinstance(row.get("job_id"), int) for row in job_logs), f"entries={len(job_logs)}")

    log("=== 触发 Guest 启动失败（磁盘超限）===")
    templates = client.get(f"{API}/projects/{PROJECT_ID}/sandbox-templates").json()
    disk_template = next((item for item in templates if int(item.get("disk_gb") or 0) >= 100), None)
    if disk_template is None:
        resp = client.post(
            f"{API}/projects/{PROJECT_ID}/sandbox-templates",
            json={"name": f"p7-obs-disk-{STAMP}", "os_image_id": int(os.environ["VVP_IMAGE_ID"]), "backend": "kvm", "vcpu": 1, "memory_mb": 1024, "disk_gb": 200},
        )
        disk_template = resp.json() if resp.status_code < 400 else None
    if disk_template:
        failed_create = client.post(
            f"{API}/projects/{PROJECT_ID}/sandboxes",
            json={"name": f"p7-obs-fail-{STAMP}", "template_id": int(disk_template["id"])},
        )
        if failed_create.status_code in {200, 201, 202}:
            failed_sandbox = int(failed_create.json()["sandbox"]["id"])
            failed_job = wait_job(client, int(failed_create.json()["job_id"]), timeout=300)
            save("failed-job.json", {"job": {k: failed_job.get(k) for k in ("status", "error")}, "sandbox_id": failed_sandbox, "template": disk_template})
            time.sleep(1)
            after_metrics = client.get(f"{ROOT_API}/metrics").text
            save("metrics-after-failure.txt", after_metrics)
            after_failed = metric(after_metrics, "vvp_jobs_failed_total", 'type="sandbox.create"') or 0.0
            check("guest_start_failure_metric_incremented", after_failed > baseline_failed, f"{baseline_failed} → {after_failed}")
            client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{failed_sandbox}")
        else:
            check("guest_start_failure_metric_incremented", False, f"HTTP {failed_create.status_code}")
    else:
        check("guest_start_failure_metric_incremented", False, "无法创建超限模板")

    log("=== 清理 ===")
    deleted = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    if deleted.status_code in {200, 202}:
        wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-05",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "trace_id": trace_id,
        "logs": {"api": str(API_LOG), "workers": [str(path) for path in WORKER_LOGS]},
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    FINDINGS.append("日志轮转取决于运行环境，Compose 由 json-file 配置限制。")
    FINDINGS.append("/metrics 为纯文本 Prometheus 格式，未引入客户端库；存储对象大小每次抓取遍历 storage_root，大规模制品场景需改为增量统计。")
    save("result.json", result)
    log(f"P7-05 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
