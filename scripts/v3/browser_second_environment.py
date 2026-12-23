"""E19 第二环境（WSL Ubuntu + Chromium）真实浏览器访问独立源应用与工作台刷新重授权。"""
from __future__ import annotations

import json
import os
import platform
import sys
import time

from playwright.sync_api import expect, sync_playwright

WIN_HOST = os.environ.get("VVP_E19_WIN_HOST", "172.24.112.1")
BASE = f"http://{WIN_HOST}:18288"
PASSWORD = os.environ.get("VVP_V3_ADMIN_PASSWORD", "")


def main() -> int:
    task_id = int(sys.argv[1])
    old_url = sys.argv[2]
    out_json = sys.argv[3]
    shots = sys.argv[4]
    result: dict = {"environment": {"platform": platform.platform(), "kernel": platform.release(),
                                    "win_host": WIN_HOST, "python": sys.version.split()[0]}}
    errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            args=[f"--host-resolver-rules=MAP *.verify-apps.localhost {WIN_HOST}"])
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = context.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        # 旧链接在重新签发前可打开应用登录页
        old_visit = page.goto(old_url, wait_until="domcontentloaded", timeout=30000)
        result["old_link_before_rotate_status"] = old_visit.status if old_visit else None
        assert result["old_link_before_rotate_status"] == 200, result["old_link_before_rotate_status"]
        expect(page.locator("#login-form")).to_be_visible(timeout=20000)
        # 在第二环境浏览器登录工作台并刷新/重新授权打开应用
        page.goto(BASE + "/")
        page.locator("#login-username").fill("admin")
        page.locator("#login-password").fill(PASSWORD)
        page.get_by_role("button", name="登录").click()
        page.wait_for_url("**/projects/1/dashboard", timeout=30000)
        page.goto(f"{BASE}/projects/1/validation/{task_id}")
        expect(page.get_by_text("应用已通过就绪探测（不是最终通过）")).to_be_visible(timeout=30000)
        page.get_by_role("tab", name="应用访问").click()
        page.wait_for_timeout(800)
        page.screenshot(path=f"{shots}/r4_e19_wsl_workspace_access.png", full_page=True)
        with context.expect_page(timeout=30000) as popup_info:
            page.get_by_role("button", name="打开应用").click()
        popup = popup_info.value
        popup.wait_for_url(lambda url: "verify-apps.localhost" in url, timeout=30000)
        new_url = popup.url
        result["new_app_url"] = new_url
        assert new_url != old_url
        expect(popup.locator("#login-form")).to_be_visible(timeout=20000)
        popup.wait_for_load_state("networkidle", timeout=20000)
        popup.wait_for_timeout(500)
        popup.locator("#username").fill("demo")
        popup.locator("#password").fill("Demo@12345")
        popup.get_by_test_id("login-submit").click()
        expect(popup.locator("#app-panel")).to_be_visible(timeout=30000)
        record = "WSL第二环境验收-" + time.strftime("%H%M%S")
        popup.locator("#record-title").fill(record)
        popup.get_by_test_id("record-submit").click()
        expect(popup.get_by_test_id("records")).to_contain_text(record, timeout=15000)
        popup.reload()
        expect(popup.locator("#app-panel")).to_be_visible(timeout=20000)
        expect(popup.get_by_test_id("records")).to_contain_text(record, timeout=15000)
        popup.get_by_test_id("logout").click()
        expect(popup.locator("#login-panel")).to_be_visible(timeout=15000)
        records_status = popup.evaluate("async () => (await fetch('/api/records')).status")
        assert records_status == 401, records_status
        result["app"] = {"record": record, "login": True, "persisted_after_reload": True,
                         "logout_blocks_api": records_status}
        popup.screenshot(path=f"{shots}/r4_e19_wsl_app.png", full_page=True)
        popup.close()
        # 重新授权后旧链接（已被轮换令牌）必须 403
        check_page = context.new_page()
        rotated = check_page.goto(old_url, wait_until="domcontentloaded", timeout=30000)
        result["old_link_after_rotate_status"] = rotated.status if rotated else None
        assert result["old_link_after_rotate_status"] == 403, result["old_link_after_rotate_status"]
        check_page.close()
        result["page_errors"] = errors[:5]
        (out := open(out_json, "w", encoding="utf-8")).write(json.dumps(result, ensure_ascii=False, indent=2))
        out.close()
        print(json.dumps(result, ensure_ascii=False))
        context.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
