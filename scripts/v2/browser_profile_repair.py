"""Measure approved startup correction and its lifetime cap in an isolated KVM Guest."""
import hashlib
import json
import re
import subprocess

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post

FACT = "param.sysctl.vm.swappiness"
DRIFT = """
import sys
from app.db import SessionLocal
from app.models import Sandbox
from app.sandbox.service import _ssh_connector
sandbox_id, project_id, value = map(int, sys.argv[1:])
assert value in (52, 64)
with SessionLocal() as session:
    box = session.get(Sandbox, sandbox_id)
    assert box.project_id == project_id and box.name == 'approved-profile-repair-test' and box.state == 'RUNNING'
    assert box.network_config['mode'] == 'isolated'
    connector = _ssh_connector(session, box)
try:
    result = connector.exec(f"printf 'vm.swappiness={value}\\n' | sudo -n tee /etc/sysctl.d/90-vvp-system-profile.conf >/dev/null "
                            f"&& sudo -n sysctl -w vm.swappiness={value} >/dev/null && sysctl -n vm.swappiness", timeout=30)
    assert result.exit_code == 0, result.stderr
    print(result.stdout.strip())
finally:
    connector.close()
"""
RECAPTURE = """
import json, sys
from app.db import SessionLocal
from app.models import Sandbox
from app.sandbox.service import collect_guest_facts
sandbox_id, project_id = map(int, sys.argv[1:])
with SessionLocal() as session:
    box = session.get(Sandbox, sandbox_id)
    assert box.project_id == project_id and box.name == 'approved-profile-repair-test' and box.state == 'RUNNING'
    assert box.network_config['mode'] == 'isolated'
print(json.dumps(collect_guest_facts(sandbox_id)))
"""


def configure_template(page, scope, image):
    page.goto(f"{BASE}/{scope}admin")
    page.get_by_role("button", name="环境模板", exact=True).click()
    page.get_by_label("模板名称", exact=True).fill("一次自动校正模板")
    page.get_by_label("模板系统镜像", exact=True).select_option(str(image))
    page.get_by_text("Guest 系统参数与数据盘", exact=True).click()
    option = page.get_by_role("combobox", name="启动后自动校正", exact=True)
    expect(option).to_be_disabled()
    page.get_by_label("Guest vm.swappiness", exact=True).fill("33")
    option.select_option("1")
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/sandbox-templates")) as added:
        page.get_by_role("button", name="创建模板", exact=True).click()
    assert added.value.status == 201
    created = added.value.json()
    assert created["init"]["system_profile"] == {"version": 1, "vm_swappiness": 33, "startup_repairs": 1}
    return created["id"]


def restart(client, endpoint):
    for action in ("stop", "start"):
        job = post(client, f"{endpoint}/{action}")["job_id"]
        assert wait_job(client, job, timeout=240)["status"] == "SUCCEEDED"
    return client.get(endpoint).raise_for_status().json()


def set_drift(project, guest, value):
    measured = subprocess.check_output(["docker", "exec", "vvpv2recovery-backend-1", "python", "-c", DRIFT,
                                       str(guest), str(project), str(value)], cwd=ROOT, timeout=60, text=True).strip()
    assert measured == str(value)


def measure(box):
    config = box["environment_config"]
    return config, next(item["measured"] for item in config["items"] if item["key"] == FACT)


def exercise(client, page, scope, image, snapshot, version, contract, evidence):
    project = int(scope.split("/")[1])
    raw = f"{scope}environment-snapshots/{snapshot}/raw"
    frozen = hashlib.sha256(client.get(raw).raise_for_status().content).hexdigest()
    template = configure_template(page, scope, image)
    app = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
    recipe = post(client, f"{scope}product-versions/{version}/recipes", name="启动前实测门禁验证", mode="native",
                  spec={"steps": [{"name": "启动样例", "command": LAUNCH}],
                        "checks": [{"name": "实际 HTTP", "type": "http", "url": "http://127.0.0.1:18080/"}]})["id"]
    precheck = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                    contract_version_id=contract, artifact_id=app)
    plan = post(client, scope + "reproduction-plans", run_id=precheck["id"])
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="批准测试 Guest 的限次内存参数校正")
    launch = post(client, scope + "sandboxes", template_id=template, plan_id=plan["id"], name="approved-profile-repair-test", ttl_hours=1)
    guest = launch["sandbox"]["id"]
    endpoint = f"{scope}sandboxes/{guest}"
    evidence.update(project=project, guest=guest, template=template, plan=plan["id"], source_snapshot=snapshot)
    try:
        assert wait_job(client, launch["job_id"], timeout=240)["status"] == "SUCCEEDED"
        initial, value = measure(restart(client, endpoint))
        assert initial["status"] == "APPLIED" and value == "33" and initial["system_profile_repairs"] == []
        evidence["unchanged_start_kept_budget"] = True

        set_drift(project, guest, 52)
        corrected, value = measure(restart(client, endpoint))
        assert corrected["status"] == "APPLIED" and value == "33"
        repair, = corrected["system_profile_repairs"]
        assert repair["state"] == "SUCCEEDED" and repair["attempt"] == 1
        assert repair["before"][0]["measured"] == "52" and repair["items"][0]["measured"] == "33"
        page.goto(f"{BASE}/{endpoint}?panel=diff")
        page.get_by_text("启动校正记录（1）", exact=True).click()
        expect(page.get_by_text(re.compile(r"52\s*→\s*33"))).to_be_visible()
        no_overflow(page)
        evidence["corrected"] = {"operation": repair["id"], "before": "52", "after": value,
                                 "image": screenshot(page, "1440x900", "profile-repair-applied")}

        set_drift(project, guest, 64)
        queued = post(client, scope + "deployment-runs", sandbox_id=guest, plan_id=plan["id"], contract_version_id=contract,
                      artifact_id=app, recipe_id=recipe, diagnostic_mode=False)
        denied = wait_job(client, queued["job_id"], timeout=150)
        run_id = queued["deployment_run"]["id"]
        run = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
        assert denied["status"] == "FAILED" and denied["error"]["error_code"] == "ENVIRONMENT_CONFIG_FAILED", denied["error"]
        assert run["state"] == "FAILED" and run["steps"] == []
        evidence["deployment_rechecked_and_blocked"] = {"job": queued["job_id"], "run": run_id,
                                                       "error": denied["error"]["error_code"], "steps": 0}
        latest = restart(client, endpoint)
        blocked, value = measure(latest)
        assert blocked["status"] == "FAILED" and latest["repro_status"] == "BLOCKED" and value == "64"
        assert blocked["system_profile_repairs"] == [repair]
        page.reload()
        config = page.locator(".guest-configuration")
        expect(config.get_by_text("64", exact=True)).to_be_visible()
        expect(config.get_by_text("不一致", exact=True)).to_be_visible()
        evidence["budget_exhausted"] = {"actual": value, "reproduction": latest["repro_status"],
                                        "image": screenshot(page, "1440x900", "profile-repair-budget-exhausted")}
        fresh = json.loads(subprocess.check_output(["docker", "exec", "vvpv2recovery-backend-1", "python", "-c", RECAPTURE,
                                                    str(guest), str(project)], cwd=ROOT, timeout=90, text=True))
        checked = client.get(endpoint).raise_for_status().json()
        assert fresh["status"] == checked["repro_status"] == "BLOCKED" and fresh["comparison_status"] != "BLOCKED"
        assert checked["environment_config"]["status"] == "FAILED"
        evidence["standalone_recapture"] = {"snapshot": fresh["snapshot_id"], "comparison": fresh["comparison_status"],
                                          "reproduction": fresh["status"], "required_config": "FAILED"}
        assert hashlib.sha256(client.get(raw).raise_for_status().content).hexdigest() == frozen
        evidence["snapshot_unchanged_sha256"] = frozen
    finally:
        removed = client.delete(endpoint).raise_for_status().json()
        assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
        evidence["cleaned"] = guest


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
            evidence["image_probe"] = probe
            try:
                template_info = client.get(scope + "sandbox-templates").raise_for_status().json()
                image = next(row["os_image_id"] for row in template_info if row["id"] == template)
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    login(page, credentials["admin"], "1440x900", project_id=int(scope.split("/")[1]))
                    exercise(client, page, scope, image, snapshot, version, contract, evidence)
                    browser.close()
                evidence["status"] = "PASS"
            finally:
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        (EVIDENCE / "browser-profile-repair.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                                             encoding="utf8")
    print("PASS approved profile correction, lifetime cap, real Guest measurements and cleanup")


if __name__ == "__main__":
    main()
