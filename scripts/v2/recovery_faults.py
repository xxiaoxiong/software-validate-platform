"""Inject worker, database, and Agent interruptions only in the isolated recovery stack."""
import json
import subprocess
import time

import httpx
from browser_workbench import BASE, login, no_overflow, screenshot
from browser_workbench import EVIDENCE as BROWSER_EVIDENCE
from guest_profile import ROOT, wait_job
from managed_deployment import (
    API,
    EVIDENCE,
    NODE,
    STAGE,
    artifact,
    create_assets,
    post,
    wait_for_process_marker,
)
from playwright.sync_api import expect, sync_playwright

PROJECT = "vvpv2recovery"
WORKER = PROJECT + "-worker-1"
DATABASE = PROJECT + "-postgres-1"
OUT = EVIDENCE / "recovery-faults.json"
RECOVERY_UI = BASE == "http://127.0.0.1:18188"


def docker(*arguments):
    return subprocess.check_output(["docker", *arguments], text=True, encoding="utf8", timeout=40).strip()


def confirm_stack():
    for container in (WORKER, DATABASE):
        assert docker("inspect", "--format", '{{index .Config.Labels "com.docker.compose.project"}}', container) == PROJECT
    assert docker("inspect", "--format", '{{index .Config.Labels "vvp.owner"}}', NODE) == "vvp-v2-recovery"


def await_readiness(client, status):
    deadline = time.monotonic() + 75
    last_response = None
    while time.monotonic() < deadline:
        try:
            response = client.get("http://127.0.0.1:18100/readyz", timeout=10)
            last_response = response.status_code
            if response.status_code == status:
                return {"status": status, "response_ms": round(response.elapsed.total_seconds() * 1000)}
        except httpx.HTTPError as error:
            last_response = type(error).__name__
        time.sleep(0.5)
    raise TimeoutError(f"Backend readiness did not reach {status}. Last observed result: {last_response}")


def inspect_old_step(client, scope, run_id, secret, checks):
    route = f"{scope}deployment-runs/{run_id}/recovery"
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=int(scope.split("/")[1]))
        page.goto(f"{BASE}/{scope}deployments/{run_id}?tab=steps")
        panel = page.get_by_role("region", name="人工恢复", exact=True)
        button = panel.get_by_role("button", name="核验旧执行单元", exact=True)
        with page.expect_response(lambda response: response.url.endswith(route)) as probed:
            button.click()
        active = probed.value.json()
        assert probed.value.status == 200 and active["state"] == "active" and active["step"] == "track-long-lived-shell"
        expect(panel.get_by_role("status")).to_contain_text("旧执行单元仍在运行或退出中")
        no_overflow(page)
        active_image = screenshot(page, "1440x900", "deployment-old-unit-active")
        deadline = time.monotonic() + 155
        while time.monotonic() < deadline:
            observed = client.get(route).raise_for_status().json()
            if observed["state"] in {"not_present", "stopped"}:
                break
            time.sleep(2)
        else:
            raise TimeoutError("The actual Guest execution unit did not stop during the test")
        with page.expect_response(lambda response: response.url.endswith(route)) as reprobed:
            button.click()
        stopped = reprobed.value.json()
        assert reprobed.value.status == 200 and stopped["state"] in {"not_present", "stopped"}
        assert stopped["unit"] == active["unit"]
        expect(panel.get_by_role("status")).to_contain_text("本次核验后部署仍需人工恢复")
        checks["recovery_readback"] = {
            "active": active, "stopped": stopped, "active_screenshot": active_image,
            "stopped_screenshot": screenshot(page, "1440x900", "deployment-old-unit-stopped"),
        }
        browser.close()


def main():
    confirm_stack()
    out = BROWSER_EVIDENCE / OUT.name if RECOVERY_UI else OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    evidence = {"checks": {}}
    checks = evidence["checks"]
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=API, timeout=40, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        try:
            scope, template, snapshot, version, contract, image_probe = create_assets(client, credentials)
            software = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
            recipe = post(client, f"{scope}product-versions/{version}/recipes", name="managed-worker-loss", mode="native", spec={
                "steps": [{"name": "track-long-lived-shell",
                           "command": "echo $$ > /home/vvp/managed-cancel.pid; sleep 125 & wait",
                           "timeout_seconds": 120}], "checks": [{"name": "space", "type": "disk", "min_free_mb": 128}],
            })
            static = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                          contract_version_id=contract, artifact_id=software)
            plan = post(client, scope + "reproduction-plans", run_id=static["id"])
            post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="隔离 Worker 故障演练")
            created = post(client, scope + "sandboxes", name="fault-injection-worker", template_id=template, plan_id=plan["id"], ttl_hours=1)
            guest = f"{scope}sandboxes/{created['sandbox']['id']}"
            evidence.update(project=scope, sandbox=created["sandbox"]["id"], image_probe_job=image_probe)
            try:
                assert wait_job(client, created["job_id"])["status"] == "SUCCEEDED"
                box = client.get(guest).raise_for_status().json()
                domain = box["domain_name"]
                assert domain.startswith(f"vvp-{box['id']}-")

                docker("exec", NODE, "systemctl", "stop", "vvp-agent")
                try:
                    agent_url = f"execution-nodes/{box['node_id']}/sync"
                    unavailable = client.post(agent_url, timeout=20)
                    assert unavailable.status_code in {502, 503, 504}, unavailable.status_code
                    assert docker("exec", NODE, "virsh", "domstate", domain) == "running"
                    checks["agent_outage_preserves_running_domain"] = unavailable.status_code
                finally:
                    docker("exec", NODE, "systemctl", "start", "vvp-agent")
                sync = post(client, agent_url)
                assert sync["status"] == "ONLINE"
                checks["agent_sync_after_restart"] = True

                bindings = {"sandbox_id": box["id"], "artifact_id": software, "recipe_id": recipe["id"],
                            "plan_id": plan["id"], "contract_version_id": contract}
                deploy = post(client, scope + "deployment-runs", **bindings)
                run_id, job_id = deploy["deployment_run"]["id"], deploy["job_id"]
                evidence["deployment"] = {"run_id": run_id, "job_id": job_id, "real_pid": wait_for_process_marker(client, guest)}
                confirm_stack()
                docker("kill", "--signal=KILL", WORKER)
                docker("start", WORKER)
                recovered = wait_job(client, job_id, timeout=130)
                detail = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
                assert recovered["status"] == "NEEDS_MANUAL_RECOVERY" and recovered["attempts"] == 1
                assert detail["state"] == "UNKNOWN"
                evidence["deployment"].update(job_status=recovered["status"], run_state=detail["state"], attempts=recovered["attempts"])
                checks["worker_loss_does_not_replay_managed_step"] = True
                if RECOVERY_UI:
                    inspect_old_step(client, scope, run_id, credentials["admin"], checks)
                    conflict = client.post(scope + "deployment-runs", json=bindings)
                    assert conflict.status_code == 409 and conflict.json()["error_code"] == "DEPLOYMENT_CONFLICT"
                    checks["same_guest_redeployment_denied_after_verification"] = conflict.status_code
                saved = client.post(f"{scope}deployment-runs/{run_id}/reports").raise_for_status().json()
                assert saved["verdict"] != "PASS_IN_SCOPE"

                confirm_stack()
                docker("stop", "--time", "5", DATABASE)
                try:
                    live = client.get("http://127.0.0.1:18100/healthz", timeout=5).raise_for_status()
                    assert live.text == "ok"
                    checks["api_liveness_during_database_outage"] = live.status_code
                    checks["database_outage_readiness"] = await_readiness(client, 503)
                finally:
                    docker("start", DATABASE)
                checks["database_recovered_readiness"] = await_readiness(client, 200)
                restored = client.get(f"jobs/{job_id}").raise_for_status().json()
                assert restored["status"] == "NEEDS_MANUAL_RECOVERY" and restored["attempts"] == 1
            finally:
                deleted = client.delete(guest).raise_for_status().json()
                evidence["cleanup_job"] = deleted["job_id"]
                assert wait_job(client, deleted["job_id"])["status"] == "SUCCEEDED"
                assert client.get(guest).raise_for_status().json()["cleanup_status"] == "DONE"
                assert not any(item.startswith(f"vvp-{evidence['sandbox']}-") for item in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines())
                checks["faulted_guest_removed"] = True
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
            evidence["status"] = "PASS"
        finally:
            out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("Agent restart, real worker loss, database disconnect/recovery, and isolated resource cleanup verified")


if __name__ == "__main__":
    main()
