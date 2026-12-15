"""P7 稳定性观测（soak）：按固定间隔采样健康、队列、Worker 心跳、存储与容器重启次数。

用途：目标 Linux 服务器上线前做 ≥24h 稳态观测；本机用短时（默认 10 分钟）跑同一条链路验证脚本，
并留下可复跑的时间线。默认只读 API 与 `/metrics`，不创建/删除沙箱，避免影响现网数据。

用法（仓库根目录）：
  ..\\.venv\\Scripts\\python.exe scripts\\p7\\soak_evidence.py
可选环境变量：
  VVP_SOAK_SECONDS（默认 600）、VVP_SOAK_INTERVAL_SECONDS（默认 15）
  VVP_API_BASE（默认 http://127.0.0.1:8000）
  VVP_SOAK_WORKERS（可选，逗号分隔的期望 worker_id，如 worker-a,worker-b；不设则要求至少 1 个在线）
  VVP_SOAK_CONTAINERS（可选，逗号分隔的容器名，默认 vvp-pg,vvp-workbench,vvp-lab-node；不存在则跳过）
  VVP_SOAK_EVID（证据目录，默认 artifacts/test-evidence/p7-soak）
  VVP_SOAK_USER / VVP_SOAK_PASSWORD（默认 admin / 读取 VVP_ADMIN_PASSWORD）
"""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
EVID = Path(os.environ.get("VVP_SOAK_EVID", str(ROOT / "artifacts/test-evidence/p7-soak")))
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
SAMPLES = EVID / "samples.jsonl"

API_BASE = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000").rstrip("/")
API = API_BASE + "/api/v1"
DURATION = float(os.environ.get("VVP_SOAK_SECONDS", "600"))
INTERVAL = float(os.environ.get("VVP_SOAK_INTERVAL_SECONDS", "15"))
EXPECTED_WORKERS = [w.strip() for w in os.environ.get("VVP_SOAK_WORKERS", "").split(",") if w.strip()]
CONTAINERS_ENV = os.environ.get("VVP_SOAK_CONTAINERS", "").strip()
CONTAINERS = [c.strip() for c in (CONTAINERS_ENV or "vvp-pg,vvp-workbench,vvp-lab-node").split(",") if c.strip()]
USERNAME = os.environ.get("VVP_SOAK_USER", "admin")
PASSWORD = os.environ.get("VVP_SOAK_PASSWORD", os.environ["VVP_ADMIN_PASSWORD"])

METRIC_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+([0-9eE.+-]+)\s*$")
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    with TIMELINE.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def parse_metrics(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    parsed: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
    for raw in text.splitlines():
        match = METRIC_RE.match(raw.strip())
        if not match:
            continue
        name, labels_raw, value = match.group(1), match.group(2) or "", match.group(3)
        labels = tuple(sorted(LABEL_RE.findall(labels_raw)))
        try:
            parsed[(name, labels)] = float(value)
        except ValueError:
            continue
    return parsed


def metric(metrics: dict, name: str, **labels: str) -> float | None:
    wanted = tuple(sorted(labels.items()))
    for (metric_name, metric_labels), value in metrics.items():
        if metric_name == name and metric_labels == wanted:
            return value
    return None


def worker_rows(metrics: dict) -> dict[str, dict[str, float]]:
    rows: dict[str, dict[str, float]] = {}
    for (name, labels), value in metrics.items():
        if name not in {"vvp_worker_up", "vvp_worker_heartbeat_age_seconds"}:
            continue
        label_map = dict(labels)
        worker_id = label_map.get("worker_id")
        if not worker_id:
            continue
        rows.setdefault(worker_id, {})[name] = value
    return rows


def resolve_containers() -> list[str]:
    """确定要观测重启次数的容器：显式列表 + compose 管理容器（目标机名称不固定）。"""
    names: list[str] = list(CONTAINERS)
    if not CONTAINERS_ENV:
        result = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=com.docker.compose.project",
             "--format", "{{.Names}}"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
        )
        if result.returncode == 0:
            names.extend(
                line.strip()
                for line in result.stdout.decode("utf-8", "replace").splitlines()
                if line.strip()
            )
    return sorted(dict.fromkeys(names))


def docker_restarts(containers: list[str]) -> dict[str, int]:
    restarts: dict[str, int] = {}
    for container in containers:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.RestartCount}}", container],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
        )
        if result.returncode == 0:
            try:
                restarts[container] = int(result.stdout.decode().strip())
            except ValueError:
                continue
    return restarts


def login(client: httpx.Client) -> str:
    response = client.post(API + "/auth/login", json={"username": USERNAME, "password": PASSWORD})
    response.raise_for_status()
    return str(response.json()["access_token"])


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    SAMPLES.write_text("", encoding="utf-8")
    log(f"soak 开始 api={API_BASE} duration={DURATION}s interval={INTERVAL}s evidence={EVID}")
    containers = resolve_containers()
    log(f"观测容器：{containers or '（未发现，重启检查将失败）'}")
    client = httpx.Client(timeout=20)
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    samples: list[dict] = []
    baseline_restarts: dict[str, int] | None = None
    expected_samples = max(1, int(DURATION // INTERVAL) + 1)
    started = time.time()
    index = 0

    while time.time() - started < DURATION:
        index += 1
        sample: dict = {"n": index, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        try:
            t0 = time.perf_counter()
            health = client.get(API_BASE + "/healthz")
            sample["healthz"] = health.status_code
            ready = client.get(API_BASE + "/readyz")
            sample["readyz"] = ready.status_code
            projects = client.get(API + "/projects", headers=headers)
            sample["projects"] = projects.status_code
            nodes = client.get(API + "/execution-nodes", headers=headers)
            sample["execution_nodes"] = nodes.status_code
            sample["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        except Exception as exc:
            sample["error"] = repr(exc)
        try:
            metrics_text = client.get(API_BASE + "/metrics").text
            metrics = parse_metrics(metrics_text)
            sample["queue_depth"] = int(metric(metrics, "vvp_queue_depth", status="QUEUED") or 0)
            sample["db_checked_out"] = metric(metrics, "vvp_db_pool_checked_out")
            sample["storage_low_space"] = metric(metrics, "vvp_storage_low_space")
            sample["storage_free_ratio"] = metric(metrics, "vvp_storage_free_ratio")
            sample["workers"] = worker_rows(metrics)
            sample["jobs_total"] = {
                f"{dict(labels).get('status')}": value
                for (name, labels), value in metrics.items()
                if name == "vvp_jobs_total"
            }
        except Exception as exc:
            sample["metrics_error"] = repr(exc)
        restarts = docker_restarts(containers)
        sample["container_restarts"] = restarts
        if baseline_restarts is None:
            baseline_restarts = dict(restarts)
        samples.append(sample)
        with SAMPLES.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
        if index % 4 == 1:
            active = [wid for wid, row in sample.get("workers", {}).items() if row.get("vvp_worker_up") == 1]
            log(
                f"sample {index} health={sample.get('healthz')}/{sample.get('readyz')} "
                f"latency={sample.get('latency_ms')}ms queue={sample.get('queue_depth')} "
                f"workers_up={active} restarts={restarts}"
            )
        elapsed = time.time() - started
        remaining = DURATION - elapsed
        if remaining > 0:
            time.sleep(min(INTERVAL, remaining))

    api_ok = all(
        s.get("healthz") == 200 and s.get("readyz") == 200
        and s.get("projects") == 200 and s.get("execution_nodes") == 200
        for s in samples
    )
    latencies = [s["latency_ms"] for s in samples if "latency_ms" in s]
    p95 = statistics.quantiles(latencies, n=20)[-1] if len(latencies) >= 20 else max(latencies or [0])
    max_queue = max((s.get("queue_depth", 0) for s in samples), default=0)
    max_pool = max((s.get("db_checked_out") or 0 for s in samples), default=0)
    low_space = any((s.get("storage_low_space") or 0) != 0 for s in samples)
    free_ratios = [s.get("storage_free_ratio") for s in samples if s.get("storage_free_ratio") is not None]
    min_free_ratio = min(free_ratios) if free_ratios else 0.0
    active_workers = sorted({
        wid for s in samples for wid, row in s.get("workers", {}).items()
        if row.get("vvp_worker_up") == 1 and (row.get("vvp_worker_heartbeat_age_seconds") or 999) < 90
    })
    stale_workers = sorted({
        wid for s in samples for wid, row in s.get("workers", {}).items()
        if row.get("vvp_worker_up") != 1
        or (row.get("vvp_worker_heartbeat_age_seconds") or 999) >= 90
    })
    expected_workers_ok = (
        all(wid in active_workers for wid in EXPECTED_WORKERS) if EXPECTED_WORKERS else bool(active_workers)
    )
    restart_delta = {
        name: restarts - baseline_restarts.get(name, restarts)
        for name, restarts in (samples[-1].get("container_restarts") or {}).items()
    } if baseline_restarts else {}
    checks = {
        "samples_collected": len(samples) >= int(expected_samples * 0.8),
        "api_and_db_reachable": api_ok,
        "latency_p95_under_2s": p95 < 2000,
        "queue_not_stuck": max_queue <= 5,
        "db_pool_available": max_pool < 20,
        "storage_not_low": not low_space and min_free_ratio > 0.05,
        "worker_heartbeat_fresh": expected_workers_ok and not stale_workers,
        "containers_no_restart": bool(restart_delta) and all(delta == 0 for delta in restart_delta.values()),
    }
    result = {
        "task": "P7 稳定性观测（soak）",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "summary": {
            "samples": len(samples),
            "expected_samples": expected_samples,
            "duration_seconds": round(time.time() - started, 1),
            "interval_seconds": INTERVAL,
        },
        "checks": checks,
        "metrics": {
            "latency_p95_ms": round(p95, 1),
            "latency_max_ms": max(latencies or [0]),
            "queue_depth_max": max_queue,
            "db_pool_checked_out_max": max_pool,
            "storage_free_ratio_min": min_free_ratio,
            "active_workers": active_workers,
            "stale_workers": stale_workers,
            "container_restart_delta": restart_delta,
        },
        "scope": {
            "api": API_BASE,
            "workload": "只读：/healthz、/readyz、/projects、/execution-nodes、/metrics",
            "note": "这是开发机短时稳态基线；≥24h 观测须在目标 Linux 服务器用同一脚本执行"
                    "（VVP_SOAK_SECONDS=86400）。",
        },
        "started_at": samples[0]["ts"] if samples else "",
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (EVID / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    failed = [name for name, ok in checks.items() if not ok]
    log(f"soak 结束：{len(samples)} 样本，checks={checks}，failed={failed}")
    client.close()
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
