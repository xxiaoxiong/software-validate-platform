"""Verify usable, revoked, expired and physically reclaimed preview sessions in the recovery lab."""
import json
import re
import time

import httpx

from guest_profile import ROOT, wait_job
from managed_deployment import API, EVIDENCE, LAUNCH, NODE, STAGE, artifact, create_assets, post
from recovery_faults import confirm_stack, docker


def main():
    confirm_stack()
    evidence = {}
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        project, template, snapshot, version, contract, _ = create_assets(client, credentials)
        software = artifact(client, project, version, "script", "native", ROOT / "fixtures/smoke/app.py")
        recipe = post(client, f"{project}product-versions/{version}/recipes", name="preview-expiry-smoke", mode="native",
                      spec={"steps": [{"name": "launch-sample", "command": LAUNCH}],
                            "checks": [{"name": "http", "type": "http", "url": "http://127.0.0.1:18080/"}]})
        precheck = post(client, project + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                        contract_version_id=contract, artifact_id=software)
        plan = post(client, project + "reproduction-plans", run_id=precheck["id"])
        post(client, f"{project}reproduction-plans/{plan['id']}/confirm", note="预览链接回收实测")
        created = post(client, project + "sandboxes", name="preview-relay-cleanup", template_id=template, plan_id=plan["id"], ttl_hours=1)
        sid = created["sandbox"]["id"]
        path = f"{project}sandboxes/{sid}"
        evidence["sandbox_id"] = sid

        def state(preview):
            rows = client.get(f"{project}preview-sessions", params={"sandbox_id": sid}).raise_for_status().json()
            return next(row["state"] for row in rows if row["id"] == preview["id"])

        def reap():
            job = post(client, "system/reap")
            assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
            return job["job_id"]

        def relay_exists(box, preview):
            port = preview["relay_port"]
            domain = re.escape(box["domain_name"])
            rules = docker("exec", NODE, "iptables", "-t", "nat", "-S")
            return bool(re.search(rf'--dport {port} .*--comment "?{domain}"? ', rules))

        try:
            assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
            box = client.get(path).raise_for_status().json()
            job = post(client, project + "deployment-runs", sandbox_id=sid, artifact_id=software, recipe_id=recipe["id"],
                       plan_id=plan["id"], contract_version_id=contract)
            assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
            preview_path = path + "/preview-sessions"
            active = post(client, preview_path, port=18080, ttl_seconds=120)
            with httpx.Client(trust_env=False, timeout=10) as guest_app:
                assert "Delivery check" in guest_app.get(active["url"]).raise_for_status().text and relay_exists(box, active)
                docker("exec", NODE, "systemctl", "stop", "vvp-agent")
                try:
                    revoke = client.delete(f"{project}preview-sessions/{active['id']}")
                    assert revoke.status_code == 202 and state(active) == "REVOKING"
                    assert guest_app.get(active["url"]).status_code == 403 and relay_exists(box, active)
                    evidence["offline_revoke"] = {"http": 202, "token_denied": 403, "held_relay_port": active["relay_port"]}
                finally:
                    docker("exec", NODE, "systemctl", "start", "vvp-agent")
                evidence["revoke_cleanup_job"] = reap()
                assert state(active) == "REVOKED" and not relay_exists(box, active)

                expiring = post(client, preview_path, port=18080, ttl_seconds=60)
                assert expiring["relay_port"] == active["relay_port"]
                assert guest_app.get(expiring["url"]).status_code == 200 and relay_exists(box, expiring)
                docker("exec", NODE, "systemctl", "stop", "vvp-agent")
                try:
                    deadline = time.monotonic() + 75
                    while guest_app.get(expiring["url"]).status_code == 200:
                        assert time.monotonic() < deadline
                        time.sleep(1)
                    assert guest_app.get(expiring["url"]).status_code == 403 and state(expiring) == "EXPIRED"
                    assert relay_exists(box, expiring)
                    evidence["expiry_during_outage_job"] = reap()
                    assert state(expiring) == "REVOKING" and relay_exists(box, expiring)
                finally:
                    docker("exec", NODE, "systemctl", "start", "vvp-agent")
                evidence["expiry_cleanup_job"] = reap()
                assert state(expiring) == "EXPIRED" and not relay_exists(box, expiring)
                replacement = post(client, preview_path, port=18080, ttl_seconds=120)
                assert replacement["relay_port"] == expiring["relay_port"]
                assert guest_app.get(expiring["url"]).status_code == 403
                assert guest_app.get(replacement["url"]).status_code == 200 and relay_exists(box, replacement)
                evidence["expired_token_denied_after_reuse"] = True
        finally:
            deleted = client.delete(path).raise_for_status().json()
            assert wait_job(client, deleted["job_id"])["status"] == "SUCCEEDED"
            assert client.get(path).raise_for_status().json()["cleanup_status"] == "DONE"
            evidence["cleanup_job"] = deleted["job_id"]
            (EVIDENCE / "preview-expiry.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Real preview revoke and expiry deny access during Agent outages, then reclaim the relay for safe reuse")


if __name__ == "__main__":
    main()
