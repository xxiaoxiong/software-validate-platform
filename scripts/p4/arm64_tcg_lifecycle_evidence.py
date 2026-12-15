"""AT-05 补充：平台级 ARM64 TCG 生命周期（start/stop/reset）真实取证。

背景：Agent 的 `start` 等待 Guest 拿 IP（TCG 约 150s）、`reset` 等待最多 300s，而后端此前用
30s 默认超时——TCG 沙箱在 UI 上停止后再启动/重置会客户端超时。本脚本在真实 TCG 沙箱上验证修复：
创建 → 停止 → 启动（计时）→ 重置（计时）→ 删除，全部经 API + Job + Host Agent 完成。

用法（仓库根目录，API/Worker/节点在线且已登记 arm64 镜像与 tcg 模板）：
  ..\\.venv\\Scripts\\python.exe scripts\\p4\\arm64_tcg_lifecycle_evidence.py
"""
from __future__ import annotations

import os

import json
import time
from pathlib import Path

import httpx

API = "http://127.0.0.1:8000/api/v1"
ROOT = Path(__file__).resolve().parents[2]
EVID = ROOT / "artifacts/test-evidence/p4-tcg-lifecycle"
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
NAME = f"tcg-lifecycle-{int(time.time())}"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    (EVID / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_job(client: httpx.Client, job_id: int, timeout: float = 1800) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(4)
    return job


def action(client: httpx.Client, pid: int, sandbox_id: int, verb: str, label: str) -> tuple[dict, float]:
    started = time.time()
    resp = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/{verb}")
    if resp.status_code >= 400:
        raise RuntimeError(f"{label} 请求失败 {resp.status_code}: {resp.text[:300]}")
    job = wait_job(client, resp.json()["job_id"])
    elapsed = round(time.time() - started, 1)
    log(f"{label}: job={job['status']} 耗时 {elapsed}s")
    if job["status"] != "SUCCEEDED":
        raise RuntimeError(f"{label} 失败: {str(job.get('error'))[:400]}")
    return job, elapsed


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    client = httpx.Client(timeout=120)
    token = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]}).json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == "demo")
    template = next(t for t in client.get(f"{API}/projects/{pid}/sandbox-templates").json() if t["name"] == "tcg-arm64-2c2g")
    log(f"使用模板 id={template['id']} backend={template['backend']}")

    checks: dict[str, bool] = {}
    timings: dict[str, float] = {}
    created = client.post(f"{API}/projects/{pid}/sandboxes", json={"name": NAME, "template_id": template["id"], "ttl_hours": 2})
    created.raise_for_status()
    sandbox_id = created.json()["sandbox"]["id"]
    job = wait_job(client, created.json()["job_id"])
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("create.json", {"job": job, "sandbox": detail})
    log(f"创建: id={sandbox_id} job={job['status']} state={detail['state']} ip={detail['ip_address']} backend={detail['backend']}")
    checks["create_running"] = job["status"] == "SUCCEEDED" and detail["state"] == "RUNNING" and detail["backend"] == "tcg"

    action(client, pid, sandbox_id, "stop", "停止")
    stopped = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("stop.json", stopped)
    checks["stopped"] = stopped["state"] == "STOPPED"
    log(f"停止后 state={stopped['state']}")

    _, timings["start"] = action(client, pid, sandbox_id, "start", "启动")
    started = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("start.json", started)
    checks["start_running"] = started["state"] == "RUNNING" and bool(started["ip_address"])
    checks["start_exceeds_old_30s_timeout"] = timings["start"] > 30
    log(f"启动后 state={started['state']} ip={started['ip_address']}")

    _, timings["reset"] = action(client, pid, sandbox_id, "reset", "重置")
    reset_detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("reset.json", reset_detail)
    checks["reset_running"] = reset_detail["state"] == "RUNNING" and bool(reset_detail["ip_address"])
    checks["reset_exceeds_old_30s_timeout"] = timings["reset"] > 30
    log(f"重置后 state={reset_detail['state']} ip={reset_detail['ip_address']}")

    delete = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    delete.raise_for_status()
    del_job = wait_job(client, delete.json()["job_id"], timeout=600)
    gone = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("delete.json", {"job": del_job, "sandbox": gone})
    checks["deleted_clean"] = gone["state"] == "DELETED" and gone["cleanup_status"] == "DONE"

    result = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "summary": {"total": len(checks), "passed": sum(checks.values()), "failed": len(checks) - sum(checks.values())},
        "checks": checks,
        "timings_seconds": timings,
        "sandbox_id": sandbox_id,
    }
    save("result.json", result)
    log(f"结果 {result['summary']}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
