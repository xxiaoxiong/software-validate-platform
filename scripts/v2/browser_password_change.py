"""Exercise self-service password change without altering the local administrator."""
import json
import os
import re
import secrets
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, screenshot
from managed_deployment import post


def main():
    username = f"workbench-password-{int(time.time())}"
    previous = secrets.token_urlsafe(22)
    updated = secrets.token_urlsafe(22)
    evidence = {"project": PROJECT, "checks": {}}
    checks = evidence["checks"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as admin:
        auth = post(admin, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        admin.headers["Authorization"] = "Bearer " + auth["access_token"]
        member = post(admin, "users", username=username, password=previous, role="viewer")
        member_url = f"projects/{PROJECT}/members"
        try:
            post(admin, member_url, user_id=member["id"], role="viewer")
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(f"{BASE}/projects/{PROJECT}/dashboard")

                def credentials(password):
                    page.get_by_label("用户名", exact=True).fill(username)
                    page.get_by_label("密码", exact=True).fill(password)
                    with page.expect_response("**/auth/login") as response:
                        page.get_by_role("button", name="登录", exact=True).click()
                    return response.value.status

                assert credentials(previous) == 200
                expect(page.get_by_role("heading", name="总览", exact=True)).to_be_visible()
                menu = page.get_by_label(re.compile("账号菜单"))

                def open_dialog():
                    menu.click()
                    page.get_by_role("button", name="修改密码", exact=True).click()
                    return page.get_by_role("dialog", name="修改密码")

                dialog = open_dialog()
                expect(dialog.get_by_label("当前密码")).to_be_focused()
                evidence["dialog_screenshot"] = screenshot(page, "1440x900", "password-change-dialog")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(menu).to_be_focused()
                checks["escape_returns_focus_to_account"] = True
                dialog = open_dialog()
                dialog.get_by_label("当前密码").fill(previous)
                dialog.get_by_label("新密码", exact=True).fill(updated)
                dialog.get_by_label("确认新密码").fill(previous)
                submit = dialog.get_by_role("button", name="保存并重新登录")
                submit.click()
                expect(dialog.get_by_role("alert")).to_contain_text("两次输入的新密码不一致")
                checks["confirmation_validated"] = True

                dialog.get_by_label("当前密码").fill(updated)
                dialog.get_by_label("确认新密码").fill(updated)
                with page.expect_response("**/auth/password") as rejected:
                    submit.click()
                assert rejected.value.status == 400
                expect(dialog.get_by_role("alert")).to_contain_text("原密码错误")
                checks["server_rejects_wrong_current_password"] = True

                token = page.evaluate("localStorage.getItem('vvp_token')")
                invalid = page.request.post(f"{BASE}/api/v1/auth/password",
                                            data={"old_password": previous, "new_password": "short"},
                                            headers={"Authorization": "Bearer " + token})
                assert invalid.status == 422
                errors = invalid.json()["details"]
                assert errors and all("input" not in error and "ctx" not in error for error in errors)
                assert previous not in invalid.text() and "\"short\"" not in invalid.text()
                checks["validation_response_redacts_submitted_values"] = True

                dialog.get_by_label("当前密码").fill(previous)
                with page.expect_response("**/auth/password") as changed:
                    submit.click()
                assert changed.value.status == 200
                expect(page.get_by_role("status")).to_contain_text("密码已更新，请使用新密码登录")
                assert page.evaluate("localStorage.getItem('vvp_token')") in {None, ""}
                checks["password_change_clears_current_sign_in"] = True
                assert credentials(previous) == 401
                assert credentials(updated) == 200
                expect(page.get_by_role("heading", name="总览", exact=True)).to_be_visible()
                checks["previous_password_fails_and_new_password_works"] = True
                browser.close()
        finally:
            removal = admin.delete(f"{member_url}/{member['id']}")
            assert removal.status_code in (204, 404)
            admin.patch(f"users/{member['id']}", json={"is_active": False}).raise_for_status()
            evidence["temporary_account_disabled"] = True
    (EVIDENCE / "browser-password-change.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Chrome password change, validation redaction, focus feedback and renewed login verified")


if __name__ == "__main__":
    main()
