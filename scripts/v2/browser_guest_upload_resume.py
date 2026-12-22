"""Resume a real large file to an isolated Guest, then verify its exact bytes."""
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import STAGE, create_assets, post
from playwright.sync_api import expect, sync_playwright

SAMPLE = ROOT / "artifacts/v2/samples/transfer-1gib.bin"
CHUNK = re.compile(r"/upload-sessions/([^/]+)/chunks/(\d+)$")
TARGET = f"/home/vvp/{SAMPLE.name}"
RANGE_TEST = os.environ.get("VVP_VERIFY_GUEST_DOWNLOAD") == "1"
NATIVE_DEST = os.environ.get("VVP_GUEST_NATIVE_OUTPUT")
AUTO_NATIVE_DIALOG = os.environ.get("VVP_AUTO_NATIVE_DIALOG") == "1"


def transfer_dialog(page, file: Path):
    page.get_by_role("button", name="传输文件", exact=True).click()
    dialog = page.get_by_role("dialog", name="传输到 Guest")
    dialog.get_by_label("本地文件", exact=True).set_input_files(file)
    return dialog


def verify_browser_download(client, page, network, scope, guest_id, evidence):
    archive = ROOT / "artifacts/v2/multiarch-oci/vvp-collector-multiarch.oci.tar"
    route = f"{scope}sandboxes/{guest_id}"
    path = f"/home/vvp/{archive.name}"
    with archive.open("rb") as source:
        result = client.post(route + "/files/upload", files={"file": (archive.name, source)}, data={"path": path}).raise_for_status().json()
    page.reload()
    row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=archive.name, exact=True))
    network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 30,
                 "downloadThroughput": 384 * 1024, "uploadThroughput": -1})
    with page.expect_response(lambda response: "/files/download?" in response.url) as beginning:
        row.get_by_role("button", name="下载", exact=True).click()
    assert beginning.value.status == 200
    assert beginning.value.headers["x-vvp-sha256"] == result["sha256"]
    page.wait_for_function("""() => {
      const el = document.querySelector('progress[aria-label="Guest 下载进度"]')
      return el && el.value > 0 && el.value < el.max
    }""", timeout=15_000)
    page.get_by_role("button", name="暂停下载", exact=True).click()
    restart = page.get_by_role("button", name="继续下载", exact=True)
    expect(restart).to_be_visible()
    paused = page.get_by_role("progressbar", name="Guest 下载进度").evaluate("node => node.value")
    assert 0 < paused < archive.stat().st_size
    evidence["paused"] = screenshot(page, "1440x900", "guest-download-paused")
    network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
    with page.expect_download(timeout=90_000) as saved, page.expect_response(lambda response: "/files/download?" in response.url) as resumed:
        restart.click()
    assert resumed.value.status == 206
    assert resumed.value.request.headers["range"] == f"bytes={paused}-"
    assert resumed.value.headers["content-range"] == f"bytes {paused}-{archive.stat().st_size - 1}/{archive.stat().st_size}"
    with saved.value.path().open("rb") as downloaded:
        final = hashlib.file_digest(downloaded, "sha256").hexdigest()
    assert final == result["sha256"]
    expect(page.get_by_text("下载完成，已核对文件 SHA-256。", exact=True)).to_be_visible()
    evidence.update(offset=paused, complete_sha256=final, resumed_http=206,
                    completed=screenshot(page, "1440x900", "guest-download-verified"))

    text_path = "/home/vvp/range-revision-check.txt"
    for value in ("prior-revision", "fresh-revision"):
        client.put(route + "/files/content", json={"path": text_path, "content": value}).raise_for_status()
        if value == "prior-revision":
            old = hashlib.sha256(value.encode()).hexdigest()
    ticket = post(client, scope + "read-tickets", purpose="guest.download", object_id=guest_id, path=text_path)
    stale = client.get(route + "/files/download", params={"path": text_path},
                       headers={"Range": "bytes=1-", "If-Match": f'"sha256-{old}"', "X-VVP-Read-Ticket": ticket["ticket"]})
    assert stale.status_code == 412 and stale.json()["error_code"] == "GUEST_DOWNLOAD_CHANGED"
    ticket = post(client, scope + "read-tickets", purpose="guest.download", object_id=guest_id, path=text_path)
    bad_range = client.get(route + "/files/download", params={"path": text_path},
                           headers={"Range": "bytes=999-", "X-VVP-Read-Ticket": ticket["ticket"]})
    assert bad_range.status_code == 416 and bad_range.headers["content-range"] == "bytes */14"
    evidence.update(changed_same_size_http=412, out_of_bounds_http=416)


def verify_native_download(page, network, digest, evidence):
    destination = Path(NATIVE_DEST).resolve()
    assert destination.is_relative_to(ROOT / "artifacts/v2") and not destination.exists()
    page.reload()
    page.get_by_role("heading", name="文件浏览", exact=True).wait_for()
    title = f"VVP Guest 原生下载验收 {uuid4().hex}"
    page.evaluate("(title) => { document.title = title }", title)
    row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=SAMPLE.name, exact=True))
    network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 25,
                 "downloadThroughput": 16 * 1024**2, "uploadThroughput": -1})
    # The ordinary desktop Save As window must select this path before the response can begin.
    with ThreadPoolExecutor(1) as executor:
        pending = None
        if AUTO_NATIVE_DIALOG:
            from windows_save_dialog import save_as

            pending = executor.submit(save_as, title, destination)
        with page.expect_response(lambda response: "/files/download?" in response.url, timeout=240_000) as begun:
            row.get_by_role("button", name="下载", exact=True).click()
            if pending:
                pending.result(timeout=35)
            else:
                print(f"原生保存窗口等待保存至 {destination}", flush=True)
    assert begun.value.status == 200 and begun.value.headers["x-vvp-sha256"] == digest
    page.wait_for_function("""() => {
      const el = document.querySelector('progress[aria-label="Guest 下载进度"]')
      return el && el.value > 0 && el.value < el.max
    }""", timeout=30_000)
    page.get_by_role("button", name="暂停下载", exact=True).click()
    resume = page.get_by_role("button", name="继续下载", exact=True)
    expect(resume).to_be_visible()
    offset = page.get_by_role("progressbar", name="Guest 下载进度").evaluate("node => node.value")
    assert 0 < offset < SAMPLE.stat().st_size
    evidence["paused"] = screenshot(page, "1440x900", "guest-native-download-paused")
    network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0,
                 "downloadThroughput": -1, "uploadThroughput": -1})
    with page.expect_response(lambda response: "/files/download?" in response.url, timeout=60_000) as resumed:
        resume.click()
    assert resumed.value.status == 206 and resumed.value.request.headers["range"] == f"bytes={offset}-"
    expect(page.get_by_text("下载完成，已核对文件 SHA-256。", exact=True)).to_be_visible(timeout=300_000)
    with destination.open("rb") as saved:
        assert hashlib.file_digest(saved, "sha256").hexdigest() == digest
    assert destination.stat().st_size == SAMPLE.stat().st_size
    evidence.update(path=str(destination.relative_to(ROOT)), bytes=destination.stat().st_size,
                    sha256=digest, continued_at=offset, continuation_status=206,
                    save_dialog="windows_native" if AUTO_NATIVE_DIALOG else "operator_selected")


def browser_transfer(client, password, scope, guest_id, digest, evidence):
    project_id = int(scope.split("/")[1])
    route = f"{scope}sandboxes/{guest_id}"
    sessions = f"{route}/files/upload-sessions"
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome", headless=not NATIVE_DEST)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        network = context.new_cdp_session(page)
        network.send("Network.enable")
        login(page, password, "1440x900", project_id=project_id)
        page.goto(f"{BASE}/{route}?panel=files")
        dialog = transfer_dialog(page, SAMPLE)
        network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 40,
                     "downloadThroughput": 48 * 1024**2, "uploadThroughput": 18 * 1024**2})
        with page.expect_response(lambda res: res.ok and CHUNK.search(res.url), timeout=180_000) as first:
            dialog.get_by_role("button", name="开始传输", exact=True).click()
        upload_id, first_index = CHUNK.search(first.value.url).groups()
        assert first_index == "0"
        evidence["active_session_id"] = upload_id
        dialog.get_by_role("button", name="暂停传输", exact=True).click()
        expect(dialog.get_by_text(re.compile("传输已暂停"))).to_be_visible()
        saved = client.get(f"{sessions}/{upload_id}").raise_for_status().json()
        assert 0 < saved["received_bytes"] < SAMPLE.stat().st_size
        received = set(saved["received_chunks"])
        no_overflow(page)
        evidence["paused"] = screenshot(page, "1440x900", "guest-direct-upload-paused")

        wrong = client.post(f"{scope}sandboxes/{guest_id + 10000}/files/upload-sessions/{upload_id}/complete")
        assert wrong.status_code == 404
        artifact_completion = client.post(f"{scope}artifacts/upload-sessions/{upload_id}/complete", json={"kind": "binary"})
        assert artifact_completion.status_code == 409 and artifact_completion.json()["error_code"] == "INVALID_STATE"
        evidence["scope_denials"] = {"wrong_guest": wrong.status_code, "asset_completion": artifact_completion.status_code}

        network.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        page.reload()
        dialog = transfer_dialog(page, SAMPLE)
        remaining = []
        page.on("request", lambda req: remaining.append(CHUNK.search(req.url).groups()) if CHUNK.search(req.url) else None)
        with page.expect_response(lambda res: res.url.endswith(f"/{sessions}/{upload_id}/complete"), timeout=360_000) as committed:
            dialog.get_by_role("button", name="开始传输", exact=True).click()
        assert committed.value.status == 201, committed.value.json()
        receipt = committed.value.json()
        assert receipt == {"path": TARGET, "bytes": SAMPLE.stat().st_size, "sha256": digest}
        assert remaining and all(session == upload_id and int(index) not in received for session, index in remaining)
        assert len(remaining) == (SAMPLE.stat().st_size + saved["chunk_size"] - 1) // saved["chunk_size"] - len(received)
        expect(dialog).to_be_hidden(timeout=30_000)
        expect(page.get_by_text(SAMPLE.name, exact=True).first).to_be_visible()
        status = client.get(f"{sessions}/{upload_id}").raise_for_status().json()
        assert status["state"] == "COMPLETED" and status["artifact_id"] is None and status["guest_receipt"] == receipt
        repeated = client.post(f"{sessions}/{upload_id}/complete").raise_for_status().json()
        assert repeated == receipt
        evidence.update(receipt=receipt, session_id=upload_id, acknowledged_before_pause=saved["received_bytes"],
                        resumed_chunks=len(remaining), completed_commit_repeat=True,
                        completed=screenshot(page, "1440x900", "guest-direct-upload-completed"))

        small = ROOT / "fixtures/smoke/app.py"
        dialog = transfer_dialog(page, small)
        blocked = re.compile(r"/upload-sessions/[^/]+/chunks/0$")
        page.route(blocked, lambda request: request.abort("connectionfailed"))
        with page.expect_response(lambda res: res.url.endswith('/' + sessions) and res.status == 201, timeout=60_000) as started:
            dialog.get_by_role("button", name="开始传输", exact=True).click()
        cancelled = started.value.json()["id"]
        evidence["cancel_session_id"] = cancelled
        expect(dialog.get_by_role("button", name="继续传输", exact=True)).to_be_enabled(timeout=20_000)
        dialog.get_by_role("button", name="取消当前上传", exact=True).click()
        confirmation = page.get_by_role("dialog", name="取消 Guest 上传")
        confirmation.get_by_role("button", name="确认取消", exact=True).click()
        expect(dialog.get_by_text("当前文件上传已取消。", exact=True)).to_be_visible(timeout=25_000)
        assert client.get(f"{sessions}/{cancelled}").raise_for_status().json()["state"] == "ABORTED"
        missing = client.get(f"{route}/files").raise_for_status().json()["entries"]
        assert small.name not in {file["name"] for file in missing}
        evidence["cancelled"] = {"session": cancelled, "state": "ABORTED", "file_absent": True}
        if RANGE_TEST:
            evidence["browser_download"] = {}
            verify_browser_download(client, page, network, scope, guest_id, evidence["browser_download"])
        if NATIVE_DEST:
            evidence["native_download"] = {}
            verify_native_download(page, network, digest, evidence["native_download"])
        browser.close()


def main():
    assert BASE == "http://127.0.0.1:18188" and SAMPLE.stat().st_size == 1024**3
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with SAMPLE.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=120, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, _, _, _, probe = create_assets(client, settings)
            evidence.update(project=scope, probe=probe)
            guest_id = None
            try:
                created = post(client, scope + "sandboxes", name="guest-upload-resume", template_id=template, ttl_hours=1)
                guest_id = created["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, created["job_id"], timeout=220)["status"] == "SUCCEEDED"
                browser_transfer(client, settings["admin"], scope, guest_id, digest, evidence)
                measure = hashlib.sha256()
                total = 0
                ranges = ({"Range": "bytes=0-2097151"}, {"Range": "bytes=2097152-", "If-Match": f'"sha256-{digest}"'}) if RANGE_TEST else ({},)
                for partial in ranges:
                    download = post(client, scope + "read-tickets", purpose="guest.download", object_id=guest_id, path=TARGET)
                    with client.stream("GET", f"{scope}sandboxes/{guest_id}/files/download", params={"path": TARGET},
                                       headers={**partial, "X-VVP-Read-Ticket": download["ticket"]}) as response:
                        response.raise_for_status()
                        if partial:
                            assert response.status_code == 206 and response.headers["x-vvp-sha256"] == digest
                        for block in response.iter_bytes(chunk_size=1024**2):
                            measure.update(block)
                            total += len(block)
                assert total == SAMPLE.stat().st_size and measure.hexdigest() == digest
                assert client.get(scope + "artifacts").raise_for_status().json()["total"] == 0
                evidence.update(download_bytes=total, download_sha256=measure.hexdigest(), artifact_library_untouched=True, range_stream=RANGE_TEST)
                evidence["status"] = "PASS"
            finally:
                for key in ("active_session_id", "cancel_session_id"):
                    if not evidence.get(key):
                        continue
                    url = f"{scope}artifacts/upload-sessions/{evidence[key]}"
                    state = client.get(url).raise_for_status().json()["state"]
                    if state in {"INIT", "UPLOADING"}:
                        client.delete(url).raise_for_status()
                if guest_id:
                    removed = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
                    assert evidence["cleanup"] == "SUCCEEDED"
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        log = ("browser-guest-native-download.json" if NATIVE_DEST else "browser-guest-download-resume.json"
               if RANGE_TEST else "browser-guest-upload-resume.json")
        (EVIDENCE / log).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
