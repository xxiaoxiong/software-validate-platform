"""Exercise drag, missing-chunk recovery, real expiration, and cancellation in Chrome."""
import hashlib
import json
import re
import subprocess
import time
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from managed_deployment import STAGE, post

ARCHIVE = ROOT / "artifacts/bin/nginx-1.27-alpine.tar"
CREATE = re.compile(r"/upload-sessions$")
CHUNK = re.compile(r"/upload-sessions/([^/]+)/chunks/(\d+)$")
WORKER = "vvpv2recovery-worker-1"


def drag_file(page):
    page.evaluate("""() => {
      const source = document.createElement('input')
      source.type = 'file'
      source.hidden = true
      source.id = 'upload-browser-evidence-source'
      document.body.append(source)
    }""")
    source = page.locator("#upload-browser-evidence-source")
    source.set_input_files(ARCHIVE)
    transfer = source.evaluate_handle("""input => {
      const transfer = new DataTransfer()
      transfer.items.add(input.files[0])
      return transfer
    }""")
    source.evaluate("input => input.remove()")
    page.locator(".artifact-picker").dispatch_event("drop", {"dataTransfer": transfer})


def interrupted(page, pane, index, acknowledged):
    fault = re.compile(rf"/chunks/{index}$")
    page.route(fault, lambda route: route.abort("connectionfailed"))
    with page.expect_response(lambda res: res.request.method == "POST" and CREATE.search(res.url), timeout=60_000) as created:
        pane.get_by_role("button", name="上传", exact=True).click()
    session = created.value.json()
    assert created.value.status == 201
    expect(pane.get_by_role("button", name="重试上传", exact=True)).to_be_visible(timeout=60_000)
    completed = acknowledged(session["id"])
    assert completed["received_chunks"] == list(range(index)), completed
    return session["id"], fault, completed["received_bytes"]


def expire_real_session(project, session_id):
    program = """import json, sys
from sqlalchemy import select
from app.db import SessionLocal
from app.models import UploadSession
from app.storage.local import storage
from app.storage.uploads import reap_upload_sessions
with SessionLocal() as session:
    active = session.scalars(select(UploadSession).where(UploadSession.state.in_(('INIT','UPLOADING')))).all()
    assert len(active) == 1 and active[0].id == sys.argv[2] and active[0].project_id == int(sys.argv[1])
    path = storage.object_path(active[0].temp_path)
    assert path.is_file()
    reap_upload_sessions(session)
    session.refresh(active[0])
    assert active[0].state == 'EXPIRED' and not path.exists()
    print(json.dumps({'state': active[0].state, 'staging_removed': True, 'test_ttl_seconds': 2}))
"""
    time.sleep(2.2)
    result = subprocess.run(["docker", "exec", "-e", "VVP_UPLOAD_SESSION_TTL_SECONDS=2", WORKER,
                             "python", "-c", program, str(project), session_id], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"Reaper verification failed ({result.returncode}): {result.stderr.strip()}")
    return json.loads(result.stdout)


def complete_retry(page, pane, digest, session=None, button="重试上传"):
    pattern = re.compile(r"/upload-sessions/([^/]+)/complete$")
    with page.expect_response(lambda res: pattern.search(res.url) and (not session or session in res.url), timeout=90_000) as complete:
        pane.get_by_role("button", name=button, exact=True).click()
    assert complete.value.status == 201, complete.value.json()
    asset = complete.value.json()
    assert asset["sha256"] == digest and asset["size_bytes"] == ARCHIVE.stat().st_size
    expect(pane.get_by_label("选择制品文件", exact=True)).to_be_enabled(timeout=20_000)
    return pattern.search(complete.value.url).group(1), asset["id"]


def verify(client, settings, evidence):
    project = post(client, "projects", name="制品上传恢复实测", key="upload-drop-" + uuid.uuid4().hex[:12])["id"]
    scope = f"projects/{project}/"
    evidence["project"] = project
    observed_sessions = set()
    sessions = scope + "artifacts/upload-sessions/"
    try:
        product = post(client, scope + "products", name="实际离线 Docker 制品")["id"]
        versions = [post(client, f"{scope}products/{product}/versions", version=number)["id"] for number in ("1.0.0", "1.1.0")]
        def status(session):
            return client.get(sessions + session).raise_for_status().json()

        with ARCHIVE.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            def observe(response):
                if response.request.method == "POST" and response.status == 201 and CREATE.search(response.url):
                    observed_sessions.add(response.json()["id"])

            page.on("response", observe)
            login(page, settings["admin"], "1440x900", project_id=project)
            page.goto(f"{BASE}/{scope}products/{product}?tab=artifacts")
            pane = page.locator(".card").filter(has=page.get_by_role("heading", name="上传制品", exact=True))

            def bind(version):
                pane.get_by_label("制品类型", exact=True).select_option("docker-archive")
                pane.get_by_label("部署方式", exact=True).select_option("docker")
                pane.get_by_label("绑定产品版本", exact=True).select_option(str(version))

            drag_file(page)
            expect(pane.get_by_text(ARCHIVE.name, exact=True)).to_be_visible()
            bind(versions[0])
            no_overflow(page)
            evidence["drop_screenshot"] = screenshot(page, "1440x900", "artifact-upload-drop")
            first, fault, acknowledged = interrupted(page, pane, 1, status)
            assert 0 < acknowledged < ARCHIVE.stat().st_size
            page.unroute(fault)
            page.reload()
            pane.get_by_label("选择制品文件", exact=True).set_input_files(ARCHIVE)
            bind(versions[0])
            requests = []
            page.on("request", lambda req: requests.append(req.url) if CHUNK.search(req.url) else None)
            same, asset = complete_retry(page, pane, digest, first, button="上传")
            assert same == first and requests and all(CHUNK.search(url).group(2) != "0" for url in requests)
            assert observed_sessions == {first}
            evidence["real_chunk_retry"] = {"file_sha256": digest, "initial_session": first, "resumed_session": same, "artifact": asset,
                                             "page_reloaded_and_file_reselected": True,
                                             "acknowledged_bytes": acknowledged, "missing_chunks": len(requests)}

            pane.get_by_label("选择制品文件", exact=True).set_input_files(ARCHIVE)
            bind(versions[1])
            expired, fault, _ = interrupted(page, pane, 0, status)
            initial = status(expired)
            assert initial["state"] in {"INIT", "UPLOADING"} and initial["received_bytes"] == 0
            with page.expect_request(lambda req: req.method == "PUT" and CHUNK.search(req.url) and expired in req.url, timeout=60_000):
                pane.get_by_role("button", name="重试上传", exact=True).click()
            expect(pane.get_by_role("button", name="重试上传", exact=True)).to_be_visible(timeout=60_000)
            expiration = expire_real_session(project, expired)
            assert status(expired)["state"] == "EXPIRED"
            page.unroute(fault)
            replacement, replacement_asset = complete_retry(page, pane, digest)
            assert replacement != expired
            expect(pane.get_by_text(re.compile("上次上传会话已过期"))).to_be_visible()
            evidence["expiration"] = {**expiration, "expired_session": expired, "replacement": replacement,
                                      "artifact": replacement_asset, "zero_chunk_session_resumed": True,
                                      "initial_state": initial["state"]}
            evidence["expiration_screenshot"] = screenshot(page, "1440x900", "artifact-upload-expired-recovered")

            pane.get_by_label("选择制品文件", exact=True).set_input_files(ARCHIVE)
            bind(versions[1])
            cancelled, fault, _ = interrupted(page, pane, 0, status)
            pane.get_by_role("button", name="取消上传", exact=True).click()
            dialog = page.get_by_role("dialog", name="取消上传")
            with page.expect_response(lambda res: res.request.method == "DELETE" and res.url.endswith(cancelled)) as deleted:
                dialog.get_by_role("button", name="确认取消", exact=True).click()
            assert deleted.value.status == 204 and status(cancelled)["state"] == "ABORTED"
            expect(pane.get_by_text("上传已取消。", exact=True)).to_be_visible()
            evidence["cancel"] = {"session": cancelled, "status": "ABORTED", "http": deleted.value.status}
            page.unroute(fault)
            browser.close()
    finally:
        for session_id in observed_sessions:
            target = client.get(sessions + session_id).raise_for_status().json()
            if target["state"] in {"INIT", "UPLOADING"}:
                client.delete(sessions + session_id).raise_for_status()
        evidence["project_archived"] = client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status().json()["archived"]


def main():
    assert BASE == "http://127.0.0.1:18188"
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=45, trust_env=False) as client:
            session = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + session["access_token"]
            verify(client, settings, evidence)
            evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-artifact-upload-recovery.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
