"""Verify deployment filters and history using existing real deployments."""
import json
import os
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def existing_deployments(password):
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        oldest = client.get(f"projects/{PROJECT}/deployment-runs", params={"page_size": 100, "sort": "oldest"}).raise_for_status().json()
        newest = client.get(f"projects/{PROJECT}/deployment-runs", params={"page_size": 100}).raise_for_status().json()
        ids = [row["id"] for row in oldest["items"]]
        assert 20 < len(ids) == oldest["total"] == newest["total"]
        assert ids == sorted(ids) and ids[::-1] == [row["id"] for row in newest["items"]]
        other = next(project["id"] for project in client.get("projects").raise_for_status().json() if project["id"] != PROJECT)
        target = oldest["items"][20]
        endpoint = f"projects/{other}/deployment-runs"
        absent = client.get(endpoint, params={"deployment_id": target["id"]}).raise_for_status().json()
        assert absent["total"] == 0 and client.get(f"{endpoint}/{target['id']}").status_code == 404
        return target, newest["items"][0]["id"], other, oldest["total"]


def main():
    password = os.environ["VVP_ADMIN_PASSWORD"]
    channel = os.environ.get("VVP_BROWSER", "chrome")
    target, newest, other, total = existing_deployments(password)
    scope = f"{BASE}/projects/{PROJECT}"
    evidence = {"project": PROJECT, "total": total, "target": target["id"], "screenshots": {}}
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        login(page, password, "1440x900", project_id=PROJECT)
        page.goto(f"{scope}/deployments")
        table = page.get_by_role("region", name="部署运行列表", exact=True)
        first = table.locator("tbody tr").first
        expect(first.get_by_role("link", name=f"运行 #{newest}", exact=True)).to_be_visible()
        page.get_by_label("排序", exact=True).select_option("oldest")
        expect(page).to_have_url(re.compile("sort=oldest"))
        page.get_by_role("button", name="下一页", exact=True).click()
        link = first.get_by_role("link", name=f"运行 #{target['id']}", exact=True)
        expect(link).to_be_visible()
        assert first.locator("time").get_attribute("datetime") == target["created_at"]
        expect(first.locator("time")).to_have_attribute("title", re.compile(r"\d{4}"))
        link.click()
        expect(page.get_by_role("heading", name=f"部署 #{target['id']}", exact=True)).to_be_visible()
        page.get_by_role("button", name="复制部署编号", exact=True).click()
        expect(page.get_by_text("部署编号已复制。", exact=True)).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == str(target["id"])
        page.get_by_role("link", name="返回部署列表", exact=True).click()
        expect(page).to_have_url(re.compile("sort=oldest.*page=2"))
        page.reload()
        expect(link).to_be_visible()
        for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
            page.set_viewport_size({"width": width, "height": height})
            no_overflow(page)
            if width == 412:
                table.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_function("document.activeElement.scrollLeft > 0")
            label = f"{width}x{height}"
            evidence["screenshots"][label] = screenshot(page, label, "deployment-search-list")
        page.set_viewport_size({"width": 1440, "height": 900})
        field = page.get_by_label("部署编号", exact=True)
        field.fill("12x")
        field.press("Enter")
        expect(field).to_have_attribute("aria-invalid", "true")
        expect(page.get_by_text("请输入 1 至 2147483647 之间的部署编号。", exact=True)).to_be_visible()
        field.fill(str(target["id"]))
        page.get_by_label("执行模式").select_option(target["mode"])
        expect(page).to_have_url(re.compile(f"mode={target['mode']}"))
        expect(field).to_have_value(str(target["id"]))
        field.press("Enter")
        expect(table.locator("tbody tr")).to_have_count(1)
        expect(link).to_be_visible()
        page.get_by_role("button", name="清除筛选", exact=True).click()
        expect(field).to_have_value("")
        expect(first.get_by_role("link", name=f"运行 #{newest}", exact=True)).to_be_visible()
        context.set_offline(True)
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_text("部署列表加载失败", exact=True)).to_be_visible()
        expect(table).to_have_count(0)
        context.set_offline(False)
        page.get_by_role("button", name="重试", exact=True).click()
        expect(first.get_by_role("link", name=f"运行 #{newest}", exact=True)).to_be_visible()
        with page.expect_response(f"**/projects/{other}/deployment-runs/{target['id']}") as denied:
            page.goto(f"{BASE}/projects/{other}/deployments/{target['id']}")
        assert denied.value.status == 404
        expect(page.get_by_text("操作未完成", exact=True)).to_be_visible()
        assert not errors, errors
    evidence.update(status="PASS", cross_project_status=404, offline_retry=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-deployment-search-{channel}.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print(f"PASS deployment search with {total} recorded runs in {channel}")


if __name__ == "__main__":
    main()
