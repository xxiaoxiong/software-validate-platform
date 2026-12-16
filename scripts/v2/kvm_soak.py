"""Run continuous real KVM lifecycle checks on the dedicated development lab."""
import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone

import httpx

from guest_profile import API, ROOT, wait_job
from guest_transfer import IMAGE_KEYS

EVIDENCE = ROOT / "artifacts/v2/test-evidence"
LAB = "vvp-lab"


def docker(*arguments):
    result = subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, timeout=20)
    return result.stdout.strip()


def observe(client, project):
    response = client.get("http://127.0.0.1:8000/readyz")
    response.raise_for_status()
    reservations = client.get(f"projects/{project}/resources").raise_for_status().json()["reservations"]
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ready": response.json()["status"],
        "resources": reservations,
        "host_disk": docker("exec", LAB, "df", "-B1", "/var/lib/libvirt/images").splitlines()[-1].split()[1:5],
        "lab_process_stats": json.loads(docker("stats", "--no-stream", "--format", "{{json .}}", LAB)),
    }


def cycle(client, project, template, name):
    scope = f"projects/{project}"
    started = time.monotonic()
    created = client.post(f"{scope}/sandboxes", json={"name": name, "template_id": template, "ttl_hours": 1})
    created = created.raise_for_status().json()
    sandbox_id = created["sandbox"]["id"]
    endpoint = f"{scope}/sandboxes/{sandbox_id}"
    record = {"sandbox_id": sandbox_id, "create_job": created["job_id"]}
    domain = ""
    try:
        job = wait_job(client, created["job_id"])
        if job["status"] != "SUCCEEDED":
            record["creation_error"] = job.get("error") or {}
            raise RuntimeError(f"Creation ended in {job['status']}")
        detail = client.get(endpoint).raise_for_status().json()
        domain = detail["domain_name"]
        if not re.fullmatch(rf"vvp-{sandbox_id}-[0-9a-f]+", domain):
            raise RuntimeError("Unexpected domain identity")
        assert detail["state"] == "RUNNING" and detail["detail"]["guest_snapshot_id"]
        assert docker("exec", LAB, "virsh", "domstate", domain) == "running"
        listing = client.get(endpoint + "/files", params={"path": "/home/vvp"}).raise_for_status().json()
        assert isinstance(listing["entries"], list)
        record.update(guest_snapshot=detail["detail"]["guest_snapshot_id"], ready_seconds=round(time.monotonic() - started, 2))
    except Exception as failure:
        record["error"] = str(failure)
    finally:
        removal = client.delete(endpoint).raise_for_status().json()
        record["delete_job"] = removal["job_id"]
        record["delete_status"] = wait_job(client, removal["job_id"])["status"]
    detail = client.get(endpoint).raise_for_status().json()
    record["resource_state"] = detail["state"]
    record["cleanup_state"] = detail["cleanup_status"]
    record["lab_domain_removed"] = not domain or domain not in docker("exec", LAB, "virsh", "list", "--all", "--name").splitlines()
    overlay_files = docker("exec", LAB, "ls", "-1", "/var/lib/libvirt/images").splitlines()
    record["overlay_removed"] = not any(name.startswith(f"vvp-{sandbox_id}-") for name in overlay_files)
    record["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return record


def main(seconds):
    key = f"v2-soak-{time.time_ns() // 1_000_000}"
    output = EVIDENCE / f"{key}.json"
    report = {"run": key, "requested_seconds": seconds, "cycles": [], "status": "IN_PROGRESS"}

    def save():
        staging = output.with_suffix(".tmp")
        staging.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        staging.replace(output)

    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        request = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + request.raise_for_status().json()["access_token"]
        project = client.post("projects", json={"key": key, "name": "KVM 稳定性实验 " + key[-6:]}).raise_for_status().json()["id"]
        report["project"] = project
        scope = f"projects/{project}"
        source = next(row for row in client.get("projects/1/os-images").raise_for_status().json()
                      if row["name"] == "ubuntu-22.04-amd64")
        image = client.post(f"{scope}/os-images", json={"name": key, **{field: source[field] for field in IMAGE_KEYS}})
        image_id = image.raise_for_status().json()["id"]
        probe = client.post(f"{scope}/os-images/{image_id}/probe", json={"node_id": 1}).raise_for_status().json()["job_id"]
        report["image_probe_job"] = probe
        save()
        assert wait_job(client, probe)["status"] == "SUCCEEDED"
        template = client.post(f"{scope}/sandbox-templates", json={"name": key, "os_image_id": image_id, "backend": "kvm",
                               "vcpu": 1, "memory_mb": 1024, "disk_gb": 15, "network": {"mode": "isolated"}})
        template_id = template.raise_for_status().json()["id"]
        started = time.monotonic()
        report["before"] = observe(client, project)
        while time.monotonic() - started < seconds:
            row = cycle(client, project, template_id, key + "-" + str(len(report["cycles"]) + 1))
            row["observation"] = observe(client, project)
            report["cycles"].append(row)
            report["elapsed_seconds"] = round(time.monotonic() - started, 2)
            save()
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if (row.get("error") or row["delete_status"] != "SUCCEEDED" or row["resource_state"] != "DELETED"
                    or row["cleanup_state"] != "DONE" or not row["lab_domain_removed"] or not row["overlay_removed"]
                    or any(item["state"] == "RESERVED" and item["count"] for item in row["observation"]["resources"])):
                report["status"] = "FAIL"
                save()
                return 1
            time.sleep(max(0, min(60, seconds - (time.monotonic() - started))))
        report["after"] = observe(client, project)
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        report["status"] = "PASS" if seconds >= 7200 else "SMOKE_PASS"
        save()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=7200)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    raise SystemExit(main(args.seconds))
