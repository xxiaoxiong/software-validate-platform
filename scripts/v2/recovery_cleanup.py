"""Verify a real overlay deletion failure and retry in the dedicated recovery lab."""
import json
from pathlib import PurePosixPath

import httpx

from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, NODE, STAGE, create_assets, post
from recovery_faults import DATABASE, confirm_stack, docker

OUT = EVIDENCE / "recovery-cleanup.json"


def reservations(sandbox_id):
    return docker("exec", DATABASE, "psql", "-U", "vvp", "-d", "vvp", "-tAc",
                  f"select state from reservations where sandbox_id = {int(sandbox_id)} order by id").splitlines()


def main():
    confirm_stack()
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {}
    with httpx.Client(base_url=API, timeout=40, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        project, template, _, _, _, _ = create_assets(client, credentials)
        created = post(client, project + "sandboxes", name="overlay-cleanup-retry", template_id=template, ttl_hours=1)
        sandbox_id = int(created["sandbox"]["id"])
        guest = f"{project}sandboxes/{sandbox_id}"
        evidence.update(sandbox_id=sandbox_id, create_job=created["job_id"])
        try:
            assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
            box = client.get(guest).raise_for_status().json()
            domain = box["domain_name"]
            assert domain.startswith(f"vvp-{sandbox_id}-") and reservations(sandbox_id) == ["RESERVED"]
            assert wait_job(client, post(client, guest + "/stop")["job_id"])["status"] == "SUCCEEDED"
            assert docker("exec", NODE, "virsh", "domstate", domain) == "shut off"
            path = f"/var/lib/libvirt/images/{domain}-overlay.qcow2"
            disk = docker("exec", NODE, "virsh", "domblklist", domain, "--details")
            assert any(line.split()[-1:] == [path] for line in disk.splitlines())
            overlay = PurePosixPath(path)
            archive = str(overlay.with_suffix(".saved-qcow2"))
            blocker = str(overlay / "vvp-test-cleanup-marker")
            docker("exec", NODE, "test", "-f", path)
            docker("exec", NODE, "mv", "--no-clobber", "--", path, archive)
            docker("exec", NODE, "test", "-f", archive)
            directory_created = False
            try:
                docker("exec", NODE, "mkdir", "--", path)
                directory_created = True
                docker("exec", NODE, "touch", "--", blocker)
                deletion = client.delete(guest).raise_for_status().json()
                failed = wait_job(client, deletion["job_id"])
                status = client.get(guest).raise_for_status().json()
                assert failed["status"] == "FAILED" and (failed["error"] or {}).get("error_code") == "CLEANUP_FAILED"
                assert (status["state"], status["cleanup_status"]) == ("ERROR", "FAILED")
                assert reservations(sandbox_id) == ["RESERVED"] and domain not in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines()
                evidence["failed_delete"] = {"job": failed["id"], "status": failed["status"], "error_code": failed["error"]["error_code"],
                                             "cleanup_status": status["cleanup_status"], "reservation": "RESERVED"}
            finally:
                if directory_created:
                    docker("exec", NODE, "rm", "-f", "--", blocker)
                    docker("exec", NODE, "rmdir", "--", path)
                docker("exec", NODE, "mv", "--", archive, path)
        finally:
            retry = client.delete(guest).raise_for_status().json()
            cleaned = wait_job(client, retry["job_id"])
            status = client.get(guest).raise_for_status().json()
            overlays = docker("exec", NODE, "ls", "-1", "/var/lib/libvirt/images").splitlines()
            assert cleaned["status"] == "SUCCEEDED" and status["cleanup_status"] == "DONE"
            assert reservations(sandbox_id) == ["RELEASED"]
            assert not any(item.startswith(f"vvp-{sandbox_id}-") for item in overlays)
            evidence["retry"] = {"job": cleaned["id"], "status": cleaned["status"], "cleanup_status": status["cleanup_status"],
                                 "reservation": "RELEASED", "overlay_removed": True}
            OUT.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Real overlay failure kept cleanup pending and retained quota. Retry verified actual resource release.")


if __name__ == "__main__":
    main()
