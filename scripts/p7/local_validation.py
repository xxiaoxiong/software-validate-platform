"""Checks for this disposable Docker Desktop lab only. Refuse to modify other Compose stacks."""
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
EV = ROOT / "artifacts/test-evidence"
sys.path.insert(0, str(ROOT / "scripts/p8"))
MODE = sys.argv[1]
if MODE not in {"policy", "recovery"} or os.environ.get("VVP_COMPOSE_PROJECT") != "vvplocal":
    raise SystemExit("Requires dedicated vvplocal stack and policy/recovery selection")
DEST = EV / ("p7-01-security" if MODE == "policy" else "p7-03-reliability")
sys.argv[1] = str(DEST)
from at14_clean_guest_deploy import API, Guest, log, save, wait_job  # noqa: E402

assert API == "http://127.0.0.1:8000/api/v1" and os.environ["VVP_NODE_CONTAINER"] == "vvp-lab"
P = int(os.environ["VVP_PROJECT_ID"])
T = int(os.environ["VVP_TEMPLATE_ID"])
N = int(os.environ["VVP_NODE_ID"])
prefix = f"projects/{P}/"
stamp = str(int(time.time()))
checks, observed, active = {}, {}, set()


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, encoding="utf8", timeout=120).strip()


def lab_service(service):
    rows = docker("ps", "-a", "--filter", "label=com.docker.compose.project=vvplocal", "--filter",
                  f"label=com.docker.compose.service={service}", "--format", "{{.ID}}").splitlines()
    if len(rows) != 1:
        raise RuntimeError(f"Expected exactly one lab {service}")
    return rows[0]


def login(username, password):
    client = httpx.Client(base_url=API+"/", timeout=120, trust_env=False)
    token = client.post("auth/login", json=dict(username=username, password=password)).raise_for_status().json()["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    return client, token


admin, admin_token = login("admin", os.environ["VVP_ADMIN_PASSWORD"])


def test(name, ok, actual=None):
    checks[name] = bool(ok)
    if actual is not None:
        observed[name] = actual
    if not ok:
        log(f"FAIL {name} {str(actual)[:120]}")


def status(name, r, allowed):
    test(name, r.status_code in allowed, r.status_code)


def get(path):
    return admin.get(path).raise_for_status().json()


def create(label, template=T):
    r = admin.post(prefix+"sandboxes", json=dict(name=f"{label}-{stamp}", template_id=template, ttl_hours=1)).raise_for_status().json()
    sid = r["sandbox"]["id"]
    active.add(sid)
    return prefix+f"sandboxes/{sid}", r["job_id"]


def clean(url):
    sid = int(url.split("/")[-1])
    r = admin.delete(url).raise_for_status().json()
    job = wait_job(admin, r["job_id"])
    row = get(url)
    test(f"delete-{sid}", job["status"] == "SUCCEEDED" and row["state"] == "DELETED" and row["cleanup_status"] == "DONE")
    if checks[f"delete-{sid}"]:
        active.discard(sid)


def events(job, token, last=0):
    r = admin.get(f"jobs/{job}/stream", params={"token": token, "last_seq": last})
    return r.text


def check_access():
    log("Creating isolated project, short-lived viewer and two fresh guests")
    project = admin.post("projects", json={"key": "isolate-"+stamp, "name": "权限验证 "+stamp}).raise_for_status().json()
    other = f"projects/{project['id']}/"
    pw = secrets.token_urlsafe(28)
    uid = admin.post("users", json={"username": "audit-"+stamp, "password": pw, "role": "viewer"}).raise_for_status().json()["id"]
    viewer, token = login("audit-"+stamp, pw)
    anon = httpx.Client(base_url=API+"/", trust_env=False)
    try:
        admin.post(other+"members", json={"user_id": uid, "role": "viewer"}).raise_for_status()
        a, jid = create("policy-a")
        b, bid = create("policy-b")
        for label, job in [("a", jid), ("b", bid)]:
            result = wait_job(admin, job)
            test("create-"+label, result["status"] == "SUCCEEDED", result.get("error"))
            if result["status"] != "SUCCEEDED":
                raise RuntimeError(result.get("error"))
        ga, gb = get(a), get(b)
        save("networks.json", [dict(id=g["id"], ip=g["ip_address"], config=g["network_config"], domain=g["domain_name"],
                                   node=g["node_id"], relay=g["ssh_port"]) for g in (ga, gb)])
        paths = ["resources", "compatibility-matrix", "compatibility-runs", "reproduction-plans", "deployment-runs",
                 "reports", "customers", "environment-profiles", "environment-snapshots", "jobs", "knowledge-notes",
                 "products", "artifacts", "os-images", "sandbox-templates", "sandboxes", "preview-sessions"]
        for path in paths:
            status("anonymous/"+path, anon.get(prefix+path), {401, 403})
            status("cross-project/"+path, viewer.get(prefix+path), {403, 404})
            status("admin/"+path, admin.get(prefix+path), {200})
            status("own-project/"+path, viewer.get(other+path), {200})
        test("only-member-project", [row["id"] for row in viewer.get("projects").json()] == [project["id"]])
        for path in [a, f"jobs/{jid}", f"jobs/{jid}/events", "users", "execution-nodes", a+"/files?path=/tmp"]:
            status("protected/"+path, viewer.get(path), {403, 404})
            status("anonymous/"+path, anon.get(path), {401, 403})
        status("object-other-project", viewer.get(other+f"sandboxes/{ga['id']}"), {404})
        status("cross-project-terminal", viewer.post(a+"/terminal-sessions"), {403, 404})
        status("cross-project-preview", viewer.post(a+"/preview-sessions", json={"port": 18080}), {403, 404})
        blocked = events(jid, token)
        test("cross-project-events", "FORBIDDEN" in blocked and "event: job-event" not in blocked)
        page = get(f"jobs/{jid}/events?limit=1")
        rest = get(f"jobs/{jid}/events?last_seq={page['last_seq']}")
        stream = events(jid, admin_token, page["last_seq"])
        seq = [json.loads(s[6:])["seq"] for s in stream.splitlines() if s.startswith("data: ") and '"seq"' in s]
        test("sse-resume", bool(seq) and seq == [e["seq"] for e in rest["items"]] and "event: end" in stream)
        save("sse-resume.json", {"first": page, "later": rest, "stream": stream})
        status("forbidden-path", admin.get(a+"/files/content", params={"path": "/etc/shadow"}), {403})
        status("reserved-preview-port", admin.post(a+"/preview-sessions", json={"port": 22}), {403})
        status("arbitrary-url-not-in-schema", admin.post(a+"/preview-sessions", json={"url": "http://localhost/"}), {422})
        status("invalid-template-cpu", admin.post(prefix+"sandbox-templates", json={"name": "invalid-"+stamp,
               "os_image_id": 1, "vcpu": "invalid"}), {422})
        test("no-node-token", "agent_token" not in json.dumps(get(prefix+"resources")))
        test("separate-guest-subnets", ga["ip_address"].rsplit(".", 1)[0] != gb["ip_address"].rsplit(".", 1)[0])
        lab = docker("exec", "vvp-lab", "iptables-save")
        save("isolation-rules.txt", lab)
        test("active-firewall", "DROP" in lab and "vvp" in lab.lower())
        left, right = Guest(ga), Guest(gb)
        try:
            mounts = left.run("cat /proc/mounts; test ! -e /dev/kvm && test ! -e /var/run/docker.sock && echo NO_DEVICES")
            test("no-host-mounts", "NO_DEVICES" in mounts and not any(v in mounts for v in ("virtiofs", " 9p ", "/var/lib/libvirt")))
            left.run("mkdir -p /srv/local-policy; echo policy >/srv/local-policy/index.html; "
                     "systemd-run --unit=policy-http /usr/bin/python3 -m http.server 18080 --directory /srv/local-policy")
            time.sleep(2)
            def local_test(guest, addr, port):
                return guest.try_run(f"python3 -c 'import socket; socket.create_connection((\"{addr}\",{port}),3).close()'")[0]
            test("guest-service-up", local_test(left, ga["ip_address"], 18080) == 0)
            test("guest-peer-blocked", local_test(right, ga["ip_address"], 18080) != 0)
            # Only the dedicated test agent and the other guest's test service are in scope.
            gateway = ga["ip_address"].rsplit(".", 1)[0]+".1"
            test("guest-management-blocked", local_test(left, gateway, 22200) != 0)
            grant = admin.post(a+"/preview-sessions", json={"port": 18080}).raise_for_status().json()
            test("authorized-preview", httpx.get(grant["url"]).text.strip() == "policy")
            admin.delete(prefix+f"preview-sessions/{grant['id']}").raise_for_status()
            test("revoked-preview", httpx.get(grant["url"]).status_code == 403)
            save("network-observation.json", {"routes": left.run("ip route"), "checks": checks,
                                                "node_has_no_docker_socket": docker("exec","vvp-lab","test","!","-S","/var/run/docker.sock")==""})
        finally:
            left.close()
            right.close()
    finally:
        status("disable-viewer", admin.patch(f"users/{uid}", json={"is_active": False}), {200})
        status("remove-viewer", admin.delete(other+f"members/{uid}"), {204})
        viewer.close()
        anon.close()


def run():
    log(f"Start {MODE}")
    try:
        if MODE == "policy":
            check_access()
        else:
            from recovery_checks import check_recovery
            check_recovery(sys.modules[__name__])
    finally:
        for sid in sorted(active):
            clean(prefix + f"sandboxes/{sid}")
    passed = sum(checks.values())
    summary = {"total": len(checks), "passed": passed, "failed": len(checks)-passed}
    save("result.json", {"status": "PASS" if all(checks.values()) else "FAIL", "checks": checks, "observed": observed,
                         "passed": all(checks.values()), "summary": summary})
    log(str(summary))
    return int(not all(checks.values()))


if __name__ == "__main__":
    sys.exit(run())
