"""Generate and print the next archived revision of a real sample deployment."""
import hashlib
import json
import os

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE
from managed_deployment import post


def main():
    source = json.loads((EVIDENCE / "browser-acceptance-evidence.json").read_text(encoding="utf8"))
    previous = source["report"]
    scope = "projects/1/"
    archive = EVIDENCE / "browser-acceptance-archive"
    archive.mkdir(exist_ok=True)
    artifacts = []
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=os.environ["VVP_ADMIN_PASSWORD"])
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        sample = client.get(f"{scope}reports/{previous['report_id']}").raise_for_status().json()
        assert sample["validation_task_id"] == source["task_id"] and sample["verdict"] == "PASS_IN_SCOPE"
        created = post(client, f"{scope}deployment-runs/{sample['deployment_run_id']}/reports")
        assert created["version"] > previous["version"] and created["verdict"] == previous["verdict"]
        for row in (source["failed_revision"], source["incomplete_revision"], previous, created):
            data = client.get(f"{scope}reports/{row['report_id']}/download").raise_for_status().content
            assert hashlib.sha256(data).hexdigest() == row["sha256"]
            name = f"report-{row['report_id']}-v{row['version']}.html"
            (archive / name).write_bytes(data)
            artifacts.append({"file": name, "sha256": row["sha256"], "verdict": row["verdict"]})
        attachment = source["manual_evidence"]
        data = client.get(f"{scope}artifacts/{attachment['artifact']}/download").raise_for_status().content
        assert hashlib.sha256(data).hexdigest() == attachment["sha256"]
        (archive / f"evidence-{attachment['artifact']}.png").write_bytes(data)

    html = (archive / name).read_text(encoding="utf8")
    channel = os.environ.get("VVP_BROWSER", "chrome")
    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch(channel=channel)
        page = browser.new_page(offline=True, java_script_enabled=False, viewport={"width": 794, "height": 1123})
        page.set_content(html, wait_until="load")
        page.emulate_media(media="print")
        expect(page.get_by_role("heading", name="9. 人工验收")).to_be_visible()
        expect(page.get_by_text(attachment["sha256"], exact=False)).to_be_visible()
        expect(page.locator(".verdict")).to_have_css("color", "rgb(17, 17, 17)")
        assert page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
        pdf = page.pdf(prefer_css_page_size=True)
        assert pdf.startswith(b"%PDF-") and b"/MediaBox [0 0 594." in pdf
        browser_version = browser.version
        browser.close()
    (archive / "signed-print.pdf").write_bytes(pdf)
    (archive / "result.json").write_text(json.dumps({"archives": artifacts, "print": {"file": "signed-print.pdf",
        "browser": channel, "version": browser_version, "page_format": "A4", "sha256": hashlib.sha256(pdf).hexdigest()}},
        indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
