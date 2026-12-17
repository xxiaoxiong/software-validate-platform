"""Verify an actual Guest's redirect, static files, upload and WebSocket in Chrome."""
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, ROOT, login, screenshot
from guest_profile import wait_job
from managed_deployment import post


def test_preview(page, context, client, evidence):
    workspace = page.get_by_role("navigation", name="沙箱工作区")
    workspace.get_by_role("button", name="应用预览").click()
    page.get_by_role("button", name="创建预览").click()
    link = page.get_by_role("link", name="打开预览", exact=True)
    expect(link).to_be_visible(timeout=20000)
    preview_url = link.get_attribute("href")
    preview_origin = urlsplit(preview_url)
    assert preview_origin.netloc != urlsplit(page.url).netloc
    origin = f"{preview_origin.scheme}://{preview_origin.netloc}"
    context.add_cookies([{"name": "browser_receipt", "value": "engineering-sample", "url": origin}])
    responses = {}

    def record(response):
        if urlsplit(response.url).netloc == preview_origin.netloc:
            suffix = urlsplit(response.url).path.removeprefix(preview_origin.path.rstrip("/"))
            responses[suffix] = response.status

    context.on("response", record)
    with page.expect_popup() as popup:
        link.click()
    application = popup.value
    expect(application.get_by_role("heading", name="Guest upload receipt")).to_be_visible(timeout=20000)
    assert urlsplit(application.url).path == preview_origin.path.rstrip("/") + "/receipts/index.html"
    expect(application.locator("body")).to_have_css("background-color", "rgb(238, 242, 255)")
    assert responses["/"] == 302 and responses["/receipts/index.html"] == responses["/receipts/receipt.css"] == 200
    assert httpx.get(origin + "/api/v1/projects", trust_env=False, timeout=8).status_code == 404

    content = secrets.token_bytes(96 * 1024)
    digest = hashlib.sha256(content).hexdigest()
    application.get_by_label("Evidence file").set_input_files({"name": "guest-receipt.bin", "mimeType": "application/octet-stream",
                                                                "buffer": content})
    with application.expect_response(lambda response: response.request.method == "POST" and
                                     urlsplit(response.url).path.endswith("/receipts/receipt")) as stored:
        application.get_by_role("button", name="Store file").click()
    assert stored.value.status == 201
    receipt = stored.value.json()
    assert receipt == {"sha256": digest, "bytes": len(content), "cookie_received": False}
    expect(application.locator("#socket-digest")).to_have_text(digest)
    evidence["screenshot"] = screenshot(application, "1440x900", "preview-redirect-upload")
    assert application.reload().status == 200
    expect(application.locator("#file-digest")).to_have_text(digest)
    cookies = {cookie["name"] for cookie in context.cookies(origin)}
    assert "browser_receipt" in cookies and "guest_receipt" not in cookies
    evidence.update(redirect_http=302, css_http=responses["/receipts/receipt.css"], js_http=responses["/receipts/receipt.js"],
                    upload_http=stored.value.status, bytes=len(content), upload_and_websocket_sha256=digest, persisted_after_reload=True,
                    guest_cookie_stripped=True, browser_cookie_stripped=True, independent_origin=True, management_api_http=404)
    application.close()
    preview = next(item for item in client.get(f"projects/{PROJECT}/preview-sessions", params={"sandbox_id": evidence["sandbox_id"]})
                   .raise_for_status().json() if item["state"] == "ACTIVE")
    client.delete(f"projects/{PROJECT}/preview-sessions/{preview['id']}").raise_for_status()
    assert httpx.get(preview_url, trust_env=False, timeout=8).status_code == 403
    evidence["revoked_http"] = 403


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    evidence = {}
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=35, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=secret)["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        options = client.get(f"projects/{PROJECT}/sandbox-templates").raise_for_status().json()
        template = next(item for item in options if item["name"] == "ubuntu2204-2c2g")
        sandbox_list = f"projects/{PROJECT}/sandboxes"
        guest = post(client, sandbox_list, name=f"v2-preview-route-{time.time_ns() // 1_000_000}", template_id=template["id"],
                     ttl_hours=1)
        evidence.update(sandbox_id=guest["sandbox"]["id"], create_job=guest["job_id"])
        scope = f"{sandbox_list}/{evidence['sandbox_id']}"
        try:
            assert wait_job(client, guest["job_id"])["status"] == "SUCCEEDED"
            fixture = (ROOT / "fixtures/smoke/preview.py").read_bytes()
            upload = client.post(scope + "/files/upload", files={"file": ("preview.py", fixture)},
                                 data={"path": "/home/vvp/preview.py"}).raise_for_status().json()
            assert upload["sha256"] == hashlib.sha256(fixture).hexdigest()
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                output = []

                def track_terminal(socket):
                    if "/ws/terminal/" in socket.url:
                        socket.on("framereceived", lambda frame: output.append(frame.decode(errors="replace") if isinstance(frame, bytes) else frame))

                page.on("websocket", track_terminal)
                login(page, secret, "1440x900")
                page.goto(f"{BASE}/{scope}")
                page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="终端", exact=True).click()
                page.get_by_role("button", name="连接终端").click()
                terminal = page.locator(".xterm-helper-textarea")
                expect(terminal).to_be_focused(timeout=30000)
                page.keyboard.type("sudo systemd-run --unit=vvp-preview-receipt --uid=vvp /usr/bin/python3 /home/vvp/preview.py 18080")
                terminal.press("Enter")
                deadline = time.monotonic() + 15
                while "Running as unit:" not in "".join(output):
                    assert time.monotonic() < deadline, "Guest receipt service did not start"
                    page.wait_for_timeout(100)
                test_preview(page, context, client, evidence)
                browser.close()
        finally:
            deleted = client.delete(scope).raise_for_status().json()
            assert wait_job(client, deleted["job_id"])["status"] == "SUCCEEDED"
            assert client.get(scope).raise_for_status().json()["cleanup_status"] == "DONE"
            evidence["cleanup_job"] = deleted["job_id"]
            (EVIDENCE / "browser-preview-routes.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Guest redirect, CSS, JavaScript, real upload, WebSocket receipt, cookie boundaries, revoke and cleanup passed")


if __name__ == "__main__":
    main()
