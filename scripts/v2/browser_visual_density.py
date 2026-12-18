"""Check desktop layout density, zoom-equivalent CSS viewports and local keyboard focus."""
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, VIEWS, login, no_overflow, screenshot

CONTRAST = [
    ("--text", "--panel"), ("--muted", "--panel"), ("--subtle", "--bg"), ("--brand-text", "--brand-soft"),
    ("--panel", "--brand"), ("--pass", "--pass-soft"), ("--fail", "--fail-soft"), ("--warn", "--warn-soft"),
    ("--code-text", "--code-bg"), ("--hero-muted", "--hero-bg"),
]


def color_contrast(page):
    measured = page.evaluate("""(pairs) => {
      const style = getComputedStyle(document.documentElement)
      const intensity = name => style.getPropertyValue(name).trim().slice(1).match(/../g)
        .map(channel => parseInt(channel, 16) / 255)
        .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
        .reduce((total, value, index) => total + value * [0.2126, 0.7152, 0.0722][index], 0)
      return pairs.map(([foreground, background]) => {
        const values = [intensity(foreground), intensity(background)].sort((a, b) => b - a)
        return {foreground, background, contrast: Math.round((values[0] + 0.05) / (values[1] + 0.05) * 100) / 100}
      })
    }""", CONTRAST)
    assert all(pair["contrast"] >= 4.5 for pair in measured), measured
    return measured


def keyboard_and_long_text(page, size):
    page.goto(f"{BASE}/projects/{PROJECT}/wizard")
    dialog_button = page.get_by_role("button", name="新建验证任务")
    dialog_button.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(dialog_button).to_be_focused()
    assert dialog_button.evaluate("el => el.matches(':focus-visible')")
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="新建验证任务")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("任务名称")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(dialog_button).to_be_focused()
    dialog_button.click()
    title = ("真实工作台长标题验证" * 13) + str(time.time_ns() // 1_000_000)
    assert len(title) <= 160
    dialog.get_by_label("任务名称").fill(title)
    with page.expect_response(re.compile(r"/validation-tasks$")) as created:
        dialog.get_by_role("button", name="创建并准备资产").click()
    assert created.value.status == 201
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    no_overflow(page)
    collapsed = screenshot(page, size, "long-validation-title")
    page.get_by_role("button", name="展开完整标题").click()
    expect(page.get_by_role("button", name="收起完整标题")).to_have_attribute("aria-expanded", "true")
    heading = page.get_by_role("heading", name=title, exact=True)
    assert heading.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    no_overflow(page)
    return {"task_id": created.value.json()["id"], "title_length": len(title), "keyboard_focus_restored": True,
            "screenshot": collapsed, "expanded_screenshot": screenshot(page, size, "long-validation-title-expanded")}


def long_queue(page, size):
    started = time.monotonic()
    with page.expect_response(re.compile(r"/jobs\?")) as loaded:
        page.goto(f"{BASE}/projects/{PROJECT}/jobs")
    first = loaded.value.json()
    assert first["total"] >= 50
    expect(page.get_by_role("region", name="项目任务列表")).to_be_visible()
    result = {"first_render_seconds": round(time.monotonic() - started, 3), "total": first["total"], "pages": 1}
    ids = {row["id"] for row in first["items"]}
    for _ in range(2):
        with page.expect_response(re.compile(r"/jobs\?")) as loaded:
            page.get_by_role("button", name="下一页", exact=True).click()
        items = {row["id"] for row in loaded.value.json()["items"]}
        assert items and ids.isdisjoint(items)
        ids.update(items)
        result["pages"] += 1
        no_overflow(page)
    result["distinct_rows_seen"] = len(ids)
    result["screenshot"] = screenshot(page, size, "paginated-real-job-history")
    return result


def main():
    result = {"viewports": {}, "page_errors": []}
    with sync_playwright() as _automation:
        channel = os.environ.get("VVP_BROWSER", "chrome")
        browser = _automation.chromium.launch(channel=channel)
        result["browser"] = {"channel": channel, "version": browser.version}
        for width, height in ((1280, 720), (1440, 900), (1920, 1080)):
            label = f"zoom125/{width}x{height}"
            viewport = {"width": round(width / 1.25), "height": round(height / 1.25)}
            context = browser.new_context(viewport=viewport, device_scale_factor=1.25)
            page = context.new_page()
            page.on("pageerror", lambda error: result["page_errors"].append(type(error).__name__))
            images = [login(page, os.environ["VVP_ADMIN_PASSWORD"], label)]
            for path, name in VIEWS:
                page.get_by_role("navigation", name="主导航").get_by_role("link", name=name, exact=True).click()
                expect(page.get_by_role("heading", level=1, name=name, exact=True)).to_be_visible()
                page.wait_for_load_state("networkidle")
                no_overflow(page)
                images.append(screenshot(page, label, path))
            page.get_by_text("查看执行能力", exact=True).first.click()
            expect(page.get_by_text("CPU 基线", exact=True).first).to_be_visible()
            no_overflow(page)
            images.append(screenshot(page, label, "admin-node-capability"))
            result["viewports"][f"{width}x{height}"] = {"css_viewport": viewport, "images": images}
            if width == 1440:
                result["contrast"] = color_contrast(page)
                result["long_title"] = keyboard_and_long_text(page, label)
                result["long_queue"] = long_queue(page, label)
            context.close()
        browser.close()
    assert not result["page_errors"], result["page_errors"]
    (EVIDENCE / "browser-visual-density.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("Three 125% equivalent viewports, 36 baseline screens, contrast, keyboard focus, long title and real queue pagination verified")


if __name__ == "__main__":
    main()
