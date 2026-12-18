"""Exercise the paged inventory and lifecycle operations against real KVM Guests."""
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import post


def search(page, query):
    page.get_by_label("查找沙箱").fill(query)
    page.get_by_role("button", name="筛选", exact=True).click()


def row_for(table, number):
    return table.get_by_role("rowheader", name=re.compile(rf"#{number}$")).locator("..")


def create_in_browser(page, scope, name, known_plan):
    page.get_by_role("button", name="创建沙箱", exact=True).click()
    form = page.get_by_role("dialog", name="创建沙箱")
    form.get_by_label("创建用途").select_option("plan")
    form.get_by_label("计划编号").fill(str(known_plan))
    with page.expect_response(re.compile(rf"/reproduction-plans/{known_plan}$")) as plan:
        form.get_by_role("button", name="查找计划").click()
    assert plan.value.status == 200
    expect(form.get_by_label("复现计划")).to_have_value(str(known_plan))
    assert form.get_by_label("环境模板").input_value()
    form.get_by_label("创建用途").select_option("diagnostic")
    expect(form.get_by_text("复现结论保持未验证", exact=False)).to_be_visible()
    form.get_by_label("名称（可选）").fill(name)
    template = form.get_by_label("环境模板")
    template.select_option(template.locator("option").filter(has_text="ubuntu2204-2c2g").first.get_attribute("value"))
    ttl = form.get_by_label("有效期（小时）")
    ttl.fill("0")
    submit = form.get_by_role("button", name="创建沙箱", exact=True)
    expect(submit).to_be_disabled()
    ttl.fill("1")
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(f"/api/v1/{scope}sandboxes")) as result:
        submit.click()
    assert result.value.status == 202
    body = result.value.request.post_data_json
    assert "plan_id" not in body and body["ttl_hours"] == 1
    return result.value.json()


def change_state(page, table, client, guest, scope, label, action, expected):
    row = row_for(table, guest)
    if row.locator("details").get_attribute("open") is None:
        row.get_by_text("操作", exact=True).click()
    response_path = f"/api/v1/{scope}sandboxes/{guest}" + (f"/{action}" if action != "delete" else "")
    method = "DELETE" if action == "delete" else "POST"
    with page.expect_response(lambda response: response.request.method == method and urlsplit(response.url).path == response_path) as request:
        row.get_by_role("button", name=label, exact=True).click()
        if action != "start":
            page.get_by_role("dialog", name=label).get_by_role("button", name=label, exact=True).click()
    assert request.value.status == 202
    job = request.value.json()["job_id"]
    ended = wait_job(client, job, timeout=210)
    assert ended["status"] == "SUCCEEDED", ended["error"]
    expect(row.get_by_text(expected, exact=True)).to_be_visible(timeout=15000)
    return job


def verify_viewer(browser, client, scope, guest):
    username, password = f"sandbox-reader-{secrets.token_hex(5)}", secrets.token_urlsafe(20)
    account = post(client, "users", username=username, password=password, role="viewer")
    try:
        post(client, scope + "members", user_id=account["id"], role="viewer")
        context = browser.new_context(viewport={"width": 1280, "height": 720})
        try:
            page = context.new_page()
            page.goto(f"{BASE}/{scope}sandboxes?q=%23{guest}")
            page.get_by_label("用户名", exact=True).fill(username)
            page.get_by_label("密码", exact=True).fill(password)
            with page.expect_response("**/api/v1/auth/login") as response:
                page.get_by_role("button", name="登录", exact=True).click()
            assert response.value.status == 200
            expect(page.get_by_role("navigation", name="主导航")).to_be_visible()
            page.goto(f"{BASE}/{scope}sandboxes?q=%23{guest}")
            table = page.get_by_role("region", name="沙箱列表")
            expect(row_for(table, guest).get_by_text("运行中", exact=True)).to_be_visible()
            expect(row_for(table, guest).get_by_text("操作", exact=True)).to_have_count(0)
            expect(page.get_by_role("button", name="创建沙箱", exact=True)).to_have_count(0)
        finally:
            context.close()
    finally:
        client.delete(f"{scope}members/{account['id']}").raise_for_status()
        client.patch(f"users/{account['id']}", json={"is_active": False}).raise_for_status()
    return account["id"]


def main():
    sample = json.loads((EVIDENCE / "browser-acceptance-evidence.json").read_text(encoding="utf8"))
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    scope = f"projects/{PROJECT}/"
    evidence = {}
    guest = None
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=40, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        archived = client.get(f"{scope}sandboxes/{sample['sandbox_id']}").raise_for_status().json()
        known_plan = archived["plan_id"]
        try:
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel="chrome")
                page = browser.new_page(viewport={"width": 1280, "height": 720})
                login(page, secret, "1280x720")
                page.goto(f"{BASE}/{scope}sandboxes")
                table = page.get_by_role("region", name="沙箱列表")
                expect(table.get_by_role("rowheader")).to_have_count(20)
                first = set(table.get_by_role("rowheader").all_text_contents())
                pagination = page.get_by_role("navigation", name="沙箱分页")
                pagination.get_by_role("button", name="下一页").click()
                expect(page).to_have_url(re.compile(r"page=2$"))
                def second_page(response):
                    url = urlsplit(response.url)
                    return url.path == f"/api/v1/{scope}sandboxes" and parse_qs(url.query).get("page") == ["2"]

                with page.expect_response(second_page):
                    page.reload()
                expect(table.get_by_role("rowheader")).to_have_count(20)
                second = set(table.get_by_role("rowheader").all_text_contents())
                assert len(first) == len(second) == 20 and first.isdisjoint(second)
                evidence["pages"] = [len(first), len(second)]
                sample_guest = sample["sandbox_id"]
                search(page, f"#{sample_guest}")
                historical = row_for(table, sample_guest)
                expect(historical.get_by_text("已回收", exact=True)).to_be_visible()
                ref = historical.get_by_role("link", name=f"验证任务 #{sample['task_id']}", exact=True)
                expect(ref).to_have_attribute("href", re.compile(rf"/wizard/{sample['task_id']}.*attempt={sample['attempt_id']}"))
                expect(historical.get_by_text("操作", exact=True)).to_have_count(0)
                summary = client.get(scope + "sandboxes", params={"summary": True, "q": f"#{sample_guest}"}).raise_for_status().json()["items"][0]
                assert summary["image_arch"] == "x86_64" and summary["validation_task_id"] == sample["task_id"]
                assert "detail" not in summary and "ssh_port" not in summary
                evidence["historical_bound_guest"] = sample_guest

                name = f"inventory-chrome-{time.time_ns() // 1_000_000}"
                created = create_in_browser(page, scope, name, known_plan)
                guest = created["sandbox"]["id"]
                evidence.update(guest=guest, create_job=created["job_id"], plan_lookup=known_plan)
                assert wait_job(client, created["job_id"], timeout=210)["status"] == "SUCCEEDED"
                search(page, name)
                row = row_for(table, guest)
                expect(row.get_by_text("运行中", exact=True)).to_be_visible()
                expect(row).to_contain_text("x86_64 · KVM")
                expect(row).to_contain_text("未绑定计划")
                expect(row).to_contain_text("2048 MiB")
                no_overflow(page)
                evidence["capture"] = screenshot(page, "1280x720", "sandbox-inventory-real")
                evidence["viewer_disabled"] = verify_viewer(browser, client, scope, guest)
                evidence["stop"] = change_state(page, table, client, guest, scope, "停止沙箱", "stop", "已停止")
                evidence["start"] = change_state(page, table, client, guest, scope, "启动沙箱", "start", "运行中")
                evidence["delete"] = change_state(page, table, client, guest, scope, "删除沙箱", "delete", "已删除")
                browser.close()
        finally:
            if guest:
                path = f"{scope}sandboxes/{guest}"
                actual = client.get(path).raise_for_status().json()
                if actual["cleanup_status"] != "DONE":
                    deleted = client.delete(path).raise_for_status().json()
                    wait_job(client, deleted["job_id"])
                    actual = client.get(path).raise_for_status().json()
                evidence["cleanup"] = actual["cleanup_status"]
            (EVIDENCE / "browser-sandbox-inventory.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        assert evidence["cleanup"] == "DONE"


if __name__ == "__main__":
    main()
