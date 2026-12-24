"""Check Guest access to one controlled HTTP dependency across network modes."""
import ipaddress
import json
import os
import subprocess
import sys
import time

import httpx

from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, NODE, ROOT, STAGE, create_assets, post

sys.path.insert(0, str(ROOT / "scripts/p8"))
from at14_clean_guest_deploy import Guest  # noqa: E402

NETWORK = "vvp-v2-recovery-lab"
SERVICE = "vvp-v2-egress-fixture"


def docker(*args):
    return subprocess.check_output(["docker", *args], cwd=ROOT, timeout=60, text=True, encoding="utf8").strip()


def make_guest(client, scope, image_id, mode, rules):
    label = f"egress-{mode}-{time.time_ns() // 1_000_000}"
    template = post(client, scope + "sandbox-templates", name=label, os_image_id=image_id, backend="kvm", vcpu=1,
                    memory_mb=1024, disk_gb=10, network={"mode": mode, "allowlist": rules})
    return post(client, scope + "sandboxes", name=label, template_id=template["id"], ttl_hours=1)


def check_guest(sandbox, address, port):
    connection = Guest(sandbox)
    try:
        command = ("python3 - <<'PY'\nimport urllib.request\n"
                   f"with urllib.request.urlopen('http://{address}:{port}/', timeout=4) as response:\n"
                   "    assert b'Delivery check' in response.read()\n    print(response.status)\nPY")
        code, output = connection.try_run(command, timeout=15)
    finally:
        connection.close()
    if code != 0:
        assert "timed out" in output, output[-300:]
    return {"exit_code": code, "http_status": 200 if output.strip() == "200" else None}


def main():
    assert docker("network", "inspect", NETWORK, "--format", '{{.Internal}} {{index .Labels "vvp.owner"}}') == "true vvp-v2-recovery"
    assert docker("inspect", NODE, "--format", '{{index .Config.Labels "vvp.owner"}}') == "vvp-v2-recovery"
    os.environ["VVP_BACKEND_CONTAINER"] = "vvpv2recovery-backend-1"
    os.environ["VVP_NODE_CONTAINER"] = NODE
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    result = {"tests": {}, "cleanup_jobs": []}
    service = docker("run", "-d", "--rm", "--name", SERVICE, "--label", "vvp.owner=vvp-v2-recovery",
                     "--network", NETWORK, "--read-only", "--cap-drop=ALL", "--mount",
                     f"type=bind,source={ROOT / 'testdata/smoke'},target=/sample,readonly",
                     "vvp/platform-backend:v2-recovery-candidate", "sh", "-ec",
                     "python /sample/app.py 18081 & exec python /sample/app.py 18080")
    try:
        address = ipaddress.IPv4Address(docker("inspect", service, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"))
        assert address.is_private and not address.is_loopback
        for port in (18080, 18081):
            command = f"import urllib.request; print(urllib.request.urlopen('http://{address}:{port}/', timeout=5).status)"
            assert docker("exec", NODE, "python3", "-c", command) == "200"
        result["both_fixture_ports_live_from_node"] = True
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            session = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + session["access_token"]
            scope, template, _, _, _, probe = create_assets(client, settings)
            result.update(project=scope, image_probe=probe)
            try:
                images = client.get(scope + "sandbox-templates").raise_for_status().json()
                image_id = next(row["os_image_id"] for row in images if row["id"] == template)
                rules = [{"cidr": f"{address}/32", "ports": [18080]}]
                for mode, config in (("isolated", []), ("allowlist", rules)):
                    created = make_guest(client, scope, image_id, mode, config)
                    path = f"{scope}sandboxes/{created['sandbox']['id']}"
                    try:
                        assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
                        box = client.get(path).raise_for_status().json()
                        assert box["network_config"]["mode"] == mode
                        allowed = check_guest(box, address, 18080)
                        other = check_guest(box, address, 18081)
                        assert (allowed["http_status"] == 200) == (mode == "allowlist")
                        assert other["http_status"] is None
                        result["tests"][mode] = {"sandbox": box["id"], "primary_port": allowed, "alternate_port": other}
                        if mode == "allowlist":
                            for action in ("stop", "start"):
                                lifecycle = post(client, f"{path}/{action}")
                                assert wait_job(client, lifecycle["job_id"])["status"] == "SUCCEEDED"
                            box = client.get(path).raise_for_status().json()
                            recovered = check_guest(box, address, 18080)
                            denied = check_guest(box, address, 18081)
                            assert recovered["http_status"] == 200 and denied["http_status"] is None
                            result["tests"]["after_restart"] = {"allowed": recovered, "denied": denied}
                    finally:
                        job = client.delete(path).raise_for_status().json()["job_id"]
                        assert wait_job(client, job)["status"] == "SUCCEEDED"
                        assert client.get(path).raise_for_status().json()["cleanup_status"] == "DONE"
                        result["cleanup_jobs"].append(job)
            finally:
                result["project_archived"] = client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status().json()["archived"]
    finally:
        assert docker("inspect", service, "--format", '{{index .Config.Labels "vvp.owner"}}') == "vvp-v2-recovery"
        docker("stop", service)
    output = EVIDENCE / os.environ.get("VVP_EGRESS_EVIDENCE", "guest-egress-matrix.json")
    assert output.resolve().parent == EVIDENCE.resolve()
    (output).write_text(json.dumps({"status": "PASS", **result}, indent=2) + "\n", encoding="utf8")
    print("Default denial, exact endpoint allowlist, wrong-port denial, and policy after Guest restart verified")


if __name__ == "__main__":
    main()
