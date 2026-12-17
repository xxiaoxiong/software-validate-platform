"""Verify reconstruction from one template and immutable report links in the live platform."""
import argparse
import hashlib
import json
import os
import subprocess

import httpx

from browser_workbench import BASE, EVIDENCE, PROJECT
from guest_profile import wait_job
from managed_deployment import post


def verify_historical_cleanup(client, scope, guest_id, node_container):
    path = f"{scope}sandboxes/{guest_id}"
    before = client.get(path).raise_for_status().json()
    assert before["state"] == "ERROR" and before["cleanup_status"] == "DONE"
    assert before["domain_name"] and before["node_id"]

    def domain_absent():
        domains = subprocess.check_output(["docker", "exec", node_container, "virsh", "list", "--all", "--name"],
                                          text=True, encoding="utf8", timeout=30)
        return before["domain_name"] not in domains.splitlines()

    assert domain_absent()
    rejections = {}
    for action in ("start", "stop", "reset", "snapshots"):
        response = client.post(f"{path}/{action}", json={"name": "closed-guest"} if action == "snapshots" else None)
        assert response.status_code == 409 and response.json()["error_code"] == "INVALID_STATE", (action, response.status_code)
        rejections[action] = response.status_code
    job_id = post(client, f"execution-nodes/{before['node_id']}/reconcile")["job_id"]
    job = wait_job(client, job_id)
    assert job["status"] == "SUCCEEDED" and guest_id in job["result"]["repaired_deleted"], job.get("error")
    after = client.get(path).raise_for_status().json()
    assert after["state"] == "DELETED" and after["cleanup_status"] == "DONE" and not after["ip_address"]
    assert after["operations"] == before["operations"] and domain_absent()
    repeated = client.delete(path).raise_for_status().json()
    assert wait_job(client, repeated["job_id"])["status"] == "SUCCEEDED"
    assert client.get(path).raise_for_status().json()["operations"] == before["operations"] and domain_absent()
    return {"guest_id": guest_id, "node_id": before["node_id"], "before": before["state"], "after": after["state"],
            "cleanup": after["cleanup_status"], "domain_absent": True, "rejections": rejections,
            "reconcile_job": job_id, "duplicate_delete_job": repeated["job_id"], "operation_history_unchanged": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair-historical-guest", action="store_true")
    parser.add_argument("--node-container", default="vvp-lab")
    arguments = parser.parse_args()
    recovery = json.loads((EVIDENCE / "validation-recovery.json").read_text(encoding="utf8"))
    full = json.loads((EVIDENCE / "browser-validation.json").read_text(encoding="utf8"))
    assert recovery["failed"]["cleanup"] == recovery["recovered"]["cleanup"] == "SUCCEEDED"
    evidence = {"project": PROJECT, "rebuild_task": recovery["task_id"], "guests": [], "report_versions": []}
    scope = f"projects/{PROJECT}/"
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=40, trust_env=False) as client:
        session = post(client, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        client.headers["Authorization"] = "Bearer " + session["access_token"]
        if arguments.repair_historical_guest:
            repair = verify_historical_cleanup(client, scope, recovery["recovered"]["guest_id"], arguments.node_container)
            (EVIDENCE / "historical-sandbox-state.json").write_text(json.dumps(repair, indent=2) + "\n", encoding="utf8")
        task = client.get(f"{scope}validation-tasks/{recovery['task_id']}").raise_for_status().json()
        history = {attempt["id"]: attempt for attempt in task["attempts"]}
        for key in ("failed", "recovered"):
            measured = recovery[key]
            attempt = history[measured["attempt_id"]]
            guest = client.get(f"{scope}sandboxes/{measured['guest_id']}").raise_for_status().json()
            assert guest["cleanup_status"] == "DONE" and guest["state"] == "DELETED"
            assert attempt["report_id"] == measured["report_id"] and attempt["report_verdict"] == measured["verdict"]
            assert guest["id"] == attempt["sandbox_id"] and guest["backend"] == "kvm"
            evidence["guests"].append({"id": guest["id"], "template": guest["template_id"], "plan": guest["plan_id"],
                                       "attempt": attempt["id"], "cleanup": guest["cleanup_status"],
                                       "artifact_sha256": attempt["binding"]["artifact_sha256"], "report": measured["report_id"]})
        initial, repeated = evidence["guests"]
        assert initial["id"] != repeated["id"] and initial["plan"] != repeated["plan"]
        assert initial["template"] == repeated["template"] and initial["template"]
        assert initial["artifact_sha256"] == repeated["artifact_sha256"]
        detail = client.get(f"{scope}reports/{full['report']['report_id']}").raise_for_status().json()
        assert detail["validation_task_id"] == full["task_id"]
        assert detail["validation_attempt_id"] == full["attempt_id"]
        assert detail["verdict"] == "PASS_IN_SCOPE"
        for key in ("failed_revision", "incomplete_revision", "report"):
            sample = full[key]
            ident = sample["report_id"]
            ticket = post(client, scope + "read-tickets", purpose="report.download", object_id=ident)
            document = client.get(f"{scope}reports/{ident}/download", headers={"X-VVP-Read-Ticket": ticket["ticket"]}).raise_for_status()
            assert hashlib.sha256(document.content).hexdigest() == sample["sha256"]
            evidence["report_versions"].append({"id": ident, "version": sample["version"], "verdict": sample["verdict"],
                                                "sha256": sample["sha256"]})
        assert {row["id"] for row in detail["revisions"]} == {row["id"] for row in evidence["report_versions"]}
        source = client.get(f"{scope}validation-tasks/{detail['validation_task_id']}").raise_for_status().json()
        origin = next(x for x in source["attempts"] if x["id"] == detail["validation_attempt_id"])
        assert origin["report_id"] == detail["id"] and origin["sandbox_id"] == full["sandbox_id"]
        assert origin["deployment_run_id"] == detail["deployment_run_id"] and origin["compatibility_run_id"]
        content = detail["content"]
        assert content["environment"]["复现计划"] == origin["plan_id"]
        assert len(content["environment"]["客户报告哈希"]) == len(content["environment"]["部署前 Guest 快照哈希"]) == 64
        assert all(key in content["reproduction"] for key in ("differences", "blocked", "unverified")) and content["limitations"]
        evidence["report_links"] = {key: origin[key] for key in ("compatibility_run_id", "sandbox_id", "deployment_run_id", "plan_id")}
        evidence["report_links"].update(task=source["id"], attempt=origin["id"],
                                        customer_sha256=content["environment"]["客户报告哈希"],
                                        guest_sha256=content["environment"]["部署前 Guest 快照哈希"],
                                        traceable_differences_and_limitations=True)
    (EVIDENCE / "template-report-regression.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Re-read the two Guest reconstructions and confirmed report manifests, SHA-256 and workflow links")


if __name__ == "__main__":
    main()
