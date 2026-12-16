"""Exercise project roles and sandbox quota against the running workbench."""
import json
import os
import re
import secrets
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, screenshot
from guest_profile import wait_job


def member_login(browser, project, username, password):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(f"{BASE}/projects/{project}/dashboard")
    page.get_by_label("用户名", exact=True).fill(username)
    page.get_by_label("密码", exact=True).fill(password)
    page.get_by_role("button", name="登录", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="总览")).to_be_visible()
    return page


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    source = json.loads((EVIDENCE / "browser-transfer-5gib.json").read_text(encoding="utf8"))
    project = source["project"]
    scope = f"projects/{project}"
    run_id = time.time_ns() // 1_000_000
    report = {"project": project, "checks": {}}
    checks = report["checks"]
    created_users = []
    original_quota = None
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        original_quota = client.get(f"{scope}/resources").raise_for_status().json()["sandbox_quota"]
        try:
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                admin = browser.new_page(viewport={"width": 1440, "height": 900})
                login(admin, secret, "1440x900")
                admin.goto(f"{BASE}/{scope}/admin")
                admin_nav = admin.get_by_role("navigation", name="系统管理栏目")
                for role in ("viewer", "delivery", "engineer"):
                    username = f"v2-{role}-{run_id}"
                    password = secrets.token_urlsafe(24)
                    admin_nav.get_by_role("button", name="用户", exact=True).click()
                    admin.get_by_role("button", name="新建账号").click()
                    dialog = admin.get_by_role("dialog", name="新建平台账号")
                    dialog.get_by_label("用户名").fill(username)
                    dialog.get_by_label("账号角色").select_option(role)
                    dialog.get_by_label("初始密码").fill(password)
                    with admin.expect_response(re.compile(r"/api/v1/users$")) as created:
                        dialog.get_by_role("button", name="创建账号").click()
                    assert created.value.status == 201
                    user_id = created.value.json()["id"]
                    created_users.append(user_id)
                    admin_nav.get_by_role("button", name="项目与成员").click()
                    admin.get_by_role("button", name="添加成员").click()
                    dialog = admin.get_by_role("dialog", name="添加项目成员")
                    dialog.get_by_label("账号").select_option(str(user_id))
                    # The effective role must be bounded by the global account permissions.
                    dialog.get_by_label("项目角色").select_option("engineer")
                    with admin.expect_response(re.compile(r"/members$")) as added:
                        dialog.get_by_role("button", name="保存成员").click()
                    assert added.value.status == 201
                    admin_row = admin.get_by_role("row").filter(has_text=username)
                    expect(admin_row).to_be_visible()

                    member = member_login(browser, project, username, password)
                    member.goto(f"{BASE}/{scope}/sandboxes")
                    expect(member.get_by_role("heading", name="沙箱与终端", exact=True)).to_be_visible()
                    create = member.get_by_role("button", name="创建沙箱", exact=True)
                    if role == "engineer":
                        expect(create).to_be_visible()
                    else:
                        expect(create).to_have_count(0)
                    member.goto(f"{BASE}/{scope}/admin")
                    expect(member.get_by_text("需要管理员权限", exact=True).first).to_be_visible()
                    if role == "viewer":
                        report["viewer_permission_image"] = screenshot(member, "1440x900", "admin-viewer-permission")
                    member.close()
                    checks[f"{role}_effective_scope"] = True

                for field, value in (("沙箱数", "0"), ("vCPU", "2"), ("内存（MiB）", "2048"), ("磁盘（GiB）", "20")):
                    admin.get_by_label(field, exact=True).fill(value)
                with admin.expect_response(re.compile(r"/sandbox-quota$")) as saved:
                    admin.get_by_role("button", name="保存配额").click()
                assert saved.value.status == 200 and saved.value.json()["sandbox_quota"]["count"] == 0
                report["quota_image"] = screenshot(admin, "1440x900", "project-members-quota")

                available = client.get(f"{scope}/sandbox-templates").raise_for_status().json()
                template_id = next(item["id"] for item in available if item["name"].startswith("v2-guest-transfer-"))
                admin.goto(f"{BASE}/{scope}/sandboxes")
                admin.get_by_role("button", name="创建沙箱", exact=True).click()
                dialog = admin.get_by_role("dialog", name="创建沙箱")
                dialog.get_by_label("环境模板").select_option(str(template_id))
                dialog.get_by_label("名称（可选）").fill(f"v2-quota-denied-{run_id}")
                with admin.expect_response(re.compile(r"/sandboxes$")) as denied:
                    dialog.get_by_role("button", name="创建沙箱").click()
                assert denied.value.status == 202
                attempted = denied.value.json()
                sandbox_id = attempted["sandbox"]["id"]
                report["quota_job"] = attempted["job_id"]
                endpoint = f"{scope}/sandboxes/{sandbox_id}"
                try:
                    failed = wait_job(client, attempted["job_id"])
                    assert failed["status"] == "FAILED" and failed["error"]["error_code"] == "PROJECT_QUOTA_EXCEEDED"
                    box = client.get(endpoint).raise_for_status().json()
                    assert not box["domain_name"]
                    checks["quota_denied_before_guest_side_effect"] = True
                finally:
                    cleanup = client.delete(endpoint).raise_for_status().json()
                    assert wait_job(client, cleanup["job_id"])["status"] == "SUCCEEDED"
                browser.close()
        finally:
            client.put(f"{scope}/sandbox-quota", json=original_quota).raise_for_status()
            for user_id in created_users:
                removal = client.delete(f"{scope}/members/{user_id}")
                assert removal.status_code in (204, 404)
                client.patch(f"users/{user_id}", json={"is_active": False}).raise_for_status()
            report["temporary_accounts_disabled"] = created_users
            (EVIDENCE / "browser-admin.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("Administrator, three project roles and an actual sandbox quota denial verified")


if __name__ == "__main__":
    main()
