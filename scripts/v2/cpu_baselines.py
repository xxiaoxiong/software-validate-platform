"""Measure real v2/v3 instruction visibility and execution through the current planner."""
import json
import os
import time

import httpx

from guest_profile import API, ROOT, wait_job

EVIDENCE = ROOT / "artifacts/v2/test-evidence"
CASES = (("v2", "p0-03-kvm-v2"), ("v3", "p0-02-kvm-v3"))


def run(client, sample, label, source):
    scope = "projects/1"
    path = source / "guest-environment-report.json"
    with path.open("rb") as stream:
        imported = client.post(f"{scope}/environment-reports/import", files={"file": (path.name, stream, "application/json")},
                               data={"host_alias": f"real-guest-cpu-{label}"}).raise_for_status().json()
    check = client.post(f"{scope}/compatibility-runs", json={
        "snapshot_id": imported["id"], **{key: sample[key] for key in ("product_version_id", "artifact_id", "contract_version_id")},
    }).raise_for_status().json()
    plan = client.post(f"{scope}/reproduction-plans", json={"run_id": check["id"]}).raise_for_status().json()
    intended = f"x86-64-{label}"
    cpu = plan["plan"]["cpu"]
    assert plan["route"] == "L2" and cpu["baseline_required"] == cpu["baseline_selected"] == intended, cpu
    assert cpu["baseline_exact"] is True
    confirmed = client.post(f"{scope}/reproduction-plans/{plan['id']}/confirm", json={"note": f"V2 CPU 实测 {intended}"})
    assert confirmed.raise_for_status().json()["state"] == "CONFIRMED"
    created = client.post(f"{scope}/sandboxes", json={"name": f"v2-cpu-{label}-{time.time_ns() // 1_000_000}",
                          "template_id": 1, "plan_id": plan["id"], "ttl_hours": 1}).raise_for_status().json()
    guest = created["sandbox"]["id"]
    endpoint = f"{scope}/sandboxes/{guest}"
    record = {"source_snapshot": imported["id"], "plan": plan["id"], "sandbox": guest, "job": created["job_id"]}
    try:
        job = wait_job(client, created["job_id"])
        assert job["status"] == "SUCCEEDED", job.get("error")
        actual = client.get(endpoint).raise_for_status().json()
        assert actual["backend"] == "kvm" and actual["cpu_config"]["baseline"] == intended
        snapshot = actual["detail"]["guest_snapshot_id"]
        details = client.get(f"{scope}/environment-snapshots/{snapshot}").raise_for_status().json()
        facts = {item["fact_key"]: item["value"] for item in details["facts"]}
        record.update(baseline=intended, real_snapshot=snapshot, flags=facts["cpu.flags"],
                      avx2=facts["cpu.instruction_probe.avx2"], aes=facts["cpu.instruction_probe.aes"])
        assert ("avx2" in record["flags"]) == (label == "v3")
        assert record["avx2"]["executed"] == (label == "v3")
    finally:
        removed = client.delete(endpoint).raise_for_status().json()
        record["cleanup_job"] = removed["job_id"]
        record["cleanup"] = wait_job(client, removed["job_id"])["status"]
        (EVIDENCE / f"cpu-baseline-{label}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    assert record["cleanup"] == "SUCCEEDED"
    return record


def main():
    source = ROOT / "artifacts/test-evidence"
    sample = json.loads((source / "p5-deployment/native-after-fix-run.json").read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        authenticated = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + authenticated.raise_for_status().json()["access_token"]
        result = {label: run(client, sample, label, source / folder) for label, folder in CASES}
    (EVIDENCE / "cpu-baselines.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("Measured distinct AVX2 visibility and execution on v2 and v3 KVM guests")


if __name__ == "__main__":
    main()
