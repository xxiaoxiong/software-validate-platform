"""Cancel live Guest transfers, verify staging cleanup and retry through Chrome."""
import hashlib
import json
import os
import re
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot
from guest_profile import wait_job
from managed_deployment import post


def wait_for_files(client, path, predicate, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entries = client.get(path + "/files", params={"path": "/home/vvp"}).raise_for_status().json()["entries"]
        if predicate(entries):
            return entries
        time.sleep(0.2)
    raise TimeoutError("Guest directory did not reach the expected transfer state")


def main():
    source = json.loads((EVIDENCE / "browser-transfer-5gib.json").read_text(encoding="utf8"))
    project = source["project"]
    scope = f"projects/{project}/"
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    sample = ROOT / "artifacts/v2/samples/guest-cancel-download.bin"
    with (sample.parent / "transfer-1gib.bin").open("rb") as stream:
        sample.write_bytes(stream.read(8 * 1024**2))
    evidence = {"artifact_id": source["artifact_id"], "bytes": source["bytes"], "checks": {}}
    checks = evidence["checks"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        credential = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + credential["access_token"]
        template = next(row for row in client.get(scope + "sandbox-templates").raise_for_status().json()
                        if row["name"].startswith("v2-guest-transfer-"))
        artifact = client.get(f"{scope}artifacts/{source['artifact_id']}").raise_for_status().json()
        creation = post(client, scope + "sandboxes", name=f"v2-transfer-cancel-{int(time.time())}", template_id=template["id"], ttl_hours=1)
        sandbox = creation["sandbox"]["id"]
        path = f"{scope}sandboxes/{sandbox}"
        evidence.update(sandbox=sandbox, start_job=creation["job_id"])
        try:
            assert wait_job(client, creation["job_id"])["status"] == "SUCCEEDED"
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
                page = context.new_page()
                login(page, secret, "1440x900")
                page.goto(f"{BASE}/{path}")
                workspace = page.get_by_role("navigation", name="沙箱工作区")
                workspace.get_by_role("button", name="文件", exact=True).click()
                breadcrumbs = page.get_by_role("navigation", name="Guest 目录路径")
                current = breadcrumbs.locator("[aria-current=location]")
                expect(current).to_have_text("vvp")
                directory = page.get_by_label("Guest 目录", exact=True)
                directory.fill("/tmp")
                page.get_by_role("button", name="传输文件").click()
                dialog = page.get_by_role("dialog", name="传输到 Guest")
                expect(dialog.get_by_text("目标目录 /home/vvp")).to_be_visible()
                dialog.get_by_role("button", name="返回", exact=True).click()
                page.get_by_role("button", name="打开目录", exact=True).click()
                expect(current).to_have_text("/tmp")
                directory.fill("/var")
                with page.expect_response(lambda response: "/files?" in response.url) as denied:
                    page.get_by_role("button", name="打开目录", exact=True).click()
                assert denied.value.status == 403
                expect(page.get_by_role("alert").filter(has_text="仅允许在授权目录内操作文件")).to_be_visible()
                expect(current).to_have_text("/tmp")
                directory.fill("/home/vvp")
                page.get_by_role("button", name="打开目录", exact=True).click()
                expect(current).to_have_text("vvp")
                breadcrumbs.get_by_role("button", name="/home", exact=True).click()
                expect(current).to_have_text("/home")
                folder = page.get_by_role("row").filter(has=page.get_by_role("cell", name="vvp", exact=True))
                folder.get_by_role("button", name="进入", exact=True).click()
                expect(current).to_have_text("vvp")
                checks["breadcrumbs_and_directory_errors_keep_active_transfer_target"] = True
                evidence["directory_screenshot"] = screenshot(page, "1440x900", "guest-directory-breadcrumbs")

                page.get_by_role("button", name="传输文件").click()
                dialog.get_by_label("来源").select_option("artifact")
                dialog.get_by_label("制品", exact=True).select_option(str(artifact["id"]))
                dialog.get_by_role("button", name="开始传输").click()
                partial = wait_for_files(client, path, lambda entries: any(
                    item["name"].startswith(".vvp-transfer-") and item["size"] > 0 for item in entries
                ))
                evidence["bytes_staged_before_cancel"] = next(item["size"] for item in partial if item["name"].startswith(".vvp-transfer-"))
                dialog.get_by_role("button", name="取消传输").click()
                expect(dialog.get_by_role("alert")).to_contain_text("已请求取消传输")
                wait_for_files(client, path, lambda entries: all(
                    not item["name"].startswith(".vvp-transfer-") and item["name"] != artifact["name"] for item in entries
                ))
                checks["cancelled_sftp_copy_removed_partial_and_never_published"] = True
                evidence["cancel_screenshot"] = screenshot(page, "1440x900", "guest-transfer-cancelled")

                with page.expect_response(re.compile(r"/files/from-artifact$"), timeout=180000) as copied:
                    dialog.get_by_role("button", name="开始传输").click()
                assert copied.value.status == 200 and copied.value.json()["sha256"] == source["sha256"]
                expect(dialog).not_to_be_visible()
                checks["retry_completed_with_original_sha256"] = True

                page.get_by_role("button", name="传输文件").click()
                dialog.get_by_label("本地文件", exact=True).set_input_files(sample)
                with page.expect_response(re.compile(r"/files/upload-sessions/[^/]+/complete$"), timeout=30000) as uploaded:
                    dialog.get_by_role("button", name="开始传输").click()
                assert uploaded.value.status == 201
                expect(dialog).not_to_be_visible()
                row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=sample.name, exact=True))
                chrome = context.new_cdp_session(page)
                chrome.send("Network.enable")
                chrome.send("Network.emulateNetworkConditions", {
                    "offline": False, "latency": 0, "downloadThroughput": 64 * 1024, "uploadThroughput": -1,
                })
                with page.expect_response(lambda response: "/files/download?" in response.url) as active:
                    row.get_by_role("button", name="下载", exact=True).click()
                assert active.value.status == 200
                page.get_by_role("button", name="取消下载", exact=True).click()
                expect(page.get_by_text("已取消下载。", exact=True)).to_be_visible()
                checks["active_stream_download_cancelled_in_browser"] = True
                chrome.send("Network.emulateNetworkConditions", {
                    "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
                })
                with page.expect_download() as download:
                    row.get_by_role("button", name="下载", exact=True).click()
                with download.value.path().open("rb") as stream:
                    received = hashlib.file_digest(stream, "sha256").hexdigest()
                assert received == uploaded.value.json()["sha256"]
                checks["fresh_download_verified_after_cancel"] = True
                browser.close()
        finally:
            cleanup = client.delete(path).raise_for_status().json()
            assert wait_job(client, cleanup["job_id"])["status"] == "SUCCEEDED"
            assert client.get(path).raise_for_status().json()["cleanup_status"] == "DONE"
            evidence["cleanup_job"] = cleanup["job_id"]
            (EVIDENCE / "browser-transfer-cancellation.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Guest {sandbox}: live 5 GiB copy cancelled and retried, Chrome download cancelled and re-read, Guest cleaned")


if __name__ == "__main__":
    main()
