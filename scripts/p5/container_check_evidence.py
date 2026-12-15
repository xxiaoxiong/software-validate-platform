"""P5-05 容器状态/重启次数检查器实机证据。

在新建干净 Guest 上执行真实 Docker Compose 部署，检查项包含新增的 `container` 类型
（状态 running + 重启次数上限），同时复核端口/HTTP/镜像加载。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p5\\container_check_evidence.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p5-05-container")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
P5_RECIPES = ROOT / "artifacts/test-evidence/p5-deployment/recipes.json"
CHECKS: dict[str, bool] = {}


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


def wait_job(client: httpx.Client, job_id: int, timeout: float = 2400) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(4)
    return job


def upload_docker(client: httpx.Client, pid: int, version_id: int) -> dict:
    path = ROOT / "artifacts/bin/nginx-1.27-alpine.tar"
    content = path.read_bytes()
    session = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": path.name, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
    ).json()
    chunk = int(session["chunk_size"])
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"上传分片失败 {resp.status_code}: {resp.text[:300]}")
    done = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "docker-archive", "product_version_id": version_id, "deployment_mode": "docker"},
    )
    if done.status_code != 201:
        raise RuntimeError(f"上传制品失败 {done.status_code}: {done.text[:300]}")
    return done.json()


def main() -> int:
    log(f"P5-05 容器检查开始，证据目录={EVID}")
    if not P5_RECIPES.is_file():
        raise RuntimeError(f"缺少 P5 配方证据: {P5_RECIPES}")
    base_spec = json.loads(P5_RECIPES.read_text(encoding="utf-8"))["docker-ok"]["spec"]
    spec = json.loads(json.dumps(base_spec))
    spec["compose_content"] = (
        "services:\n  web:\n    image: nginx:1.27-alpine\n    container_name: vvp-web\n"
        "    ports:\n      - \"8080:80\"\n    restart: \"no\"\n"
    )
    spec["checks"] = [
        {"type": "container", "container": "vvp-web", "max_restarts": 0, "name": "container-vvp-web"},
        {"type": "port", "port": 8080, "name": "port-8080"},
        {"type": "http", "url": "http://127.0.0.1:8080/", "status": 200, "name": "http-nginx"},
        {"type": "log", "command": "sudo docker images --format '{{.Repository}}:{{.Tag}}'", "contains": "nginx:1.27-alpine", "name": "image-loaded"},
    ]

    client = httpx.Client(timeout=600)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    node = next(n for n in client.get(f"{API}/execution-nodes").json() if n["name"] == "lab-node-1")
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    template = next(t for t in client.get(f"{API}/projects/{pid}/sandbox-templates").json() if t["name"] == "ubuntu2204-2c2g")

    product = client.post(f"{API}/projects/{pid}/products", json={"name": f"P5-05-容器检查-{STAMP}"}).json()
    version = client.post(f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}).json()
    contract = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/contracts",
        json={"rules": [{"id": "OS", "fact_key": "os.id", "operator": "eq", "expected": "ubuntu", "severity": "warn"}]},
    ).json()
    client.post(f"{API}/projects/{pid}/contracts/{contract['id']}/publish").raise_for_status()
    artifact = upload_docker(client, pid, version["id"])
    reference = ROOT / "artifacts/test-evidence/p0-08-ubuntu2204/guest-environment-report.json"
    snapshot = client.post(
        f"{API}/projects/{pid}/environment-reports/import",
        files={"file": (reference.name, reference.read_bytes(), "application/json")},
        data={"host_alias": f"p5-05-ref-{STAMP}"},
    ).json()
    compat = client.post(
        f"{API}/projects/{pid}/compatibility-runs",
        json={
            "snapshot_id": snapshot["id"],
            "contract_version_id": contract["id"],
            "product_version_id": version["id"],
            "artifact_id": artifact["id"],
        },
    ).json()
    plan = client.post(f"{API}/projects/{pid}/reproduction-plans", json={"run_id": compat["id"]}).json()
    plan = client.post(f"{API}/projects/{pid}/reproduction-plans/{plan['id']}/confirm", json={"note": "P5-05 容器检查"}).json()
    created = client.post(
        f"{API}/projects/{pid}/sandboxes",
        json={"name": f"p5-05-{STAMP}", "template_id": template["id"], "plan_id": plan["id"], "ttl_hours": 1},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:300]}")
    sandbox_id = int(created.json()["sandbox"]["id"])
    create_job = wait_job(client, int(created.json()["job_id"]))
    sandbox = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox.json", {"id": sandbox_id, "state": sandbox["state"], "repro": sandbox.get("repro_status")})
    check("guest_running", create_job["status"] == "SUCCEEDED" and sandbox["state"] == "RUNNING", f"id={sandbox_id}")

    recipe = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/recipes",
        json={"name": "p5-05-docker-container", "mode": "docker", "spec": spec},
    )
    if recipe.status_code >= 400:
        raise RuntimeError(f"创建配方失败 {recipe.status_code}: {recipe.text[:300]}")
    recipe = recipe.json()
    run = client.post(
        f"{API}/projects/{pid}/deployment-runs",
        json={"sandbox_id": sandbox_id, "artifact_id": artifact["id"], "recipe_id": recipe["id"], "plan_id": plan["id"]},
    )
    if run.status_code >= 400:
        raise RuntimeError(f"创建部署失败 {run.status_code}: {run.text[:300]}")
    run_id = int(run.json()["deployment_run"]["id"])
    deploy_job = wait_job(client, int(run.json()["job_id"]))
    detail = client.get(f"{API}/projects/{pid}/deployment-runs/{run_id}").json()
    save("deployment-run.json", detail)
    items = (detail.get("check_runs") or [{}])[0].get("items", [])
    container = next((item for item in items if item["name"] == "container-vvp-web"), {})
    check(
        "container_check_pass",
        deploy_job["status"] == "SUCCEEDED"
        and detail.get("state") == "SUCCEEDED"
        and container.get("status") == "PASS"
        and (container.get("actual") or {}).get("status") == "running"
        and (container.get("actual") or {}).get("restarts") == 0,
        json.dumps(container, ensure_ascii=False)[:300],
    )
    check(
        "all_checks_pass",
        len(items) == 4 and all(item["status"] == "PASS" for item in items),
        str([(item["name"], item["status"]) for item in items]),
    )
    check("http_200", any(item["name"] == "http-nginx" and item.get("actual") == "200" for item in items), "")

    deleted = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    if deleted.status_code in {200, 202}:
        wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P5-05",
        "scope": "容器状态/重启次数检查",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sandbox_id": sandbox_id,
        "deployment_run_id": run_id,
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P5-05 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
