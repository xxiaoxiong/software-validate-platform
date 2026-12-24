"""P5-04/P5-05/P5-06/P5-07 部署执行实机证据（Native + Docker，真实 Guest）。

覆盖：
  1) native 成功：脚本落盘 → systemd 启动 → 端口/HTTP/文件/磁盘检查全 PASS → 漂移复核 STABLE；
  2) native 检查失败：HTTP 期望端口无人监听 → CHECKS_FAILED（服务起来但检查不过）；
  3) native 服务退出：ExecStart=/bin/true → systemd-status 步骤失败 → FAILED 且 failed_step 可定位；
  4) docker：离线 docker 静态包 + compose 插件 + 离线镜像（docker load）→ compose up → HTTP 检查 PASS，
     预期环境变更（docker 版本）被识别为预期，不误报漂移；
  5) 重新执行检查（不重新部署）与报告生成。

用法（backend 目录下）：..\\.venv\\Scripts\\python.exe ..\\scripts\\p5\\deployment_evidence.py <证据目录>
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
NODE_NAME = os.environ.get("VVP_NODE_NAME", "lab-node-1")
TEMPLATE_NAME = os.environ.get("VVP_TEMPLATE_NAME", "ubuntu2204-2c2g")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p5-deployment")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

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


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def wait_job(client: httpx.Client, job_id: int, timeout: float = 2400) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(4)
    return job


def upload_artifact(client: httpx.Client, pid: int, filename: str, content: bytes, kind: str, version_id: int, mode: str) -> dict:
    session = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": filename, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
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
        json={"kind": kind, "product_version_id": version_id, "deployment_mode": mode},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"制品上传失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def create_recipe(client: httpx.Client, pid: int, version_id: int, name: str, mode: str, spec: dict) -> dict:
    resp = client.post(
        f"{API}/projects/{pid}/product-versions/{version_id}/recipes",
        json={"name": name, "mode": mode, "spec": spec},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"配方创建失败 {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def run_deployment(client: httpx.Client, pid: int, sandbox_id: int, artifact_id: int, recipe_id: int, plan_id: int, label: str) -> dict:
    resp = client.post(
        f"{API}/projects/{pid}/deployment-runs",
        json={"sandbox_id": sandbox_id, "artifact_id": artifact_id, "recipe_id": recipe_id, "plan_id": plan_id},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"[{label}] 创建部署运行失败 {resp.status_code}: {resp.text[:400]}")
    body = resp.json()
    run_id = body["deployment_run"]["id"]
    job = wait_job(client, body["job_id"])
    detail = client.get(f"{API}/projects/{pid}/deployment-runs/{run_id}").json()
    save(f"{label}-run.json", detail)
    checks = (detail.get("check_runs") or [{}])[0].get("items", []) if detail.get("check_runs") else []
    log(
        f"[{label}] job={job['status']} state={detail['state']} drift={(detail.get('drift') or {}).get('status')} "
        f"checks={[(c['name'], c['status']) for c in checks]}"
    )
    return {"run": detail, "job": job, "checks": checks}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} 证据目录={EVID}")
    client = httpx.Client(timeout=600)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == NODE_NAME)
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    next(i for i in images if i["name"] == "ubuntu-22.04-amd64" and i["verified"])
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next(t for t in templates if t["name"] == TEMPLATE_NAME)
    stamp = time.strftime("%H%M%S")

    # 产品版本 + 契约（复现计划需要）
    product = client.post(f"{API}/projects/{pid}/products", json={"name": f"P5部署产品-{stamp}"}).json()
    version = client.post(f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}).json()
    contract = client.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/contracts", json={"rules": RULES}
    ).json()
    published = client.post(f"{API}/projects/{pid}/contracts/{contract['id']}/publish").raise_for_status().json()
    save("contract-published.json", published)

    native_artifact = upload_artifact(client, pid, "app.py", APP_PY, "script", version["id"], "native")
    archive = (ROOT / "artifacts" / "bin" / "nginx-1.27-alpine.tar").read_bytes()
    docker_artifact = upload_artifact(client, pid, "nginx-1.27-alpine.tar", archive, "docker-archive", version["id"], "docker")
    log(f"制品：native={native_artifact['id']} docker={docker_artifact['id']} ({len(archive)} bytes)")

    # 参考环境快照 → 复现计划 → 沙箱（门禁 VERIFIED 后部署）
    reference = Path(os.environ.get("VVP_REFERENCE_REPORT", ROOT / "artifacts/test-evidence/p0-02-kvm-v3/guest-environment-report.json"))
    snapshot = client.post(
        f"{API}/projects/{pid}/environment-reports/import",
        files={"file": (reference.name, reference.read_bytes(), "application/json")},
        data={"host_alias": f"p5-ref-{stamp}"},
    ).json()
    def fresh(artifact, label):
        run = client.post(
            f"{API}/projects/{pid}/compatibility-runs",
            json={
                "snapshot_id": snapshot["id"],
                "contract_version_id": contract["id"],
                "product_version_id": version["id"],
                "artifact_id": artifact["id"],
            },
        ).json()
        save(f"{label}-compat.json", run)
        plan = client.post(f"{API}/projects/{pid}/reproduction-plans", json={"run_id": run["id"]}).json()
        plan = client.post(
            f"{API}/projects/{pid}/reproduction-plans/{plan['id']}/confirm", json={"note": "P5 部署前置复现基线"}
        ).json()
        log(f"复现计划 id={plan['id']} state={plan['state']} blocking={plan['plan']['blocking_reasons']}")

        save(f"{label}-plan.json", plan)
        created = client.post(
            f"{API}/projects/{pid}/sandboxes",
            json={"name": f"p5-{label}-{stamp}", "template_id": template["id"], "plan_id": plan["id"], "ttl_hours": 2},
        )
        created.raise_for_status()
        sandbox_id = created.json()["sandbox"]["id"]
        job = wait_job(client, created.json()["job_id"])
        sandbox = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
        save(f"{label}-sandbox.json", sandbox)
        log(f"沙箱 id={sandbox_id} job={job['status']} state={sandbox['state']} repro={sandbox['repro_status']}")
        if job["status"] != "SUCCEEDED" or sandbox["repro_status"] not in {"VERIFIED", "DEGRADED"}:
            raise RuntimeError(f"沙箱不可部署: job={job['status']} repro={sandbox['repro_status']}")

        return sandbox_id, plan

    def cleanup(sid):
        response = client.delete(f"{API}/projects/{pid}/sandboxes/{sid}").raise_for_status()
        job = wait_job(client, response.json()["job_id"])
        final = client.get(f"{API}/projects/{pid}/sandboxes/{sid}").raise_for_status().json()
        save(f"cleanup-{sid}.json", {"job": job["status"], "state": final["state"], "cleanup_status": final["cleanup_status"]})
        if final["state"] != "DELETED" or final["cleanup_status"] != "DONE":
            raise RuntimeError(f"清理失败 {sid}")

    sandbox_id, plan = fresh(native_artifact, "native")
    # --- 配方 -------------------------------------------------------------
    unit_ok = UNIT_TEMPLATE.format(port=18080).replace("\\n", "\n")
    native_spec_ok = {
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
    native_spec_bad = json.loads(json.dumps(native_spec_ok))
    native_spec_bad["checks"][2] = {"type": "http", "url": "http://127.0.0.1:18081/", "status": 200, "name": "http-wrong-port"}
    native_spec_exit = json.loads(json.dumps(native_spec_ok))
    native_spec_exit.pop("service")
    native_spec_exit["steps"] = [
        {"name": "install-files", "command": "sudo mkdir -p /opt/vvp-app && sudo cp /opt/vvp-artifacts/app.py /opt/vvp-app/app.py"},
        {"name": "service-exits", "command": "sudo systemctl stop vvp-demo.service && sudo systemd-run --unit=vvp-oneshot --wait /bin/true"},
        {"name": "assert-running", "command": "systemctl is-active vvp-oneshot.service"},
    ]
    docker_spec = {
        "steps": [{"name": "docker-preflight", "command": "uname -r && nproc", "required": True}],
        "artifact_path": "/opt/vvp-artifacts/nginx-1.27-alpine.tar",
        "remote_dir": "/opt/vvp-app",
        "assets": ["docker-27.5.1.tgz", "docker-compose-linux-x86_64"],
        "install_docker": (
            "set -e; "
            "sudo tar -xzf /opt/vvp-assets/docker-27.5.1.tgz -C /usr/local/bin --strip-components=1 --wildcards 'docker/*'; "
            "sudo mkdir -p /usr/local/lib/docker/cli-plugins; "
            "sudo install -m 0755 /opt/vvp-assets/docker-compose-linux-x86_64 /usr/local/lib/docker/cli-plugins/docker-compose; "
            "sudo mkdir -p /etc/docker; "
            "echo '{\"log-driver\":\"json-file\",\"log-opts\":{\"max-size\":\"10m\"}}' | sudo tee /etc/docker/daemon.json >/dev/null; "
            "sudo sh -c 'nohup dockerd --host=unix:///var/run/docker.sock >/var/log/dockerd.log 2>&1 &'; "
            "for i in $(seq 1 40); do sudo docker info >/dev/null 2>&1 && break; sleep 2; done; "
            "sudo docker version --format '{{.Server.Version}}'"
        ),
        "compose_content": (
            "services:\n  web:\n    image: nginx:1.27-alpine\n    ports:\n      - \"8080:80\"\n    restart: \"no\"\n"
        ),
        "settle_seconds": 8,
        "checks": [
            {"type": "port", "port": 8080, "name": "port-8080"},
            {"type": "http", "url": "http://127.0.0.1:8080/", "status": 200, "name": "http-nginx"},
            {"type": "log", "command": "sudo docker ps --format '{{.Names}} {{.Status}}'", "contains": "Up", "name": "container-up"},
            {"type": "log", "command": "sudo docker images --format '{{.Repository}}:{{.Tag}}'", "contains": "nginx:1.27-alpine", "name": "image-loaded"},
        ],
        "observe_seconds": 5,
        "expected_environment_changes": ["container.docker.version"],
    }
    recipes = {
        "native-ok": create_recipe(client, pid, version["id"], "native-ok", "native", native_spec_ok),
        "native-bad-check": create_recipe(client, pid, version["id"], "native-bad-check", "native", native_spec_bad),
        "native-exit": create_recipe(client, pid, version["id"], "native-exit", "native", native_spec_exit),
        "docker-ok": create_recipe(client, pid, version["id"], "docker-ok", "docker", docker_spec),
    }
    save("recipes.json", recipes)
    log(f"配方：{ {k: v['id'] for k, v in recipes.items()} }")

    results: dict[str, dict] = {}
    results["native_ok"] = run_deployment(client, pid, sandbox_id, native_artifact["id"], recipes["native-ok"]["id"], plan["id"], "native-ok")

    # 重新执行检查（不重新部署）必须在服务仍运行时做，否则会把“被人为停止”误判成部署退步。
    checks_job = client.post(f"{API}/projects/{pid}/deployment-runs/{results['native_ok']['run']['id']}/checks")
    checks_job.raise_for_status()
    rerun = wait_job(client, checks_job.json()["job_id"])
    rerun_detail = client.get(f"{API}/projects/{pid}/deployment-runs/{results['native_ok']['run']['id']}").json()
    save("native-ok-rerun-checks.json", rerun_detail)
    rounds = sorted(rerun_detail.get("check_runs") or [], key=lambda r: r["id"])
    log(f"重新检查 job={rerun['status']} 检查轮次={len(rounds)} state={rerun_detail['state']}")

    report = client.post(f"{API}/projects/{pid}/deployment-runs/{results['native_ok']['run']['id']}/reports")
    report_body = report.json() if report.content else {}
    save("report-create.json", {"status": report.status_code, "body": report_body})
    log(f"报告生成 -> {report.status_code} verdict={report_body.get('verdict')}")

    docker_sid, docker_plan = fresh(docker_artifact, "docker")
    mismatched = client.post(f"{API}/projects/{pid}/deployment-runs", json={
        "sandbox_id": sandbox_id, "artifact_id": docker_artifact["id"], "recipe_id": recipes["docker-ok"]["id"],
        "plan_id": plan["id"],
    })
    save("mismatch.json", {"status": mismatched.status_code, "body": mismatched.json()})
    if mismatched.status_code != 409:
        raise RuntimeError("禁止跨计划替换制品")
    results["docker_ok"] = run_deployment(client, pid, docker_sid, docker_artifact["id"], recipes["docker-ok"]["id"], docker_plan["id"], "docker-ok")
    for sid, port, label in [(sandbox_id, 18080, "native"), (docker_sid, 8080, "docker")]:
        base = f"{API}/projects/{pid}/sandboxes/{sid}/preview-sessions"
        grant = client.post(base, json={"port": port}).raise_for_status().json()
        url = grant["url"]
        response = httpx.get(url, timeout=30)
        evidence = {"http": response.status_code, "body": response.text[:1400], "sandbox": sid}
        if label == "native" and response.status_code == 200:
            count = httpx.post(url+"requests").raise_for_status().json()["count"]
            evidence["stored"] = httpx.get(url+"requests").raise_for_status().json()["count"] == count and count > 0
        client.delete(f"{API}/projects/{pid}/preview-sessions/{grant['id']}").raise_for_status()
        evidence["revoked"] = httpx.get(url).status_code
        save(f"{label}-preview.json", evidence)
        results[label+"_preview"] = evidence
    cleanup(docker_sid)
    results["native_bad"] = run_deployment(client, pid, sandbox_id, native_artifact["id"], recipes["native-bad-check"]["id"], plan["id"], "native-bad-check")
    results["native_exit"] = run_deployment(client, pid, sandbox_id, native_artifact["id"], recipes["native-exit"]["id"], plan["id"], "native-exit")

    for name, command in {
        "dependency": "dpkg-query -W x11-utils",
        "port-conflict": "python3 -c 'import socket; a=socket.socket(); a.bind((\"127.0.0.1\",0)); a.listen(); b=socket.socket(); b.bind(a.getsockname())'",
        "offline-missing": "sudo dpkg -i /opt/vvp-assets/required.deb",
    }.items():
        spec = {"steps": [{"name": name, "command": command}], "checks": native_spec_ok["checks"]}
        recipe = create_recipe(client, pid, version["id"], name, "native", spec)
        results[name] = run_deployment(client, pid, sandbox_id, native_artifact["id"], recipe["id"], plan["id"], name)
    results["after_fix"] = run_deployment(client, pid, sandbox_id, native_artifact["id"],
                                          recipes["native-ok"]["id"], plan["id"], "native-after-fix")
    cleanup(sandbox_id)

    native_ok = results["native_ok"]
    native_bad = results["native_bad"]
    native_exit = results["native_exit"]
    docker_ok = results["docker_ok"]
    docker_facts = (docker_ok["run"].get("result") or {}).get("facts") or {}
    checks = {
        "new_attempt_after_failures": results["after_fix"]["run"]["state"] == "SUCCEEDED"
        and results["after_fix"]["run"]["id"] > results["offline-missing"]["run"]["id"]
        and len(results["after_fix"]["checks"]) == 5
        and all(c["status"] == "PASS" for c in results["after_fix"]["checks"]),
        "separate_overlays": docker_sid != sandbox_id,
        "negative_failures": all(results[label]["run"]["state"] == "FAILED" and
                                 results[label]["run"]["result"]["failed_step"] == label
                                 for label in ("dependency", "port-conflict", "offline-missing")),
        "preview": all(results[label+"_preview"]["http"] == 200 and results[label+"_preview"]["revoked"] == 403
                       for label in ("native", "docker")) and results["native_preview"].get("stored") is True,
        "native_success": native_ok["run"]["state"] == "SUCCEEDED"
        and len(native_ok["checks"]) == 5
        and all(c["status"] == "PASS" for c in native_ok["checks"]),
        "native_drift_stable": (native_ok["run"].get("drift") or {}).get("status") == "STABLE",
        "native_check_failure_detected": native_bad["run"]["state"] == "CHECKS_FAILED"
        and any(c["name"] == "http-wrong-port" and c["status"] == "FAIL" for c in native_bad["checks"]),
        "native_step_failure_detected": native_exit["run"]["state"] == "FAILED"
        and (native_exit["run"].get("result") or {}).get("failed_step") == "assert-running",
        "docker_success": docker_ok["run"]["state"] == "SUCCEEDED"
        and len(docker_ok["checks"]) == 4
        and all(c["status"] == "PASS" for c in docker_ok["checks"]),
        "docker_version_recorded": bool(docker_facts.get("docker_version")),
        "docker_drift_expected_only": (docker_ok["run"].get("drift") or {}).get("status") == "STABLE",
        "rerun_checks_succeeded": rerun["status"] == "SUCCEEDED"
        and len(rounds) >= 2
        and all(i["status"] == "PASS" for i in rounds[-1]["items"]),
        "report_verdict_incomplete_without_acceptance": report.status_code == 201
        and report_body.get("verdict") == "INCOMPLETE",
    }
    result = {"checks": checks, "passed": all(checks.values())}
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
