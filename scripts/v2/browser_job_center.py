"""Exercise project-scoped task navigation using real node reconciliation jobs."""
import json
import os
import re
import secrets
import time
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import NODE, STAGE, post


def real_reconciliations(client, project, node_id):
    params = {"job_type": "node.reconcile", "status": "SUCCEEDED", "sort": "oldest", "page_size": 50}
    path = f"projects/{project}/jobs"
    current = client.get(path, params=params).raise_for_status().json()
    for _ in range(max(0, 23 - current["total"])):
        started = post(client, f"execution-nodes/{node_id}/reconcile?project_id={project}")
        job = wait_job(client, started["job_id"], timeout=120)
        assert not started["duplicate"] and job["project_id"] == project and job["status"] == "SUCCEEDED"
        time.sleep(1.05)  # The operator endpoint deduplicates requests within a second.
    rows = client.get(path, params=params).raise_for_status().json()["items"]
    assert len(rows) >= 23
    return rows


def check_job_navigation(page, project, jobs, evidence):
    scope = f"{BASE}/projects/{project}"
    page.goto(scope + "/jobs")
    page.get_by_label("任务状态", exact=True).select_option("SUCCEEDED")
    page.get_by_label("任务类型", exact=True).select_option("node.reconcile")
    page.get_by_label("排序", exact=True).select_option("oldest")
    table = page.get_by_role("region", name="项目任务列表", exact=True)
    first = table.get_by_role("link").first
    expect(first).to_have_text(f"执行节点对账 #{jobs[0]['id']}", use_inner_text=True)
    expect(table.get_by_text("执行成功", exact=True)).to_have_count(20)
    assert table.locator("time").first.get_attribute("datetime") == jobs[0]["created_at"]
    page.get_by_role("button", name="下一页", exact=True).click()
    expect(page).to_have_url(re.compile(r"page=2(?:&|$)"))
    second_id = jobs[20]["id"]
    expect(first).to_have_text(f"执行节点对账 #{second_id}", use_inner_text=True)
    first.click()
    expect(page.get_by_role("heading", name=f"任务 #{second_id}", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="事件时间线", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_role("heading", name="事件时间线", exact=True)).to_be_visible()
    page.get_by_role("button", name="复制任务编号", exact=True).click()
    expect(page.get_by_text("任务编号已复制。", exact=True)).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == str(second_id)
    page.get_by_role("link", name="返回列表", exact=True).click()
    expect(page).to_have_url(re.compile(r"page=2(?:&|$)"))
    expect(first).to_have_text(f"执行节点对账 #{second_id}", use_inner_text=True)
    page.reload()
    expect(page.get_by_label("任务状态", exact=True)).to_have_value("SUCCEEDED")
    expect(page.get_by_label("任务类型", exact=True)).to_have_value("node.reconcile")
    expect(page.get_by_label("排序", exact=True)).to_have_value("oldest")
    expect(first).to_have_text(f"执行节点对账 #{second_id}", use_inner_text=True)
    for width, height in ((1280, 720), (1440, 900), (1920, 1080)):
        page.set_viewport_size({"width": width, "height": height})
        no_overflow(page)
        size = f"{width}x{height}"
        evidence.setdefault("page_two", {})[size] = screenshot(page, size, "jobs-second-page")
    page.set_viewport_size({"width": 1440, "height": 900})
    field = page.get_by_label("任务编号", exact=True)
    field.fill("12x")
    field.press("Enter")
    expect(page.get_by_role("alert").filter(has_text="请输入有效的正整数任务编号。")).to_be_visible()
    field.fill(str(jobs[0]["id"]))
    field.press("Enter")
    expect(table.get_by_role("link")).to_have_count(1)
    expect(first).to_have_text(f"执行节点对账 #{jobs[0]['id']}", use_inner_text=True)
    evidence.update(selected_job=second_id, exact_match=jobs[0]["id"])


def check_network_and_empty(page, project, other, job_id, evidence):
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": 800, "downloadThroughput": 50_000, "uploadThroughput": 50_000,
    })
    try:
        page.get_by_label("任务状态", exact=True).select_option("FAILED")
        expect(page.get_by_text("正在载入任务", exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="项目任务列表", exact=True)).to_have_count(0)
        evidence["slow"] = screenshot(page, "1440x900", "jobs-slow-response")
        expect(page.get_by_text("暂无匹配任务", exact=True)).to_be_visible(timeout=15_000)
        previous = re.compile(rf"/api/v1/projects/{project}/jobs\?.*status=SUCCEEDED")
        with page.expect_request(previous):
            page.get_by_label("任务状态", exact=True).select_option("SUCCEEDED")
        with page.expect_event("requestfailed", predicate=lambda request: previous.search(request.url)) as aborted:
            page.get_by_label("切换项目", exact=True).select_option(str(other))
        assert aborted.value.failure == "net::ERR_ABORTED"
        expect(page).to_have_url(re.compile(rf"/projects/{other}/jobs$"))
        expect(page.get_by_role("region", name="项目任务列表", exact=True)).to_have_count(0)
        evidence["previous_project_request_aborted"] = True
    finally:
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
        })
        cdp.detach()
    expect(page.get_by_text("暂无匹配任务", exact=True)).to_be_visible()
    evidence["empty"] = screenshot(page, "1440x900", "jobs-empty")
    attempted = []
    page.on("request", lambda request: attempted.append(request.url))
    page.goto(f"{BASE}/projects/{other}/jobs/{job_id}")
    expect(page.get_by_text("任务请求未完成", exact=True)).to_be_visible()
    assert not any(re.search(rf"/jobs/{job_id}/events", url) for url in attempted)
    expect(page.get_by_role("heading", name="事件时间线", exact=True)).to_have_count(0)
    page.goto(f"{BASE}/projects/{project}/jobs")
    expect(page.get_by_role("region", name="项目任务列表", exact=True)).to_be_visible()
    page.context.set_offline(True)
    try:
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_text("任务请求未完成", exact=True)).to_be_visible(timeout=20_000)
        evidence["offline"] = screenshot(page, "1440x900", "jobs-offline")
    finally:
        page.context.set_offline(False)
    page.get_by_role("button", name="重试", exact=True).click()
    expect(page.get_by_text("任务请求未完成", exact=True)).not_to_be_visible()
    expect(page.get_by_role("region", name="项目任务列表", exact=True)).to_be_visible()
    page.set_viewport_size({"width": 412, "height": 892})
    no_overflow(page)
    assert page.get_by_role("region", name="项目任务列表", exact=True).evaluate("(node) => node.scrollWidth > node.clientWidth")
    evidence["narrow"] = screenshot(page, "412x892", "jobs-narrow")


def verify_infrastructure_visibility(admin, project, job_id):
    name = f"jobs-viewer-{uuid.uuid4().hex[:10]}"
    password = secrets.token_urlsafe(24)
    account = post(admin, "users", username=name, password=password, role="viewer")
    try:
        post(admin, f"projects/{project}/members", user_id=account["id"], role="viewer")
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=30, trust_env=False) as member:
            token = post(member, "auth/login", username=name, password=password)["access_token"]
            member.headers["Authorization"] = "Bearer " + token
            assert member.get(f"projects/{project}/jobs").raise_for_status().json()["items"] == []
            assert member.get("dashboard", params={"project_id": project}).raise_for_status().json()["job_counts"] == {}
            for path in (f"projects/{project}/jobs/{job_id}", f"jobs/{job_id}", f"jobs/{job_id}/events", f"jobs/{job_id}/stream"):
                assert member.get(path).status_code == 404
            assert member.post(f"projects/{project}/read-tickets",
                               json={"purpose": "job.stream", "object_id": job_id}).status_code == 404
    finally:
        admin.patch(f"users/{account['id']}", json={"is_active": False}).raise_for_status()
        admin.delete(f"projects/{project}/members/{account['id']}").raise_for_status()
    return True


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    browser_channel = os.environ.get("VVP_BROWSER", "chrome")
    assert browser_channel in {"chrome", "msedge"}
    evidence = {"status": "INCOMPLETE", "browser": browser_channel}
    with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
        account = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + account["access_token"]
        node = next(item for item in client.get("execution-nodes").raise_for_status().json() if item["name"] == NODE)
        project = post(client, "projects", name="任务中心真实对账队列复测", key=f"jobs-active-{uuid.uuid4().hex[:10]}")["id"]
        other = post(client, "projects", name="任务中心空白与对象范围复测", key=f"jobs-empty-{uuid.uuid4().hex[:10]}")["id"]
        try:
            jobs = real_reconciliations(client, project, node["id"])
            assert client.get(f"projects/{other}/jobs/{jobs[0]['id']}").status_code == 404
            evidence["infrastructure_admin_only"] = verify_infrastructure_visibility(client, project, jobs[0]["id"])
            with sync_playwright() as play:
                browser = play.chromium.launch(channel=browser_channel)
                context = browser.new_context(viewport={"width": 1440, "height": 900},
                                              permissions=["clipboard-read", "clipboard-write"])
                page = context.new_page()
                login(page, credentials["admin"], "1440x900", project_id=project)
                check_job_navigation(page, project, jobs, evidence)
                check_network_and_empty(page, project, other, jobs[0]["id"], evidence)
                browser.close()
            evidence.update(status="PASS", project=project, empty_project=other, node=node["id"],
                            actual_jobs=[job["id"] for job in jobs])
        finally:
            client.patch(f"projects/{other}", json={"archived": True}).raise_for_status()
            client.patch(f"projects/{project}", json={"archived": True}).raise_for_status()
            (EVIDENCE / f"browser-job-center-{browser_channel}.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS actual task pagination, scoped details, clipboard, filters, offline recovery and empty state")


if __name__ == "__main__":
    main()
