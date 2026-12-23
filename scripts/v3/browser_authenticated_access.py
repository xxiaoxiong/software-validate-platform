"""V3 真实 KVM 浏览器验收脚本（需先启动隔离栈并准备管理员/项目 1；密码通过 VVP_V3_ADMIN_PASSWORD 提供）。"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V3_BASE_URL", "http://127.0.0.1:18288")
PASSWORD = os.environ.get("VVP_V3_ADMIN_PASSWORD", "")
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))
TASK_ID = int((EVIDENCE / "docker_task_id.txt").read_text().strip())
RESULT = EVIDENCE / "access_acceptance_result.json"


def main() -> int:
    result = {"task_id": TASK_ID}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", accept_downloads=True)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(BASE + "/")
        page.locator("#login-username").fill("admin")
        page.locator("#login-password").fill(PASSWORD)
        page.get_by_role("button", name="登录").click()
        page.wait_for_url("**/projects/1/dashboard", timeout=30000)
        page.goto(f"{BASE}/projects/1/validation/{TASK_ID}")
        expect(page.locator(".focus-card")).to_be_visible(timeout=20000)
        expect(page.get_by_text("应用已通过就绪探测（不是最终通过）")).to_be_visible(timeout=20000)
        page.screenshot(path=str(EVIDENCE / "10-workspace-overview.png"), full_page=True)
        print("workspace overview ok")

        # 应用访问标签 + 打开真实应用
        page.get_by_role("tab", name="应用访问").click()
        expect(page.get_by_text("web (8080)")).to_be_visible(timeout=10000)
        expect(page.locator(".probe", has_text="可访问")).to_be_visible()
        page.screenshot(path=str(EVIDENCE / "11-access-tab.png"), full_page=True)
        with context.expect_page(timeout=20000) as popup_info:
            page.get_by_role("button", name="打开应用").click()
        popup = popup_info.value
        popup.wait_for_url(lambda url: "verify-apps.localhost" in url, timeout=20000)
        popup.wait_for_load_state("domcontentloaded")
        app_url = popup.url
        print("application url:", app_url)
        assert ".verify-apps.localhost:18290/" in app_url, app_url
        assert "127.0.0.1" not in app_url

        # 真实登录（Cookie 会话）
        expect(popup.locator("#login-form")).to_be_visible(timeout=15000)
        popup.locator("#username").fill("demo")
        popup.locator("#password").fill("Demo@12345")
        popup.get_by_test_id("login-submit").click()
        expect(popup.locator("#app-panel")).to_be_visible(timeout=15000)
        username = "V3验收-" + time.strftime("%H%M%S")
        popup.locator("#record-title").fill(username)
        popup.get_by_test_id("record-submit").click()
        expect(popup.get_by_test_id("records")).to_contain_text(username, timeout=10000)
        popup.reload()
        expect(popup.locator("#app-panel")).to_be_visible(timeout=15000)
        expect(popup.get_by_test_id("records")).to_contain_text(username, timeout=10000)
        print("login + record write + refresh persisted:", username)
        popup.screenshot(path=str(EVIDENCE / "12-app-authenticated.png"), full_page=True)

        # Cookie 隔离与平台凭据边界
        cookies = context.cookies()
        app_cookies = [c for c in cookies if "verify-apps.localhost" in c["domain"]]
        control_cookies = [c for c in cookies if "127.0.0.1" in c["domain"]]
        result["cookies"] = {
            "app": [(c["name"], c["domain"], bool(c["httpOnly"]), c["sameSite"]) for c in app_cookies],
            "control_plane": [c["name"] for c in control_cookies],
        }
        assert any(c["name"] == "sid" for c in app_cookies), app_cookies
        assert not control_cookies, control_cookies

        # 注销后会话失效
        popup.get_by_test_id("logout").click()
        expect(popup.locator("#login-panel")).to_be_visible(timeout=15000)
        popup.reload()
        expect(popup.locator("#login-panel")).to_be_visible(timeout=15000)
        records_status = popup.evaluate("async () => { const r = await fetch('/api/records'); return r.status }")
        assert records_status == 401, records_status
        result["logout_records_http"] = records_status
        print("logout + refresh -> login; /api/records", records_status)
        popup.close()

        # 业务验收：逐项记录 + 签验
        page.bring_to_front()
        page.get_by_role("tab", name="验收").click()
        expect(page.locator('section[aria-label="人工验收"]')).to_be_visible(timeout=10000)
        page.screenshot(path=str(EVIDENCE / "13-acceptance-before.png"), full_page=True)
        checklist = page.evaluate("""async () => {
          const token = localStorage.getItem('vvp_token');
          const ws = await (await fetch('/api/v1/projects/1/validation-tasks/TASK_ID_PLACEHOLDER/workspace', {headers:{Authorization:'Bearer '+token}})).json();
          return ws.deployment.checklist.items;
        }""".replace("TASK_ID_PLACEHOLDER", str(TASK_ID)))
        print("checklist items:", [item["id"] for item in checklist])
        for item in checklist:
            page.locator("#acceptance-item").select_option(item["id"])
            page.locator("#acceptance-result").select_option("PASS")
            page.locator("#acceptance-note").fill(f"真实浏览器验收通过：{item['title']}")
            page.get_by_role("button", name="保存记录").click()
            expect(page.locator("#acceptance-item")).to_have_value("", timeout=15000)
        page.get_by_role("button", name="提交签验").click()
        page.get_by_role("button", name="提交签验").last.click()
        expect(page.get_by_text("已签验").first).to_be_visible(timeout=20000)
        print("acceptance signed")
        page.screenshot(path=str(EVIDENCE / "14-acceptance-signed.png"), full_page=True)

        # 生成报告 + 下载
        page.get_by_role("tab", name="证据与报告").click()
        page.get_by_role("button", name="生成报告（真实内容）").click()
        expect(page.get_by_text("v1 · #").first).to_be_visible(timeout=30000)
        page.wait_for_timeout(1000)
        report_section = page.locator("section.ws-panel", has_text="验证报告与证据")
        row_text = report_section.locator("table tbody tr").first.inner_text()
        print("report row:", row_text)
        with page.expect_download(timeout=30000) as download_info:
            report_section.get_by_role("button", name="下载 HTML").first.click()
        download = download_info.value
        target = EVIDENCE / "v3-report-v1.html"
        download.save_as(str(target))
        html = target.read_text(encoding="utf-8")
        sha = hashlib.sha256(target.read_bytes()).hexdigest()
        result["report"] = {"file": str(target), "sha256": sha, "bytes": target.stat().st_size, "row": row_text}
        for needle in ("交付集合", "manifest SHA-256", "应用入口与访问范围", "人工验收"):
            if needle not in html:
                raise AssertionError(f"report missing {needle}")
        manifest = page.evaluate("""async () => {
          const token = localStorage.getItem('vvp_token');
          const ws = await (await fetch('/api/v1/projects/1/validation-tasks/TASK_ID_PLACEHOLDER/workspace', {headers:{Authorization:'Bearer '+token}})).json();
          const r = await (await fetch('/api/v1/projects/1/reports/' + ws.reports[0].id, {headers:{Authorization:'Bearer '+token}})).json();
          return r.sha256;
        }""".replace("TASK_ID_PLACEHOLDER", str(TASK_ID)))
        assert manifest == sha, (manifest, sha)
        result["report_sha_matches_archive"] = True
        print("report downloaded; sha matches archive:", sha[:16])
        page.screenshot(path=str(EVIDENCE / "15-evidence-report.png"), full_page=True)
        result["page_errors"] = errors
        RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("RESULT", json.dumps(result, ensure_ascii=False)[:1200])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
