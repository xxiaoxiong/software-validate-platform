"""Observe periodic TTL cleanup of an interrupted real KVM Guest in the recovery lab."""

import json
import os
import re
import subprocess
import time

import httpx
from browser_interrupted_creation import observe, owned_resources
from browser_sandbox_creation_trace import prepare
from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import API, NODE, STAGE, artifact, create_assets, post
from playwright.sync_api import expect, sync_playwright
from recovery_faults import DATABASE, WORKER, confirm_stack, docker


def apply_test_deadline(project, sandbox_id):
    sql = (
        "update sandboxes set expires_at = now() + interval '3 seconds' "
        f"where id = {int(sandbox_id)} and project_id = {int(project)} and state = 'ERROR' "
        "and detail ? 'creation_recovery_job_id' returning expires_at"
    )
    output = docker("exec", DATABASE, "psql", "-U", "vvp", "-d", "vvp", "-qtAc", sql)
    assert output and len(output.splitlines()) == 1
    return output


def check_reconciliation(client, settings, scope, sandbox, *, retained):
    project = int(scope.split("/")[1])
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, settings["admin"], "1440x900", project_id=project)
        page.get_by_role("link", name="系统管理", exact=True).click()
        page.get_by_role("navigation", name="系统管理栏目").get_by_role("button", name="执行节点", exact=True).click()
        card = page.get_by_role("article").filter(has=page.get_by_role("heading", name=NODE, exact=True))
        card.get_by_role("button", name="对账", exact=True).click()
        with page.expect_response(re.compile(r"/execution-nodes/\d+/reconcile(?:\?|$)")) as submitted:
            page.get_by_role("dialog").get_by_role("button", name="确认执行", exact=True).click()
        assert submitted.value.status == 202
        job_id = submitted.value.json()["job_id"]
        job = wait_job(client, job_id, timeout=60)
        assert job["status"] == "SUCCEEDED"
        result = job["result"]
        assert sandbox["domain_name"] not in result["orphans"] and sandbox["domain_name"] not in result["missing"]
        matches = [row for row in result["pending_cleanup"] if row["sandbox_id"] == sandbox["id"]]
        panel = card.get_by_role("region", name="节点对账结果", exact=True)
        expect(panel).to_be_visible()
        if retained:
            assert len(matches) == 1 and matches[0]["domain_present"] and matches[0]["manual_recovery"]
            expect(panel.get_by_role("link", name=f"沙箱 #{sandbox['id']}", exact=True)).to_be_visible()
        else:
            assert not matches
            expect(panel.get_by_role("link", name=f"沙箱 #{sandbox['id']}", exact=True)).to_have_count(0)
        no_overflow(page)
        return {"job": job_id, "result": result, "screenshot": screenshot(page, "1440x900", f"reconcile-retained-{retained}")}


def run(client, settings, evidence):
    projects = []
    guests = []
    trial = evidence["interrupted"]
    base_image = "/var/lib/libvirt/images/jammy-server-cloudimg-amd64.img"
    try:
        scope, template, snapshot, version, contract, _ = create_assets(client, settings)
        projects.append(scope)
        sibling_scope, sibling_template, *_ = create_assets(client, settings)
        projects.append(sibling_scope)
        sibling = post(client, sibling_scope + "sandboxes", name="ttl-other-project-control",
                       template_id=sibling_template, ttl_hours=1)
        sibling_id = sibling["sandbox"]["id"]
        sibling_path = f"{sibling_scope}sandboxes/{sibling_id}"
        guests.append(sibling_path)
        assert wait_job(client, sibling["job_id"], timeout=240)["status"] == "SUCCEEDED"
        before = client.get(sibling_path).raise_for_status().json()
        sibling_resources = owned_resources(sibling_id, before["domain_name"], before["ssh_port"])
        assert sibling_resources["domains"] and sibling_resources["reservations"] == ["RESERVED"]
        base_before = docker("exec", NODE, "sha256sum", base_image).split()[0]
        asset = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
        recipe = post(client, f"{scope}product-versions/{version}/recipes", name="TTL 启动恢复", mode="native",
                      spec={"steps": [{"name": "核对制品", "command": "test -s /opt/vvp-artifacts/app.py"}]})
        binding = {"snapshot_id": snapshot, "product_version_id": version, "contract_version_id": contract,
                   "artifact_id": asset, "recipe_id": recipe["id"]}
        task = prepare(client, scope, binding, "中断的沙箱到期回收")
        try:
            observe(client, scope, task, template, settings["admin"], trial)
        finally:
            if "sandbox" in trial:
                guests.append(f"{scope}sandboxes/{trial['sandbox']}")
        assert trial["after_interrupt"]["state"] == "ERROR"
        path = guests[-1]
        time.sleep(7)
        retained = client.get(path).raise_for_status().json()
        assert retained["state"] == "ERROR" and retained["cleanup_status"] == "NONE"
        evidence["retained_before_ttl"] = True
        reconcile = os.environ.get("VVP_VERIFY_NODE_RECONCILE") == "1"
        if reconcile:
            docker("exec", NODE, "systemctl", "restart", "vvp-agent")
            assert docker("exec", NODE, "systemctl", "is-active", "vvp-agent") == "active"
            evidence["reconcile_before_ttl"] = check_reconciliation(client, settings, scope, retained, retained=True)
        evidence["accelerated_test_deadline"] = apply_test_deadline(scope.split("/")[1], trial["sandbox"])
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            state = client.get(path).raise_for_status().json()
            if state["state"] == "DELETED" and state["cleanup_status"] == "DONE":
                break
            time.sleep(1)
        else:
            raise TimeoutError("Periodic worker did not clean the expired interrupted Guest")
        released = owned_resources(trial["sandbox"], trial["domain"], trial["relay"])
        assert not any(released[key] for key in ("domains", "overlays", "relay_rules", "terminal_sessions", "preview_sessions"))
        assert released["reservations"] == ["RELEASED"]
        worker_log = subprocess.check_output(["docker", "logs", "--tail", "100", WORKER],
                                             stderr=subprocess.STDOUT, text=True, encoding="utf8", timeout=20)
        assert f"sandbox_ids=[{trial['sandbox']}]" in worker_log
        after = client.get(sibling_path).raise_for_status().json()
        assert after["state"] == "RUNNING" and after["domain_name"] == before["domain_name"]
        assert owned_resources(sibling_id, after["domain_name"], after["ssh_port"]) == sibling_resources
        assert docker("exec", NODE, "sha256sum", base_image).split()[0] == base_before
        if reconcile:
            evidence["reconcile_after_ttl"] = check_reconciliation(client, settings, scope, retained, retained=False)
        evidence.update(after_ttl=released, other_project_control={"path": sibling_path, "unchanged": True},
                        shared_base_sha256=base_before, periodic_worker_logged=True)
    finally:
        for path in reversed(guests):
            current = client.get(path).raise_for_status().json()
            if current["cleanup_status"] != "DONE":
                deleted = client.delete(path).raise_for_status().json()
                assert wait_job(client, deleted["job_id"], timeout=210)["status"] == "SUCCEEDED"
            assert client.get(path).raise_for_status().json()["cleanup_status"] == "DONE"
            evidence["cleaned"].append(path)
        for scope in projects:
            client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()


def main():
    assert BASE == "http://127.0.0.1:18188" and os.environ.get("VVP_CHECK_CREATION_RECOVERY") != "1"
    confirm_stack()
    assert docker("exec", WORKER, "printenv", "VVP_REAP_INTERVAL_SECONDS") == "5"
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE", "interrupted": {}, "cleaned": []}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            run(client, settings, evidence)
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "interrupted-creation-ttl.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
                                                                        encoding="utf8")


if __name__ == "__main__":
    main()
