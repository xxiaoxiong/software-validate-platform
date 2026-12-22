"""Exercise detail-before-list focus restoration with real knowledge responses."""
import json
import os
import re

from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot


def exercise(page, path, note, preserve_user_focus):
    list_request = re.compile(rf"/api/v1/projects/{PROJECT}/knowledge-notes\?")
    held = []

    def delay_list(route):
        held.append(route)

    page.route(list_request, delay_list)
    try:
        page.goto(f"{path}?note={note['id']}")
        expect(page.get_by_role("heading", name=note["title"], exact=True)).to_be_visible()
        expect(page.get_by_text("正在读取问题记录", exact=True)).to_be_visible()
        assert len(held) == 1
        page.get_by_role("button", name="关闭详情", exact=True).click()
        keyword = page.get_by_label("关键字", exact=True)
        expect(keyword).to_be_focused()
        tag = page.get_by_role("textbox", name="标签", exact=True)
        if preserve_user_focus:
            tag.focus()
        held.pop().continue_()
        note_link = page.get_by_role("link", name=re.compile(re.escape(note["title"])))
        expect(note_link).to_be_visible()
        expect(tag if preserve_user_focus else note_link).to_be_focused()
        return screenshot(page, "1280x720", "preserved-user-focus" if preserve_user_focus else "restored-note-focus")
    finally:
        for route in held:
            route.abort()
        page.unroute(list_request, delay_list)


def main():
    channel = os.environ.get("VVP_BROWSER", "chrome")
    path = f"{BASE}/projects/{PROJECT}/knowledge"
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        login(page, os.environ["VVP_ADMIN_PASSWORD"], "1280x720", project_id=PROJECT)
        with page.expect_response(re.compile(rf"/api/v1/projects/{PROJECT}/knowledge-notes\?")) as records:
            page.goto(path)
        items = records.value.json()["items"]
        assert items, "This acceptance case needs an existing real knowledge entry"
        note = items[0]
        restored = exercise(page, path, note, preserve_user_focus=False)
        preserved = exercise(page, path, note, preserve_user_focus=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-knowledge-focus-{channel}.json").write_text(json.dumps({
        "status": "PASS", "project_id": PROJECT, "note_id": note["id"],
        "restored_after_real_list_response": restored, "preserved_user_focus": preserved,
    }, indent=2) + "\n", encoding="utf8")
    print(f"PASS delayed list restored focus without overriding further interaction in {channel}")


if __name__ == "__main__":
    main()
