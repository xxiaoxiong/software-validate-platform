"""Disconnect an active SSH deployment for one Guest inside the isolated recovery node."""
import ipaddress
import json

import httpx

from guest_profile import ROOT, wait_job
from managed_deployment import API, EVIDENCE, NODE, STAGE, artifact, create_assets, post, wait_for_process_marker
from recovery_faults import confirm_stack, docker


def main():
    confirm_stack()
    evidence = {}
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        project, template, snapshot, version, contract, _ = create_assets(client, credentials)
        payload = artifact(client, project, version, "script", "native", ROOT / "testdata/smoke/app.py")
        recipe = post(client, f"{project}product-versions/{version}/recipes", name="managed-ssh-interruption", mode="native", spec={
            "steps": [{"name": "tracked-stream", "command": "echo $$ > /home/vvp/managed-cancel.pid; "
                       "for i in $(seq 1 45); do echo \"sample $i\"; sleep 1; done", "timeout_seconds": 70}],
            "checks": [{"name": "space", "type": "disk", "min_free_mb": 128}],
        })
        precheck = post(client, project + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                        contract_version_id=contract, artifact_id=payload)
        plan = post(client, project + "reproduction-plans", run_id=precheck["id"])
        post(client, f"{project}reproduction-plans/{plan['id']}/confirm", note="隔离 SSH 故障测试")
        created = post(client, project + "sandboxes", name="ssh-interruption", template_id=template, plan_id=plan["id"], ttl_hours=1)
        sandbox_id = created["sandbox"]["id"]
        guest = f"{project}sandboxes/{sandbox_id}"
        try:
            assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
            box = client.get(guest).raise_for_status().json()
            domain = box["domain_name"]
            assert domain.startswith(f"vvp-{sandbox_id}-")
            ip = ipaddress.IPv4Address(box["ip_address"])
            assert ip in ipaddress.IPv4Network("10.200.0.0/16")
            deploy = post(client, project + "deployment-runs", sandbox_id=sandbox_id, artifact_id=payload, recipe_id=recipe["id"],
                          plan_id=plan["id"], contract_version_id=contract)
            run_id, job_id = deploy["deployment_run"]["id"], deploy["job_id"]
            pid = wait_for_process_marker(client, guest)
            evidence.update(sandbox=sandbox_id, deployment=run_id, job=job_id, real_pid=pid)
            rule = ("-d", f"{ip}/32", "-p", "tcp", "--dport", "22", "-m", "comment", "--comment", f"vvp-ssh-test-{sandbox_id}",
                    "-j", "REJECT", "--reject-with", "tcp-reset")
            confirm_stack()
            docker("exec", NODE, "iptables", "-I", "FORWARD", "1", *rule)
            try:
                docker("exec", NODE, "iptables", "-C", "FORWARD", *rule)
                job = wait_job(client, job_id, timeout=110)
                assert docker("exec", NODE, "virsh", "domstate", domain) == "running"
                status = client.get(f"{project}deployment-runs/{run_id}").raise_for_status().json()["state"]
                error = job["error"]
                evidence.update(job_state=job["status"], run_state=status, attempts=job["attempts"],
                                error_code=error.get("error_code"), interruption=error.get("details"))
                assert job["status"] == "NEEDS_MANUAL_RECOVERY" and status == "UNKNOWN" and job["attempts"] == 1
                assert error["error_code"] == "DEPLOYMENT_RECOVERY_REQUIRED" and error["details"]["unit_stopped"] is False
            finally:
                docker("exec", NODE, "iptables", "-D", "FORWARD", *rule)
            assert wait_for_process_marker(client, guest, seconds=20) == pid
            evidence["ssh_recovered"] = True
        finally:
            deletion = client.delete(guest).raise_for_status().json()
            assert wait_job(client, deletion["job_id"])["status"] == "SUCCEEDED"
            assert client.get(guest).raise_for_status().json()["cleanup_status"] == "DONE"
            assert not any(name.startswith(f"vvp-{sandbox_id}-") for name in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines())
            evidence["cleanup"] = {"job": deletion["job_id"], "status": "DONE"}
            (EVIDENCE / "recovery-ssh.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Live deployment SSH interruption preserved UNKNOWN, avoided replay and allowed Guest cleanup")


if __name__ == "__main__":
    main()
