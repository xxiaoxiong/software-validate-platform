"""Preserve real failure and recovery evidence in two revisions of the same task."""
import json
import os
import uuid

import httpx

from guest_profile import API, ROOT, wait_job

SOURCE = ROOT / "artifacts/test-evidence/p5-deployment"
OUT = ROOT / "artifacts/v2/test-evidence/validation-recovery.json"
SCOPE = "projects/1/"


def execute(client, sample, task_id, revision, evidence):
    payload = {key: sample[key] for key in ("snapshot_id", "artifact_id", "product_version_id", "contract_version_id", "recipe_id")}
    response = client.post(f"{SCOPE}validation-tasks/{task_id}/attempts", json={
        **payload, "revision": revision, "request_key": uuid.uuid4().hex,
    }).raise_for_status().json()
    attempt = response["id"]
    binding = {"validation_attempt_id": attempt}
    evidence.update(attempt_id=attempt, recipe_id=sample["recipe_id"], revision=revision + 1)
    static = client.post(SCOPE + "compatibility-runs", json={**{key: value for key, value in payload.items() if key != "recipe_id"}, **binding})
    run_id = static.raise_for_status().json()["id"]
    plan = client.post(SCOPE + "reproduction-plans", json={"run_id": run_id, **binding}).raise_for_status().json()
    plan_id = plan["id"]
    confirmation = client.post(f"{SCOPE}reproduction-plans/{plan_id}/confirm", json={"note": "样例恢复测试", **binding})
    assert confirmation.raise_for_status().json()["state"] == "CONFIRMED"
    sandbox = client.post(SCOPE + "sandboxes", json={"name": f"v2-recovery-{task_id}-{revision + 1}", "template_id": 1,
                          "plan_id": plan_id, **binding}).raise_for_status().json()
    guest = sandbox["sandbox"]["id"]
    evidence["guest_id"] = guest
    try:
        assert wait_job(client, sandbox["job_id"])["status"] == "SUCCEEDED"
        body = {"sandbox_id": guest, "artifact_id": payload["artifact_id"], "recipe_id": payload["recipe_id"],
                "plan_id": plan_id, "contract_version_id": payload["contract_version_id"], **binding}
        deploy = client.post(SCOPE + "deployment-runs", json=body).raise_for_status().json()
        run_id = deploy["deployment_run"]["id"]
        job = wait_job(client, deploy["job_id"], timeout=210)
        url = f"{SCOPE}deployment-runs/{run_id}"
        run = client.get(url).raise_for_status().json()
        report = client.post(url + "/reports").raise_for_status().json()
        evidence.update(job_id=deploy["job_id"], job_status=job["status"], deployment_id=run_id,
                        deployment_state=run["state"], failed_step=run["result"].get("failed_step"),
                        report_id=report["report_id"], verdict=report["verdict"], artifact_sha256=run["artifact_sha256"])
        return body
    finally:
        removed = client.delete(f"{SCOPE}sandboxes/{guest}").raise_for_status().json()
        evidence["cleanup"] = wait_job(client, removed["job_id"])["status"]
        assert evidence["cleanup"] == "SUCCEEDED"


def main():
    samples = [json.loads((SOURCE / name).read_text(encoding="utf8")) for name in ("native-exit-run.json", "native-after-fix-run.json")]
    evidence = {"failed": {}, "recovered": {}}
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + auth.raise_for_status().json()["access_token"]
        task = client.post(SCOPE + "validation-tasks", json={"title": "V2 样例故障修复与重验", "request_key": uuid.uuid4().hex})
        task_id = task.raise_for_status().json()["id"]
        evidence["task_id"] = task_id
        try:
            stale = execute(client, samples[0], task_id, 0, evidence["failed"])
            failed = evidence["failed"]
            assert failed["deployment_state"] == "FAILED" and failed["failed_step"] in {"service-exits", "assert-running"}
            assert failed["verdict"] == "FAILED"
            execute(client, samples[1], task_id, 1, evidence["recovered"])
            current = evidence["recovered"]
            assert current["deployment_state"] == "SUCCEEDED" and current["job_status"] == "SUCCEEDED"
            assert current["verdict"] == "INCOMPLETE" and current["guest_id"] != failed["guest_id"]
            assert current["artifact_sha256"] == failed["artifact_sha256"]
            assert client.post(SCOPE + "deployment-runs", json=stale).status_code == 409
            history = client.get(f"{SCOPE}validation-tasks/{task_id}").raise_for_status().json()["attempts"]
            assert [item["deployment_run_id"] for item in history] == [current["deployment_id"], failed["deployment_id"]]
            evidence["stale_replay_denied"] = True
        finally:
            OUT.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("Actual native service failure and corrected recovery retained in separate task revisions")


if __name__ == "__main__":
    main()
