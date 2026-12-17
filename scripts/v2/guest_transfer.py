"""Transfer a verified artifact into a real KVM Guest and stream it back."""
import hashlib
import argparse
import json
import os
import time
from pathlib import Path

import httpx

from guest_profile import API, ROOT, wait_job

EVIDENCE = Path(os.environ.get("VVP_V2_TRANSFER_EVIDENCE", ROOT / "artifacts/v2/test-evidence"))
BASE = os.environ.get("VVP_V2_BASE", API.removesuffix("/api/v1/")) + "/api/v1/"
IMAGE_KEYS = ("arch", "os_version", "source", "license", "path", "format", "sha256", "boot_mode",
              "machine", "firmware", "init_method", "backend")


def main(gib):
    source_name = "browser-transfer.json" if gib == 1 else f"browser-transfer-{gib}gib.json"
    artifact = json.loads((EVIDENCE / source_name).read_text(encoding="utf8"))
    scope = f"projects/{artifact['project']}"
    name = f"v2-guest-transfer-{time.time_ns() // 1_000_000}"
    evidence = {"source_artifact": artifact["artifact_id"], "checks": {}}
    checks = evidence["checks"]
    with httpx.Client(base_url=BASE, timeout=1800, trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + auth.raise_for_status().json()["access_token"]
        source_project = os.environ.get("VVP_V2_TRANSFER_IMAGE_PROJECT", "1")
        source = next(row for row in client.get(f"projects/{source_project}/os-images").raise_for_status().json()
                      if row["name"] == "ubuntu-22.04-amd64")
        image = client.post(f"{scope}/os-images", json={
            "name": name, **{key: source[key] for key in IMAGE_KEYS},
        }).raise_for_status().json()
        node_id = int(os.environ.get("VVP_V2_TRANSFER_NODE", "1"))
        probe = client.post(f"{scope}/os-images/{image['id']}/probe", json={"node_id": node_id}).raise_for_status().json()
        assert wait_job(client, probe["job_id"])["status"] == "SUCCEEDED"
        evidence["image_probe_job"] = probe["job_id"]
        template = client.post(f"{scope}/sandbox-templates", json={
            "name": name, "os_image_id": image["id"], "backend": "kvm", "vcpu": 1,
            "memory_mb": 1024, "disk_gb": 16, "network": {"mode": "isolated"},
        }).raise_for_status().json()
        creation = client.post(f"{scope}/sandboxes", json={
            "name": name, "template_id": template["id"], "ttl_hours": 1,
        }).raise_for_status().json()
        guest_id = creation["sandbox"]["id"]
        evidence["sandbox_id"] = guest_id
        url = f"{scope}/sandboxes/{guest_id}"
        try:
            assert wait_job(client, creation["job_id"])["status"] == "SUCCEEDED"
            path = f"/home/vvp/transfer-{gib}gib.bin"
            command = {"artifact_id": artifact["artifact_id"], "path": path}
            started = time.monotonic()
            copied = client.post(f"{url}/files/from-artifact", json=command).raise_for_status().json()
            assert copied["sha256"] == artifact["sha256"] and copied["bytes"] == artifact["bytes"]
            evidence["write_seconds"] = round(time.monotonic() - started, 2)
            checks["verified_atomic_guest_publish"] = True
            assert client.post(f"{url}/files/from-artifact", json=command).status_code == 409
            checks["requires_explicit_overwrite"] = True
            started = time.monotonic()
            received = hashlib.sha256()
            size = 0
            with client.stream("GET", f"{url}/files/download", params={"path": path}) as response:
                response.raise_for_status()
                assert int(response.headers["Content-Length"]) == artifact["bytes"]
                for chunk in response.iter_bytes(chunk_size=1024**2):
                    received.update(chunk)
                    size += len(chunk)
            assert size == artifact["bytes"] and received.hexdigest() == artifact["sha256"]
            evidence.update(bytes=size, sha256=received.hexdigest(), read_seconds=round(time.monotonic() - started, 2))
            checks["streaming_download_matches_original"] = True
        finally:
            removal = client.delete(url).raise_for_status().json()
            evidence["cleanup"] = wait_job(client, removal["job_id"])["status"]
            file_name = "guest-transfer.json" if gib == 1 else f"guest-transfer-{gib}gib.json"
            (EVIDENCE / file_name).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
        assert evidence["cleanup"] == "SUCCEEDED"
    print(f"Guest {guest_id}: {size} bytes written and downloaded with matching SHA-256")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gib", nargs="?", type=int, choices=(1, 5), default=1)
    main(parser.parse_args().gib)
