"""Verify a real GiB browser upload, pause/reload/resume, and streaming download."""
import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot

CHUNK_ACK = re.compile(r"/upload-sessions/([^/]+)/chunks/(\d+)$")


def main(gib):
    artifact = ROOT / f"artifacts/v2/samples/transfer-{gib}gib.bin"
    assert artifact.stat().st_size == gib * 1024**3
    binding = Path(os.environ.get("VVP_V2_TRANSFER_BINDING", EVIDENCE / "browser-assets.json"))
    output = Path(os.environ.get("VVP_V2_TRANSFER_EVIDENCE", EVIDENCE))
    batch = json.loads(binding.read_text("utf8"))
    project, product, version = (batch[field] for field in ("project_id", "product_id", "version_id"))
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    started = time.monotonic()
    with artifact.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        chrome = context.new_cdp_session(page)
        chrome.send("Network.enable")
        login(page, secret, "1440x900")
        endpoint = f"{BASE}/projects/{project}/products/{product}"

        def choose_file():
            page.get_by_role("button", name="制品", exact=True).click()
            pane = page.locator(".card").filter(has=page.get_by_role("heading", name="上传制品", exact=True))
            pane.get_by_label("选择制品文件").set_input_files(artifact)
            pane.locator("select").nth(0).select_option("binary")
            pane.locator("select").nth(1).select_option("native")
            pane.locator("select").nth(2).select_option(str(version))
            return pane

        page.goto(endpoint)
        pane = choose_file()
        chrome.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 40, "downloadThroughput": 32 * 1024**2, "uploadThroughput": 16 * 1024**2,
        })
        with page.expect_response(lambda response: response.ok and CHUNK_ACK.search(response.url), timeout=120000) as first:
            pane.get_by_role("button", name="上传", exact=True).click()
        first_response = first.value
        matcher = CHUNK_ACK.search(first_response.url)
        assert matcher is not None
        upload_session, first_index = matcher.groups()
        acknowledged = first_response.json()["received_bytes"]
        assert 0 < acknowledged < artifact.stat().st_size
        page.get_by_role("button", name="暂停", exact=True).click()
        expect(page.get_by_text("上传已暂停", exact=False)).to_be_visible()
        context.set_offline(True)
        context.set_offline(False)
        chrome.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
        })
        page.reload()
        pane = choose_file()
        resent = []
        page.on("request", lambda request: resent.append(request.url) if CHUNK_ACK.search(request.url) else None)
        with page.expect_response(
            lambda response: "/upload-sessions/" + upload_session + "/complete" in response.url, timeout=900000
        ) as complete:
            pane.get_by_role("button", name="上传", exact=True).click()
        expect(page.get_by_text("从服务端已收分片继续")).to_be_visible()
        assert complete.value.status == 201
        outcome = complete.value.json()
        assert outcome["sha256"] == digest
        assert outcome["size_bytes"] == artifact.stat().st_size
        assert resent and all(upload_session in url and CHUNK_ACK.search(url).group(2) != first_index for url in resent)
        screenshot(page, "1440x900", f"transfer-{gib}gib-complete")
        browser.close()
    with httpx.Client(base_url=BASE + "/api/v1/", trust_env=False, timeout=120) as client:
        logged = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + logged["access_token"]
        ticket = client.post(f"projects/{project}/read-tickets", json={
            "purpose": "artifact.download", "object_id": outcome["id"],
        }).raise_for_status().json()
        received = hashlib.sha256()
        total = 0
        with client.stream("GET", f"projects/{project}/artifacts/{outcome['id']}/download",
                           headers={"X-VVP-Read-Ticket": ticket["ticket"]}) as response:
            response.raise_for_status()
            assert int(response.headers["Content-Length"]) == artifact.stat().st_size
            for chunk in response.iter_bytes(chunk_size=1024**2):
                received.update(chunk)
                total += len(chunk)
        assert total == artifact.stat().st_size and received.hexdigest() == digest
    report = {
        "project": project, "artifact_id": outcome["id"], "sha256": digest, "bytes": total,
        "acknowledged_before_pause": acknowledged, "resumed_chunks": len(resent),
        "first_chunk_not_resent": True, "streaming_download_digest_matches": True,
        "elapsed_seconds": round(time.monotonic() - started, 2),
    }
    file_name = "browser-transfer.json" if gib == 1 else f"browser-transfer-{gib}gib.json"
    (output / file_name).write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gib", nargs="?", type=int, choices=(1, 5), default=1)
    main(parser.parse_args().gib)
