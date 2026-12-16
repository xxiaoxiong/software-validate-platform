"""Verify persisted object bindings for the two browser-tested production-style samples."""
import json
import os

import httpx

from guest_profile import API, ROOT

EVIDENCE = ROOT / "artifacts/v2/test-evidence"
SCOPE = "projects/1/"


def main():
    evidence = {}
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        logged = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + logged.raise_for_status().json()["access_token"]
        for name, record in (("native", "browser-validation.json"), ("docker", "browser-docker.json")):
            browser = json.loads((EVIDENCE / record).read_text(encoding="utf8"))
            task = client.get(f"{SCOPE}validation-tasks/{browser['task_id']}").raise_for_status().json()
            attempt = next(row for row in task["attempts"] if row["id"] == browser["attempt_id"])
            artifact = client.get(f"{SCOPE}artifacts/{attempt['binding']['artifact_id']}").raise_for_status().json()
            deployment = client.get(f"{SCOPE}deployment-runs/{attempt['deployment_run_id']}").raise_for_status().json()
            sandbox = client.get(f"{SCOPE}sandboxes/{browser['sandbox_id']}").raise_for_status().json()
            archive = client.get(f"{SCOPE}reports/{browser['report']['report_id']}").raise_for_status().json()
            snapshot_id = deployment["result"]["guest_snapshot_id"]
            guest = client.get(f"{SCOPE}environment-snapshots/{snapshot_id}").raise_for_status().json()
            assert attempt["plan_id"] == deployment["plan_id"] and attempt["plan_state"] == "CONFIRMED"
            assert attempt["binding"]["artifact_id"] == deployment["artifact_id"]
            assert deployment["artifact_sha256"] == artifact["sha256"]
            assert deployment["validation_attempt_id"] == attempt["id"] == archive["validation_attempt_id"]
            assert deployment["state"] == "SUCCEEDED" and deployment["mode"] == name
            assert guest["id"] == sandbox["detail"]["guest_snapshot_id"] and len(guest["facts"]) > 50
            assert sandbox["backend"] == "kvm" and sandbox["detail"]["image_probe"]["method"] == "agent_boot"
            assert archive["sha256"] == browser["report"]["sha256"] and archive["verdict"] == "PASS_IN_SCOPE"
            assert all(row["status"] == "SUCCEEDED" for row in attempt["jobs"])
            evidence[name] = {"task": task["id"], "attempt": attempt["id"], "sandbox": sandbox["id"], "plan": attempt["plan_id"],
                              "snapshot": snapshot_id, "collected_facts": len(guest["facts"]), "deployment": deployment["id"],
                              "archive": archive["id"], "verdict": archive["verdict"], "sha256": archive["sha256"]}
    (EVIDENCE / "workflow-evidence.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("Confirmed real browser task to plan, KVM snapshot, software artifact, deployment and archived report links")


if __name__ == "__main__":
    main()
