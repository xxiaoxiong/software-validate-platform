"""Exercise real host ENOSPC on a bounded filesystem local to the recovery node."""
import json
import subprocess

import httpx

from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, NODE, STAGE, create_assets, post
from recovery_cleanup import reservations
from recovery_faults import confirm_stack, docker

IMAGES = "/var/lib/libvirt/images"
BACKING = "/var/lib/libvirt/vvp-enospc-backing"
BASE = "jammy-server-cloudimg-amd64.img"


def main():
    confirm_stack()
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {}
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=credentials["admin"])["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        project, template, _, _, _, _ = create_assets(client, credentials)
        assert docker("exec", NODE, "virsh", "list", "--all", "--name") == ""
        baseline_files = set(docker("exec", NODE, "ls", "-1", IMAGES).splitlines())
        baseline_networks = docker("exec", NODE, "virsh", "net-list", "--all", "--name")
        baseline_rules = {table: docker("exec", NODE, "iptables", "-t", table, "-S") for table in ("nat", "filter")}
        assert BASE in baseline_files and all(not path.startswith("vvp-") for path in baseline_files)
        docker("exec", NODE, "mkdir", "--", BACKING)
        mounted_backing = mounted_test = mounted_base = False
        guest = None
        try:
            docker("exec", NODE, "mount", "--bind", IMAGES, BACKING)
            mounted_backing = True
            docker("exec", NODE, "mount", "--make-private", BACKING)
            docker("exec", NODE, "mount", "-t", "tmpfs", "-o", "size=2m,mode=0755", "vvp-enospc-test", IMAGES)
            mounted_test = True
            docker("exec", NODE, "touch", f"{IMAGES}/{BASE}")
            docker("exec", NODE, "mount", "--bind", f"{BACKING}/{BASE}", f"{IMAGES}/{BASE}")
            mounted_base = True
            docker("exec", NODE, "mount", "-o", "remount,bind,ro", f"{IMAGES}/{BASE}")
            filled = subprocess.run(["docker", "exec", "-e", "LC_ALL=C", NODE, "dd", "if=/dev/zero",
                                     f"of={IMAGES}/vvp-enospc-filler", "bs=1M", "count=4"],
                                    capture_output=True, text=True, encoding="utf8", timeout=15)
            assert filled.returncode == 1 and "No space left on device" in filled.stderr
            evidence["actual_filesystem_enospc"] = True
            evidence["capacity"] = docker("exec", NODE, "df", "-Pk", IMAGES).splitlines()[-1]
            created = post(client, project + "sandboxes", name="isolated-host-enospc", template_id=template, ttl_hours=1)
            sandbox_id = created["sandbox"]["id"]
            guest = f"{project}sandboxes/{sandbox_id}"
            failed = wait_job(client, created["job_id"], timeout=120)
            row = client.get(guest).raise_for_status().json()
            assert failed["status"] == "FAILED" and "No space left on device" in failed["error"]["message"]
            assert row["state"] == "ERROR" and row["cleanup_status"] in {"PENDING", "DONE"}
            evidence["failure"] = {"sandbox": sandbox_id, "job": failed["id"], "status": failed["status"],
                                   "error": failed["error"]["message"], "cleanup": row["cleanup_status"]}
            evidence["temporary_mount_no_overlay"] = not any(name.startswith(f"vvp-{sandbox_id}-") for name in
                                                             docker("exec", NODE, "ls", "-1", IMAGES).splitlines())
            assert evidence["temporary_mount_no_overlay"]
        finally:
            if mounted_base:
                docker("exec", NODE, "umount", f"{IMAGES}/{BASE}")
            if mounted_test:
                docker("exec", NODE, "umount", IMAGES)
            if mounted_backing:
                docker("exec", NODE, "umount", BACKING)
            docker("exec", NODE, "rmdir", "--", BACKING)
            if guest:
                deleted = client.delete(guest).raise_for_status().json()
                assert wait_job(client, deleted["job_id"])["status"] == "SUCCEEDED"
                assert client.get(guest).raise_for_status().json()["cleanup_status"] == "DONE"
                assert reservations(sandbox_id) == ["RELEASED"]
                evidence["cleanup_job"] = deleted["job_id"]
            evidence["restored"] = {
                "images": set(docker("exec", NODE, "ls", "-1", IMAGES).splitlines()) == baseline_files,
                "network": docker("exec", NODE, "virsh", "net-list", "--all", "--name") == baseline_networks,
                "relays_and_isolation": all(docker("exec", NODE, "iptables", "-t", table, "-S") == rule
                                            for table, rule in baseline_rules.items()),
                "domains": docker("exec", NODE, "virsh", "list", "--all", "--name") == "",
            }
            (EVIDENCE / "recovery-enospc.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
            assert all(evidence["restored"].values()), evidence["restored"]
    print("Host ENOSPC was observed on a 2 MiB private mount; startup failure and full recovery verified")


if __name__ == "__main__":
    main()
