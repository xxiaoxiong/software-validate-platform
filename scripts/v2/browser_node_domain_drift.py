"""Reconcile actual missing and unregistered libvirt domains on the isolated node."""

import json
import re
from uuid import uuid4

import httpx
from browser_interrupted_creation import owned_resources
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import API, NODE, STAGE, create_assets, post
from playwright.sync_api import expect, sync_playwright
from recovery_faults import confirm_stack, docker


def reconcile(page, client, artifact_name):
    panel = page.get_by_role("article").filter(has=page.get_by_role("heading", name=NODE, exact=True))
    panel.get_by_role("button", name="对账", exact=True).click()
    with page.expect_response(re.compile(r"/execution-nodes/\d+/reconcile(?:\?|$)")) as submitted:
        page.get_by_role("dialog").get_by_role("button", name="确认执行", exact=True).click()
    assert submitted.value.status == 202
    job_id = submitted.value.json()["job_id"]
    job = wait_job(client, job_id, timeout=75)
    assert job["status"] == "SUCCEEDED"
    result = panel.get_by_role("region", name="节点对账结果", exact=True)
    expect(result).to_be_visible()
    expect(page.get_by_role("link", name=f"执行节点对账 #{job_id}", exact=True)).to_be_visible()
    no_overflow(page)
    return result, {"job": job_id, "result": job["result"],
                    "screenshot": screenshot(page, "1440x900", artifact_name)}


def exercise(client, settings, evidence):
    scope, template, *_ = create_assets(client, settings)
    project = int(scope.split("/")[1])
    evidence["project"] = project
    guests = []
    orphan = "vvp-reconcile-audit-" + uuid4().hex[:10]
    orphan_xml = f"<domain type='kvm'><name>{orphan}</name><memory unit='MiB'>128</memory><vcpu>1</vcpu><os><type arch='x86_64'>hvm</type></os></domain>"
    orphan_created = False
    try:
        for label in ("missing-managed-domain", "healthy-managed-control"):
            created = post(client, scope + "sandboxes", name=label, template_id=template, ttl_hours=1)
            path = f"{scope}sandboxes/{created['sandbox']['id']}"
            guests.append(path)
            assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
        missing_path, control_path = guests
        stopped = post(client, missing_path + "/stop")
        assert wait_job(client, stopped["job_id"], timeout=120)["status"] == "SUCCEEDED"
        missing = client.get(missing_path).raise_for_status().json()
        control = client.get(control_path).raise_for_status().json()
        assert missing["state"] == "STOPPED" and control["state"] == "RUNNING"
        assert missing["domain_name"].startswith(f"vvp-{missing['id']}-")
        before = owned_resources(missing["id"], missing["domain_name"], missing["ssh_port"])
        control_before = owned_resources(control["id"], control["domain_name"], control["ssh_port"])
        assert before["domains"] == [missing["domain_name"]] and before["overlays"] and before["reservations"] == ["RESERVED"]
        assert control_before["domains"] and control_before["reservations"] == ["RESERVED"]
        key_path = f"/var/lib/vvp/storage/keys/sandbox-{missing['id']}/id_ed25519"
        docker("exec", "vvpv2recovery-backend-1", "test", "-f", key_path)
        # Remove only the stopped trial's libvirt definition, leaving Agent records and files for recovery.
        docker("exec", NODE, "virsh", "undefine", missing["domain_name"])
        docker("exec", NODE, "sh", "-ec", 'printf "%s" "$1" | virsh define /dev/stdin', "sh", orphan_xml)
        orphan_created = True
        assert orphan in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines()
        evidence.update(missing=missing["domain_name"], orphan=orphan, before=before, control=control["id"])
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, settings["admin"], "1440x900", project_id=project)
            page.get_by_role("link", name="系统管理", exact=True).click()
            sections = page.get_by_role("navigation", name="系统管理栏目")
            sections.get_by_role("button", name="执行节点", exact=True).click()
            panel, evidence["initial_reconcile"] = reconcile(page, client, "node-domain-drift-before-cleanup")
            initial = evidence["initial_reconcile"]["result"]
            assert initial["missing"] == [missing["domain_name"]] and initial["orphans"] == [orphan]
            assert len(initial["pending_cleanup"]) == 1 and initial["pending_cleanup"][0]["cleanup_status"] == "PENDING"
            expect(panel.get_by_text(missing["domain_name"], exact=True)).to_be_visible()
            expect(panel.get_by_text(orphan, exact=True)).to_be_visible()
            sections.get_by_role("button", name="项目资源", exact=True).click()
            page.get_by_role("button", name="立即清理过期沙箱", exact=True).click()
            with page.expect_response(re.compile(r"/system/reap\?project_id=" + str(project) + "$")) as response:
                page.get_by_role("dialog").get_by_role("button", name="确认执行", exact=True).click()
            assert response.value.status == 202
            reap = response.value.json()
            completed = wait_job(client, reap["job_id"], timeout=120)
            assert completed["status"] == "SUCCEEDED" and completed["project_id"] == project
            assert {"sandbox_id": missing["id"], "result": "DELETED"} in completed["result"]["results"]
            state = client.get(missing_path).raise_for_status().json()
            assert (state["state"], state["cleanup_status"]) == ("DELETED", "DONE")
            docker("exec", "vvpv2recovery-backend-1", "sh", "-ec", 'test ! -e "$1"', "sh", key_path)
            after = owned_resources(missing["id"], missing["domain_name"], missing["ssh_port"])
            assert after["reservations"] == ["RELEASED"] and not any(after[k] for k in ("domains", "overlays", "relay_rules"))
            evidence.update(reap_job=reap["job_id"], after=after, credential_removed=True)
            sections.get_by_role("button", name="执行节点", exact=True).click()
            panel, evidence["final_reconcile"] = reconcile(page, client, "node-domain-drift-after-cleanup")
            final = evidence["final_reconcile"]["result"]
            assert final["orphans"] == [orphan] and not (final["missing"] or final["pending_cleanup"])
            expect(panel.get_by_text(orphan, exact=True)).to_be_visible()
            assert orphan in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines()
            assert client.get(control_path).raise_for_status().json()["state"] == "RUNNING"
            assert owned_resources(control["id"], control["domain_name"], control["ssh_port"]) == control_before
            evidence.update(unregistered_domain_preserved=True, healthy_guest_preserved=True)
            browser.close()
    finally:
        if orphan_created:
            docker("exec", NODE, "virsh", "undefine", orphan)
        for path in reversed(guests):
            if client.get(path).raise_for_status().json()["cleanup_status"] != "DONE":
                response = client.delete(path).raise_for_status().json()
                assert wait_job(client, response["job_id"], timeout=210)["status"] == "SUCCEEDED"
        client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()


def main():
    assert BASE == "http://127.0.0.1:18188"
    confirm_stack()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            exercise(client, settings, evidence)
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "node-domain-drift.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
