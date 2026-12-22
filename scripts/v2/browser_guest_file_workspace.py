"""Exercise multi-file transfers and bounded text editing in a real KVM Guest."""
import hashlib
import json
import re

import httpx
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import STAGE, create_assets, post
from playwright.sync_api import expect, sync_playwright

INITIAL = "实际 Guest 初始内容\n"
UPDATED = "编辑后写入 Ubuntu\n"
CONCURRENT = "另一会话已经保存\n"
BINARY = b"Guest\x00binary"


def payload(name, data):
    return {"name": name, "mimeType": "application/octet-stream", "buffer": data}


def row(page, name):
    return page.get_by_role("row").filter(has=page.get_by_role("cell", name=name, exact=True))


def save_confirm(page):
    page.get_by_role("button", name="保存到 Guest", exact=True).click()
    return page.get_by_role("dialog", name="保存文件", exact=True)


def check_files(client, page, route, evidence):
    text_path = "/home/vvp/workspace.txt"
    text_params = {"path": text_path}
    files = [
        payload("workspace.txt", INITIAL.encode()),
        payload("empty.txt", b""),
        payload("workspace.bin", BINARY),
    ]
    page.get_by_role("button", name="传输文件", exact=True).click()
    dialog = page.get_by_role("dialog", name="传输到 Guest")
    dialog.get_by_label("本地文件", exact=True).set_input_files(files)
    receipts = []
    pattern = re.compile(r"/files/upload-sessions/[-a-f0-9]+/complete$")

    def capture(response):
        if pattern.search(response.url) and response.status == 201:
            receipts.append(response.json())

    page.on("response", capture)
    dialog.get_by_role("button", name="开始传输", exact=True).click()
    expect(dialog).to_be_hidden(timeout=30_000)
    expect(page.get_by_text("已完成 3 个文件的 Guest 摘要核对。", exact=True)).to_be_visible()
    page.remove_listener("response", capture)
    assert receipts == [{"path": "/home/vvp/" + entry["name"], "bytes": len(entry["buffer"]),
                         "sha256": hashlib.sha256(entry["buffer"]).hexdigest()} for entry in files]
    evidence["receipts"] = receipts

    path_input = page.get_by_role("textbox", name="Guest 目录", exact=True)
    open_directory = page.get_by_role("button", name="打开目录", exact=True)
    breadcrumbs = page.get_by_role("navigation", name="Guest 目录路径")
    permission_checks = []
    for path, message in (("/root", "Guest 账号无权读取该目录"), ("/etc", "仅允许在授权目录内操作文件")):
        path_input.fill(path)
        with page.expect_response(re.compile(r"/files\?path=")) as denied:
            open_directory.click()
        assert denied.value.status == 403 and denied.value.json()["error_code"] == "FORBIDDEN_PATH"
        expect(page.get_by_role("alert").filter(has_text=message)).to_be_visible()
        expect(breadcrumbs.get_by_text("vvp", exact=True)).to_be_visible()
        expect(row(page, "workspace.txt")).to_be_visible()
        permission_checks.append({"path": path, "http": denied.value.status, "message": message})
    evidence["directory_permissions"] = permission_checks
    evidence["directory_permission_screenshot"] = screenshot(page, "1440x900", "guest-directory-permission")
    path_input.fill("/home/vvp")
    with page.expect_response(re.compile(r"/files\?path=")) as recovered:
        open_directory.click()
    assert recovered.value.status == 200
    expect(page.get_by_role("alert").filter(has_text=permission_checks[-1]["message"])).to_have_count(0)

    with page.expect_download() as saved:
        row(page, "empty.txt").get_by_role("button", name="下载", exact=True).click()
    assert saved.value.path().stat().st_size == 0
    evidence["empty_download_bytes"] = 0

    with page.expect_response(lambda res: "/files/content?" in res.url) as rejected:
        row(page, "workspace.bin").get_by_role("button", name="查看", exact=True).click()
    assert rejected.value.status == 415 and rejected.value.json()["error_code"] == "NOT_TEXT_FILE"
    expect(page.get_by_role("alert").filter(has_text="在线编辑仅支持 UTF-8 文本文件")).to_be_visible()
    evidence["binary_preview_http"] = rejected.value.status

    row(page, "workspace.txt").get_by_role("button", name="查看", exact=True).click()
    editor = page.get_by_role("textbox", name="Guest 文件内容", exact=True)
    expect(editor).to_have_value(INITIAL)
    editor.fill(UPDATED)
    save_confirm(page).get_by_role("button", name="取消", exact=True).click()
    assert client.get(route + "/files/content", params=text_params).raise_for_status().json()["content"] == INITIAL
    modal = save_confirm(page)
    evidence["confirmation"] = screenshot(page, "1440x900", "guest-editor-confirm-overwrite")
    with page.expect_response(lambda res: res.request.method == "PUT" and res.url.endswith("/files/content")) as saved:
        modal.get_by_role("button", name="确认执行", exact=True).click()
    changed = saved.value.json()
    assert saved.value.status == 200 and changed["sha256"] == hashlib.sha256(UPDATED.encode()).hexdigest()
    expect(page.get_by_text(re.compile("已保存 /home/vvp/workspace.txt"))).to_be_visible()
    evidence["confirmed_edit_sha256"] = changed["sha256"]

    client.put(route + "/files/content", json={**text_params, "content": CONCURRENT}).raise_for_status()
    editor.fill("需要重新打开的本地修改\n")
    modal = save_confirm(page)
    with page.expect_response(lambda res: res.request.method == "PUT" and res.url.endswith("/files/content")) as stale:
        modal.get_by_role("button", name="确认执行", exact=True).click()
    assert stale.value.status == 409 and stale.value.json()["error_code"] == "GUEST_FILE_CHANGED"
    expect(page.get_by_role("alert").filter(has_text="文件内容已变化，请重新打开文件再保存")).to_be_visible()
    assert client.get(route + "/files/content", params=text_params).raise_for_status().json()["content"] == CONCURRENT
    rejected = client.put(route + "/files/content", json={**text_params, "content": "测" * 350_000})
    assert rejected.status_code == 413 and rejected.json()["error_code"] == "FILE_TOO_LARGE"
    binary = client.put(route + "/files/content", json={"path": "/home/vvp/workspace.bin", "content": "试图作为文本保存"})
    assert binary.status_code == 415
    listing = client.get(route + "/files").raise_for_status().json()["entries"]
    assert not any(entry["name"].startswith(".vvp-text-") for entry in listing)
    edited = next(entry for entry in listing if entry["name"] == "workspace.txt")
    assert edited["mode"] == "0o100640"
    editor.scroll_into_view_if_needed()
    no_overflow(page)
    evidence.update(stale_edit_http=409, oversized_edit_http=413, binary_overwrite_http=415,
                    preserved_mode=edited["mode"], no_staged_text_files=True,
                    conflict=screenshot(page, "1440x900", "guest-editor-conflict"))


def main():
    assert BASE == "http://127.0.0.1:18188"
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=120, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, _, _, _, probe = create_assets(client, settings)
            evidence.update(project=scope, probe=probe)
            guest_id = None
            try:
                guest = post(client, scope + "sandboxes", name="guest-file-workspace", template_id=template, ttl_hours=1)
                guest_id = guest["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, guest["job_id"], timeout=220)["status"] == "SUCCEEDED"
                route = f"{scope}sandboxes/{guest_id}"
                with sync_playwright() as automation:
                    for channel, viewport in (("chrome", (1440, 900)), ("msedge", (1280, 720))):
                        browser = automation.chromium.launch(channel=channel)
                        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
                        size = f"{viewport[0]}x{viewport[1]}"
                        login(page, settings["admin"], size, project_id=int(scope.split("/")[1]))
                        page.goto(f"{BASE}/{route}?panel=files")
                        if channel == "chrome":
                            check_files(client, page, route, evidence)
                        else:
                            row(page, "workspace.txt").get_by_role("button", name="查看", exact=True).click()
                            editor = page.get_by_role("textbox", name="Guest 文件内容", exact=True)
                            expect(editor).to_have_value(CONCURRENT)
                            editor.scroll_into_view_if_needed()
                            no_overflow(page)
                            evidence["edge_reopen"] = screenshot(page, size, "guest-editor-reopened")
                        browser.close()
                assert client.get(scope + "artifacts").raise_for_status().json()["total"] == 0
                evidence["status"] = "PASS"
            finally:
                if guest_id:
                    removed = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
                    assert evidence["cleanup"] == "SUCCEEDED"
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        print(f"{evidence['status']} Guest {evidence['guest']}, cleanup {evidence['cleanup']}")
    finally:
        (EVIDENCE / "browser-guest-file-workspace.json").write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
