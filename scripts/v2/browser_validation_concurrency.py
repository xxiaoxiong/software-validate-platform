"""Test two Chrome tabs and coincident API writes against one real validation workflow."""
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post


def submit_together(client, url, payload, status):
    barrier = threading.Barrier(2)

    def request():
        barrier.wait(timeout=5)
        response = client.post(url, json=payload)
        assert response.status_code == status, response.text[:300]
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(request) for _ in range(2)]
        return [result.result() for result in requests]


def verify_tabs(client, password, scope, foreign, old, next_contract, evidence):
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        first, stale = context.new_page(), context.new_page()
        project = int(scope.split("/")[1])
        login(first, password, "1440x900", project_id=project)
        task_id = old["task"]
        workspace = f"{BASE}/{scope}wizard/{task_id}"
        for tab in (first, stale):
            tab.goto(workspace)
            expect(tab.get_by_role("button", name="准备新尝试", exact=True)).to_be_visible()
            tab.get_by_role("button", name="准备新尝试", exact=True).click()
            tab.get_by_label("已发布契约", exact=True).select_option(str(next_contract))
            tab.get_by_role("button", name="下一步：兼容性预检", exact=True).click()
            expect(tab.get_by_text("尚未执行预检。", exact=True)).to_be_visible()

        with first.expect_response(re.compile(r"/compatibility-runs$")) as precheck:
            first.get_by_role("button", name="执行兼容性预检", exact=True).click()
        assert precheck.value.status == 201
        new_check = precheck.value.json()["id"]
        expect(first.get_by_text(re.compile(rf"^分析 #{new_check}\b"))).to_be_visible()
        with stale.expect_response(re.compile(rf"/validation-tasks/{task_id}/attempts$")) as conflict:
            stale.get_by_role("button", name="执行兼容性预检", exact=True).click()
        assert conflict.value.status == 409 and conflict.value.json()["error_code"] == "STALE_REVISION"
        expect(stale.get_by_text(re.compile(rf"^分析 #{new_check}\b"))).to_be_visible()
        expect(stale.get_by_text("任务状态已更新，已载入当前尝试。", exact=False)).to_be_visible()
        no_overflow(stale)
        evidence["reconciled_tab"] = screenshot(stale, "1440x900", "validation-current-after-conflict")

        loaded = client.get(f"{scope}validation-tasks/{task_id}").raise_for_status().json()
        current = loaded["current_attempt"]
        assert current["revision"] == 2 and current["compatibility_run_id"] == new_check
        assert current["binding"]["contract_version_id"] == next_contract
        assert all(current[key] is None for key in ("plan_id", "sandbox_id", "deployment_run_id", "report_id"))
        assert len(loaded["attempts"]) == 2
        expect(stale.get_by_text("尝试历史（2）", exact=True)).to_be_visible()
        stale.get_by_text("尝试历史（2）", exact=True).click()
        stale.get_by_role("link", name=re.compile(r"^v1 ·")).click()
        expect(stale.get_by_role("heading", name=f"验证尝试 #{old['attempt']}", exact=True)).to_be_visible()
        expect(stale.get_by_role("link", name=f"报告 #{old['report']}", exact=True)).to_be_visible()
        evidence["old_history"] = screenshot(stale, "1440x900", "validation-original-report-retained")

        wrong_project = f"{foreign}wizard/{task_id}"
        with stale.expect_response(re.compile(rf"/{foreign}validation-tasks/{task_id}$")) as denied:
            stale.goto(f"{BASE}/{wrong_project}")
        assert denied.value.status == 404
        expect(stale.get_by_role("alert").filter(has_text="验证任务不存在")).to_be_visible()
        expect(stale.get_by_role("link", name=f"报告 #{old['report']}", exact=True)).to_have_count(0)
        evidence.update(current={"attempt": current["id"], "compatibility": new_check},
                        stale_tab_status=conflict.value.status, wrong_project_status=denied.value.status)
        browser.close()


def exercise(client, credentials, evidence):
    scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
    evidence.update(project=int(scope.split("/")[1]), probe=probe)
    foreign = None
    guest = None
    try:
        installed = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
        recipe = post(client, f"{scope}product-versions/{version}/recipes", name="隔离沙箱 HTTP 样例", mode="native",
                      spec={"steps": [{"name": "启动实际 HTTP 服务", "command": LAUNCH}],
                            "checks": [{"name": "HTTP 探测", "type": "http", "url": "http://127.0.0.1:18080/"}]})
        extra_contract = post(client, f"{scope}product-versions/{version}/contracts", rules=[{
            "id": "arch", "fact_key": "cpu.arch", "operator": "eq", "expected": "x86_64", "severity": "blocker", "fidelity": "EXACT",
        }])
        post(client, f"{scope}contracts/{extra_contract['id']}/publish")
        task, repeated = submit_together(client, scope + "validation-tasks", {
            "title": "真实流程并发验收", "request_key": uuid.uuid4().hex,
        }, 201)
        assert task == repeated and task["revision"] == 0
        task_id = task["id"]
        attempts = f"{scope}validation-tasks/{task_id}/attempts"
        selections = {"snapshot_id": snapshot, "product_version_id": version, "artifact_id": installed,
                      "contract_version_id": contract, "recipe_id": recipe["id"]}
        initial, reused = submit_together(client, attempts, {**selections, "revision": 0, "request_key": uuid.uuid4().hex}, 201)
        assert initial == reused and initial["revision"] == 1
        attempt = {"validation_attempt_id": initial["id"]}
        check = post(client, scope + "compatibility-runs", **{k: v for k, v in selections.items() if k != "recipe_id"}, **attempt)
        plan = post(client, scope + "reproduction-plans", run_id=check["id"], **attempt)
        post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="并发验收使用本机实际 KVM", **attempt)
        one, two = submit_together(client, scope + "sandboxes", {**attempt, "name": "validation-concurrency",
                                   "template_id": template, "plan_id": plan["id"], "ttl_hours": 1}, 202)
        guest = one["sandbox"]["id"]
        assert one["job_id"] == two["job_id"] and guest == two["sandbox"]["id"]
        moving = client.post(attempts, json={**selections, "revision": 1, "request_key": uuid.uuid4().hex})
        assert moving.status_code == 409 and moving.json()["error_code"] == "ATTEMPT_RUNNING"
        assert wait_job(client, one["job_id"], timeout=240)["status"] == "SUCCEEDED"

        run, repeat = submit_together(client, scope + "deployment-runs", {**attempt, "sandbox_id": guest,
                                      "artifact_id": installed, "recipe_id": recipe["id"], "contract_version_id": contract,
                                      "plan_id": plan["id"]}, 202)
        run_id = run["deployment_run"]["id"]
        assert run_id == repeat["deployment_run"]["id"] and run["job_id"] == repeat["job_id"]
        assert wait_job(client, run["job_id"], timeout=240)["status"] == "SUCCEEDED"
        result = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
        assert result["result"]["checks_summary"]["passed"] == 1
        report = post(client, f"{scope}deployment-runs/{run_id}/reports")
        old = {"task": task_id, "attempt": initial["id"], "plan": plan["id"], "guest": guest, "deployment": run_id,
               "report": report["report_id"], "sha256": report["sha256"], "sandbox_job": one["job_id"], "deploy_job": run["job_id"]}
        evidence.update(initial=old, binding_during_creation=moving.json()["error_code"])
        other = post(client, "projects", key="validation-concurrency-empty-" + uuid.uuid4().hex[:10], name="独立验证空项目")
        foreign = f"projects/{other['id']}/"
        verify_tabs(client, credentials["admin"], scope, foreign, old, extra_contract["id"], evidence)
        old_attempt = client.get(f"{attempts}/{old['attempt']}").raise_for_status().json()["attempt"]
        assert (old_attempt["plan_id"], old_attempt["sandbox_id"], old_attempt["deployment_run_id"], old_attempt["report_id"]) == (
            old["plan"], guest, run_id, old["report"])
        assert client.get(f"{scope}reports/{old['report']}").raise_for_status().json()["sha256"] == old["sha256"]
    finally:
        if guest:
            removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
            assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
            evidence["cleaned"] = guest
        client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        if foreign:
            client.patch(foreign.rstrip("/"), json={"archived": True}).raise_for_status()


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            exercise(client, credentials, evidence)
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-validation-concurrency.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                                                      encoding="utf8")
    print("PASS Chrome reconciliation, one real KVM deployment, unchanged archived report and project isolation")


if __name__ == "__main__":
    main()
