"""Runs inside the offline KVM guest, with a project-specific control plane and real ARM Guest."""
import hashlib
import json
import os
import time
from pathlib import Path

import httpx

client = httpx.Client(base_url="http://127.0.0.1:8000/api/v1/", timeout=180, trust_env=False)
report = json.loads(Path("/tmp/arm-report.json").read_bytes())
out = Path("/tmp/tcg-results")
out.mkdir(exist_ok=True)


def save(name, value):
    (out / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2))


def post(path, /, **data):
    r = client.post(path, json=data)
    if r.is_error:
        raise ValueError((path, r.status_code, r.json().get("error_code")))
    return r.json()


def wait(job_id):
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        result = client.get(f"jobs/{job_id}").raise_for_status().json()
        if result["status"] not in ("CLAIMED", "RUNNING", "QUEUED"):
            save(f"job-{job_id}", result)
            print(job_id, result["status"], flush=True)
            if result["status"] != "SUCCEEDED":
                raise RuntimeError(result["error"])
            return
        time.sleep(5)
    raise TimeoutError(job_id)


client.headers["Authorization"] = "Bearer " + post("auth/login", username="admin", password=os.environ["ADMIN"])["access_token"]
p = "projects/1/"
if probed_image := os.environ.get("PROBED_IMAGE_ID"):
    node = next(item for item in client.get("execution-nodes").raise_for_status().json()
                if item["id"] == int(os.environ["PROBED_NODE_ID"]))
    img = next(item for item in client.get(p + "os-images").raise_for_status().json() if item["id"] == int(probed_image))
    assert img["verified"] and img["verification"]["scope"] == "diagnostic" and img["verification"]["node_id"] == node["id"]
else:
    node = post("execution-nodes", name="offline-arm", endpoint="tcp://arm-lab:22200",
                relay_host="arm-lab", agent_token=os.environ["AGENT"])
    node = post(f"execution-nodes/{node['id']}/sync")
    img = post(p + "os-images", name="ubuntu-22.04-arm64", arch="aarch64", os_version="22.04.5",
               source="https://cloud-images.ubuntu.com/jammy/", license="Ubuntu cloud image",
               backend="tcg", path="jammy-server-cloudimg-arm64.img", format="qcow2", machine="virt-6.2",
               boot_mode="uefi", sha256=os.environ["ARM_SHA"])
    post(p+f"os-images/{img['id']}/verify", evidence_ref="artifacts/test-evidence/p0-04-arm64-tcg",
         checks={"boot": True, "ssh": True, "collector": True})
save("node", node)
assert node["capabilities"]["tcg_arches"] == ["arm64"] and not node["capabilities"]["kvm"]
assert any(f["fact_key"] == "cpu.arch" and f.get("value") == "aarch64" for f in report["facts"])
tpl = post(p+"sandbox-templates", name="arm-lab-2c2g", os_image_id=img["id"], backend="tcg",
           vcpu=2, memory_mb=2048, disk_gb=15, cpu_model="cortex-a72", network={"mode": "isolated"})
snap = client.post(p+"environment-reports/import", files={"file": ("arm.json", Path("/tmp/arm-report.json").read_bytes(), "application/json")},
                   data={"host_alias": "offline-arm"}).raise_for_status().json()
prod = post(p+"products", name="ARM offline application")
ver = post(p+f"products/{prod['id']}/versions", version="1.0")
checklist = post(p+f"product-versions/{ver['id']}/acceptance-checklists", items=[
    {"id": "http", "title": "诊断样例访问", "procedure": "打开实际 Guest 服务并写入一次，重新读取。",
     "expected": "HTTP 200 且持久化计数一致。"}])
contract = post(p+f"product-versions/{ver['id']}/contracts", rules=[
    {"id": "ARM-ARCH", "fact_key": "cpu.arch", "operator": "eq", "expected": "aarch64", "fidelity": "EXACT", "severity": "blocker"}])
post(p+f"contracts/{contract['id']}/publish")
app = Path("/tmp/arm-app.py").read_bytes()
session = post(p+"artifacts/upload-sessions", filename="app.py", size_bytes=len(app), sha256=hashlib.sha256(app).hexdigest())
base = p+f"artifacts/upload-sessions/{session['id']}"
client.put(base+"/chunks/0", content=app, headers={"Content-Type": "application/octet-stream"}).raise_for_status()
artifact = post(base+"/complete", product_version_id=ver["id"], kind="script", deployment_mode="native")
compat = post(p+"compatibility-runs", snapshot_id=snap["id"], contract_version_id=contract["id"],
              product_version_id=ver["id"], artifact_id=artifact["id"])
save("compat", compat)
plan = post(p+"reproduction-plans", run_id=compat["id"])
plan = post(p+f"reproduction-plans/{plan['id']}/confirm", note="TCG 仅用于受信样例功能诊断，未知项不作合格结论")
save("plan", plan)
assert plan["route"] == "L3" and plan["plan"]["backend"] == "tcg"
print("Start real ARM guest", flush=True)
created = post(p+"sandboxes", name="arm64-offline", template_id=tpl["id"], plan_id=plan["id"], ttl_hours=2)
sid = created["sandbox"]["id"]
url = p+f"sandboxes/{sid}"
try:
    wait(created["job_id"])
    box = client.get(url).raise_for_status().json()
    save("sandbox", box)
    assert box["repro_status"] == "DEGRADED", box["detail"]["reproduction"]
    assert box["state"] == "RUNNING" and box["backend"] == "tcg"
    actual = client.get(p+f"environment-snapshots/{box['detail']['guest_snapshot_id']}").raise_for_status().json()
    save("guest", actual)
    cmd = ("test $(uname -m) = aarch64 && sudo install -d -o vvp -g vvp /opt/vvp-app && "
           "sudo cp /opt/vvp-artifacts/app.py /opt/vvp-app/ && "
           "sudo systemd-run --unit=arm-check --uid=vvp /usr/bin/python3 /opt/vvp-app/app.py 18080 && "
           "for i in $(seq 1 60); do "
           "if curl --max-time 4 -fsS http://127.0.0.1:18080/ | grep -q 'Delivery check'; then exit 0; fi; "
           "sleep 2; done; sudo journalctl --no-pager -u arm-check -n 25; exit 1")
    recipe = post(p+f"product-versions/{ver['id']}/recipes", name="arm-smoke", mode="native",
                  spec={"observe_seconds":15, "steps": [{"name": "start-arm", "command": cmd}], "checks": [
                      {"type": "systemd", "name": "service", "service": "arm-check.service"},
                      {"type": "http", "name": "http", "url": "http://127.0.0.1:18080/", "status": 200}]})
    deployment = {"sandbox_id": sid, "artifact_id": artifact["id"], "recipe_id": recipe["id"], "plan_id": plan["id"]}
    if os.environ.get("REQUIRE_TCG_DIAGNOSTIC") == "1":
        formal = client.post(p+"deployment-runs", json={**deployment, "diagnostic_mode": False})
        assert formal.status_code == 409 and formal.json()["error_code"] == "TCG_DIAGNOSTIC_REQUIRED"
        save("tcg-submission-gate", {"status": formal.status_code, "code": formal.json()["error_code"]})
    run = post(p+"deployment-runs", **deployment, diagnostic_mode=True)
    wait(run["job_id"])
    detail = client.get(p+f"deployment-runs/{run['deployment_run']['id']}").raise_for_status().json()
    save("deployment", detail)
    assert detail["state"] == "SUCCEEDED"
    assert detail["checklist"]["id"] == checklist["id"] and detail["result"]["diagnostic_mode"] is True
    grant = post(url+"/preview-sessions", port=18080)
    target = grant["url"].replace("http://127.0.0.1:8089/", "http://gateway:8089/")
    with httpx.Client(timeout=40, trust_env=False) as preview:
        page = preview.get(target).raise_for_status()
        assert "Delivery check" in page.text
        count = preview.post(target+"requests").raise_for_status().json()["count"]
        assert count > 0 and preview.get(target+"requests").json()["count"] == count
        client.delete(p+f"preview-sessions/{grant['id']}").raise_for_status()
        assert preview.get(target).status_code == 403
        save("preview", {"http": page.status_code, "count": count, "revoked": 403})
    run_path = p + f"deployment-runs/{detail['id']}"
    observed = post(run_path + "/acceptance", items=[{"item": "http", "status": "PASS", "note": f"HTTP 200，实际 Guest 保存计数 {count}。"}])
    assert observed["coverage"]["completed_count"] == observed["coverage"]["required_count"] == 1
    rejected = client.post(run_path + "/acceptance", json={"sign": True})
    assert rejected.status_code == 409 and rejected.json()["error_code"] == "ACCEPTANCE_NOT_SIGNABLE"
    archived = post(run_path + "/reports")
    assert archived["verdict"] == "INCOMPLETE"
    save("report-gate", {"signature_status": rejected.status_code, "signature_code": rejected.json()["error_code"],
                         "completed": 1, "report_id": archived["report_id"], "verdict": archived["verdict"], "sha256": archived["sha256"]})
    checks = {"create_running": box["state"] == "RUNNING", "reproduction": box["repro_status"] == "DEGRADED",
              "diagnostic_cannot_sign_or_pass": rejected.status_code == 409 and archived["verdict"] == "INCOMPLETE",
              "http": page.status_code == 200, "write": count > 0}
    for action, state in (("stop", "STOPPED"), ("start", "RUNNING"), ("reset", "RUNNING")):
        wait(post(url+"/"+action)["job_id"])
        row = client.get(url).raise_for_status().json()
        save(action, row)
        checks["stopped" if action == "stop" else action+"_running"] = row["state"] == state
        if state == "RUNNING":
            checks[action+"_ssh"] = client.get(url+"/files", params={"path":"/tmp"}).status_code == 200
finally:
    wait(client.delete(url).raise_for_status().json()["job_id"])
    cleanup = client.get(url).raise_for_status().json()
    save("cleanup", {"state": cleanup["state"], "cleanup": cleanup["cleanup_status"]})
    assert cleanup["state"] == "DELETED" and cleanup["cleanup_status"] == "DONE"
checks["deleted_clean"] = cleanup["state"] == "DELETED" and cleanup["cleanup_status"] == "DONE"
assert all(checks.values())
save("result", {"status": "PASS", "checks": checks, "scope": "trusted sample, diagnostic only", "reproduction": box["repro_status"]})
