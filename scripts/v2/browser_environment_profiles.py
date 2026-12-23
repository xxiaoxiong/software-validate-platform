"""Verify bounded profile searches and deep links using the project's recorded environments."""

import json
import os
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def measured_profiles(password):
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        endpoint = f"projects/{PROJECT}/environment-profiles"
        old = client.get(endpoint).raise_for_status().json()
        second = client.get(endpoint, params={"page": 2}).raise_for_status().json()
        newest = client.get(endpoint, params={"page_size": 20, "sort": "newest"}).raise_for_status().json()
        assert len(old) == newest["total"] == second["total"] > 50
        assert second["items"] == old[20:40] and newest["items"] == list(reversed(old[-20:]))
        target = next(row for row in old if row["snapshot_count"] >= 2)
        existing = client.get(f"{endpoint}/{target['id']}").raise_for_status().json()
        assert len(existing["snapshots"]) == target["snapshot_count"] >= 2
        latest = client.get(f"{endpoint}/{target['id']}", params={"snapshot_limit": 1}).raise_for_status().json()
        assert latest["snapshots"] == existing["snapshots"][:1]
        exact = {"page": 1, "q": f"#{target['id']}", "customer_id": target["customer"]["id"], "sort": "newest"}
        assert client.get(endpoint, params=exact).raise_for_status().json()["items"] == [target]
        by_alias = client.get(endpoint, params={"page": 1, "q": target["host_alias"].upper()}).raise_for_status().json()
        assert any(row["id"] == target["id"] for row in by_alias["items"])
        assert client.get(endpoint, params={"page": 1, "q": "%"}).raise_for_status().json()["total"] < len(old)
        other = next(row["id"] for row in client.get("projects").raise_for_status().json() if row["id"] != PROJECT)
        foreign = f"projects/{other}/environment-profiles"
        assert client.get(foreign, params=exact).raise_for_status().json()["total"] == 0
        assert client.get(f"{foreign}/{target['id']}").status_code == 404
        assert client.get(endpoint, params={"page": 0}).status_code == 422
        return old, second["items"][0], newest["items"][0], target, latest["snapshots"][0]


def main():
    password = os.environ["VVP_ADMIN_PASSWORD"]
    channel = os.environ.get("VVP_BROWSER", "chrome")
    records, older, newest, target, snapshot = measured_profiles(password)
    url = f"{BASE}/projects/{PROJECT}/environments"
    evidence = {"project": PROJECT, "profiles": len(records), "page_size": 20, "browser": channel, "screenshots": {}}
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors, profile_requests = [], []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        page.on("request", lambda request: profile_requests.append(request.url) if "/environment-profiles" in request.url else None)
        login(page, password, "1440x900", project_id=PROJECT)
        page.goto(url)
        page.wait_for_load_state("networkidle")
        assert not profile_requests
        page.get_by_role("button", name="环境档案", exact=True).click()
        table = page.get_by_role("region", name="环境档案列表", exact=True)
        first = table.locator("tbody tr").first
        expect(first.get_by_role("button", name=f"复制档案编号 {records[0]['id']}", exact=True)).to_be_visible()
        expect(table.locator("tbody tr")).to_have_count(20)
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(first.get_by_role("button", name=f"复制档案编号 {older['id']}", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_role("navigation", name="环境档案分页")).to_contain_text(f"共 {len(records)} 条 · 第 2 页")
        expect(first.locator("time")).to_have_attribute("datetime", older["created_at"])
        expect(first).to_contain_text(re.compile(r"20\d{2}年"))
        opening = first.get_by_role("button", name="查看画像", exact=True)
        opening.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name=f"九域画像 · {older['host_alias']}", exact=True)).to_be_focused()
        page.get_by_role("link", name="返回环境档案列表", exact=True).click()
        expect(opening).to_be_focused()
        expect(page.get_by_role("navigation", name="环境档案分页")).to_contain_text("第 2 页")

        page.get_by_label("建档顺序", exact=True).select_option("newest")
        expect(first.get_by_role("button", name=f"复制档案编号 {newest['id']}", exact=True)).to_be_visible()
        search = page.get_by_label("查找主机", exact=True)
        search.fill(f"#{target['id']}")
        customer = page.get_by_role("region", name="环境档案", exact=True).get_by_label("关联客户", exact=True)
        customer.select_option(str(target["customer"]["id"]))
        expect(page).to_have_url(re.compile("profile_customer="))
        expect(search).to_have_value(f"#{target['id']}")
        search.press("Enter")
        expect(table.locator("tbody tr")).to_have_count(1)
        copy = first.get_by_role("button", name=f"复制档案编号 {target['id']}", exact=True)
        copy.click()
        expect(page.get_by_role("status").filter(has_text="已复制档案编号")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == str(target["id"])
        page.reload()
        expect(copy).to_be_visible()
        expect(customer).to_have_value(str(target["customer"]["id"]))
        for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
            page.set_viewport_size({"width": width, "height": height})
            no_overflow(page)
            if width == 412:
                table.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_function("document.activeElement.scrollLeft > 0")
            size = f"{width}x{height}"
            evidence["screenshots"][size] = screenshot(page, size, "environment-profiles")
        page.set_viewport_size({"width": 1440, "height": 900})
        latest = page.get_by_role("link", name=f"打开最新快照 #{snapshot['id']}", exact=True)
        cdp = context.new_cdp_session(page)
        try:
            cdp.send("Network.enable")
            cdp.send("Network.setBlockedURLs", {"urls": [f"{BASE}/api/v1/projects/{PROJECT}/environment-snapshots/{snapshot['id']}"]})
            first.get_by_role("button", name="查看画像", exact=True).click()
            expect(latest).to_be_visible()
            expect(page.get_by_role("alert").filter(has_text="最新快照事实加载失败")).to_be_visible()
            cdp.send("Network.setBlockedURLs", {"urls": []})
            page.get_by_role("button", name="重试", exact=True).click()
            expect(page.get_by_role("region", name="关键环境信息", exact=True)).to_be_visible()
            evidence["profile_survives_failed_facts_request"] = True
        finally:
            cdp.detach()
        expect(latest).to_be_visible()
        page.reload()
        latest.click()
        expect(page.get_by_role("heading", name=f"环境快照 #{snapshot['id']}", exact=True)).to_be_visible()
        page.get_by_role("link", name="返回环境档案", exact=True).click()
        expect(latest).to_be_visible()
        page.get_by_role("link", name="返回环境档案列表", exact=True).click()
        expect(copy).to_be_visible()

        context.set_offline(True)
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(page.get_by_role("alert").filter(has_text="环境档案加载失败")).to_be_visible()
        expect(table).to_have_count(0)
        context.set_offline(False)
        page.get_by_role("button", name="重试", exact=True).click()
        expect(copy).to_be_visible()

        empty = next(row for row in records if row["snapshot_count"] == 0)
        page.goto(url + f"?tab=profiles&profile={empty['id']}")
        expect(page.get_by_text("该档案暂无快照", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name=re.compile("打开最新快照"))).to_have_count(0)
        evidence["empty_profile_preserved"] = empty["id"]
        page.goto(url + "?tab=profiles&profile_page=999")
        expect(page.get_by_role("navigation", name="环境档案分页")).to_contain_text(f"第 {(len(records) + 19) // 20} 页")
        cdp = context.new_cdp_session(page)
        try:
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 900, "downloadThroughput": -1, "uploadThroughput": -1,
            })
            ordered = re.compile(r"/environment-profiles\?.*sort=newest")
            with page.expect_request(ordered):
                page.get_by_label("建档顺序", exact=True).select_option("newest")
            with page.expect_event("requestfailed", predicate=lambda request: bool(ordered.search(request.url))) as failed:
                page.get_by_role("button", name="环境快照", exact=True).click()
            assert failed.value.failure == "net::ERR_ABORTED"
            expect(page.get_by_role("region", name="环境快照列表", exact=True)).to_be_visible()
            evidence["leaving_profiles_aborted_list"] = True
        finally:
            cdp.detach()
        assert not errors, errors
    evidence.update(status="PASS", eager_requests=0, matched_profile=target["id"], opened_snapshot=snapshot["id"],
                    preserved_unpaginated_contract=True, project_detail_status=404, errors=errors)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-environment-profiles-{channel}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"PASS environment profile query for {len(records)} profiles in {channel}")


if __name__ == "__main__":
    main()
