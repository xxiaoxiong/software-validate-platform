"""Verify real PTY resize, clipboard, UTF-8 and reconnect in Chrome and Edge."""
import json
import os
import re
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot
from guest_profile import wait_job
from managed_deployment import post


def receive(page, output, pattern, start=0, *, ansi=False):
    deadline = time.monotonic() + 20
    visible = ""
    while time.monotonic() < deadline:
        visible = bytes(output[start:]).decode("utf-8", "replace")
        if not ansi:
            visible = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", visible).replace("\r", "")
        found = re.search(pattern, visible)
        if found:
            return found
        page.wait_for_timeout(80)
    raise AssertionError(f"Guest output did not match {pattern!r}: {visible[-500:]!r}")


def size_from_pty(page, output):
    start = len(output)
    page.keyboard.type("stty size")
    page.keyboard.press("Enter")
    result = receive(page, output, r"\r?\n(\d+) (\d+)\r?\n", start)
    return list(map(int, result.groups()))


def verify_paced_output(page, output, frames):
    start = len(output)
    page.keyboard.type(r"printf '\nRATE-START\n'; head -c 2097152 /dev/zero | tr '\000' x; printf '\nRATE-END\n'")
    page.keyboard.press("Enter")
    match = receive(page, output, r"\r?\nRATE-START\r?\n(x{2097152})\r?\nRATE-END\r?\n", start, ansi=True)
    first, last = start + match.start(1), start + match.end(1)
    payload = [(stamp, count) for stamp, offset, count in frames if offset < last and first < offset + count]
    assert payload and max(count for _, count in payload) <= 16 * 1024
    duration = payload[-1][0] - payload[0][0]
    throughput = (last - first - 16 * 1024) / duration
    assert 0 < throughput < 1.10 * 1024 * 1024, (throughput, duration)
    return {"actual_bytes": last - first, "frames": len(payload), "elapsed_seconds": round(duration, 3),
            "observed_bytes_per_second": round(throughput)}


def verify_browser_exit(page, client, scope, guest, output):
    page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="终端").click()
    start = len(output)
    page.get_by_role("button", name="连接终端", exact=True).click()
    receive(page, output, r"vvp@[^\n]+\$ ", start)
    path = f"{scope}sandboxes/{guest}/terminal-sessions"
    reservations = []
    try:
        for _ in range(3):
            reservations.append(post(client, path)["id"])
        assert client.post(path).status_code == 409
        page.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            response = client.post(path)
            if response.status_code == 201:
                reservations.append(response.json()["id"])
                return True
            assert response.status_code == 409
            time.sleep(0.2)
        raise AssertionError("Closing the browser tab did not release the active terminal slot")
    finally:
        for reservation in reservations:
            client.post(f"{scope}terminal-sessions/{reservation}/close").raise_for_status()


def exercise(browser, client, scope, guest, password, channel):
    with browser.new_context(viewport={"width": 1280, "height": 720}) as context:
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        page = context.new_page()
        output, paths, frames = bytearray(), [], []

        def receive_frame(frame):
            data = frame if isinstance(frame, bytes) else frame.encode()
            frames.append((time.monotonic(), len(output), len(data)))
            output.extend(data)

        def track(socket):
            if "/ws/terminal/" not in socket.url:
                return
            paths.append(socket.url)
            socket.on("framereceived", receive_frame)

        page.on("websocket", track)
        login(page, password, "1280x720")
        page.goto(f"{BASE}/{scope}sandboxes/{guest}?panel=terminal")
        trigger = page.get_by_role("button", name="连接终端", exact=True)
        with page.expect_response(re.compile(r"/terminal-sessions$")) as ticket:
            trigger.click()
        original = ticket.value.json()["id"]
        xterm = page.locator(".xterm-helper-textarea")
        expect(xterm).to_be_focused(timeout=20000)
        receive(page, output, r"vvp@[^\n]+\$ ")
        normal = size_from_pty(page, output)
        page.get_by_role("button", name="全屏", exact=True).click()
        expect(page.get_by_role("button", name="退出全屏", exact=True)).to_be_visible()
        assert page.evaluate("document.fullscreenElement?.classList.contains('guest-terminal')")
        expect(xterm).to_be_focused()
        full = size_from_pty(page, output)
        assert full[0] > normal[0], (normal, full)
        capture = screenshot(page, "1280x720", f"terminal-fullscreen-{channel}")
        page.get_by_role("button", name="退出全屏", exact=True).click()
        expect(page.get_by_role("button", name="全屏", exact=True)).to_be_visible()
        expect(xterm).to_be_focused()

        # The clipboard uses the isolated headless browser and a controlled sample command.
        content = "printf '%s\\n' '剪贴板验证'"
        page.evaluate("text => navigator.clipboard.writeText(text)", content)
        start = len(output)
        page.get_by_role("button", name="粘贴", exact=True).click()
        expect(xterm).to_be_focused()
        page.keyboard.press("Enter")
        receive(page, output, r"\r?\n剪贴板验证\r?\n", start)
        page.keyboard.type(r"printf '\033[31m' && printf 'COPY-LINE\n' && printf '\033[0m'")
        page.keyboard.press("Enter")
        receive(page, output, r"\x1b\[31mCOPY-LINE\r?\n", start, ansi=True)
        visible = page.locator(".xterm-rows > div").get_by_text("COPY-LINE", exact=True)
        expect(visible).to_be_visible(timeout=12000)
        marker = visible.bounding_box()
        assert marker
        page.mouse.click(marker["x"] + marker["width"] / 2, marker["y"] + marker["height"] / 2, click_count=3)
        copy = page.get_by_role("button", name="复制选区", exact=True)
        expect(copy).to_be_enabled()
        copy.click()
        assert "COPY-LINE" in page.evaluate("navigator.clipboard.readText()")
        expect(page.get_by_text("已复制选区。", exact=True)).to_be_visible()
        page.evaluate("navigator.clipboard.writeText('')")

        client.post(f"{scope}terminal-sessions/{original}/close").raise_for_status()
        expect(page.get_by_text("已断开", exact=True)).to_be_visible(timeout=15000)
        start = len(output)
        with page.expect_response(re.compile(r"/terminal-sessions$")) as ticket:
            page.get_by_role("button", name="重新连接", exact=True).click()
        reopened = ticket.value.json()["id"]
        assert reopened != original
        expect(xterm).to_be_focused()
        receive(page, output, r"vvp@[^\n]+\$ ", start)
        start = len(output)
        page.keyboard.type("sleep 90")
        page.keyboard.press("Enter")
        receive(page, output, r"sleep 90\r?\n", start)
        page.keyboard.press("Control+c")
        receive(page, output, r"vvp@[^\n]+\$ ", start)
        page.keyboard.type("printf '\\nINTERRUPTED\\n'")
        page.keyboard.press("Enter")
        receive(page, output, r"\r?\nINTERRUPTED\r?\n", start)
        rate = None
        if os.environ.get("VVP_TERMINAL_PACING") == "1":
            rate = verify_paced_output(page, output, frames)
            start = len(output)
            page.keyboard.type("printf '\\nFINAL-OUTPUT\\n'; exit")
            page.keyboard.press("Enter")
            receive(page, output, r"\r?\nFINAL-OUTPUT\r?\n", start)
            expect(page.get_by_text("已断开", exact=True)).to_be_visible(timeout=15000)
            with page.expect_response(re.compile(r"/terminal-sessions$")) as ticket:
                page.get_by_role("button", name="重新连接", exact=True).click()
            after_exit = ticket.value.json()["id"]
            assert after_exit not in (original, reopened)
            reopened = after_exit
            expect(xterm).to_be_focused()
            rate["remote_exit_preserved_final_output"] = True
        with page.expect_response(re.compile(rf"/terminal-sessions/{reopened}/close$")) as closed:
            page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="概览").click()
        assert closed.value.status == 200
        expect(page.locator(".xterm")).to_have_count(0)
        assert len(paths) == (3 if rate else 2) and all("?" not in url for url in paths)
        if rate:
            rate["browser_exit_released_slot"] = verify_browser_exit(page, client, scope, guest, output)
        return {"version": browser.version, "normal_size": normal, "fullscreen_size": full, "capture": capture,
                "clipboard_utf8": True, "ansi": True, "interrupt": True, "session_replaced": True,
                "closed_on_navigation": True, "paced_output": rate}


def verify_ticket_expiry(automation, client, scope, guest, ticket, issued_at):
    lifetime = ticket["ticket_expires_at"] - issued_at
    assert 0 < lifetime <= 92
    with automation.chromium.launch(channel="chrome") as browser:
        page = browser.new_page()
        page.goto(BASE)
        remaining = max(0, ticket["ticket_expires_at"] - time.time())
        while remaining > 0:
            page.wait_for_timeout(min(remaining + 0.25, 10) * 1000)
            remaining = ticket["ticket_expires_at"] - time.time()
        established = page.evaluate("""session => new Promise(resolve => {
          const url = new URL('/api/v1/ws/terminal/' + session.id, location.href)
          url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
          const connection = new WebSocket(url, [session.protocol, 'ticket.' + session.ticket])
          const timeout = setTimeout(() => { resolve(null); connection.close() }, 15000)
          connection.onopen = () => { clearTimeout(timeout); resolve(true); connection.close() }
          connection.onclose = () => { clearTimeout(timeout); resolve(false) }
        })""", ticket)
        assert established is False
    fresh = post(client, f"{scope}sandboxes/{guest}/terminal-sessions")
    assert fresh["id"] != ticket["id"]
    for session in (ticket, fresh):
        client.post(f"{scope}terminal-sessions/{session['id']}/close").raise_for_status()
    return {"expired_ticket_refused": True, "fresh_ticket_issued": True,
            "ticket_lifetime_seconds": round(lifetime, 3)}


def main():
    scope = f"projects/{PROJECT}/"
    password = os.environ["VVP_ADMIN_PASSWORD"]
    template = int(os.environ.get("VVP_TEMPLATE_ID", "1"))
    evidence = {}
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=40, trust_env=False) as client:
        token = post(client, "auth/login", username="admin", password=password)
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        created = post(client, scope + "sandboxes", name=f"terminal-ui-{time.time_ns() // 1_000_000}", template_id=template, ttl_hours=1)
        guest = created["sandbox"]["id"]
        evidence.update(guest=guest, job=created["job_id"])
        try:
            job = wait_job(client, created["job_id"], timeout=210)
            assert job["status"] == "SUCCEEDED", job["error"]
            with sync_playwright() as automation:
                for channel in ("chrome", "msedge"):
                    browser = automation.chromium.launch(channel=channel)
                    try:
                        evidence[channel] = exercise(browser, client, scope, guest, password, channel)
                    finally:
                        browser.close()
                if os.environ.get("VVP_TERMINAL_PACING") == "1":
                    issued_at = time.time()
                    expiry = post(client, f"{scope}sandboxes/{guest}/terminal-sessions")
                    evidence["ticket_expiration"] = verify_ticket_expiry(automation, client, scope, guest, expiry, issued_at)
        finally:
            removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
            assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
            actual = client.get(f"{scope}sandboxes/{guest}").raise_for_status().json()
            evidence["cleanup"] = actual["cleanup_status"]
            (EVIDENCE / "browser-terminal-controls.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    assert evidence["cleanup"] == "DONE"


if __name__ == "__main__":
    main()
