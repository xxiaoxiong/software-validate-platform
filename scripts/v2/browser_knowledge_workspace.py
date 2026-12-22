"""Exercise knowledge navigation and writes against an isolated real platform."""

import json
import os
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from managed_deployment import STAGE, post

TAG = "工作台验收记录"


def check_navigation(page, project, notes, evidence):
    page.goto(f"{BASE}/projects/{project}/knowledge")
    keyword = page.get_by_label("关键字", exact=True)
    keyword.fill("验收测试")
    page.get_by_role("textbox", name="标签", exact=True).fill(TAG)
    page.get_by_role("button", name="搜索", exact=True).click()
    page.get_by_label("创建顺序").select_option("oldest")
    rows = page.locator(".knowledge-list > li")
    expect(rows).to_have_count(16)
    expect(rows.first.get_by_role("link")).to_contain_text(notes[0]["title"])
    for _ in range(3):
        page.get_by_role("button", name="下一页").click()
    expect(rows).to_have_count(5)
    note = notes[48]
    first = rows.first.get_by_role("link")
    expect(first).to_contain_text(note["title"])
    first.click()
    heading = page.get_by_role("heading", name=note["title"], exact=True)
    expect(heading).to_be_visible()
    expect(heading).to_be_focused()
    page.reload()
    expect(heading).to_be_visible()
    expect(keyword).to_have_value("验收测试")
    expect(page.get_by_label("创建顺序")).to_have_value("oldest")
    expect(page.get_by_text("第 4 / 4 页", exact=True)).to_be_visible()
    page.get_by_role("button", name="复制记录编号").click()
    expect(page.get_by_text("记录编号已复制", exact=True)).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == str(note["id"])
    for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
        size = f"{width}x{height}"
        page.set_viewport_size({"width": width, "height": height})
        no_overflow(page)
        if width < 760:
            expect(page.get_by_role("region", name="问题记录", exact=True)).to_be_hidden()
        evidence.setdefault("images", {})[size] = screenshot(page, size, "knowledge-filtered-detail")
    page.get_by_role("button", name="关闭详情").click()
    expect(first).to_be_focused()
    expect(page).to_have_url(re.compile(r"page=4(?:&|$)"))
    expect(heading).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 900})
    evidence["restored_note"] = note["id"]


def check_writes(page, evidence):
    trigger = page.get_by_role("button", name="新建记录")
    trigger.focus()
    page.keyboard.press("Enter")
    editor = page.get_by_role("dialog", name="新建问题记录")
    field = editor.get_by_label("问题标题")
    expect(field).to_be_focused()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    assert editor.evaluate("el => el.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(editor).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.click()
    title = "浏览器实际提交的验收测试条目"
    field.fill(title)
    editor.get_by_label("标签").fill(TAG)
    editor.get_by_label("修复步骤").fill("保留项目范围与实际响应后重试。")
    with page.expect_response(lambda res: res.url.endswith("/knowledge-notes") and res.request.method == "POST") as created:
        editor.get_by_role("button", name="保存问题").click()
    assert created.value.status == 201
    note = created.value.json()["id"]
    heading = page.get_by_role("heading", name=title, exact=True)
    expect(heading).to_be_visible()
    page.get_by_role("button", name="编辑", exact=True).click()
    editor = page.get_by_role("dialog", name="编辑问题记录")
    editor.get_by_label("症状").fill("网络中断后列表需要重试。")
    with page.expect_response(lambda res: res.request.method == "PATCH" and res.url.endswith(f"/knowledge-notes/{note}")) as saved:
        editor.get_by_role("button", name="保存问题").click()
    assert saved.value.status == 200
    expect(page.get_by_role("region", name="问题详情").get_by_text("网络中断后列表需要重试。", exact=True)).to_be_visible()
    remove = page.get_by_role("button", name="删除记录")
    remove.click()
    confirmation = page.get_by_role("dialog", name="删除问题记录")
    confirmation.get_by_role("button", name="取消", exact=True).click()
    expect(heading).to_be_visible()
    remove.click()
    with page.expect_response(lambda res: res.request.method == "DELETE" and res.url.endswith(f"/knowledge-notes/{note}")) as deleted:
        confirmation.get_by_role("button", name="删除记录", exact=True).click()
    assert deleted.value.status == 204
    expect(page.get_by_text("问题记录已删除", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(r"page=4(?:&|$)"))
    evidence["browser_created_edited_deleted_note"] = note


def check_network_and_scope(page, project, other, note, evidence):
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": 800, "downloadThroughput": 50_000, "uploadThroughput": 50_000,
    })
    try:
        previous = re.compile(rf"/api/v1/projects/{project}/knowledge-notes\?")
        with page.expect_request(previous):
            page.get_by_role("button", name="清除条件").click()
        expect(page.get_by_text("正在读取问题记录", exact=True)).to_be_visible()
        with page.expect_event("requestfailed", predicate=lambda request: previous.search(request.url)) as aborted:
            page.get_by_label("切换项目").select_option(str(other))
        assert aborted.value.failure == "net::ERR_ABORTED"
    finally:
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
        })
        cdp.detach()
    expect(page.get_by_text("尚未记录常见问题", exact=True)).to_be_visible()
    with page.expect_response(f"**/api/v1/projects/{other}/knowledge-notes/{note}") as denied:
        page.goto(f"{BASE}/projects/{other}/knowledge?note={note}")
    assert denied.value.status == 404
    expect(page.get_by_text("无法完成问题操作", exact=True)).to_be_visible()
    page.context.set_offline(True)
    try:
        page.get_by_role("button", name="搜索", exact=True).click()
        expect(page.get_by_text("无法读取问题记录", exact=True)).to_be_visible()
    finally:
        page.context.set_offline(False)
    page.get_by_role("button", name="重试", exact=True).click()
    expect(page.get_by_text("尚未记录常见问题", exact=True)).to_be_visible()
    evidence.update(previous_project_request_aborted=True, cross_project_status=denied.value.status, offline_recovery=True)


def main():
    assert os.environ.get("VVP_V2_ISOLATED") == "1", "Point this write test at the disposable test stack."
    channel = os.environ.get("VVP_BROWSER", "chrome")
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE", "browser": channel, "page_errors": []}
    projects = []
    with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
        account = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + account["access_token"]
        try:
            for label in ("常见问题导航验收", "常见问题空项目验收"):
                projects.append(post(client, "projects", name=label, key=f"knowledge-qa-{uuid.uuid4().hex[:12]}")["id"])
            project, other = projects
            evidence["projects"] = projects
            notes = [post(client, f"projects/{project}/knowledge-notes",
                          title=f"验收测试条目 {index:02} " + ("复核受限交付环境下的证据与操作回跳" * 8 if index == 49 else ""),
                          symptom="验收记录用于实际分页和项目范围检查。", tags=[TAG]) for index in range(1, 54)]
            evidence["persisted_note_count"] = len(notes)
            with sync_playwright() as play:
                browser = play.chromium.launch(channel=channel)
                context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
                page = context.new_page()
                page.on("pageerror", lambda err: evidence["page_errors"].append(type(err).__name__))
                login(page, credentials["admin"], "1440x900", project_id=project)
                check_navigation(page, project, notes, evidence)
                check_writes(page, evidence)
                check_network_and_scope(page, project, other, notes[0]["id"], evidence)
                browser.close()
            assert not evidence["page_errors"], evidence["page_errors"]
            evidence["status"] = "PASS"
        finally:
            for project in projects:
                client.patch(f"projects/{project}", json={"archived": True}).raise_for_status()
            evidence["archived_projects"] = projects
            (EVIDENCE / f"browser-knowledge-workspace-{channel}.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS real knowledge writes, four pages, scoped detail, keyboard, clipboard and network recovery")


if __name__ == "__main__":
    main()
