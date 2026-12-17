"""Verify the difference workspace using actual cross-architecture and repeat collections."""
import json
import os

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def compare(page, base, target):
    lookup = page.get_by_label("查找比较快照", exact=True)
    for label, identifier in (("基准快照", base), ("目标快照", target)):
        lookup.fill(f"#{identifier}")
        page.get_by_role("button", name="搜索候选", exact=True).click()
        page.get_by_label(label, exact=True).select_option(str(identifier))
    with page.expect_response("**/environment-diffs") as compared:
        page.get_by_role("button", name="比较", exact=True).click()
    assert compared.value.status == 200
    return compared.value.json()


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    historical = json.loads((EVIDENCE / "browser-dashboard-states.json").read_text("utf8"))["blocked_task"]["snapshot"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as client:
        credential = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + credential["access_token"]
        snapshots = client.get(f"projects/{PROJECT}/environment-snapshots", params={"q": "v2-collector-download-"}).raise_for_status().json()["items"]
    newer, previous = snapshots[:2]
    assert newer["id"] != previous["id"] and newer["report_id"] != previous["report_id"]
    evidence = {"project": PROJECT}
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        login(page, secret, "1280x720")
        page.get_by_role("navigation", name="主导航").get_by_role("link", name="客户环境").click()
        page.get_by_role("button", name="快照差异", exact=True).click()
        cross = compare(page, historical, newer["id"])
        architecture = next(item for item in cross["changed"] if item["fact_key"] == "cpu.arch")
        assert architecture["critical"] and architecture["base_value"] in {"arm64", "aarch64"} and architecture["value"] == "x86_64"
        page.get_by_label("领域", exact=True).select_option("cpu")
        page.get_by_label("影响", exact=True).select_option("critical")
        table = page.get_by_role("region", name="快照差异明细")
        row = table.get_by_role("row").filter(has_text="cpu.arch")
        expect(row).to_contain_text("值已变化")
        expect(row).to_contain_text("关键影响")
        row.get_by_text("原始证据", exact=True).click()
        expect(row.get_by_text("基准 COLLECTED", exact=False)).to_be_visible()
        expect(row.get_by_text("目标 COLLECTED", exact=False)).to_be_visible()
        no_overflow(page)
        evidence["cross_architecture"] = {"base": historical, "target": newer["id"], "summary": cross["summary"],
                                          "screenshot": screenshot(page, "1280x720", "environment-diff-architecture")}

        repeated = compare(page, previous["id"], newer["id"])
        absent = next(item for item in repeated["unknown"] if item["base_status"] == item["target_status"] and
                      item["base_status"] in {"NOT_PRESENT", "NOT_SUPPORTED", "NO_PERMISSION"})
        assert absent["base_value"] is None and absent["value"] is None
        assert any(item["fact_key"] == "cpu.arch" and item["base_value"] == item["value"] == "x86_64"
                   for item in repeated["unchanged_critical"])
        page.get_by_label("领域", exact=True).select_option("")
        page.get_by_label("影响", exact=True).select_option("")
        page.get_by_label("搜索事实", exact=True).fill(absent["fact_key"])
        matching = table.get_by_role("row").filter(has_text=absent["fact_key"]).first
        expect(matching).to_contain_text("无法判定")
        expect(matching.get_by_text("无实测值", exact=True)).to_have_count(2)
        matching.get_by_text("原始证据", exact=True).click()
        expect(matching.get_by_text("基准 " + absent["base_status"], exact=False)).to_be_visible()
        expect(matching.get_by_text("目标 " + absent["target_status"], exact=False)).to_be_visible()
        evidence["repeat_collection"] = {"base": previous["id"], "target": newer["id"], "summary": repeated["summary"],
                                         "same_missing_status": absent["base_status"], "fact": absent["fact_key"],
                                         "measured_architecture_remained_equal": True,
                                         "screenshot": screenshot(page, "1280x720", "environment-diff-unmeasured")}
        browser.close()
    (EVIDENCE / "browser-snapshot-diff.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Chrome distinguished architecture changes, verified equality and equal missing statuses in real snapshot comparisons")


if __name__ == "__main__":
    main()
