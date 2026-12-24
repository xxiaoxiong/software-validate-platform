"""AT-08 补充取证：在全新建的干净 Guest 上执行真实原生产品部署。

背景：P5 证据中的 native/docker 部署共用同一个沙箱（sandbox 26），不足以证明
“不同干净 Guest”。本脚本按 P5 相同配方在新建 Guest（新 sandbox）上重跑 native
部署与自动检查，并记录沙箱 id 与部署运行 id。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p8\\at08_native_fresh_guest.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p8-at08-fresh-guest")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")

RULES = [
    {
        "id": "R-GLIBC",
        "title": "glibc 最低版本",
        "fact_key": "lib.glibc",
        "operator": "version_gte",
        "expected": "2.31",
        "scheme": "deb",
        "severity": "blocker",
        "fidelity": "EXACT",
    }
]
APP_PY = (ROOT / "testdata/smoke/app.py").read_bytes()

UNIT_TEMPLATE = (
    "[Unit]\\nDescription=VVP demo http\\nAfter=network.target\\n"
    "[Service]\\nUser=vvp\\nType=simple\\nExecStart=/usr/bin/python3 /opt/vvp-app/app.py {port}\\n"
    "Restart=no\\n[Install]\\nWantedBy=multi-user.target\\n"
)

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


def upload_artifact(client: httpx.Client, pid: int, content: bytes, version_id: int) -> dict:
    session = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": "app.py", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
    ).json()
    chunk = session["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        client.put(
            f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        ).raise_for_status()
    resp = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "script", "product_version_id": version_id, "deployment_mode": "native"},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"制品上传失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def main() -> int:
    log(f"AT-08 全新 Guest 原生部署开始，证据目录={EVID}")
    client = httpx.Client(timeout=600)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == "lab-node-1")
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next(t for t in templates if t["name"] == "ubuntu2204-2c2g")

    product = client.post(f"{API}/projects/{pid}/products", json={"name": f"AT08-产品-{STAMP}"}).json()
    version = client.post(f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}).json()
    contract = client.post(f"{API}/projects/{pid}/product-versions/{version['id']}/contracts", json={"rules": RULES}).json()
    client.post(f"{API}/projects/{pid}/contracts/{contract['id']}/publish").raise_for_status()
    artifact = upload_artifact(client, pid, APP_PY, version["id"])
    log(f"制品 id={artifact['id']} sha={artifact['sha256'][:12]}")

    reference = ROOT / "artifacts/test-evidence/p0-02-kvm-v3/guest-environment-report.json"
    snapshot = client.post(
        f"{API}/projects/{pid}/environment-reports/import",
        files={"file": (reference.name, reference.read_bytes(), "application/json")},
        data={"host_alias": f"at08-ref-{STAMP}"},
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
    plan = client.post(f"{API}/projects/{pid}/reproduction-plans/{plan['id']}/confirm", json={"note": "AT-08 干净 Guest 原生部署"}).json()
    log(f"复现计划 id={plan['id']} blocking={plan['plan']['blocking_reasons']}")

    created = client.post(
        f"{API}/projects/{pid}/sandboxes",
        json={"name": f"at08-fresh-{STAMP}", "template_id": template["id"], "plan_id": plan["id"], "ttl_hours": 1},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:400]}")
    sandbox_id = int(created.json()["sandbox"]["id"])
    create_job = wait_job(client, int(created.json()["job_id"]))
    sandbox = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("fresh-sandbox.json", sandbox)
    log(f"新 Guest sandbox={sandbox_id} job={create_job['status']} state={sandbox['state']} repro={sandbox['repro_status']}")
    check(
        "fresh_guest_created",
        create_job["status"] == "SUCCEEDED" and sandbox["state"] == "RUNNING" and bool(sandbox.get("ip_address")),
        f"state={sandbox['state']} ip={sandbox.get('ip_address')}",
    )

    unit_ok = UNIT_TEMPLATE.format(port=18080).replace("\\n", "\n")
    spec = {
        "steps": [
            {"name": "install-files", "command": "sudo install -d -o vvp -g vvp /opt/vvp-app && sudo cp /opt/vvp-artifacts/app.py /opt/vvp-app/app.py"},
            {
                "name": "write-unit",
                "command": "printf '%b' " + json.dumps(unit_ok) + " | sudo tee /etc/systemd/system/vvp-demo.service >/dev/null && sudo systemctl daemon-reload",
            },
        ],
        "service": "vvp-demo.service",
        "checks": [
            {"type": "systemd", "service": "vvp-demo.service", "name": "systemd-active"},
            {"type": "port", "port": 18080, "name": "port-18080"},
            {"type": "http", "url": "http://127.0.0.1:18080/", "status": 200, "name": "http-18080"},
            {"type": "file", "path": "/opt/vvp-app/app.py", "contains": "vvp native demo app", "name": "file-app"},
            {"type": "disk", "min_free_mb": 512, "name": "disk-free"},
        ],
        "observe_seconds": 5,
        "expected_environment_changes": [],
    }
    recipe = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/recipes",
        json={"name": "at08-native-ok", "mode": "native", "spec": spec},
    )
    if recipe.status_code >= 400:
        raise RuntimeError(f"配方创建失败 {recipe.status_code}: {recipe.text[:400]}")
    recipe = recipe.json()

    created_run = client.post(
        f"{API}/projects/{pid}/deployment-runs",
        json={"sandbox_id": sandbox_id, "artifact_id": artifact["id"], "recipe_id": recipe["id"], "plan_id": plan["id"]},
    )
    if created_run.status_code >= 400:
        raise RuntimeError(f"创建部署运行失败 {created_run.status_code}: {created_run.text[:400]}")
    run_id = int(created_run.json()["deployment_run"]["id"])
    deploy_job = wait_job(client, int(created_run.json()["job_id"]))
    detail = client.get(f"{API}/projects/{pid}/deployment-runs/{run_id}").json()
    save(
        "fresh-guest-native-run.json",
        {
            "deployment_run_id": run_id,
            "sandbox_id": sandbox_id,
            "job_status": deploy_job["status"],
            "artifact_sha256": detail.get("artifact_sha256"),
            "run": detail,
        },
    )
    checks = (detail.get("check_runs") or [{}])[0].get("items", [])
    check(
        "native_deploy_succeeded_on_fresh_guest",
        deploy_job["status"] == "SUCCEEDED" and detail.get("state") == "SUCCEEDED",
        f"job={deploy_job['status']} state={detail.get('state')}",
    )
    check(
        "fresh_guest_checks_all_pass",
        len(checks) == 5 and all(item["status"] == "PASS" for item in checks),
        str([(c["name"], c["status"]) for c in checks]),
    )
    check(
        "fresh_guest_http_real_response",
        any(c["name"] == "http-18080" and c["actual"] == "200" for c in checks),
        str([(c["name"], c.get("actual")) for c in checks]),
    )
    history = client.get(f"{API}/projects/{pid}/deployment-runs/{run_id}").json()
    log(f"部署运行 id={run_id} drift={(history.get('drift') or {}).get('status')}")

    grant = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/preview-sessions", json={"port": 18080}).raise_for_status().json()
    try:
        browser = subprocess.run(
            [os.environ.get("VVP_BROWSER_PYTHON", sys.executable), str(ROOT / "scripts/p6/browser_acceptance.py"), str(EVID), "preview"],
            env={**os.environ, "VVP_TEST_PAGE": grant["url"]}, timeout=100, check=False,
        )
        check("preview_browser_persistence", browser.returncode == 0)
    finally:
        client.delete(f"{API}/projects/{pid}/preview-sessions/{grant['id']}").raise_for_status()
    check("preview_revoked", httpx.get(grant["url"]).status_code == 403)
    deleted = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    if deleted.status_code in {200, 202}:
        wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)
    final = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    check("fresh_guest_cleaned", final.get("state") == "DELETED", f"state={final.get('state')} cleanup={final.get('cleanup_status')}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P8 AT-08",
        "scope": "全新干净 Guest 上的真实原生部署",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sandbox_id": sandbox_id,
        "deployment_run_id": run_id,
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"AT-08 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
