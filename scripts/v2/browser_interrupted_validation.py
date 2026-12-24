"""Resume a validation task in a new KVM Guest after a real worker interruption."""

import json
import re
from uuid import uuid4

import httpx
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import API, LAUNCH, NODE, STAGE, artifact, create_assets, post, wait_for_process_marker
from playwright.sync_api import expect, sync_playwright
from recovery_faults import WORKER, confirm_stack, docker, inspect_old_step
from report_archive_audit import audit_report


def execute_next_attempt(client, scope, task_id, template, recipe_id, secret, guests, evidence):
    project = int(scope.split("/")[1])
    workspace = f"{BASE}/{scope}wizard/{task_id}"
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=project)
        original = client.get(f"{scope}validation-tasks/{task_id}").raise_for_status().json()["current_attempt"]
        pending = []
        deployment_read = re.compile(rf"/api/v1/{scope}deployment-runs/{original['deployment_run_id']}$")
        page.route(deployment_read, lambda route: pending.append(route))
        with page.expect_request(deployment_read):
            page.goto(workspace)
        next_attempt = page.get_by_role("button", name="准备新尝试", exact=True)
        expect(next_attempt).to_be_disabled()
        assert len(pending) == 1
        pending.pop().continue_()
        page.unroute(deployment_read)
        expect(next_attempt).to_be_enabled()
        evidence["new_attempt_waited_for_restore"] = True
        next_attempt.click()
        page.get_by_label("部署配方", exact=True).select_option(str(recipe_id))
        page.get_by_role("button", name="下一步：兼容性预检", exact=True).click()
        with page.expect_response(re.compile(rf"/validation-tasks/{task_id}/attempts$")) as started:
            page.get_by_role("button", name="执行兼容性预检", exact=True).click()
        attempt = started.value.json()
        assert started.value.status == 201 and attempt["revision"] == 2
        assert all(attempt[key] is None for key in ("plan_id", "sandbox_id", "deployment_run_id", "report_id"))
        evidence["attempt"] = attempt["id"]
        page.get_by_role("button", name="下一步：生成复现计划", exact=True).click()
        page.get_by_role("button", name="生成复现计划", exact=True).click()
        page.get_by_placeholder("确认说明").fill("复核旧执行单元后在全新沙箱验证")
        page.get_by_role("button", name="确认计划", exact=True).click()
        page.get_by_role("button", name="下一步：创建沙箱", exact=True).click()
        page.get_by_label("沙箱模板", exact=True).select_option(str(template))
        page.get_by_placeholder("沙箱名称（可选）").fill("worker-recovery-clean-guest")
        with page.expect_response(re.compile(r"/sandboxes$")) as created:
            page.get_by_role("button", name="创建沙箱", exact=True).click()
        assert created.value.status == 202
        created_guest = created.value.json()
        guest_id = created_guest["sandbox"]["id"]
        guests.append(guest_id)
        assert guest_id != guests[0]
        assert wait_job(client, created_guest["job_id"], timeout=240)["status"] == "SUCCEEDED"
        guest_path = f"{scope}sandboxes/{guest_id}"
        guest = client.get(guest_path).raise_for_status().json()
        orphan = client.get(guest_path + "/files/content", params={"path": "/home/vvp/managed-cancel.pid"})
        assert guest["backend"] == "kvm" and orphan.status_code == 404
        evidence.update(sandbox=guest_id, domain=guest["domain_name"], old_file_absent_http=orphan.status_code)
        page.goto(workspace)
        navigation = page.get_by_role("navigation", name="验证操作步骤")
        navigation.get_by_role("button", name="执行部署").click()
        with page.expect_response(re.compile(r"/deployment-runs$")) as deployed:
            page.get_by_role("button", name="执行部署", exact=True).last.click()
        assert deployed.value.status == 202
        deployment = deployed.value.json()
        run_id = deployment["deployment_run"]["id"]
        job = wait_job(client, deployment["job_id"], timeout=210)
        assert job["status"] == "SUCCEEDED" and job["attempts"] == 1
        run = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
        measured = run["check_runs"][0]["items"]
        assert run["state"] == "SUCCEEDED" and measured[0]["name"] == "HTTP 探测" and measured[0]["status"] == "PASS"
        evidence.update(run=run_id, job=deployment["job_id"], artifact_sha256=run["artifact_sha256"], checks=measured)
        page.get_by_role("button", name="下一步：查看自动检查", exact=True).click(timeout=45_000)
        no_overflow(page)
        evidence["checks_screenshot"] = screenshot(page, "1440x900", "recovered-attempt-http-check")
        navigation.get_by_role("button", name="生成报告").click()
        with page.expect_response(re.compile(rf"/deployment-runs/{run_id}/reports$")) as archived:
            page.get_by_role("button", name="生成报告", exact=True).last.click()
        report = archived.value.json()
        assert archived.value.status == 201 and report["verdict"] == "INCOMPLETE"
        evidence["report"] = report["report_id"]
        page.get_by_text("尝试历史（2）", exact=True).click()
        page.get_by_role("link", name=re.compile(r"^v1 ·")).click()
        expect(page.get_by_role("heading", name=re.compile(r"^验证尝试 #"))).to_be_visible()
        evidence["old_attempt_screenshot"] = screenshot(page, "1440x900", "recovered-task-original-attempt")
        browser.close()
    return report


def exercise(client, secret, settings, evidence):
    scope, template, snapshot, version, contract, probe = create_assets(client, settings)
    guests = []
    evidence.update(project=scope, image_probe_job=probe, old={}, recovered={}, cleanup=[])
    old = evidence["old"]
    try:
        software = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
        recipe_path = f"{scope}product-versions/{version}/recipes"
        initial = post(client, recipe_path, name="中断的安装", mode="native", spec={
            "steps": [{"name": "track-long-lived-shell", "command": "echo $$ > /home/vvp/managed-cancel.pid; sleep 65 & wait",
                       "timeout_seconds": 120}], "checks": [{"name": "space", "type": "disk", "min_free_mb": 128}],
        })
        fixed = post(client, recipe_path, name="重新验证 HTTP 服务", mode="native", spec={
            "steps": [{"name": "启动实际 HTTP 服务", "command": LAUNCH}],
            "checks": [{"name": "HTTP 探测", "type": "http", "url": "http://127.0.0.1:18080/"}],
        })
        task = post(client, scope + "validation-tasks", title="Worker 中断后的真实交付恢复", request_key=uuid4().hex)["id"]
        evidence["task"] = task
        task_url = f"{scope}validation-tasks/{task}"
        selections = {"snapshot_id": snapshot, "product_version_id": version, "artifact_id": software, "contract_version_id": contract}
        attempt = post(client, task_url + "/attempts", **selections, recipe_id=initial["id"], revision=0, request_key=uuid4().hex)
        binding = {"validation_attempt_id": attempt["id"]}
        check = post(client, scope + "compatibility-runs", **selections, **binding)
        plan = post(client, scope + "reproduction-plans", run_id=check["id"], **binding)
        post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="隔离 KVM 受控实测", **binding)
        created = post(client, scope + "sandboxes", name="worker-interrupted-guest", template_id=template, plan_id=plan["id"], **binding)
        guest_id = created["sandbox"]["id"]
        guests.append(guest_id)
        assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
        guest_path = f"{scope}sandboxes/{guest_id}"
        old_domain = client.get(guest_path).raise_for_status().json()["domain_name"]
        deployment_body = {"sandbox_id": guest_id, "artifact_id": software, "recipe_id": initial["id"],
                           "plan_id": plan["id"], "contract_version_id": contract}
        deployment = post(client, scope + "deployment-runs", **deployment_body, **binding)
        run_id, job_id = deployment["deployment_run"]["id"], deployment["job_id"]
        old.update(attempt=attempt["id"], sandbox=guest_id, domain=old_domain, run=run_id, job=job_id)
        old["real_pid"] = wait_for_process_marker(client, guest_path)
        active = client.post(task_url + "/attempts", json={**selections, "recipe_id": fixed["id"], "revision": 1, "request_key": uuid4().hex})
        assert active.status_code == 409 and active.json()["error_code"] == "ATTEMPT_RUNNING"
        old["active_replacement_denied_http"] = active.status_code
        confirm_stack()
        docker("kill", "--signal=KILL", WORKER)
        docker("start", WORKER)
        interrupted = wait_job(client, job_id, timeout=130)
        assert interrupted["status"] == "NEEDS_MANUAL_RECOVERY" and interrupted["attempts"] == 1
        inspect_old_step(client, scope, run_id, secret, old)
        same_guest = client.post(scope + "deployment-runs", json=deployment_body)
        assert same_guest.status_code == 409 and same_guest.json()["error_code"] == "ATTEMPT_REQUIRED"
        old["unbound_redeployment"] = {"status": same_guest.status_code, "error": same_guest.json()["error_code"]}
        duplicate = post(client, scope + "deployment-runs", **deployment_body, **binding)
        assert duplicate["duplicate"] and duplicate["job_id"] == job_id and duplicate["deployment_run"]["id"] == run_id
        old["bound_redeployment_reused_original"] = True
        run_url = f"{scope}deployment-runs/{run_id}"
        report = post(client, run_url + "/reports")
        assert report["verdict"] == "INCOMPLETE"
        old.update(report=report["report_id"], sha256=report["sha256"])
        new_report = execute_next_attempt(client, scope, task, template, fixed["id"], secret, guests, evidence["recovered"])
        stale = client.post(scope + "deployment-runs", json={**deployment_body, **binding})
        assert stale.status_code == 409 and stale.json()["error_code"] == "STALE_ATTEMPT"
        evidence["stale_attempt_replay"] = {"status": stale.status_code, "error": stale.json()["error_code"]}
        old_run = client.get(run_url).raise_for_status().json()
        history = client.get(task_url).raise_for_status().json()["attempts"]
        assert len(history) == 2 and [row["id"] for row in history] == [evidence["recovered"]["attempt"], old["attempt"]]
        for retained, saved in zip(history, (evidence["recovered"], old), strict=True):
            assert (retained["sandbox_id"], retained["deployment_run_id"], retained["report_id"]) == (
                saved["sandbox"], saved["run"], saved["report"])
        assert old_run["state"] == "UNKNOWN" and old_run["artifact_sha256"] == evidence["recovered"]["artifact_sha256"]
        assert evidence["recovered"]["domain"] != old_domain
        assert client.get(f"jobs/{job_id}").raise_for_status().json()["attempts"] == 1
        for saved_report in (report, new_report):
            audited = audit_report(client, scope.rstrip("/"), {"id": saved_report["report_id"], "verdict": saved_report["verdict"]})
            assert audited["downloaded_sha256"] == saved_report["sha256"] and audited["file_hash_matches"] and audited["content_hash_matches"]
            evidence.setdefault("archives", []).append(audited)
        evidence["history"] = [{"attempt": row["id"], "run": row["deployment_run_id"], "report": row["report_id"]} for row in history]
    finally:
        for guest in reversed(guests):
            url = f"{scope}sandboxes/{guest}"
            deleted = client.delete(url).raise_for_status().json()
            assert wait_job(client, deleted["job_id"], timeout=210)["status"] == "SUCCEEDED"
            assert client.get(url).raise_for_status().json()["cleanup_status"] == "DONE"
            domains = docker("exec", NODE, "virsh", "list", "--all", "--name").splitlines()
            assert not any(name.startswith(f"vvp-{guest}-") for name in domains)
            evidence["cleanup"].append({"sandbox": guest, "job": deleted["job_id"], "domain_removed": True})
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
            exercise(client, settings["admin"], settings, evidence)
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-interrupted-validation.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
                                                                     encoding="utf8")


if __name__ == "__main__":
    main()
