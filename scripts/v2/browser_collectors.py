"""Download both real releases, run the AMD64 binary offline and import its report."""
import hashlib
import json
import os
import re
import subprocess
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    stage = EVIDENCE / "collector-browser-download"
    stage.mkdir(exist_ok=True)
    result = {"project": PROJECT, "downloads": {}}
    historical = json.loads((EVIDENCE / "browser-dashboard-states.json").read_text("utf8"))["blocked_task"]["snapshot"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as client:
        location = f"projects/{PROJECT}/collectors"
        assert client.get(location).status_code == 401
        access = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + access["access_token"]
        release = {entry["architecture"]: entry for entry in client.get(location).raise_for_status().json()}
        assert set(release) == {"amd64", "arm64"} and all(row["available"] for row in release.values())
        outdated = client.get(location + "/amd64/download", params={"sha256": "0" * 64})
        assert outdated.status_code == 409 and outdated.json()["error_code"] == "COLLECTOR_CHANGED"
        customer = next(row for row in client.get(f"projects/{PROJECT}/customers").raise_for_status().json() if row["code"] == "unassigned")
        result["digest_changed_http"] = 409

    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1280, "height": 720}, accept_downloads=True)
        login(page, secret, "1280x720")
        page.get_by_role("navigation", name="主导航").get_by_role("link", name="客户环境").click()
        trigger = page.get_by_role("button", name="下载采集器", exact=True)
        trigger.click()
        dialog = page.get_by_role("dialog", name="Linux 离线采集器")
        table = dialog.get_by_role("region", name="已发布的采集器")
        for architecture, opcode in (("amd64", 62), ("arm64", 183)):
            entry = release[architecture]
            row = table.get_by_role("row").filter(has_text=architecture)
            expect(row).to_contain_text(entry["version"])
            expect(row).to_contain_text(entry["sha256"])
            with page.expect_download(timeout=50000) as transfer:
                dialog.get_by_role("button", name=f"下载 {architecture} 采集器").click()
            binary = stage / entry["name"]
            assert transfer.value.suggested_filename == binary.name
            transfer.value.save_as(binary)
            with binary.open("rb") as stream:
                header = stream.read(20)
                assert header[:6] == b"\x7fELF\x02\x01" and int.from_bytes(header[18:20], "little") == opcode
                stream.seek(0)
                assert hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]
            assert binary.stat().st_size == entry["bytes"]
            expect(dialog.get_by_role("status")).to_contain_text(f"{architecture} SHA-256 已核对")
            result["downloads"][architecture] = {**entry, "local_file": binary.relative_to(EVIDENCE.parent).as_posix()}
        dialog.get_by_text("离线采集命令", exact=True).click()
        expect(dialog.get_by_text("--offline --preview", exact=False)).to_be_visible()
        no_overflow(page)
        result["screenshot"] = screenshot(page, "1280x720", "environment-collector-release")
        dialog.press("Escape")
        expect(dialog).to_be_hidden()
        expect(trigger).to_be_focused()

        alias = f"v2-collector-download-{time.time_ns() // 1_000_000}"
        image = os.environ.get("VVP_COLLECTOR_TEST_IMAGE", "vvp/platform-backend:1.0.0")
        command = "install -m 0755 /download/vvp-collector-linux-amd64 /tmp/vvp-collector; /tmp/vvp-collector \"$@\""
        docker = ["docker", "run", "--rm", "--network", "none", "--mount", f"type=bind,source={stage},target=/download,readonly",
                  "--entrypoint", "sh", image, "-ec", command, "collector"]
        version = subprocess.check_output([*docker, "version"], timeout=30, text=True, encoding="utf8").strip()
        assert version == f"vvp-collector {release['amd64']['version']} (linux/amd64)"
        report = subprocess.check_output([*docker, "--offline", "--stdout", "--alias", alias], timeout=90)
        parsed = json.loads(report)
        assert parsed["tool"]["version"] == release["amd64"]["version"] and parsed["facts"]
        report_path = stage / "downloaded-amd64-report.json"
        report_path.write_bytes(report)

        page.get_by_role("button", name="导入报告", exact=True).click()
        importer = page.get_by_role("dialog", name="导入环境报告")
        importer.get_by_label("环境报告 JSON").set_input_files(report_path)
        with page.expect_response("**/environment-reports/import") as imported:
            importer.get_by_role("button", name="导入报告", exact=True).click()
        assert imported.value.status == 201
        snapshot = imported.value.json()
        assert snapshot["summary"]["fact_count"] == len(parsed["facts"])
        expect(page.get_by_text("报告已导入", exact=True)).to_be_visible()
        result.update(version_output=version, snapshot=snapshot["id"], report_file=report_path.name,
                      fact_count=snapshot["summary"]["fact_count"], offline_collection=True, keyboard_focus_restored=True)

        listing = page.get_by_role("region", name="环境快照列表")
        expect(listing.get_by_role("link", name=f"快照 #{snapshot['id']}", exact=True)).to_be_visible()
        expect(listing.get_by_role("link", name=f"快照 #{historical}", exact=True)).to_have_count(0)
        pager = page.get_by_role("navigation", name="环境快照分页")
        pager.get_by_role("button", name="下一页").click()
        page.wait_for_url(re.compile(r"/environments\?page=2$"))
        page.reload()
        expect(pager.get_by_text(re.compile(r"第 2 / \d+ 页"))).to_be_visible()
        expect(listing.get_by_role("link", name=f"快照 #{snapshot['id']}", exact=True)).to_have_count(0)
        page.get_by_label("查找快照", exact=True).fill(f"#{historical}")
        page.get_by_role("button", name="搜索快照", exact=True).click()
        listing.get_by_role("link", name=f"快照 #{historical}", exact=True).click()
        expect(page.get_by_role("heading", name=f"环境快照 #{historical}", exact=True)).to_be_visible()
        page.get_by_role("link", name="返回环境列表", exact=True).click()
        expect(page.get_by_label("查找快照", exact=True)).to_have_value(f"#{historical}")
        expect(listing.get_by_role("link", name=f"快照 #{historical}", exact=True)).to_be_visible()
        no_overflow(page)
        result["historical_snapshot_screenshot"] = screenshot(page, "1280x720", "environment-historical-snapshot")

        page.get_by_role("button", name="快照差异", exact=True).click()
        lookup = page.get_by_label("查找比较快照", exact=True)
        lookup.fill(f"#{historical}")
        page.get_by_role("button", name="搜索候选").click()
        page.get_by_label("基准快照", exact=True).select_option(str(historical))
        lookup.fill(f"#{snapshot['id']}")
        page.get_by_role("button", name="搜索候选").click()
        page.get_by_label("目标快照", exact=True).select_option(str(snapshot["id"]))
        expect(page.get_by_label("基准快照", exact=True)).to_have_value(str(historical))
        with page.expect_response("**/environment-diffs") as difference:
            page.get_by_role("button", name="比较", exact=True).click()
        assert difference.value.ok and any(item["fact_key"] == "cpu.arch" for item in difference.value.json()["changed"])
        result.update(historical_snapshot=historical, pagination_and_filter_restore=True, comparison_retains_older_selection=True)

        categories = page.get_by_role("navigation", name="环境资料分类")
        categories.get_by_role("button", name="客户", exact=True).click()
        page.get_by_label("查找客户", exact=True).fill(customer["code"])
        customer_rows = page.get_by_role("region", name="客户列表").get_by_role("row")
        expect(customer_rows).to_have_count(2)
        expect(customer_rows.last).to_contain_text(customer["name"])
        categories.get_by_role("button", name="环境档案", exact=True).click()
        profile_search = page.get_by_label("查找主机", exact=True)
        profile_search.fill(alias)
        profile_search.press("Enter")
        profiles = page.get_by_role("region", name="环境档案列表").get_by_role("row")
        expect(profiles).to_have_count(2)
        expect(profiles.last).to_contain_text(alias)
        profiles.last.get_by_role("button", name="查看画像").click()
        expect(page.get_by_role("heading", name=f"九域画像 · {alias}", exact=True)).to_be_visible()
        result["customer_and_host_search"] = True
        browser.close()

    (EVIDENCE / "browser-collector-release.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print("Chrome verified both collector ELF downloads, the AMD64 executable ran offline, and its real report was imported")


if __name__ == "__main__":
    main()
