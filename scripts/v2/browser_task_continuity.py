"""Verify actual browser double-click, offline recovery, new login and project isolation."""
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    title = f"V2 刷新和并发实测 {time.time_ns() // 1_000_000}"
    samples = json.loads((EVIDENCE / "workflow-evidence.json").read_text(encoding="utf8"))
    results = {"checks": {}}
    checks = results["checks"]
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        login(page, secret, "1440x900")
        nav = page.get_by_role("navigation", name="主导航")
        nav.get_by_role("link", name="验证任务").click()
        page.get_by_role("button", name="新建验证任务").click()
        form = page.get_by_role("dialog", name="新建验证任务")
        form.get_by_label("任务名称").fill(title)
        submitted = []
        page.on("request", lambda request: submitted.append(request) if request.method == "POST" and request.url.endswith("/validation-tasks") else None)
        with page.expect_response(re.compile(r"/validation-tasks$")) as created:
            form.get_by_role("button", name="创建并准备资产").evaluate("button => { button.click(); button.click(); }")
        assert created.value.status == 201
        task = created.value.json()["id"]
        expect(page.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
        assert len(submitted) == 1
        checks["double_click_emits_one_request"] = True
        task_path = f"{BASE}/projects/{PROJECT}/wizard/{task}"
        auth = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')")}
        duplicate = page.request.post(created.value.url, headers=auth, data=submitted[0].post_data_json)
        assert duplicate.status == 201 and duplicate.json()["id"] == task
        checks["server_idempotency_reuses_task"] = True
        context.close()

        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        login(page, secret, "1440x900")
        page.goto(task_path)
        expect(page.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
        existing = samples["docker"]
        page.goto(f"{BASE}/projects/{PROJECT}/wizard/{existing['task']}")
        expect(page.get_by_role("link", name=f"#{existing['archive']}", exact=True).first).to_be_visible()
        checks["fresh_context_restores_binding_and_report"] = True

        page.get_by_role("navigation", name="主导航").get_by_role("link", name="验证任务").click()
        page.get_by_label("查找任务").fill(title)
        page.get_by_role("button", name="搜索", exact=True).click()
        task_row = page.get_by_role("link", name=re.compile(title))
        expect(task_row).to_be_visible()
        context.set_offline(True)
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_text("无法读取验证任务", exact=True)).to_be_visible()
        results["offline_image"] = screenshot(page, "1440x900", "validation-offline")
        context.set_offline(False)
        page.get_by_role("button", name="重试", exact=True).click()
        expect(task_row).to_have_count(1)
        checks["offline_and_retry_keep_single_task"] = True
        separate = json.loads((EVIDENCE / "browser-assets.json").read_text(encoding="utf8"))["project_id"]
        page.get_by_label("切换项目").select_option(str(separate))
        expect(page).to_have_url(re.compile(rf"/projects/{separate}/"))
        page.goto(f"{BASE}/projects/{separate}/wizard")
        expect(page.get_by_role("heading", level=1, name="验证任务", exact=True)).to_be_visible()
        expect(task_row).to_have_count(0)
        checks["project_switch_does_not_restore_prior_tasks"] = True
        browser.close()
    results["task_id"] = task
    (EVIDENCE / "browser-task-continuity.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Task {task}: browser idempotency, new login, offline recovery and project switch verified")


if __name__ == "__main__":
    main()
