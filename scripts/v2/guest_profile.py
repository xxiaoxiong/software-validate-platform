"""Measure actual applied profile values in an ephemeral local KVM Guest."""
import json
import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "artifacts/v2/test-evidence/guest-system-profile.json"
API = "http://127.0.0.1:8088/api/v1/"


def wait_job(client, job_id, timeout=160):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"jobs/{job_id}").raise_for_status().json()
        if job["status"] not in {"QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"}:
            return job
        time.sleep(1)
    raise TimeoutError(f"Job {job_id} did not reach a terminal state")


def main():
    project = int(os.environ.get("VVP_V2_READ_PROJECT", "1"))
    root = f"projects/{project}"
    expected = {"param.timezone": "Asia/Shanghai", "param.sysctl.vm.swappiness": "33"}
    evidence = {}
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        credential = client.post("auth/login", json={
            "username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"],
        }).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + credential["access_token"]
        originals = client.get(f"{root}/sandbox-templates").raise_for_status().json()
        base = next(row for row in originals if row["name"] == "ubuntu2204-2c2g")
        new_template = {
            "name": f"v2-profile-sample-{time.time_ns() // 1_000_000}", "os_image_id": base["os_image_id"], "backend": "kvm",
            "vcpu": 1, "memory_mb": 1024, "disk_gb": 15, "network": {"mode": "isolated"},
            "init": {"system_profile": {"version": 1, "timezone": "Asia/Shanghai", "vm_swappiness": 33}},
        }
        invalid = client.post(f"{root}/sandbox-templates", json={
            **new_template, "init": {"system_profile": {"version": 1, "vm_swappiness": 101}},
        })
        assert invalid.status_code == 422
        template = client.post(f"{root}/sandbox-templates", json=new_template).raise_for_status().json()
        evidence.update(template_id=template["id"], invalid_profile_status=invalid.status_code)
        created = client.post(f"{root}/sandboxes", json={
            "name": new_template["name"], "template_id": template["id"], "ttl_hours": 1,
        }).raise_for_status().json()
        guest_id = created["sandbox"]["id"]
        evidence["sandbox_id"] = guest_id
        try:
            job = wait_job(client, created["job_id"])
            assert job["status"] == "SUCCEEDED", job["error"].get("message")
            result = client.get(f"{root}/sandboxes/{guest_id}").raise_for_status().json()["environment_config"]
            evidence["environment_config"] = result
            values = {item["key"]: item["measured"] for item in result["items"]}
            assert result["status"] == "APPLIED" and values == expected
            applied = result["system_profile_application"]
            assert applied["status"] == "APPLIED" and all(x["applied"] for x in applied["items"])
            assert any(x["before"] != x["measured"] for x in applied["items"])
            for step in ("stop", "start"):
                action = client.post(f"{root}/sandboxes/{guest_id}/{step}").raise_for_status().json()
                state = wait_job(client, action["job_id"])["status"]
                evidence[step] = state
                assert state == "SUCCEEDED"
            after = client.get(f"{root}/sandboxes/{guest_id}").raise_for_status().json()["environment_config"]
            assert {item["key"]: item["measured"] for item in after["items"]} == expected
            evidence["after_restart_measured_at"] = after["measured_at"]
        finally:
            removal = client.delete(f"{root}/sandboxes/{guest_id}").raise_for_status().json()
            evidence["cleanup"] = wait_job(client, removal["job_id"])["status"]
            DEST.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        assert evidence["cleanup"] == "SUCCEEDED"
    print(f"Guest {guest_id} applied requested values and retained them after restart")


if __name__ == "__main__":
    main()
