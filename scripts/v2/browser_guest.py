"""Create, exercise and remove a real KVM Guest through the workbench."""
import json
import os
import re
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    client = httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False)
    credential = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + credential["access_token"]
    scope = f"projects/{PROJECT}/sandboxes"
    guest_id = None
    evidence = {"checks": {}}
    terminal_pages = []
    output = []

    def track_terminal(ws):
        if '/ws/terminal/' not in ws.url:
            return
        terminal_pages.append(ws.url)
        ws.on("framereceived", lambda frame: output.append(frame.decode(errors="replace") if isinstance(frame, bytes) else frame))

    def expect_guest_output(page, pattern):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            visible = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", "".join(output)).replace("\r", "")
            if re.search(pattern, visible):
                return
            page.wait_for_timeout(100)
        raise AssertionError("Expected terminal output was not produced: " + repr("".join(output)[-950:]))
    try:
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("websocket", track_terminal)
            login(page, secret, "1440x900")
            page.get_by_role("navigation", name="主导航").get_by_role("link", name="沙箱与终端").click()
            page.get_by_role("button", name="创建沙箱", exact=True).click()
            form = page.get_by_role("dialog", name="创建沙箱")
            name = "v2-browser-guest-" + str(time.time_ns() // 1_000_000)
            form.get_by_label("名称（可选）").fill(name)
            template_option = form.get_by_label("环境模板").locator("option").filter(has_text="ubuntu2204-2c2g").first
            form.get_by_label("环境模板").select_option(template_option.get_attribute("value"))
            with page.expect_response(re.compile(rf"/api/v1/{scope}$")) as capture:
                form.get_by_role("button", name="创建沙箱", exact=True).click()
            assert capture.value.status == 202
            data = capture.value.json()
            guest_id = data["sandbox"]["id"]
            evidence.update(guest_id=guest_id, create_job=data["job_id"])
            page.get_by_role("link", name=re.compile("查看任务 #")).click()
            expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
            expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=170000)
            evidence["checks"]["real_kvm_created"] = True
            page.get_by_role("link", name=re.compile("打开关联沙箱")).click()
            page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="终端", exact=True).click()
            page.get_by_role("button", name="连接终端").click()
            expect(page.get_by_text("已连接", exact=True)).to_be_visible(timeout=30000)
            xterm = page.locator(".xterm-helper-textarea")
            expect(xterm).to_be_focused(timeout=15000)
            xterm.press("Control+c")
            xterm.press("Control+u")
            page.keyboard.type("uname -m; id -un")
            page.keyboard.press("Enter")
            expect_guest_output(page, r"\r?\nx86_64\r?\n[a-z0-9_-]+\r?\n")
            page.keyboard.type("stty size")
            page.keyboard.press("Enter")
            expect_guest_output(page, r"\r?\n[1-9][0-9]+ [1-9][0-9]+\r?\n")
            assert terminal_pages and all("?" not in url for url in terminal_pages)
            evidence["checks"]["terminal_guest_command"] = True
            evidence["checks"]["terminal_no_query_credentials"] = True
            evidence["screenshot"] = screenshot(page, "1440x900", "guest-terminal")
            page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="文件").click()
            expect(page.locator(".xterm")).to_have_count(0)
            expect(page.get_by_role("heading", name="文件浏览")).to_be_visible()
            evidence["checks"]["terminal_released_on_tab_change"] = True
            page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="概览").click()
            page.get_by_role("button", name="删除", exact=True).click()
            dialog = page.get_by_role("dialog", name="确认操作")
            expect(dialog).to_be_visible()
            dialog.press("Escape")
            expect(dialog).not_to_be_visible()
            result = client.get(f"{scope}/{guest_id}").raise_for_status().json()
            assert result["state"] == "RUNNING"
            evidence["checks"]["destructive_modal_escape_leaves_domain"] = True
            browser.close()
    finally:
        if guest_id:
            deletion = client.delete(f"{scope}/{guest_id}").raise_for_status().json()
            evidence["cleanup_job"] = deletion["job_id"]
            for _ in range(90):
                state = client.get("jobs/" + str(deletion["job_id"])).raise_for_status().json()["status"]
                if state not in {"QUEUED", "CLAIMED", "RUNNING"}:
                    break
                time.sleep(1)
            evidence["cleanup_status"] = state
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "browser-guest.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
        client.close()
    assert evidence.get("cleanup_status") == "SUCCEEDED"
    print("Guest", guest_id, "checks", len(evidence["checks"]), "cleanup", evidence["cleanup_status"])


if __name__ == "__main__":
    main()
