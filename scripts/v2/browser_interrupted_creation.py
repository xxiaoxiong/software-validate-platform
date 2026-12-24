"""Close Chrome and interrupt the isolated worker during actual KVM creation."""

import json
import os
import re
import time

import httpx
from browser_sandbox_creation_trace import begin, prepare
from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import API, NODE, STAGE, artifact, create_assets, post
from playwright.sync_api import expect, sync_playwright
from recovery_cleanup import reservations
from recovery_faults import DATABASE, WORKER, confirm_stack, docker


def owned_resources(sandbox_id, domain, relay):
    prefix = f"vvp-{sandbox_id}-"
    rules = docker("exec", NODE, "iptables", "-t", "nat", "-S").splitlines()
    counts = docker("exec", DATABASE, "psql", "-U", "vvp", "-d", "vvp", "-tAc",
                    f"select (select count(*) from terminal_sessions where sandbox_id = {sandbox_id}), "
                    f"(select count(*) from preview_sessions where sandbox_id = {sandbox_id})").split("|")
    return {
        "domains": [name for name in docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines() if name.startswith(prefix)],
        "overlays": [name for name in docker("exec", NODE, "ls", "-1", "/var/lib/libvirt/images").splitlines() if name.startswith(prefix)],
        "relay_rules": [rule for rule in rules if re.search(rf"--dport {relay}(?: |$)", rule)],
        "reservations": reservations(sandbox_id),
        "terminal_sessions": int(counts[0]),
        "preview_sessions": int(counts[1]),
        "domain": domain,
    }


def observe(client, scope, task, template, secret, evidence):
    project = int(scope.split("/")[1])
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=project)
        job_id, sandbox_id = begin(page, scope, task, template)
        evidence.update(job=job_id, sandbox=sandbox_id)
        trace = page.get_by_role("region", name="沙箱执行记录", exact=True)
        expect(trace.get_by_text("执行节点创建覆盖盘与虚拟机", exact=True)).to_be_visible(timeout=30_000)
        job = client.get(f"jobs/{job_id}").raise_for_status().json()
        assert job["status"] == "RUNNING" and job["stage"] == "sandbox_booting"
        guest = client.get(f"{scope}sandboxes/{sandbox_id}").raise_for_status().json()
        domain, relay = guest["domain_name"], guest["ssh_port"]
        assert domain.startswith(f"vvp-{sandbox_id}-") and relay > 0
        evidence.update(domain=domain, relay=relay, before_close=screenshot(page, "1440x900", "creation-before-close"))
        browser.close()
        startup_deadline = time.monotonic() + 18
        while time.monotonic() < startup_deadline:
            if f"{domain}-overlay.qcow2" in docker("exec", NODE, "ls", "-1", "/var/lib/libvirt/images").splitlines():
                break
            time.sleep(0.2)
        else:
            raise TimeoutError("The execution node did not start creating the actual overlay")
        assert client.get(f"jobs/{job_id}").raise_for_status().json()["stage"] == "sandbox_booting"
        evidence["overlay_observed_before_worker_kill"] = True
        confirm_stack()
        docker("kill", "--signal=KILL", WORKER)
        docker("start", WORKER)
        stopped = wait_job(client, job_id, timeout=130)
        assert stopped["status"] == "NEEDS_MANUAL_RECOVERY" and stopped["attempts"] == 1
        assert stopped["error"]["error_code"] == "LEASE_EXPIRED"
        before_manual = client.get(f"{scope}sandboxes/{sandbox_id}").raise_for_status().json()
        evidence["after_interrupt"] = {"job": stopped["status"], "attempts": stopped["attempts"],
                                       "state": before_manual["state"], "cleanup": before_manual["cleanup_status"],
                                       "resources": owned_resources(sandbox_id, domain, relay)}
        assert evidence["after_interrupt"]["resources"]["reservations"] == ["RESERVED"]
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=project)
        page.goto(f"{BASE}/{scope}wizard/{task}")
        page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="创建沙箱").click()
        expect(page.get_by_role("link", name=f"任务 #{job_id} 的事件", exact=True)).to_be_visible()
        expect(page.get_by_role("status").filter(has_text="需人工恢复")).to_be_visible()
        current = client.get(f"{scope}validation-tasks/{task}").raise_for_status().json()["current_attempt"]
        assert current["sandbox_id"] == sandbox_id and [row["id"] for row in current["jobs"]] == [job_id]
        no_overflow(page)
        evidence["after_reopen"] = screenshot(page, "1440x900", "creation-interrupted-reopened")
        if os.environ.get("VVP_CHECK_CREATION_RECOVERY") == "1":
            assert before_manual["state"] == "ERROR"
            trace = page.get_by_role("region", name="沙箱执行记录", exact=True)
            expect(trace.get_by_text("租约过期，需核对真实副作用与实例状态，禁止自动重放", exact=True)).to_be_visible()
            page.goto(f"{BASE}/{scope}sandboxes/{sandbox_id}")
            recovery = page.get_by_role("alert").filter(has_text="沙箱创建已中断")
            expect(recovery.get_by_role("link", name="查看创建任务", exact=True)).to_be_visible()
            evidence["recovery_screenshot"] = screenshot(page, "1440x900", "creation-recovery-sandbox")
            page.get_by_role("button", name="删除", exact=True).click()
            with page.expect_response(lambda response: response.request.method == "DELETE" and
                                      response.url.endswith(f"/{scope}sandboxes/{sandbox_id}")) as deleted:
                page.get_by_role("button", name="确认执行", exact=True).click()
            assert deleted.value.status == 202
            evidence["browser_cleanup_job"] = deleted.value.json()["job_id"]
        browser.close()


def clean(client, scope, evidence):
    sandbox_id = evidence["sandbox"]
    guest = f"{scope}sandboxes/{sandbox_id}"
    removed = evidence.get("browser_cleanup_job") or client.delete(guest).raise_for_status().json()["job_id"]
    assert wait_job(client, removed, timeout=210)["status"] == "SUCCEEDED"
    sandbox = client.get(guest).raise_for_status().json()
    assert sandbox["state"] == "DELETED" and sandbox["cleanup_status"] == "DONE"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        resources = owned_resources(sandbox_id, evidence["domain"], evidence["relay"])
        if not any(resources[key] for key in ("domains", "overlays", "relay_rules")):
            break
        time.sleep(1)
    assert resources["reservations"] == ["RELEASED"]
    assert not any(resources[key] for key in ("domains", "overlays", "relay_rules", "terminal_sessions", "preview_sessions"))
    assert client.get(f"jobs/{evidence['job']}").raise_for_status().json()["attempts"] == 1
    evidence["cleanup"] = {"job": removed, "state": sandbox["state"], "resources": resources}


def main():
    assert BASE == "http://127.0.0.1:18188"
    confirm_stack()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
            evidence.update(project=scope, image_probe=probe)
            try:
                asset = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
                recipe = post(client, f"{scope}product-versions/{version}/recipes", name="中断启动验证", mode="native",
                              spec={"steps": [{"name": "核对制品", "command": "test -s /opt/vvp-artifacts/app.py"}]})
                binding = {"snapshot_id": snapshot, "product_version_id": version, "contract_version_id": contract,
                           "artifact_id": asset, "recipe_id": recipe["id"]}
                task = prepare(client, scope, binding, "启动中关闭浏览器与 Worker 中断")
                evidence["task"] = task
                observe(client, scope, task, template, credentials["admin"], evidence)
            finally:
                if "domain" in evidence:
                    clean(client, scope, evidence)
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "interrupted-creation.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
