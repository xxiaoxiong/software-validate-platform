"""Check account and membership operations in an isolated Compose project."""

import json
import os
import re
import secrets
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_admin import member_login
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from managed_deployment import STAGE, post


def check_existing_directory(page, client, scope, channel):
    response = client.get("users").raise_for_status().json()
    oldest = client.get("users", params={"page_size": 5, "page": 2}).raise_for_status().json()
    assert [{key: value for key, value in row.items() if key != "created_at"} for row in oldest["items"]] == response[5:10]
    assert oldest["total"] == len(response) > 5
    account_requests = []
    page.on("request", lambda request: account_requests.append(request.url) if re.search(r"/api/v1/users(?:\?|$)", request.url) else None)
    page.goto(f"{BASE}/{scope}/admin")
    page.wait_for_load_state("networkidle")
    assert not account_requests
    nav = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    nav.get_by_role("button", name="用户", exact=True).click()
    page.get_by_label("每页条数", exact=True).select_option("5")
    page.get_by_role("navigation", name="用户分页").get_by_role("button", name="下一页", exact=True).click()
    table = page.get_by_role("region", name="平台账号列表", exact=True)
    first = table.locator("tbody tr").first
    ident = oldest["items"][0]["id"]
    copy = first.get_by_role("button", name=f"复制账号编号 {ident}", exact=True)
    expect(copy).to_be_visible()
    expect(first.locator("time")).to_have_attribute("datetime", oldest["items"][0]["created_at"])
    page.reload()
    expect(copy).to_be_visible()
    copy.click()
    expect(page.get_by_role("status").filter(has_text="已复制账号编号")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == str(ident)
    page.set_viewport_size({"width": 412, "height": 892})
    no_overflow(page)
    table.focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_function("document.activeElement.scrollLeft > 0")
    shot = screenshot(page, "412x892", f"{channel}-user-directory")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.context.set_offline(True)
    page.get_by_role("button", name="刷新", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="用户列表加载失败")).to_be_visible()
    expect(table).to_have_count(0)
    page.context.set_offline(False)
    page.get_by_role("button", name="重试", exact=True).click()
    expect(copy).to_be_visible()
    assert all("page_size=" in url for url in account_requests)
    return len(response), shot


def create_account(page, username, password, output):
    page.get_by_role("button", name="新建账号", exact=True).click()
    dialog = page.get_by_role("dialog", name="新建平台账号", exact=True)
    dialog.get_by_label("用户名", exact=True).fill(username)
    dialog.get_by_label("显示名", exact=True).fill("隔离查看账号")
    dialog.get_by_label("初始密码", exact=True).fill(password)
    with page.expect_response(lambda response: response.url.endswith("/users") and response.request.method == "POST") as created:
        dialog.get_by_role("button", name="创建账号", exact=True).click()
    assert created.value.status == 201
    output["id"] = created.value.json()["id"]
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("button", name="新建账号", exact=True)).to_be_focused()


def check_membership(page, client, scope, ident, username):
    nav = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    nav.get_by_role("button", name="项目与成员", exact=True).click()
    page.get_by_role("button", name="添加成员", exact=True).click()
    dialog = page.get_by_role("dialog", name="添加项目成员", exact=True)
    field = dialog.get_by_label("查找可添加账号", exact=True)
    field.fill(f"#{ident}")
    with page.expect_response(re.compile(r"/member-candidates\?.*q=%23")) as candidates:
        field.press("Enter")
    data = candidates.value.json()
    assert candidates.value.status == 200 and data["total"] == 1 and data["items"][0]["id"] == ident
    dialog.get_by_label("账号", exact=True).select_option(str(ident))
    dialog.get_by_label("项目角色", exact=True).select_option("engineer")
    with page.expect_response(lambda response: response.url.endswith("/members") and response.request.method == "POST") as added:
        dialog.get_by_role("button", name="保存成员", exact=True).click()
    assert added.value.status == 201
    search = page.get_by_label("查找成员", exact=True)
    search.fill(f"#{ident}")
    search.press("Enter")
    page.get_by_label("配置角色", exact=True).select_option("engineer")
    table = page.get_by_role("region", name="项目成员列表", exact=True)
    row = table.locator("tbody tr").filter(has_text=username)
    expect(row).to_contain_text("配置为工程师")
    page.reload()
    expect(row).to_be_visible()
    expect(row).to_contain_text("查看者")
    expect(row.locator("time")).to_have_attribute("datetime", re.compile(r"^20\d{2}-"))
    assert client.get(f"{scope}/member-candidates", params={"q": f"#{ident}"}).raise_for_status().json()["total"] == 0
    members = client.get(f"{scope}/members", params={"page": 2, "page_size": 1}).raise_for_status().json()
    assert members["total"] == 2 and members["items"][0]["user_id"] == ident
    return screenshot(page, "1440x900", "filtered-members")


def check_disable(page, client, member_client, ident):
    nav = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    nav.get_by_role("button", name="用户", exact=True).click()
    field = page.get_by_label("查找账号", exact=True)
    field.fill(f"#{ident}")
    field.press("Enter")
    page.get_by_label("平台角色", exact=True).select_option("viewer")
    state = page.get_by_label("账号状态", exact=True)
    state.select_option("true")
    table = page.get_by_role("region", name="平台账号列表", exact=True)
    toggle = table.get_by_role("button", name="停用", exact=True)
    toggle.click()
    dialog = page.get_by_role("dialog", name="停用账号", exact=True)
    dialog.get_by_role("button", name="取消", exact=True).click()
    expect(toggle).to_be_focused()
    assert member_client.get("me").status_code == 200
    toggle.click()
    with page.expect_response(lambda response: response.url.endswith(f"/users/{ident}") and response.request.method == "PATCH") as changed:
        dialog.get_by_role("button", name="停用账号", exact=True).click()
    assert changed.value.status == 200 and changed.value.json()["is_active"] is False
    expect(page.get_by_text("没有匹配的账号", exact=True)).to_be_visible()
    assert member_client.get("me").status_code == 401
    state.select_option("false")
    expect(table.get_by_role("button", name="启用", exact=True)).to_be_visible()
    assert client.get("users", params={"page": 1, "q": f"#{ident}", "active": "false"}).raise_for_status().json()["total"] == 1
    return screenshot(page, "1440x900", "disabled-account")


def check_remove_and_reenable(page, client, scope, ident, username):
    nav = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    nav.get_by_role("button", name="项目与成员", exact=True).click()
    table = page.get_by_role("region", name="项目成员列表", exact=True)
    row = table.locator("tbody tr").filter(has_text=username)
    row.get_by_role("button", name="移除", exact=True).click()
    dialog = page.get_by_role("dialog", name="移除项目成员", exact=True)
    with page.expect_response(lambda response: response.request.method == "DELETE" and response.url.endswith(f"/members/{ident}")) as removed:
        dialog.get_by_role("button", name="移除成员", exact=True).click()
    assert removed.value.status == 204
    expect(page.get_by_text("没有匹配的成员", exact=True)).to_be_visible()
    expect(page.get_by_label("查找成员", exact=True)).to_be_focused()
    with page.expect_response(re.compile(r"/members\?.*q=%23")) as refreshed:
        page.get_by_role("button", name="刷新", exact=True).click()
    assert refreshed.value.status == 200 and refreshed.value.json()["total"] == 0
    path = f"{scope}/member-candidates"
    assert client.get(path, params={"q": f"#{ident}"}).raise_for_status().json()["total"] == 0
    nav.get_by_role("button", name="用户", exact=True).click()
    page.get_by_role("region", name="平台账号列表", exact=True).get_by_role("button", name="启用", exact=True).click()
    dialog = page.get_by_role("dialog", name="启用账号", exact=True)
    with page.expect_response(lambda response: response.url.endswith(f"/users/{ident}") and response.request.method == "PATCH") as enabled:
        dialog.get_by_role("button", name="启用账号", exact=True).click()
    assert enabled.value.status == 200 and enabled.value.json()["is_active"] is True
    assert client.get(path, params={"q": f"#{ident}"}).raise_for_status().json()["total"] == 1


def main():
    assert BASE == "http://127.0.0.1:18188"
    channel = os.environ.get("VVP_BROWSER", "chrome")
    secret = json.loads(STAGE.read_text(encoding="utf8"))["admin"]
    username = f"directory-{uuid.uuid4().hex[:12]}"
    password = secrets.token_urlsafe(24)
    evidence = {"status": "INCOMPLETE", "browser": channel}
    account = {}
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=45) as client:
        auth = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        project = post(client, "projects", key=f"directory-{uuid.uuid4().hex[:12]}", name="账号与成员真实回归")["id"]
        scope = f"projects/{project}"
        evidence["project"] = project
        try:
            with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
                context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(type(error).__name__))
                login(page, secret, "1440x900", project_id=project)
                total, narrow = check_existing_directory(page, client, scope, channel)
                create_account(page, username, password, account)
                member_shot = check_membership(page, client, scope, account["id"], username)
                member = member_login(browser, project, username, password)
                member.goto(f"{BASE}/{scope}/admin")
                expect(member.get_by_text("需要管理员权限", exact=True).first).to_be_visible()
                member.close()
                with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as viewer:
                    token = post(viewer, "auth/login", username=username, password=password)["access_token"]
                    viewer.headers["Authorization"] = "Bearer " + token
                    assert viewer.get("users", params={"page": 1}).status_code == 403
                    assert viewer.get(f"{scope}/member-candidates").status_code == 403
                    visible = viewer.get(f"{scope}/members", params={"page": 1}).raise_for_status().json()["items"]
                    assert visible and all("account_role" not in row and "assigned_at" not in row for row in visible)
                    disable_shot = check_disable(page, client, viewer, account["id"])
                    assert viewer.post("auth/login", json={"username": username, "password": password}).status_code == 403
                check_remove_and_reenable(page, client, scope, account["id"], username)
                assert not errors, errors
                evidence.update(status="PASS", user=account["id"], directory_before=total,
                                existing_session_after_disable=401, viewer_directory_status=403,
                                viewer_candidates_status=403, disabled_account_excluded_after_removal=True,
                                viewer_member_rows_omit_global_roles=True, reenabled_unassigned_account_is_candidate=True,
                                screenshots=[narrow, member_shot, disable_shot])
        finally:
            if account:
                client.patch(f"users/{account['id']}", json={"is_active": False}).raise_for_status()
                removed = client.delete(f"{scope}/members/{account['id']}")
                assert removed.status_code in (204, 404)
                evidence["test_account_disabled_and_membership_removed"] = True
            evidence["project_archived"] = client.patch(scope, json={"archived": True}).raise_for_status().json()["archived"]
            EVIDENCE.mkdir(parents=True, exist_ok=True)
            (EVIDENCE / f"browser-account-directory-{channel}.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
