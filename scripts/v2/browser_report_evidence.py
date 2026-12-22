"""Verify the read-only browser presentation against existing project archives."""
import hashlib
import json
import os

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot


def main():
    password = os.environ["VVP_ADMIN_PASSWORD"]
    scope = f"projects/{PROJECT}"
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False) as client:
        authenticated = client.post("auth/login", json={"username": "admin", "password": password}).raise_for_status()
        client.headers["Authorization"] = f"Bearer {authenticated.json()['access_token']}"
        report = client.get(f"{scope}/reports/23").raise_for_status().json()
        older = client.get(f"{scope}/reports/20").raise_for_status().json()
    content = report["content"]
    reference = next(entry for entry in content["acceptance"] if entry.get("evidence_sha256"))
    checks = content["checks"]
    assert report["verdict"] == "PASS_IN_SCOPE" and older["verdict"] == "FAILED"
    assert len(checks) > 0 and all(entry["status"] == "PASS" for entry in checks)
    evidence = {"archives": {}, "screenshots": {}, "verified_evidence_sha256": reference["evidence_sha256"]}
    channel = os.environ.get("VVP_BROWSER", "chrome")
    with sync_playwright() as automation, automation.chromium.launch(channel=channel) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        login(page, password, "1440x900", project_id=PROJECT)
        page.goto(f"{BASE}/{scope}/reports?report=23&verdict=PASS_IN_SCOPE")
        conclusions = page.get_by_role("region", name="各阶段验证结论")
        expect(conclusions.get_by_role("row").filter(has_text="自动检查")).to_contain_text(f"通过 {len(checks)} · 失败 0 · 跳过 0 · 未知 0")
        for summary, label in (("查看归档自动检查", "归档自动检查"), ("查看归档验收记录", "归档验收记录")):
            toggle = page.get_by_text(summary, exact=True)
            toggle.focus()
            page.keyboard.press("Enter")
            expect(toggle).to_be_focused()
            expect(page.get_by_role("region", name=label, exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="归档验收记录", exact=True).get_by_text(reference["evidence_sha256"], exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="归档自动检查", exact=True).get_by_role("row")).to_have_count(len(checks) + 1)
        for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
            page.set_viewport_size({"width": width, "height": height})
            no_overflow(page)
            if width == 412:
                table = page.get_by_role("region", name="归档验收记录", exact=True)
                assert table.evaluate("(el) => el.scrollWidth > el.clientWidth")
                table.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_function("document.activeElement.scrollLeft > 0")
            label = f"{width}x{height}"
            evidence["screenshots"][label] = screenshot(page, label, "report-evidence")
        for archive in (report, older):
            if archive is older:
                page.locator(f'a[href*="report={older["id"]}"]').click()
            expect(page.get_by_role("heading", name=f"报告 #{archive['id']}", exact=True)).to_be_visible()
            with page.expect_download() as received:
                page.get_by_role("button", name="下载 HTML", exact=True).click()
            digest = hashlib.sha256(received.value.path().read_bytes()).hexdigest()
            assert digest == archive["sha256"]
            evidence["archives"][archive["id"]] = {"sha256": digest, "verdict": archive["verdict"]}
        page.get_by_role("link", name="返回报告").click()
        verdict = page.get_by_label("最终结论", exact=True)
        expect(verdict).to_have_value("PASS_IN_SCOPE")
        expect(verdict.locator("option:checked")).to_have_text("范围内通过")
        assert not errors, errors
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / f"browser-report-evidence-{channel}.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS real archived evidence, keyboard, responsive layouts and unchanged archive hashes")


if __name__ == "__main__":
    main()
