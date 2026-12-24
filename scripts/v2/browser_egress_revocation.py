"""Verify live Guest egress revocation and a DNS change on the isolated KVM node."""
import ipaddress
import json
import os
import re
import shlex
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_egress_matrix import NETWORK, Guest, check_guest, docker, make_guest
from guest_profile import wait_job
from managed_deployment import NODE, ROOT, STAGE, create_assets, post

PORT = 18080
HOSTNAME = "vvp-engineering-egress.test"
OWNER = "vvp-v2-recovery"
SERVER = r"""import app, time
class Handler(app.Handler):
    protocol_version = 'HTTP/1.1'
    def do_GET(self):
        if self.path != '/stream':
            return super().do_GET()
        self.send_response(200)
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            for number in range(450):
                self.wfile.write(f'{number}\n'.encode())
                self.wfile.flush()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):
            pass
app.ThreadingHTTPServer(('0.0.0.0', 18080), Handler).serve_forever()
"""


def start_fixture(name):
    container = docker(
        "run", "-d", "--rm", "--name", name, "--label", f"vvp.owner={OWNER}", "--network", NETWORK,
        "--read-only", "--cap-drop=ALL", "--mount", f"type=bind,source={ROOT / 'testdata/smoke'},target=/sample,readonly",
        "-w", "/sample", "vvp/platform-backend:knowledge-report-verified", "python", "-B", "-c", SERVER,
    )
    try:
        address = ipaddress.IPv4Address(docker("inspect", container, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"))
        assert address.is_private and not address.is_loopback
        command = f"import urllib.request; print(urllib.request.urlopen('http://{address}:{PORT}/', timeout=5).status)"
        assert docker("exec", NODE, "bash", "-ec",
                      f"for _ in 1 2 3 4 5; do python3 -c {shlex.quote(command)} 2>/dev/null && exit 0; sleep 1; done; exit 1") == "200"
    except Exception:
        stop_fixture(container)
        raise
    return container, address


def stop_fixture(container):
    assert docker("inspect", container, "--format", '{{index .Config.Labels "vvp.owner"}}') == OWNER
    docker("stop", container)


def change_dns(network, operation, address):
    assert re.fullmatch(r"vvp[a-zA-Z0-9_-]{1,55}", network)
    xml = f'<host ip="{address}"><hostname>{HOSTNAME}</hostname></host>'
    docker("exec", NODE, "virsh", "net-update", network, operation, "dns-host", xml, "--live", "--config")


def resolve_guest(guest, expected):
    route = guest.run("ip -4 route show default", timeout=10)
    match = re.search(r"\bvia ([\d.]+) dev ([a-zA-Z0-9_.:-]+)", route)
    assert match, route
    gateway = match.group(1)
    assert ipaddress.IPv4Address(gateway).is_private
    program = f"""import json, socket, struct
request = b'\\x41\\x10\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00'
for label in {HOSTNAME!r}.split('.'):
    request += bytes((len(label),)) + label.encode()
request += b'\\x00\\x00\\x01\\x00\\x01'
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.settimeout(2)
    sock.connect(({gateway!r}, 53))
    sock.send(request)
    response = sock.recv(4096)
assert response[:2] == request[:2] and response[2] & 128
answers = struct.unpack_from('!H', response, 6)[0]
offset = len(request)
addresses = []
for _ in range(answers):
    while response[offset] and response[offset] & 192 != 192:
        offset += 1 + response[offset]
    offset += 2 if response[offset] & 192 == 192 else 1
    kind, protocol, _, size = struct.unpack_from('!HHIH', response, offset)
    offset += 10
    if kind == 1 and protocol == 1 and size == 4:
        addresses.append(socket.inet_ntoa(response[offset:offset + size]))
    offset += size
print(json.dumps(addresses))
"""
    deadline = time.monotonic() + 18
    observed = ""
    while time.monotonic() < deadline:
        status, observed = guest.try_run("python3 -c " + shlex.quote(program), timeout=8)
        if status == 0 and json.loads(observed) == [str(expected)]:
            return gateway, str(expected)
        time.sleep(1)
    raise AssertionError(f"Guest DNS {gateway} did not return {expected}: {observed[-350:]}")


def established_probe(guest, address):
    program = f"""import http.client, sys
c = http.client.HTTPConnection({str(address)!r}, {PORT}, timeout=4)
c.request("GET", "/")
first = c.getresponse()
print(first.status, flush=True)
assert b"Delivery check" in first.read() and c.sock is not None
assert sys.stdin.readline()
try:
    c.request("GET", "/")
    print(c.getresponse().status, flush=True)
except TimeoutError:
    print("TIMEOUT", flush=True)
finally:
    c.close()
"""
    channel = guest.client.get_transport().open_session(timeout=20)
    channel.settimeout(20)
    channel.exec_command("python3 -u -c " + shlex.quote(program))
    output = channel.makefile()
    assert output.readline().strip() == "200"
    return channel, output


def streaming_probe(guest, address):
    program = f"""import http.client, sys
c = http.client.HTTPConnection({str(address)!r}, {PORT}, timeout=3)
c.request("GET", "/stream")
stream = c.getresponse()
assert stream.status == 200 and stream.readline() == b"0\\n"
print("STREAM STARTED", flush=True)
assert sys.stdin.readline()
try:
    while stream.readline():
        pass
    print("STREAM CLOSED", flush=True)
except TimeoutError:
    print("STREAM TIMEOUT", flush=True)
finally:
    c.close()
"""
    channel = guest.client.get_transport().open_session(timeout=20)
    channel.settimeout(20)
    channel.exec_command("python3 -u -c " + shlex.quote(program))
    output = channel.makefile()
    assert output.readline().strip() == "STREAM STARTED"
    return channel, output


def browser_revoke(secret, scope, guest_id, evidence):
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=int(scope.split("/")[1]))
        page.goto(f"{BASE}/{scope}sandboxes/{guest_id}?panel=overview")
        page.get_by_role("button", name="撤销出站放行", exact=True).click()
        modal = page.get_by_role("dialog", name="撤销出站放行", exact=True)
        with page.expect_response(lambda reply: reply.url.endswith("/egress/revoke"), timeout=90_000) as changed:
            modal.get_by_role("button", name="确认撤销", exact=True).click()
        assert changed.value.status == 200, changed.value.json()
        assert changed.value.json()["network_config"]["mode"] == "isolated"
        row = page.get_by_role("region", name="沙箱运行参数").get_by_role("row").filter(has_text="网络策略")
        expect(row.get_by_text("默认隔离", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="撤销出站放行", exact=True)).to_have_count(0)
        no_overflow(page)
        evidence["browser"] = screenshot(page, "1440x900", "guest-egress-revoked")
        page.get_by_role("navigation", name="沙箱工作区").get_by_role("button", name="应用预览", exact=True).click()
        page.get_by_label("Guest 端口", exact=True).fill("18777")
        page.get_by_role("button", name="创建预览", exact=True).click()
        with page.expect_popup() as preview:
            page.get_by_role("link", name="打开预览", exact=True).click()
        expect(preview.value.get_by_role("heading", name="Guest preview after egress revocation", exact=True)).to_be_visible()
        evidence["preview_after_revocation"] = True
        browser.close()


def check_sandbox(client, settings, scope, template, approved, alternate, evidence):
    templates = client.get(scope + "sandbox-templates").raise_for_status().json()
    image_id = next(row["os_image_id"] for row in templates if row["id"] == template)
    rules = [{"cidr": f"{approved}/32", "ports": [PORT]}]
    created = make_guest(client, scope, image_id, "allowlist", rules)
    guest_id = created["sandbox"]["id"]
    path = f"{scope}sandboxes/{guest_id}"
    evidence["guest"] = guest_id
    try:
        started = wait_job(client, created["job_id"], timeout=220)
        assert started["status"] == "SUCCEEDED", started.get("error")
        box = client.get(path).raise_for_status().json()
        network = box["detail"]["agent_create"]["network"]
        guest = Guest(box)
        try:
            try:
                change_dns(network, "add-last", approved)
                resolver, earlier = resolve_guest(guest, approved)
                assert check_guest(box, earlier, PORT)["http_status"] == 200
                change_dns(network, "delete", approved)
                change_dns(network, "add-last", alternate)
                _, later = resolve_guest(guest, alternate)
                assert check_guest(box, later, PORT)["http_status"] is None
                evidence["dns"] = {"hostname": HOSTNAME, "resolver": resolver, "before": earlier,
                                   "after": later, "new_address_blocked": True}
            except (AssertionError, RuntimeError) as failure:
                evidence["dns_error"] = str(failure)
            guest.run("printf '<h1>Guest preview after egress revocation</h1>' > /var/tmp/vvp-egress-index.html; "
                      "mkdir -p /var/tmp/vvp-egress-preview; mv /var/tmp/vvp-egress-index.html /var/tmp/vvp-egress-preview/index.html; "
                      "systemd-run --unit=vvp-egress-preview --uid=vvp /usr/bin/python3 -m http.server 18777 --directory /var/tmp/vvp-egress-preview",
                      timeout=30)
            channel, output = established_probe(guest, approved)
            stream, incoming = streaming_probe(guest, approved)
            try:
                browser_revoke(settings["admin"], scope, guest_id, evidence)
                channel.sendall(b"continue\n")
                stream.sendall(b"continue\n")
                assert output.readline().strip() == "TIMEOUT"
                assert incoming.readline().strip() == "STREAM TIMEOUT"
            finally:
                output.close()
                channel.close()
                incoming.close()
                stream.close()
        finally:
            guest.close()
        box = client.get(path).raise_for_status().json()
        assert box["network_config"]["mode"] == "isolated" and box["network_config"]["allowlist"] == []
        assert check_guest(box, approved, PORT)["http_status"] is None
        evidence.update(established_requests_blocked=True, established_replies_blocked=True, new_connection_blocked=True)
        duplicate = post(client, path + "/egress/revoke")
        assert duplicate["network_config"]["mode"] == "isolated"
        for action in ("stop", "start"):
            lifecycle = post(client, f"{path}/{action}")
            assert wait_job(client, lifecycle["job_id"], timeout=220)["status"] == "SUCCEEDED"
        box = client.get(path).raise_for_status().json()
        assert box["network_config"]["mode"] == "isolated" and check_guest(box, approved, PORT)["http_status"] is None
        evidence["persisted_after_restart"] = True
        audit = client.get(scope + "audit-logs").raise_for_status().json()["items"]
        entries = [item for item in audit if item["action"] == "sandbox.egress_revoke" and item["object_id"] == str(guest_id)]
        assert len(entries) == 1 and entries[0]["detail"]["mode"] == "isolated"
        evidence["audit_id"] = entries[0]["id"]
    finally:
        removed = client.delete(path).raise_for_status().json()
        evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
        assert evidence["cleanup"] == "SUCCEEDED"


def main():
    assert BASE == "http://127.0.0.1:18188"
    assert docker("network", "inspect", NETWORK, "--format", '{{.Internal}} {{index .Labels "vvp.owner"}}') == "true " + OWNER
    assert docker("inspect", NODE, "--format", '{{index .Config.Labels "vvp.owner"}}') == OWNER
    os.environ["VVP_BACKEND_CONTAINER"] = "vvpv2recovery-backend-1"
    os.environ["VVP_NODE_CONTAINER"] = NODE
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    fixtures = []
    try:
        for name in ("vvp-egress-approved", "vvp-egress-alternate"):
            fixtures.append(start_fixture(name))
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=100, trust_env=False) as client:
            authority = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + authority["access_token"]
            scope, template, _, _, _, probe = create_assets(client, settings)
            evidence.update(project=scope, probe=probe)
            try:
                check_sandbox(client, settings, scope, template, fixtures[0][1], fixtures[1][1], evidence)
            finally:
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        for container, _ in fixtures:
            stop_fixture(container)
        if evidence.get("audit_id") and evidence.get("dns") and evidence.get("cleanup") == "SUCCEEDED":
            evidence["status"] = "PASS"
        (EVIDENCE / "browser-egress-revocation.json").write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"{evidence['status']} Guest {evidence['guest']}, cleanup {evidence['cleanup']}")
    assert evidence["status"] == "PASS", evidence.get("dns_error")


if __name__ == "__main__":
    main()
