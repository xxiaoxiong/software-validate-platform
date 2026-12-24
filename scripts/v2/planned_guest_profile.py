"""Verify real measured customer-profile inputs and a Guest-side configuration failure gate."""
import json
import os

import httpx

from guest_profile import API as MAIN_API, ROOT, wait_job
from managed_deployment import API, EVIDENCE, LAUNCH, STAGE, artifact, create_assets, post


def measured_report():
    source = json.loads((EVIDENCE / "guest-system-profile.json").read_text(encoding="utf8"))
    with httpx.Client(base_url=MAIN_API, timeout=45, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        box = client.get(f"projects/1/sandboxes/{source['sandbox_id']}").raise_for_status().json()
        snapshot = box["detail"]["guest_snapshot_id"]
        payload = client.get(f"projects/1/environment-snapshots/{snapshot}/raw").raise_for_status().content
    data = json.loads(payload)
    facts = {row["fact_key"]: row.get("value") for row in data["facts"]}
    assert facts["param.timezone"] == "Asia/Shanghai" and str(facts["param.sysctl.vm.swappiness"]) == "33"
    output = EVIDENCE / "profile-source-guest-report.json"
    output.write_bytes(payload)
    return output, snapshot


def imported_target(client, scope, project, snapshot):
    with httpx.Client(base_url=MAIN_API, timeout=45, trust_env=False) as source:
        auth = post(source, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        source.headers["Authorization"] = "Bearer " + auth["access_token"]
        payload = source.get(f"projects/{project}/environment-snapshots/{snapshot}/raw").raise_for_status().content
    return client.post(scope + "environment-reports/import",
                       files={"file": (f"measured-{snapshot}.json", payload, "application/json")},
                       data={"host_alias": f"measured-image-target-{snapshot}"}).raise_for_status().json()["id"]


def provision(client, scope, template, plan, recipe, artifact_id, contract, label):
    created = post(client, scope + "sandboxes", name=f"managed-profile-{label}", template_id=template,
                   plan_id=plan, ttl_hours=1)
    guest_id = created["sandbox"]["id"]
    url = f"{scope}sandboxes/{guest_id}"
    record = {"sandbox": guest_id, "creation_job": created["job_id"]}
    try:
        assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
        box = client.get(url).raise_for_status().json()
        record.update(reproduction=box["repro_status"], application=box["environment_config"])
        deployment = client.post(scope + "deployment-runs", json={
            "sandbox_id": guest_id, "artifact_id": artifact_id, "recipe_id": recipe, "plan_id": plan,
            "contract_version_id": contract,
        })
        record["deployment_response"] = deployment.status_code
        if label == "unsupported-zone":
            assert box["environment_config"]["status"] == "FAILED" and box["repro_status"] == "BLOCKED"
            assert deployment.status_code == 409
            record["deployment_error"] = deployment.json()["error_code"]
        else:
            assert box["environment_config"]["status"] == "APPLIED"
            values = {row["key"]: row["measured"] for row in box["environment_config"]["items"]}
            assert values["param.timezone"] == "Asia/Shanghai" and values["param.sysctl.vm.swappiness"] == "33"
            job = deployment.raise_for_status().json()
            assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
            actual = client.get(f"{scope}deployment-runs/{job['deployment_run']['id']}").raise_for_status().json()
            assert actual["state"] == "SUCCEEDED" and actual["result"]["checks_summary"]["passed"] == 1
            record["successful_deployment"] = actual["id"]
    finally:
        removal = client.delete(url).raise_for_status().json()
        record["cleanup"] = wait_job(client, removal["job_id"])["status"]
        (EVIDENCE / f"profile-plan-{label}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    assert record["cleanup"] == "SUCCEEDED"
    return record


def main():
    report, actual_source_id = measured_report()
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        scope, template, snapshot, version, contract, probe = create_assets(client, credentials, report)
        artifact_id = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
        recipe = post(client, f"{scope}product-versions/{version}/recipes", name="real profile deployment", mode="native",
                      spec={"steps": [{"name": "native-service", "command": LAUNCH}],
                            "checks": [{"name": "native-http", "type": "http", "url": "http://127.0.0.1:18080/"}]})
        checked = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                       contract_version_id=contract, artifact_id=artifact_id)
        plan = post(client, scope + "reproduction-plans", run_id=checked["id"])
        profile = plan["plan"]["environment_spec"]["system_profile"]
        assert profile == {"version": 1, "timezone": "Asia/Shanghai", "vm_swappiness": 33}
        image_matching = {"exact": plan["plan"]["image"]["match"]}
        assert image_matching["exact"]["grade"] == "EXACT"
        for source, expected in ((43, "APPROXIMATE"), (126, "MISMATCH")):
            incoming = imported_target(client, scope, 1, source)
            comparison = post(client, scope + "compatibility-runs", snapshot_id=incoming, product_version_id=version,
                              contract_version_id=contract, artifact_id=artifact_id)
            candidate = post(client, scope + "reproduction-plans", run_id=comparison["id"])
            match = candidate["plan"]["image"]["match"]
            assert match["grade"] == expected, match
            reasons = candidate["plan"]["blocking_reasons"]
            saved = {"plan": candidate["id"], "source_snapshot": source, "match": match, "blocking_reasons": reasons}
            if expected == "MISMATCH":
                assert "OS_IMAGE_RELEASE_MISMATCH" in reasons and candidate["state"] == "DRAFT_MANUAL_REVIEW"
                post(client, f"{scope}reproduction-plans/{candidate['id']}/confirm", note="实测不匹配，记录拒绝创建沙箱")
                blocked = client.post(scope + "sandboxes", json={"name": "mismatched-os", "template_id": template,
                                                                "plan_id": candidate["id"]})
                assert blocked.status_code == 409 and blocked.json()["error_code"] == "PLAN_IMAGE_OS_MISMATCH"
                saved["create_denial"] = blocked.json()["error_code"]
            image_matching[expected.lower()] = saved
        post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="来源于已实测 Guest 的脱敏客户样例")
        template_data = next(row for row in client.get(scope + "sandbox-templates").raise_for_status().json() if row["id"] == template)
        unsupported = post(client, scope + "sandbox-templates", os_image_id=template_data["os_image_id"], name="unknown-timezone",
                           init={"system_profile": {"version": 1, "timezone": "Vvp/Unavailable_Zone"}},
                           disk_gb=18, vcpu=1, memory_mb=1536, network={"mode": "isolated"})
        healthy = provision(client, scope, template, plan["id"], recipe["id"], artifact_id, contract, "success")
        failed = provision(client, scope, unsupported["id"], plan["id"], recipe["id"], artifact_id, contract, "unsupported-zone")
        evidence = {"source_snapshot": actual_source_id, "imported_snapshot": snapshot, "plan_id": plan["id"], "profile": profile,
                    "image_probe_job": probe, "image_matching": image_matching, "success": healthy, "failure": failed}
        (EVIDENCE / "planned-profile.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("Real profile imported, applied and deployed; unavailable Guest timezone fails configuration and blocks deployment")


if __name__ == "__main__":
    main()
