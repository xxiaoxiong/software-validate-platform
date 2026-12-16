"""Run an independent offline control plane and isolated ARM64 node in a disposable KVM VM."""
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/p8"))
if len(sys.argv) == 1:
    sys.argv.append(str(ROOT / "artifacts/test-evidence/p4-tcg-arm64"))
from at14_clean_guest_deploy import API, EVID, OFFLINE_DIR, Guest, log, save, wait_job  # noqa: E402

project = int(os.environ["VVP_PROJECT_ID"])
client = httpx.Client(timeout=90, base_url=API+"/", trust_env=False)
token = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]}).raise_for_status()
client.headers["Authorization"] = "Bearer "+token.json()["access_token"]
base = f"projects/{project}/"
template = client.post(base+"sandbox-templates", json={
    "name": "offline-tcg-outer-"+str(int(time.time())), "os_image_id": int(os.environ["VVP_IMAGE_ID"]),
    "backend": "kvm", "vcpu": 4, "memory_mb": 6144, "disk_gb": 35, "network": {"mode": "isolated"},
}).raise_for_status().json()
created = client.post(base+"sandboxes", json={"name": "tcg-outer-"+str(int(time.time())), "template_id": template["id"],
                                               "ttl_hours": 2}).raise_for_status().json()
url = base+f"sandboxes/{created['sandbox']['id']}"
guest = None
admin, agent = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
try:
    log(f"Waiting for {url}")
    job = wait_job(client, created["job_id"])
    box = client.get(url).raise_for_status().json()
    save("outer.json", box)
    assert job["status"] == "SUCCEEDED" and box["network_config"]["mode"] == "isolated"
    guest = Guest(box)
    code, folder = guest.try_run("mktemp -d /tmp/offline-arm.XXXXXXXX")
    assert not code and folder.startswith("/tmp/offline-arm.")
    log("Uploading verified offline assets")
    assets = ROOT / "artifacts"
    for name in ("platform-images.tar", "platform-bundle.tar.gz", "offline-deploy.sh", "SHA256SUMS"):
        guest.upload(folder, OFFLINE_DIR / name)
    image = assets / "images/jammy-server-cloudimg-arm64.img"
    with image.open("rb") as src:
        arm_hash = hashlib.file_digest(src, "sha256").hexdigest()
    assert arm_hash == os.environ["VVP_ARM_SHA"]
    with (assets / "work/lab.tar").open("rb") as src:
        lab_hash = hashlib.file_digest(src, "sha256").hexdigest()
    guest.upload(folder, assets / "work/lab.tar")
    guest.upload(folder, image)
    guest.upload(folder, ROOT / "scripts/p4/tcg_api_inner.py")
    guest.upload(folder, ROOT / "fixtures/smoke/app.py", "arm-app.py")
    guest.upload(folder, assets / "test-evidence/p0-04-arm64-tcg/guest-environment-report.json", "arm-report.json")
    setup = guest.run(f"""set -euo pipefail
cd {folder}
echo '{arm_hash}  {image.name}' | sha256sum -c -
echo '{lab_hash}  lab.tar' | sha256sum -c -
VVP_TCG_TRUSTED_SHA256={hashlib.sha256((ROOT / "fixtures/smoke/app.py").read_bytes()).hexdigest()} VVP_ADMIN_PASSWORD={admin} bash offline-deploy.sh . >installer.log 2>&1 || {{ tail -15 installer.log; exit 1; }}
docker load -i lab.tar
docker network create --internal tcg-lab
docker run -d --name arm-lab --network tcg-lab --privileged --cgroupns private --memory=3g --cpus=3 --tmpfs /run --tmpfs /run/lock vvp/lab-node:local
docker cp /opt/vvp-deploy/artifacts/bin/vvp-host-agent-linux-amd64 arm-lab:/usr/local/bin/agent
docker cp {image.name} arm-lab:/var/lib/libvirt/images/
docker exec arm-lab bash -ec 'chmod 444 /var/lib/libvirt/images/*.img; test -z "$(ip route show default)"; ip route; systemctl is-active libvirtd'
printf '%s\\n' '{agent}' | docker exec -i arm-lab bash -ec 'umask 077; cat >/etc/arm.token; systemd-run --unit=vvp-agent --setenv=VVP_AGENT_TCG_ISOLATED=1 /usr/local/bin/agent -tcp 0.0.0.0:22200 -token-file /etc/arm.token'
for name in vvp-backend-1 vvp-worker-1 vvp-gateway-1; do docker network connect tcg-lab "$name"; done
docker inspect --format '{{{{.HostConfig.NetworkMode}}}} {{{{.HostConfig.Memory}}}} {{{{.HostConfig.NanoCpus}}}}' arm-lab
docker network inspect --format '{{{{.Internal}}}}' tcg-lab
docker exec vvp-backend-1 python -m app.cli create-project --key arm --name ARM
for f in arm-app.py arm-report.json tcg_api_inner.py; do docker cp "$f" vvp-backend-1:/tmp/; done
docker exec arm-lab systemctl is-active vvp-agent
""", timeout=700)
    save("setup.txt", setup)
    log("Running ARM guest on isolated API and worker")
    code, text = guest.try_run(f"""sudo docker exec -e ADMIN={admin} -e AGENT={agent} -e ARM_SHA={arm_hash} vvp-backend-1 python -u /tmp/tcg_api_inner.py""", timeout=2600)
    save("inner.log", text.replace(admin, "***").replace(agent, "***"))
    log(f"ARM process status {code}")
    files = guest.run("docker exec vvp-backend-1 ls -1 /tmp/tcg-results")
    import re
    for name in files.splitlines():
        if not re.fullmatch(r"[-a-z0-9]+\.json", name):
            raise ValueError("Invalid evidence name")
        save(name, json.loads(guest.run(f"docker exec vvp-backend-1 cat /tmp/tcg-results/{name}")))
    save("after.txt", guest.run("docker exec arm-lab virsh list --all; docker exec arm-lab virsh net-list --all"))
    if code or not (EVID / "result.json").is_file():
        raise RuntimeError("ARM run failed, inspect inner.log")
finally:
    if guest:
        guest.close()
    cleanup = client.delete(url).raise_for_status().json()
    wait_job(client, cleanup["job_id"])
    final = client.get(url).raise_for_status().json()
    save("outer-cleanup.json", {"state": final["state"], "cleanup": final["cleanup_status"]})
    assert final["state"] == "DELETED" and final["cleanup_status"] == "DONE"
    log("Outer KVM removed")
