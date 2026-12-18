"""Exercise the real local workbench. Saves screenshots and assertions without credentials."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V2_BASE", "http://127.0.0.1:8088")
DEST = Path(os.environ.get("VVP_V2_SCREENSHOTS", ROOT / "artifacts/v2/screenshots/after")).resolve()
EVIDENCE = Path(os.environ.get("VVP_V2_EVIDENCE", ROOT / "artifacts/v2/test-evidence")).resolve()
PROJECT = int(os.environ.get("VVP_V2_READ_PROJECT", "1"))
VIEWS = [
    ("dashboard", "总览"), ("wizard", "验证任务"), ("environments", "客户环境"),
    ("products", "产品与制品"), ("sandboxes", "沙箱与终端"), ("deployments", "部署与检查"),
    ("reports", "报告与验收"), ("compatibility", "兼容性矩阵"), ("knowledge", "常见问题"), ("admin", "系统管理"),
]


def screenshot(page, size, name):
    path = DEST / size / f"{name}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=path, quality=87, animations="disabled")
    return str(path.relative_to(ROOT).as_posix())


def no_overflow(page):
    dimensions = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert dimensions[0] <= dimensions[1] + 1, f"Page horizontal overflow {dimensions}"


def login(page, secret, size, *, project_id=PROJECT):
    page.goto(f"{BASE}/projects/{project_id}/dashboard")
    expect(page.get_by_role("heading", name="登录工作台")).to_be_visible()
    no_overflow(page)
    login_image = screenshot(page, size, "00-login")
    page.get_by_label("用户名", exact=True).fill("admin")
    page.get_by_label("密码", exact=True).fill(secret)
    with page.expect_response("**/api/v1/auth/login") as res:
        page.get_by_role("button", name="登录", exact=True).click()
    assert res.value.status == 200
    expect(page.get_by_role("heading", name="总览", exact=True)).to_be_visible()
    return login_image


def run():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    result = {"checks": {}, "images": [], "errors": []}
    with sync_playwright() as automation:
        channel = os.environ.get("VVP_BROWSER", "chrome")
        browser = automation.chromium.launch(channel=channel)
        result["browser"] = {"channel": channel, "version": browser.version}
        for width, height in [(1280, 720), (1440, 900), (1920, 1080)]:
            size = f"{width}x{height}"
            page = browser.new_page(viewport={"width": width, "height": height}, accept_downloads=True)
            page.on("pageerror", lambda exc: result["errors"].append(type(exc).__name__))
            page.on("console", lambda msg: result["errors"].append("console.error") if msg.type == "error" else None)
            result["images"].append(login(page, secret, size))
            for name, title in VIEWS:
                page.get_by_role("navigation", name="主导航").get_by_role("link", name=title, exact=True).click()
                expect(page.get_by_role("heading", level=1, name=title)).to_be_visible()
                expect(page).to_have_url(re.compile(rf"/projects/{PROJECT}/{name}$"))
                page.wait_for_load_state("networkidle")
                no_overflow(page)
                result["images"].append(screenshot(page, size, name))
            result["checks"][f"{size}_ten_routes"] = True
            if width != 1440:
                page.close()
                continue

            page.get_by_role("navigation", name="主导航").get_by_role("link", name="客户环境").click()
            snapshot = page.get_by_role("region", name="环境快照列表").get_by_role("link", name=re.compile(r"^快照 #")).first
            expect(snapshot).to_be_visible()
            snapshot.click()
            expect(page.get_by_role("heading", level=1, name=re.compile("环境快照 #"))).to_be_visible()
            snapshot_link = page.url
            page.reload()
            expect(page.get_by_role("button", name="查看原始报告")).to_be_visible()
            assert page.url == snapshot_link
            result["images"].append(screenshot(page, size, "snapshot-detail"))
            page.get_by_role("link", name="用此快照发起验证").click()
            expect(page.get_by_role("heading", level=1, name="验证任务")).to_be_visible()
            assert "snapshot=" in page.url
            expect(page.get_by_role("dialog", name="新建验证任务")).to_be_visible()
            expect(page.get_by_text("将带入快照", exact=False)).to_be_visible()
            result["images"].append(screenshot(page, size, "validation-context"))
            page.get_by_role("dialog", name="新建验证任务").get_by_role("button", name="取消").click()
            result["checks"]["snapshot_deep_link_and_wizard_context"] = True

            page.get_by_role("link", name="任务中心", exact=True).click()
            expect(page.get_by_role("heading", name="任务中心", exact=True)).to_be_visible()
            job = page.locator(".data-table tbody").get_by_role("link").first
            expect(job).to_be_visible()
            job.click()
            expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
            page.reload()
            expect(page.locator(".timeline li").first).to_be_visible()
            result["images"].append(screenshot(page, size, "job-timeline"))
            result["checks"]["job_timeline_and_reload"] = True

            page.get_by_role("navigation", name="主导航").get_by_role("link", name="报告与验收").click()
            page.locator(".data-table tbody").get_by_role("link").first.click()
            expect(page.get_by_role("heading", name="归档内容")).to_be_visible()
            expect(page.get_by_role("columnheader", name="验证阶段")).to_be_visible()
            expect(page.get_by_role("cell", name="人工验收", exact=True)).to_be_visible()
            summary = page.get_by_label("归档信息")
            digest = summary.locator("code").inner_text()
            with page.expect_download() as capture:
                page.get_by_role("button", name="下载 HTML").click()
            value = hashlib.sha256(capture.value.path().read_bytes()).hexdigest()
            assert value == digest
            result["images"].append(screenshot(page, size, "report-detail"))
            result["checks"]["report_download_checksum"] = True

            selector = page.get_by_label("切换项目")
            alternatives = selector.locator("option").evaluate_all("(rows) => rows.map(row => row.value)")
            alternatives = [value for value in alternatives if value and value != str(PROJECT)]
            if alternatives:
                selector.select_option(alternatives[0])
                expect(page).to_have_url(re.compile(rf"/projects/{alternatives[0]}/reports$"))
                assert page.get_by_label("归档信息").count() == 0
                result["checks"]["project_switch_drops_old_detail"] = True
            page.get_by_role("button", name="展开或收起导航").focus()
            page.keyboard.press("Enter")
            expect(page.locator(".workbench")).to_have_class(re.compile("nav-collapsed"))
            page.keyboard.press("Enter")
            expect(page.locator(".workbench")).not_to_have_class(re.compile("nav-collapsed"))
            result["checks"]["keyboard_sidebar"] = True
            page.locator(".workspace-inner").evaluate("(el) => el.style.zoom = '1.25'")
            no_overflow(page)
            result["checks"]["report_page_layout_125_css_zoom"] = True
            page.close()
        browser.close()
    assert not result["errors"], result["errors"]
    (EVIDENCE / "browser-workbench.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"{len(result['checks'])} browser checks; {len(result['images'])} screenshots; {len(result['errors'])} page errors")


if __name__ == "__main__":
    sys.exit(run())
