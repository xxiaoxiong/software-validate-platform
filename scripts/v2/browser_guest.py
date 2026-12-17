"""Create, exercise and remove a real KVM Guest through the workbench."""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot
from guest_profile import wait_job


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    client = httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False)
    credential = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + credential["access_token"]
    scope = f"projects/{PROJECT}/sandboxes"
    guest_id = None
    create_job = None
    cleanup_job = None
    evidence = {"checks": {}}
    terminal_pages = []
    output = []

    def track_terminal(ws):
        if '/ws/terminal/' not in ws.url:
            return
        terminal_pages.append(ws.url)
        ws.on("framereceived", lambda frame: output.append(frame.decode(errors="replace") if isinstance(frame, bytes) else frame))

    def expect_guest_output(page, pattern):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            visible = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", "".join(output)).replace("\r", "")
            if re.search(pattern, visible):
                return
            page.wait_for_timeout(100)
        raise AssertionError("Expected terminal output was not produced: " + repr("".join(output)[-950:]))
    try:
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
            page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            page.on("websocket", track_terminal)
            login(page, secret, "1440x900")
            workspace = page.get_by_role("navigation", name="沙箱工作区")
            confirm = page.get_by_role("dialog", name="确认操作")
            page.get_by_role("navigation", name="主导航").get_by_role("link", name="沙箱与终端").click()
            page.get_by_role("button", name="创建沙箱", exact=True).click()
            form = page.get_by_role("dialog", name="创建沙箱")
            name = "v2-browser-guest-" + str(time.time_ns() // 1_000_000)
            form.get_by_label("名称（可选）").fill(name)
            template_option = form.get_by_label("环境模板").locator("option").filter(has_text="ubuntu2204-2c2g").first
            form.get_by_label("环境模板").select_option(template_option.get_attribute("value"))
            with page.expect_response(re.compile(rf"/api/v1/{scope}$")) as capture:
                form.get_by_role("button", name="创建沙箱", exact=True).click()
            assert capture.value.status == 202
            data = capture.value.json()
            guest_id = data["sandbox"]["id"]
            create_job = data["job_id"]
            evidence.update(guest_id=guest_id, create_job=create_job)
            guest_path = f"{scope}/{guest_id}"

            def lifecycle(label, expected_state, suffix="", confirmation=True):
                method = "POST" if suffix else "DELETE"
                with page.expect_response(lambda response: response.request.method == method and
                                          response.url.endswith(f"/api/v1/{guest_path}{suffix}")) as request:
                    page.get_by_role("button", name=label, exact=True).click()
                    if confirmation:
                        confirm.get_by_role("button", name="确认执行").click()
                assert request.value.status == 202, request.value.status
                job_id = request.value.json()["job_id"]
                expect(page.get_by_text(re.compile(rf"{label}沙箱完成（任务 #{job_id}）"))).to_be_visible(timeout=160000)
                box = client.get(guest_path).raise_for_status().json()
                assert box["state"] == expected_state, box["state"]
                return job_id

            page.get_by_role("link", name=re.compile("查看任务 #")).click()
            expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
            expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=170000)
            evidence["checks"]["real_kvm_created"] = True
            page.get_by_role("link", name=re.compile("打开关联沙箱")).click()
            page.get_by_role("button", name="快照", exact=True).click()
            snapshot = page.get_by_role("dialog", name="创建沙箱快照")
            snapshot.get_by_label("快照名称").fill("browser-lifecycle")
            with page.expect_response(re.compile(rf"/api/v1/{guest_path}/snapshots$"), timeout=50000) as captured:
                snapshot.get_by_role("button", name="创建快照", exact=True).click()
            assert captured.value.status == 200, captured.value.json().get("error_code")
            domain = client.get(guest_path).raise_for_status().json()["domain_name"]
            assert "browser-lifecycle" in node_output("virsh", "snapshot-list", domain, "--name")
            evidence["checks"]["real_vm_snapshot"] = True
            workspace.get_by_role("button", name="终端", exact=True).click()
            with page.expect_response(re.compile(rf"/api/v1/{guest_path}/terminal-sessions$")) as ticket_response:
                page.get_by_role("button", name="连接终端").click()
            expect(page.get_by_text("已连接", exact=True)).to_be_visible(timeout=30000)
            ticket = ticket_response.value.json()
            replay = page.evaluate("""({session, protocol, ticket}) => new Promise(resolve => {
              const url = new URL(`/api/v1/ws/terminal/${session}`, location.origin)
              url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
              const socket = new WebSocket(url, [protocol, `ticket.${ticket}`])
              const timeout = setTimeout(() => { socket.close(); resolve('timeout') }, 5000)
              socket.addEventListener('open', () => { clearTimeout(timeout); resolve('opened'); socket.close() })
              socket.addEventListener('close', () => { clearTimeout(timeout); resolve('rejected') })
            })""", {"session": ticket["id"], "protocol": ticket["protocol"], "ticket": ticket["ticket"]})
            assert replay == "rejected"
            evidence["checks"]["consumed_terminal_ticket_rejected"] = True
            pending = []
            try:
                for _ in range(3):
                    reserved = client.post(f"{guest_path}/terminal-sessions").raise_for_status().json()
                    pending.append(reserved["id"])
                excess = client.post(f"{guest_path}/terminal-sessions")
                assert excess.status_code == 409 and excess.json()["error_code"] == "TERMINAL_LIMIT"
                evidence["checks"]["terminal_limit_preserves_active_session"] = True
            finally:
                for session_id in pending:
                    client.post(f"projects/{PROJECT}/terminal-sessions/{session_id}/close").raise_for_status()
            xterm = page.locator(".xterm-helper-textarea")
            expect(xterm).to_be_focused(timeout=15000)
            xterm.press("Control+c")
            xterm.press("Control+u")
            page.keyboard.type("uname -m; id -un")
            page.keyboard.press("Enter")
            expect_guest_output(page, r"\r?\nx86_64\r?\n[a-z0-9_-]+\r?\n")
            page.keyboard.type("stty size")
            page.keyboard.press("Enter")
            expect_guest_output(page, r"\r?\n[1-9][0-9]+ [1-9][0-9]+\r?\n")
            assert terminal_pages and all("?" not in url for url in terminal_pages)
            evidence["checks"]["terminal_guest_command"] = True
            evidence["checks"]["terminal_no_query_credentials"] = True
            evidence["screenshot"] = screenshot(page, "1440x900", "guest-terminal")
            workspace.get_by_role("button", name="文件").click()
            expect(page.locator(".xterm")).to_have_count(0)
            expect(page.get_by_role("heading", name="文件浏览")).to_be_visible()
            evidence["checks"]["terminal_released_on_tab_change"] = True

            filename = "browser-proof.txt"
            content = f"real Guest upload #{guest_id}\n".encode()
            digest = hashlib.sha256(content).hexdigest()
            page.get_by_role("button", name="传输文件").click()
            transfer = page.get_by_role("dialog", name="传输到 Guest")
            transfer.get_by_label("本地文件", exact=True).set_input_files({"name": filename, "mimeType": "text/plain", "buffer": content})
            transfer.get_by_role("button", name="开始传输").click()
            expect(transfer).not_to_be_visible(timeout=45000)
            expect(page.get_by_text(re.compile(digest))).to_be_visible()
            file_row = page.get_by_role("row").filter(has_text=filename)
            with page.expect_download() as downloaded:
                file_row.get_by_role("button", name="下载").click()
            assert hashlib.sha256(Path(downloaded.value.path()).read_bytes()).hexdigest() == digest
            evidence["checks"]["upload_download_digest"] = digest

            workspace.get_by_role("button", name="终端", exact=True).click()
            page.get_by_role("button", name="连接终端").click()
            expect(xterm).to_be_focused(timeout=30000)
            page.keyboard.type("mkdir -p /tmp/vvp-browser-preview; cp /home/vvp/browser-proof.txt /tmp/vvp-browser-preview/; "
                               "sudo systemd-run --unit=vvp-browser-preview --uid=vvp /usr/bin/python3 -m http.server 18080 "
                               "--directory /tmp/vvp-browser-preview && echo 'PREVIEW READY'")
            page.keyboard.press("Enter")
            expect_guest_output(page, r"\nPREVIEW READY\n")
            workspace.get_by_role("button", name="应用预览").click()
            page.get_by_role("button", name="创建预览").click()
            preview_link = page.get_by_role("link", name="打开预览", exact=True)
            with page.expect_popup() as popup:
                preview_link.click()
            app = popup.value
            app.get_by_role("link", name=filename).click()
            expect(app.locator("body")).to_have_text(content.decode().strip())
            assert app.url.split("/")[2] != page.url.split("/")[2]
            assert app.reload().status == 200
            old_url = app.url
            app.close()
            evidence["checks"]["guest_preview_independent_origin_and_refresh"] = True
            evidence["preview_screenshot"] = screenshot(page, "1440x900", "guest-preview")

            workspace.get_by_role("button", name="概览").click()
            stops, starts = [], []
            for _ in range(2):
                stops.append(lifecycle("停止", "STOPPED", "/stop"))
                assert httpx.get(old_url, timeout=8, trust_env=False).status_code == 403
                starts.append(lifecycle("启动", "RUNNING", "/start", confirmation=False))
            assert len(set(stops + starts)) == 4
            evidence["checks"]["two_real_restart_cycles"] = {"stop_jobs": stops, "start_jobs": starts}
            workspace.get_by_role("button", name="文件", exact=True).click()
            page.reload()
            expect(file_row).to_be_visible(timeout=20000)
            evidence["checks"]["guest_file_and_tab_persist_after_restart_and_reload"] = True
            evidence["checks"]["reset_job"] = lifecycle("重置", "RUNNING", "/reset")
            page.get_by_role("button", name="打开目录").click()
            expect(file_row).to_have_count(0, timeout=30000)
            workspace.get_by_role("button", name="操作记录").click()
            expect(page.get_by_role("heading", name="生命周期操作记录")).to_be_visible()
            expect(page.get_by_role("region", name="生命周期操作明细").get_by_role("row").filter(has_text="重置沙箱")).to_be_visible()
            evidence["operations_screenshot"] = screenshot(page, "1440x900", "guest-lifecycle-history")

            page.get_by_role("button", name="删除", exact=True).click()
            expect(confirm).to_be_visible()
            confirm.press("Escape")
            expect(confirm).not_to_be_visible()
            result = client.get(guest_path).raise_for_status().json()
            assert result["state"] == "RUNNING"
            evidence["checks"]["destructive_modal_escape_leaves_domain"] = True
            cleanup_job = lifecycle("删除", "DELETED")
            evidence["checks"]["ui_delete"] = True
            browser.close()
    finally:
        if guest_id:
            if cleanup_job is None:
                wait_job(client, create_job)
                deletion = client.delete(f"{scope}/{guest_id}").raise_for_status().json()
                cleanup_job = deletion["job_id"]
            evidence["cleanup_job"] = cleanup_job
            evidence["cleanup_status"] = wait_job(client, cleanup_job)["status"]
            resource = client.get(f"{scope}/{guest_id}").raise_for_status().json()
            domains = node_output("virsh", "list", "--all", "--name")
            overlays = node_output("ls", "-1", "/var/lib/libvirt/images")
            evidence["checks"]["cleanup_verified"] = resource["cleanup_status"] == "DONE" and all(
                not item.startswith(f"vvp-{guest_id}-") for item in domains + overlays)
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "browser-guest.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
        client.close()
    assert evidence.get("cleanup_status") == "SUCCEEDED" and evidence["checks"]["cleanup_verified"]
    print("Guest", guest_id, "checks", len(evidence["checks"]), "cleanup", evidence["cleanup_status"])


def node_output(*args):
    return subprocess.check_output(["docker", "exec", "vvp-lab", *args], text=True, encoding="utf8", timeout=30).splitlines()


if __name__ == "__main__":
    main()
