"""Exercise both compatibility histories against existing measured project records."""

import json
import os
import re

import httpx
from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from playwright.sync_api import expect, sync_playwright


def sources(password):
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as client:
        auth = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        result = {}
        other = next(row["id"] for row in client.get("projects").raise_for_status().json() if row["id"] != PROJECT)
        for label, endpoint in (("runs", "compatibility-runs"), ("plans", "reproduction-plans")):
            path = f"projects/{PROJECT}/{endpoint}"
            first = client.get(path, params={"sort": "newest"}).raise_for_status().json()
            second = client.get(path, params={"sort": "oldest", "page": 2}).raise_for_status().json()
            assert 20 < first["total"] == second["total"] and len(first["items"]) == 20
            item = second["items"][0]
            empty = client.get(f"projects/{other}/{endpoint}", params={"number": item["id"]}).raise_for_status().json()
            assert empty["total"] == 0 and client.get(f"projects/{other}/{endpoint}/{item['id']}").status_code == 404
            assert client.get(path, params={"number": 2147483648}).status_code == 422
            result[label] = {"item": item, "total": first["total"], "newest": first["items"][0]["id"]}
        drafts = client.get(f"projects/{PROJECT}/reproduction-plans", params={"state": "DRAFT"}).raise_for_status().json()
        assert drafts["items"]
        result["draft"] = drafts["items"][0]
        return result


def check_history(page, context, tab, data, evidence):
    runs = tab == "runs"
    name, kind = ("预检运行历史", "预检") if runs else ("复现计划历史", "计划")
    status_label = "预检结论" if runs else "计划状态"
    page.get_by_role("navigation", name="兼容性栏目").get_by_role("button", name="预检历史" if runs else "复现计划", exact=True).click()
    expect(page.get_by_role("region", name="环境与制品兼容性矩阵", exact=True)).to_be_hidden()
    table = page.get_by_role("region", name=name, exact=True)
    expect(table.get_by_role("button", name=f"复制{kind}编号 {data['newest']}", exact=True)).to_be_visible()
    page.get_by_label("创建顺序", exact=True).select_option("oldest")
    page.get_by_role("button", name="下一页", exact=True).click()
    item = data["item"]
    copy = table.get_by_role("button", name=f"复制{kind}编号 {item['id']}", exact=True)
    expect(copy).to_be_visible()
    expect(page.get_by_role("navigation", name="历史分页")).to_contain_text(f"共 {data['total']} 条 · 第 2 页")
    page.reload()
    expect(copy).to_be_visible()
    row = copy.locator("xpath=ancestor::tr")
    assert row.locator("time").get_attribute("datetime") == item["created_at"]
    expect(row).to_contain_text(re.compile(r"20\d{2}年"))
    copy.click()
    expect(page.get_by_role("status").filter(has_text="已复制编号")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == str(item["id"])
    if runs:
        details = row.get_by_role("button", name="详情", exact=True)
        details.click()
        heading = page.get_by_role("heading", name=f"运行 #{item['id']}", exact=True)
        expect(heading).to_be_focused()
        page.get_by_role("button", name="关闭", exact=True).click()
        expect(details).to_be_focused()
    number = page.get_by_label(f"{kind}编号", exact=True)
    number.fill(str(item["id"]))
    page.get_by_role("button", name="查找", exact=True).click()
    result = item["summary"]["conclusion"] if runs else item["state"]
    page.get_by_label(status_label, exact=True).select_option("DRAFT" if result == "DRAFT_MANUAL_REVIEW" else result)
    expect(table.locator("tbody tr")).to_have_count(1)
    expect(copy).to_be_visible()
    expect(page.get_by_role("navigation", name="历史分页")).to_contain_text("共 1 条")
    shots = {}
    for width, height in ((1440, 900), (412, 892)):
        page.set_viewport_size({"width": width, "height": height})
        no_overflow(page)
        if width == 412:
            table.focus()
            page.keyboard.press("ArrowRight")
            page.wait_for_function("document.activeElement.scrollLeft > 0")
        size = f"{width}x{height}"
        shots[size] = screenshot(page, size, f"compatibility-history-{tab}")
    page.set_viewport_size({"width": 1440, "height": 900})
    context.set_offline(True)
    page.get_by_role("button", name="刷新", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="无法读取历史")).to_be_visible()
    context.set_offline(False)
    page.get_by_role("button", name="重试", exact=True).click()
    expect(copy).to_be_visible()
    evidence[tab] = {"id": item["id"], "total": data["total"], "offset_page": 2, "screenshots": shots}


def main():
    channel, password = os.environ.get("VVP_BROWSER", "chrome"), os.environ["VVP_ADMIN_PASSWORD"]
    data = sources(password)
    evidence = {"browser": channel, "project": PROJECT}
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        login(page, password, "1440x900", project_id=PROJECT)
        page.goto(f"{BASE}/projects/{PROJECT}/compatibility")
        expect(page.get_by_role("region", name="环境与制品兼容性矩阵", exact=True)).to_be_visible()
        for tab in ("runs", "plans"):
            check_history(page, context, tab, data[tab], evidence)
        field = page.get_by_label("计划编号", exact=True)
        field.fill(str(data["draft"]["id"]))
        page.get_by_role("button", name="查找", exact=True).click()
        page.get_by_label("计划状态", exact=True).select_option("DRAFT")
        page.get_by_placeholder("确认说明（必填）").fill("交互确认按钮测试，随后取消")
        page.get_by_role("button", name="确认计划", exact=True).click()
        dialog = page.get_by_role("dialog", name="确认复现计划", exact=True)
        dialog.get_by_role("button", name="取消", exact=True).click()
        expect(dialog).to_have_count(0)
        page.reload()
        expect(page.get_by_placeholder("确认说明（必填）")).to_be_visible()
        assert not errors
        evidence.update(status="PASS", cancellation=True, errors=errors)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-compatibility-history-{channel}.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
