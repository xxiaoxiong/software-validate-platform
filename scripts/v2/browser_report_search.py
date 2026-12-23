"""Check report history navigation against archived reports and downloads."""

import hashlib
import json
import os
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def recorded_reports(password):
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        endpoint = f"projects/{PROJECT}/reports"
        oldest = client.get(endpoint, params={"sort": "oldest", "page": 2}).raise_for_status().json()
        newest = client.get(endpoint).raise_for_status().json()
        assert 20 < oldest["total"] == newest["total"]
        target = oldest["items"][0]
        details = client.get(f"{endpoint}/{target['id']}").raise_for_status().json()
        other = next(row["id"] for row in client.get("projects").raise_for_status().json() if row["id"] != PROJECT)
        foreign = f"projects/{other}/reports"
        assert client.get(foreign, params={"report_id": target["id"]}).raise_for_status().json()["total"] == 0
        assert client.get(f"{foreign}/{target['id']}").status_code == 404
        assert client.get(endpoint, params={"report_id": 2147483648}).status_code == 422
        return target, newest["items"][0]["id"], oldest["total"], details["sha256"]


def main():
    password = os.environ["VVP_ADMIN_PASSWORD"]
    channel = os.environ.get("VVP_BROWSER", "chrome")
    target, newest, total, digest = recorded_reports(password)
    ident = target["id"]
    url = f"{BASE}/projects/{PROJECT}/reports"
    evidence = {"project": PROJECT, "total": total, "report": ident, "browser": channel, "screenshots": {}}
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        login(page, password, "1440x900", project_id=PROJECT)
        page.goto(url)
        table = page.get_by_role("region", name="报告列表", exact=True)
        first = table.locator("tbody tr").first
        expect(first.get_by_role("button", name=f"复制报告编号 {newest}", exact=True)).to_be_visible()
        page.get_by_label("生成顺序", exact=True).select_option("oldest")
        page.get_by_role("button", name="下一页", exact=True).click()
        copy = first.get_by_role("button", name=f"复制报告编号 {ident}", exact=True)
        expect(copy).to_be_visible()
        expect(first.locator("time")).to_have_attribute("datetime", target["created_at"])
        expect(first).to_contain_text(re.compile(r"20\d{2}年"))
        copy.click()
        expect(page.get_by_role("status").filter(has_text=f"已复制报告编号 #{ident}")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == str(ident)
        link = first.get_by_role("link")
        link.focus()
        page.keyboard.press("Enter")
        summary = page.get_by_role("region", name="归档信息")
        expect(summary).to_be_focused()
        with page.expect_download() as capture:
            page.get_by_role("button", name="下载 HTML", exact=True).click()
        with capture.value.path().open("rb") as handle:
            assert hashlib.file_digest(handle, "sha256").hexdigest() == digest
        page.get_by_role("link", name="返回报告", exact=True).click()
        expect(link).to_be_focused()
        expect(page.get_by_role("navigation", name="报告分页")).to_contain_text(f"共 {total} 条 · 第 2 页")
        page.reload()
        expect(copy).to_be_visible()

        field = page.get_by_label("报告编号", exact=True)
        field.fill("12x")
        field.press("Enter")
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(page.get_by_role("alert").filter(has_text="请输入 1 至 2147483647 之间的报告编号")).to_be_visible()
        field.fill(str(ident))
        verdict = page.get_by_label("最终结论", exact=True)
        verdict.select_option(target["verdict"])
        expect(page).to_have_url(re.compile("verdict="))
        expect(field).to_have_value(str(ident))
        field.press("Enter")
        expect(table.locator("tbody tr")).to_have_count(1)
        expect(copy).to_be_visible()
        page.reload()
        expect(field).to_have_value(str(ident))
        expect(verdict).to_have_value(target["verdict"])
        for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
            page.set_viewport_size({"width": width, "height": height})
            no_overflow(page)
            if width == 412:
                table.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_function("document.activeElement.scrollLeft > 0")
            size = f"{width}x{height}"
            evidence["screenshots"][size] = screenshot(page, size, "report-search")
        page.set_viewport_size({"width": 1440, "height": 900})

        verdict.select_option("BLOCKED" if target["verdict"] != "BLOCKED" else "UNVERIFIED")
        expect(page.get_by_text("暂无匹配的归档报告", exact=True)).to_be_visible()
        page.get_by_role("button", name="清除筛选", exact=True).click()
        expect(field).to_have_value("")
        expect(first.get_by_role("button", name=f"复制报告编号 {newest}", exact=True)).to_be_visible()
        context.set_offline(True)
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_role("alert").filter(has_text="操作未完成")).to_be_visible()
        expect(table).to_have_count(0)
        context.set_offline(False)
        page.get_by_role("button", name="重试", exact=True).click()
        expect(first.get_by_role("button", name=f"复制报告编号 {newest}", exact=True)).to_be_visible()
        page.goto(url + "?page=999")
        expect(page.get_by_role("navigation", name="报告分页")).to_contain_text(f"第 {(total + 19) // 20} 页")
        cdp = context.new_cdp_session(page)
        try:
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 900, "downloadThroughput": -1, "uploadThroughput": -1,
            })
            order = page.get_by_label("生成顺序", exact=True)
            pending = re.compile(r"/reports\?.*sort=oldest")
            with page.expect_request(pending):
                order.select_option("oldest")
            with page.expect_event("requestfailed", predicate=lambda request: bool(pending.search(request.url))) as failed:
                order.select_option("")
            assert failed.value.failure == "net::ERR_ABORTED"
            expect(first.get_by_role("button", name=f"复制报告编号 {newest}", exact=True)).to_be_visible()
            evidence["superseded_request_aborted"] = True
        finally:
            cdp.detach()
        assert not errors, errors
    evidence.update(status="PASS", downloaded_sha256=digest, foreign_detail_status=404, errors=errors)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-report-search-{channel}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"PASS report search for {total} archived reports in {channel}")


if __name__ == "__main__":
    main()
