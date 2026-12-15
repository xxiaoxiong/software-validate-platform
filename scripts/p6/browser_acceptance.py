"""Run installed Chromium on real UI/preview. Credentials never enter screenshots or result files."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DEST = Path(sys.argv[1]).resolve()
DEST.relative_to(ROOT / "artifacts")
DEST.mkdir(parents=True, exist_ok=True)
MODE = sys.argv[2]
URL = os.environ["VVP_TEST_PAGE"]
if urlsplit(URL).hostname not in {"127.0.0.1", "localhost"}:
    raise ValueError("Use a local SSH tunnel for browser acceptance")

with sync_playwright() as automation:
    browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
    page = browser.new_page(viewport={"width": 1512, "height": 960})
    errors = []
    page.on("pageerror", lambda _: errors.append("pageerror"))
    page.on("response", lambda r: errors.append(r.status) if r.status >= 400 and r.request.resource_type in {"xhr", "fetch"} else None)
    result = {"browser": browser.version, "mode": MODE, "errors": errors}
    try:
        page.goto(URL, wait_until="networkidle")
        if MODE == "preview":
            out = page.locator("output")
            before = int(out.inner_text())
            page.get_by_role("button", name="Record a request").click()
            expect(out).to_have_text(str(before + 1))
            page.reload(wait_until="networkidle")
            expect(out).to_have_text(str(before + 1))
            result.update(before=before, after_reload=int(out.inner_text()))
            page.screenshot(path=DEST / "preview.jpg")
        else:
            page.get_by_placeholder("用户名").fill("admin")
            page.get_by_placeholder("密码").fill(os.environ["VVP_ADMIN_PASSWORD"])
            page.get_by_role("button", name="登录").click()
            tabs = page.locator("aside.side a")
            expect(tabs).to_have_count(10)
            page.wait_for_load_state("networkidle")
            result["tabs"] = tabs.all_text_contents()
            names = ["dashboard", "customer-environment", "product-artifacts", "wizard", "sandboxes",
                     "deployments", "reports", "compatibility", "knowledge", "admin"]
            if os.getenv("VVP_UI_PROJECT"):
                page.locator("aside select").select_option(value=os.environ["VVP_UI_PROJECT"])
            for idx, name in enumerate(names):
                tabs.nth(idx).click()
                expect(tabs.nth(idx)).to_have_class("active")
                page.wait_for_load_state("networkidle")
                expect(page.locator("main")).to_be_visible()
                if not page.locator("main").inner_text().strip():
                    raise ValueError(f"Empty view {name}")
                page.screenshot(path=DEST / f"{idx + 1:02}-{name}.jpg", quality=86)
                if idx == 1 and os.environ.get("VVP_DIFF_PAIR"):
                    left, right = os.environ["VVP_DIFF_PAIR"].split(",")
                    card = page.locator("div.card").filter(has=page.get_by_role("heading", name="快照差异"))
                    card.locator("select").nth(0).select_option(value=left, timeout=5000)
                    card.locator("select").nth(1).select_option(value=right, timeout=5000)
                    with page.expect_response("**/environment-diffs") as resp:
                        card.get_by_role("button", name="比较", exact=True).click()
                    data = resp.value.json()
                    assert str(data["base_snapshot_id"]) == left and str(data["target_snapshot_id"]) == right
                    expect(card.get_by_text(f"基准 #{left}", exact=False)).to_be_visible()
                    card.screenshot(path=DEST / "snapshot-diff.jpg")
                    result["diff"] = data["summary"]
            page.get_by_role("button", name="退出", exact=True).click()
            expect(page.get_by_placeholder("密码")).to_be_visible()
            result["logout"] = True
        if errors:
            raise ValueError("Page errors or HTTP failures")
        result["status"] = "PASS"
    except Exception as exc:
        result.update(status="FAIL", error=type(exc).__name__)
    finally:
        browser.close()
        (DEST / f"{MODE}-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(result)
    sys.exit(0 if result["status"] == "PASS" else 1)
