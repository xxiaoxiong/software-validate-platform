"""Exercise tracked deployment commands in the isolated recovery lab."""
import hashlib
import json
import re
import time
import uuid

import httpx

from guest_profile import ROOT, wait_job

EVIDENCE = ROOT / "artifacts/v2/test-evidence"
NODE = "vvp-v2-recovery-node"
STAGE = ROOT / "artifacts/v2/recovery-lab/credentials.json"
API = "http://127.0.0.1:18100/api/v1/"
LAUNCH = (
    "set -e; sudo install -m 0644 /opt/vvp-artifacts/app.py /opt/vvp-app/app.py; "
    "sudo systemd-run --unit=vvp-managed-demo --uid=vvp /usr/bin/python3 /opt/vvp-app/app.py 18080; "
    "printf '%s\\n' 'literal $HOME %s' > /home/vvp/runtime-literal"
)
DOCKER = (
    "set -e; sudo tar -xzf /opt/vvp-assets/docker-27.5.1.tgz -C /usr/local/bin --strip-components=1; "
    "sudo install -d /usr/local/lib/docker/cli-plugins; "
    "sudo install -m 0755 /opt/vvp-assets/docker-compose-linux-x86_64 /usr/local/lib/docker/cli-plugins/docker-compose; "
    "sudo sh -c 'nohup dockerd --host=unix:///var/run/docker.sock >/var/log/dockerd.log 2>&1 &'; "
    "for i in $(seq 1 40); do if sudo docker info >/dev/null 2>&1; then exit 0; fi; sleep 2; done; exit 1"
)


def post(client, path, /, **body):
    response = client.post(path, json=body)
    if not response.is_success:
        raise RuntimeError(f"POST {path}: HTTP {response.status_code} {response.json().get('error_code')}")
    return response.json()


def artifact(client, scope, version, kind, mode, path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    created = post(client, scope + "artifacts/upload-sessions", filename=path.name, sha256=digest, size_bytes=path.stat().st_size)
    url = f"{scope}artifacts/upload-sessions/{created['id']}"
    with path.open("rb") as stream:
        index = 0
        while block := stream.read(created["chunk_size"]):
            client.put(f"{url}/chunks/{index}", content=block, headers={"Content-Type": "application/octet-stream"}).raise_for_status()
            index += 1
    return post(client, url + "/complete", product_version_id=version, kind=kind, deployment_mode=mode)["id"]


def create_assets(client, credentials, report_path=None):
    existing = client.get("execution-nodes").raise_for_status().json()
    node = next((row for row in existing if row["name"] == NODE), None)
    if node is None:
        node = post(client, "execution-nodes", name=NODE, endpoint=f"tcp://{NODE}:22200", relay_host=NODE, agent_token=credentials["agent"])
    node = post(client, f"execution-nodes/{node['id']}/sync")
    assert node["capabilities"]["kvm"] is True
    key = "managed-" + uuid.uuid4().hex[:12]
    project = post(client, "projects", key=key, name="受控部署恢复实测")
    scope = f"projects/{project['id']}/"
    proof = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
    image = post(client, scope + "os-images", name="ubuntu-22.04-amd64", arch="x86_64", os_version="22.04.5",
                 path="jammy-server-cloudimg-amd64.img", format="qcow2", sha256=proof["actual_sha256"],
                 source="https://cloud-images.ubuntu.com/jammy/", license="Ubuntu cloud image", machine="q35")
    job = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
    assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
    template = post(client, scope + "sandbox-templates", name="controlled-lifecycle", os_image_id=image["id"],
                    vcpu=1, memory_mb=1536, disk_gb=18, backend="kvm", network={"mode": "isolated"})
    original = report_path or ROOT / "artifacts/test-evidence/p0-collector/repeat-1.json"
    with original.open("rb") as sample:
        snapshot = client.post(scope + "environment-reports/import", files={"file": (original.name, sample, "application/json")},
                               data={"host_alias": "controlled-deployment-collector"}).raise_for_status().json()
    product = post(client, scope + "products", name="受控运行真实样例")
    version = post(client, f"{scope}products/{product['id']}/versions", version="1.0.0")
    contracts = f"{scope}product-versions/{version['id']}/contracts"
    contract = post(client, contracts, rules=[{"id": "architecture", "fact_key": "cpu.arch", "operator": "eq",
                                             "expected": "x86_64", "severity": "blocker", "fidelity": "EXACT"}])
    post(client, f"{scope}contracts/{contract['id']}/publish")
    return scope, template["id"], snapshot["id"], version["id"], contract["id"], job["job_id"]


def wait_for_process_marker(client, guest, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        response = client.get(guest + "/files/content", params={"path": "/home/vvp/managed-cancel.pid"})
        if response.status_code == 200:
            value = response.json()["content"].strip()
            if value.isdigit():
                return int(value)
        time.sleep(0.5)
    raise TimeoutError("No actual Guest process marker")


def cases(client, scope, template, snapshot, version, contract, evidence):
    native = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
    docker = artifact(client, scope, version, "docker-archive", "docker", ROOT / "artifacts/bin/nginx-1.27-alpine.tar")
    scenarios = [
        ("native", "native", native, {"steps": [{"name": "launch-real-native", "command": LAUNCH}],
                                       "checks": [{"name": "native-http", "type": "http", "url": "http://127.0.0.1:18080/"}]}),
        ("docker", "docker", docker, {
            "steps": [{"name": "verify-docker-guest", "command": "uname -m"}],
            "artifact_path": "/opt/vvp-artifacts/nginx-1.27-alpine.tar",
            "assets": ["docker-27.5.1.tgz", "docker-compose-linux-x86_64"], "install_docker": DOCKER,
            "compose_content": 'services:\n  web:\n    image: nginx:1.27-alpine\n    pull_policy: never\n    ports: ["8080:80"]\n',
            "checks": [{"name": "docker-http", "type": "http", "url": "http://127.0.0.1:8080/"}],
            "expected_environment_changes": ["container.docker.version"],
        }),
        ("cancel", "native", native, {"steps": [{"name": "await-cancel", "timeout_seconds": 90,
                                                "command": "echo $$ > /home/vvp/managed-cancel.pid; sleep 80 & wait"}],
                                       "checks": [{"name": "remaining-space", "type": "disk", "min_free_mb": 128}]}),
        ("timeout", "native", native, {"steps": [{"name": "await-timeout", "timeout_seconds": 5, "command": "sleep 90 & wait"}],
                                        "checks": [{"name": "remaining-space", "type": "disk", "min_free_mb": 128}]}),
    ]
    for name, mode, artifact_id, spec in scenarios:
        recipe = post(client, f"{scope}product-versions/{version}/recipes", name=f"managed-{name}", mode=mode, spec=spec)
        check = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                     contract_version_id=contract, artifact_id=artifact_id)
        plan = post(client, scope + "reproduction-plans", run_id=check["id"])
        post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="独立 KVM 候选实测")
        created = post(client, scope + "sandboxes", name=f"managed-{name}", template_id=template, plan_id=plan["id"], ttl_hours=1)
        guest_id = created["sandbox"]["id"]
        guest = f"{scope}sandboxes/{guest_id}"
        row = evidence[name] = {"guest": guest_id, "sandbox_job": created["job_id"]}
        try:
            assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
            launched = post(client, scope + "deployment-runs", sandbox_id=guest_id, artifact_id=artifact_id,
                            recipe_id=recipe["id"], plan_id=plan["id"], contract_version_id=contract)
            run_id, job_id = launched["deployment_run"]["id"], launched["job_id"]
            row.update(run_id=run_id, job_id=job_id)
            if name == "cancel":
                row["actual_process_pid"] = wait_for_process_marker(client, guest)
                post(client, f"jobs/{job_id}/cancel")
            ended = wait_job(client, job_id, timeout=180)
            run = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
            row.update(job_status=ended["status"], run_status=run["state"], failed_step=run["result"].get("failed_step"),
                       checks=run["result"].get("checks_summary"), error_code=ended["error"].get("error_code"))
            if name in {"cancel", "timeout"}:
                row["interruption"] = ended["error"].get("details")
                assert ended["status"] == "NEEDS_MANUAL_RECOVERY" and run["state"] == "UNKNOWN", row
                assert row["interruption"]["unit_stopped"] is True and re.match(r"vvp-deploy-\d+-[0-9a-f]{16}$", row["interruption"]["unit"])
                assert row["interruption"]["cause"] == ("CANCELLED" if name == "cancel" else "TimeoutError")
            else:
                assert ended["status"] == run["state"] == "SUCCEEDED", row
                assert run["result"]["checks_summary"]["passed"] == 1
                if name == "native":
                    literal = client.get(guest + "/files/content", params={"path": "/home/vvp/runtime-literal"})
                    assert literal.raise_for_status().json()["content"].strip() == "literal $HOME %s"
                    row["bash_literal_preserved"] = True
                else:
                    assert run["result"]["facts"]["docker_version"]
                    row["docker_daemon_persists_between_steps"] = True
        finally:
            removed = client.delete(guest).raise_for_status().json()
            row["cleanup"] = wait_job(client, removed["job_id"])["status"]
        assert row["cleanup"] == "SUCCEEDED"
        print(name, row["job_status"], row["run_status"], flush=True)


def main():
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"cases": {}}
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        try:
            scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
            evidence.update(project=scope, probe=probe)
            cases(client, scope, template, snapshot, version, contract, evidence["cases"])
            evidence["status"] = "PASS"
        finally:
            destination = EVIDENCE / "managed-deployment.json"
            destination.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
