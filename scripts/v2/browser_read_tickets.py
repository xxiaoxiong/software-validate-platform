"""Verify real browser downloads, event reconnection and time-limited read tickets."""
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, ROOT, login, screenshot
from guest_profile import wait_job


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    sample = json.loads((ROOT / "artifacts/test-evidence/p5-deployment/native-after-fix-run.json").read_text(encoding="utf8"))
    report = json.loads((EVIDENCE / "browser-validation.json").read_text(encoding="utf8"))["report"]
    path = f"projects/{PROJECT}"
    evidence = {"checks": {}}
    checks = evidence["checks"]
    with httpx.Client(base_url=BASE + "/api/v1/", trust_env=False, timeout=40) as client:
        login_response = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + login_response["access_token"]
        product = next(row["id"] for row in client.get(path + "/products").raise_for_status().json() if any(
            sample["product_version_id"] == version["id"] for version in client.get(f"{path}/products/{row['id']}").json()["versions"]))

        def issue(purpose, object_id):
            return client.post(path + "/read-tickets", json={"purpose": purpose, "object_id": object_id}).raise_for_status().json()

        expiry = issue("artifact.download", sample["artifact_id"])
        expiring_at = datetime.fromisoformat(expiry["expires_at"])
        artifact_path = f"{path}/artifacts/{sample['artifact_id']}/download"
        report_path = f"{path}/reports/{report['report_id']}/download"
        wrong_purpose = client.get(report_path, headers={"X-VVP-Read-Ticket": expiry["ticket"]})
        assert wrong_purpose.status_code == 401 and wrong_purpose.json()["error_code"] == "READ_TICKET_INVALID"
        checks["wrong_purpose_rejected"] = 401
        revoke = issue("artifact.download", sample["artifact_id"])
        assert client.delete(f"{path}/read-tickets/{revoke['id']}").status_code == 204
        assert client.get(artifact_path, headers={"X-VVP-Read-Ticket": revoke["ticket"]}).status_code == 401
        checks["revoked_ticket_rejected"] = 401

        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
            context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            page = context.new_page()
            login(page, secret, "1440x900")

            def check_reads(kind, predicate):
                def match(request):
                    url = urlsplit(request.url)
                    if not predicate(url):
                        return False
                    assert "x-vvp-read-ticket" in request.all_headers()
                    assert not {"ticket", "token", "access_token"}.intersection(parse_qs(url.query))
                    checks[kind] = True
                    return True
                return match

            page.goto(f"{BASE}/{path}/environments/{sample['snapshot_id']}")
            raw = page.get_by_role("button", name="查看原始报告")
            with page.expect_request(check_reads("snapshot_uses_header_ticket", lambda url: url.path.endswith("/raw"))):
                raw.click()
            expect(page.get_by_text(re.compile(r'"report_id"')).first).to_be_visible()

            page.goto(f"{BASE}/{path}/reports?report={report['report_id']}")
            report_download = page.get_by_role("button", name="下载 HTML")
            with page.expect_request(check_reads("report_uses_header_ticket", lambda url: url.path.endswith(report_path))):
                with page.expect_download() as download:
                    report_download.click()
            assert hashlib.sha256(Path(download.value.path()).read_bytes()).hexdigest() == report["sha256"]

            page.goto(f"{BASE}/{path}/products/{product}")
            page.get_by_label("当前版本").select_option(str(sample["product_version_id"]))
            page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="制品", exact=True).click()
            row = page.get_by_role("row").filter(has_text="app.py")
            with page.expect_request(check_reads("artifact_uses_header_ticket", lambda url: url.path.endswith(artifact_path))):
                with page.expect_download() as download:
                    row.get_by_role("button", name="下载", exact=True).click()
            assert hashlib.sha256(Path(download.value.path()).read_bytes()).hexdigest() == sample["artifact_sha256"]

            creation = client.post(path + "/sandboxes", json={"name": f"v2-event-stream-{time.time_ns() // 1_000_000}",
                                                              "template_id": 1, "ttl_hours": 1}).raise_for_status().json()
            sid, job_id = creation["sandbox"]["id"], creation["job_id"]
            guest = f"{path}/sandboxes/{sid}"
            evidence.update(sandbox=sid, job=job_id)
            try:
                job_url = f"{BASE}/{path}/jobs/{job_id}"
                with page.expect_request(check_reads("events_use_header_ticket", lambda url: url.path.endswith(f"/jobs/{job_id}/stream"))):
                    page.goto(job_url)
                expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
                first = client.get(f"jobs/{job_id}/events").raise_for_status().json()
                assert first["items"] and first["job_status"] in {"QUEUED", "CLAIMED", "RUNNING"}
                context.set_offline(True)
                page.wait_for_timeout(2200)
                context.set_offline(False)
                page.reload()
                expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=160000)
                actual = client.get(f"jobs/{job_id}/events").raise_for_status().json()
                expected = [event["seq"] for event in actual["items"]]
                rows = page.get_by_role("list").filter(has=page.get_by_text(f"#{expected[-1]}", exact=True)).first
                expect(rows.locator("code")).to_have_count(len(expected), timeout=15000)
                assert [int(text.removeprefix("#")) for text in rows.locator("code").all_inner_texts()] == expected
                checks["reconnected_events"] = expected
                evidence["events_screenshot"] = screenshot(page, "1440x900", "ticketed-job-stream")
                page.goto(f"{BASE}/{guest}?panel=files")
                page.get_by_role("button", name="传输文件").click()
                data = b"Actual Guest file for the read-ticket test.\n"
                filename = "download-ticket-check.txt"
                form = page.get_by_role("dialog", name="传输到 Guest")
                form.get_by_label("本地文件", exact=True).set_input_files({"name": filename, "mimeType": "text/plain", "buffer": data})
                form.get_by_role("button", name="开始传输").click()
                expect(form).not_to_be_visible(timeout=45000)
                with page.expect_request(check_reads("guest_file_uses_header_ticket", lambda url: url.path.endswith("/files/download"))):
                    with page.expect_download() as download:
                        page.get_by_role("row").filter(has_text=filename).get_by_role("button", name="下载", exact=True).click()
                assert hashlib.sha256(Path(download.value.path()).read_bytes()).digest() == hashlib.sha256(data).digest()
            finally:
                wait_job(client, job_id)
                delete = client.delete(guest).raise_for_status().json()
                assert wait_job(client, delete["job_id"])["status"] == "SUCCEEDED"
                assert client.get(guest).raise_for_status().json()["cleanup_status"] == "DONE"
                checks["guest_cleanup"] = delete["job_id"]
            browser.close()

        remaining = (expiring_at - datetime.now(timezone.utc)).total_seconds()
        time.sleep(max(0, remaining) + 1)
        denied = client.get(artifact_path, headers={"X-VVP-Read-Ticket": expiry["ticket"]})
        assert denied.status_code == 401 and denied.json()["error_code"] == "READ_TICKET_INVALID"
        checks["genuine_expiry_without_consumption"] = 401
        once = issue("artifact.download", sample["artifact_id"])
        ticket_headers = {"X-VVP-Read-Ticket": once["ticket"]}
        assert client.get(artifact_path, headers=ticket_headers).status_code == 200
        assert client.get(artifact_path, headers=ticket_headers).status_code == 401
        checks["successful_then_replay_rejected"] = True

    (EVIDENCE / "browser-read-tickets.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Verified {len(checks)} short-ticket and browser reconnect checks on real resources")


if __name__ == "__main__":
    main()
