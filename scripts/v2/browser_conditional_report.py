"""Archive a signed engineering sample with observed, noncritical Guest drift."""

import hashlib
import json
import os

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from browser_reproduction_revision import prepare_plan
from guest_profile import wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post


def provision(client, scope, template, snapshot, version, contract):
    package = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
    recipe = post(client, f"{scope}product-versions/{version}/recipes", name="工程样例报告漂移复测", mode="native", spec={
        "steps": [{"name": "启动真实服务并更改 Guest 时区", "command": LAUNCH + "; sudo timedatectl set-timezone Etc/GMT+3"}],
        "checks": [{"name": "真实原生 HTTP", "type": "http", "url": "http://127.0.0.1:18080/"}],
    })
    checklist = post(client, f"{scope}product-versions/{version}/acceptance-checklists", items=[
        {"id": "page", "title": "应用页面", "procedure": "通过受控预览打开 Guest 应用。", "expected": "实际页面显示 Delivery check。"},
        {"id": "persist", "title": "刷新后保留写入", "procedure": "写入一次，再刷新页面并留存实测截图。",
         "expected": "写入计数刷新前后都为 1。", "evidence_required": True},
    ])
    _, owner, plan = prepare_plan(client, scope, {
        "snapshot_id": snapshot, "product_version_id": version, "contract_version_id": contract,
        "artifact_id": package, "recipe_id": recipe["id"],
    }, "真实报告的条件通过")
    plan = post(client, f"{scope}reproduction-plans/{plan['id']}/revise",
                node_id=plan["plan"]["selected_node_id"], template_id=template, **owner)
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="隔离工程样例复测", **owner)
    guest = post(client, scope + "sandboxes", name="conditional-report-evidence", template_id=template, plan_id=plan["id"], ttl_hours=1, **owner)
    return guest, {"artifact_id": package, "recipe_id": recipe["id"], "plan_id": plan["id"],
                   "contract_version_id": contract, "checklist_id": checklist["id"], "diagnostic_mode": False, **owner}


def collect_browser_evidence(page, client, scope, guest, version):
    preview = post(client, f"{scope}sandboxes/{guest}/preview-sessions", port=18080, ttl_seconds=120)
    try:
        app = page.context.new_page()
        try:
            assert app.goto(preview["url"]).status == 200
            expect(app.get_by_role("heading", name="Delivery check", exact=True)).to_be_visible()
            value = app.locator("output")
            expect(value).to_have_text("0")
            app.get_by_role("button", name="Record a request").click()
            expect(value).to_have_text("1")
            assert app.reload().status == 200
            expect(value).to_have_text("1")
            image = EVIDENCE / f"conditional-guest-{guest}.png"
            app.screenshot(path=image)
        finally:
            app.close()
    finally:
        client.delete(f"{scope}preview-sessions/{preview['id']}").raise_for_status()
    return artifact(client, scope, version, "", "", image), hashlib.sha256(image.read_bytes()).hexdigest()


def verify_report(page, client, scope, path, evidence_id, evidence_hash, evidence):
    manual = path + "/acceptance"
    post(client, manual, items=[{"item": "page", "status": "PASS", "note": "已通过实际受控预览访问 Guest 应用。"}])
    missing = client.post(manual, json={"sign": True})
    assert missing.status_code == 422 and "persist" in missing.json()["details"]["missing"]
    unsigned = post(client, path + "/reports")
    assert unsigned["verdict"] == "INCOMPLETE"
    signature = post(client, manual, sign=True, items=[
        {"item": "persist", "status": "PASS", "note": "仅签隔离工程样例。实际写入一次，刷新后的计数仍为 1。", "evidence_artifact_id": evidence_id},
    ])
    assert signature["signed_at"] and signature["coverage"]["completed_count"] == 2
    issued = post(client, path + "/reports")
    report_id = issued["report_id"]
    archive = client.get(f"{scope}reports/{report_id}").raise_for_status().json()
    assert issued["verdict"] == archive["verdict"] == "CONDITIONAL"
    assert issued["version"] == unsigned["version"] + 1
    assert any(row["evidence_sha256"] == evidence_hash for row in archive["content"]["acceptance"])
    previous = client.get(f"{scope}reports/{unsigned['report_id']}").raise_for_status().json()
    assert previous["sha256"] == unsigned["sha256"] and previous["verdict"] == "INCOMPLETE"
    page.goto(f"{BASE}/{scope}reports?report={report_id}")
    expect(page.get_by_role("region", name="归档信息").get_by_text("有条件通过", exact=True)).to_be_visible()
    expect(page.get_by_text("param.timezone", exact=True)).to_be_visible()
    differences = page.get_by_role("region", name="报告复现差异")
    expect(differences.get_by_text("有差异", exact=True).first).to_be_visible()
    expect(page.get_by_role("region", name="各阶段验证结论").get_by_text("通过 1 · 失败 0 · 跳过 0 · 未知 0", exact=True)).to_be_visible()
    no_overflow(page)
    with page.expect_download() as received:
        page.get_by_role("button", name="下载 HTML", exact=True).click()
    raw = received.value.path().read_bytes()
    assert evidence_hash.encode() in raw
    assert hashlib.sha256(raw).hexdigest() == issued["sha256"]
    (EVIDENCE / "conditional-report.html").write_bytes(raw)
    evidence.update(unsigned=unsigned, conditional=issued, signature_scope="isolated engineering sample",
                    evidence_id=evidence_id, evidence_sha256=evidence_hash,
                    screenshot=screenshot(page, "1440x900", "report-conditional"))


def main():
    assert os.environ.get("VVP_V2_ISOLATED") == "1"
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    scope = None
    guest_id = None
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=80, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            try:
                scope, template, snapshot, version, contract, probe = create_assets(client, settings)
                project = int(scope.split("/")[1])
                evidence.update(project=project, image_probe=probe)
                guest, payload = provision(client, scope, template, snapshot, version, contract)
                guest_id = guest["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, guest["job_id"], timeout=240)["status"] == "SUCCEEDED"
                measured = client.get(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                assert measured["detail"]["image_probe"]["method"] == "agent_boot"
                started = post(client, scope + "deployment-runs", sandbox_id=guest_id, **payload)
                run = started["deployment_run"]["id"]
                path = f"{scope}deployment-runs/{run}"
                assert wait_job(client, started["job_id"], timeout=240)["status"] == "SUCCEEDED"
                deploy = client.get(path).raise_for_status().json()
                changes = deploy["drift"]["unexpected"]
                assert deploy["state"] == "SUCCEEDED" and deploy["check_runs"][0]["summary"]["passed"] == 1
                assert len(changes) == 1 and changes[0]["fact_key"] == "param.timezone" and changes[0]["after"] == "Etc/GMT+3"
                evidence.update(run=run, drift=changes[0], deployed_job=started["job_id"])
                with sync_playwright() as automation, automation.chromium.launch(channel="chrome") as browser:
                    context = browser.new_context(viewport={"width": 1440, "height": 900})
                    page = context.new_page()
                    login(page, settings["admin"], "1440x900", project_id=project)
                    proof, digest = collect_browser_evidence(page, client, scope, guest_id, version)
                    verify_report(page, client, scope, path, proof, digest, evidence)
            finally:
                if guest_id:
                    deletion = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    assert wait_job(client, deletion["job_id"], timeout=210)["status"] == "SUCCEEDED"
                    evidence["cleanup"] = "DONE"
                if scope:
                    client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
                    evidence["project_archived"] = True
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-conditional-report.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS signed engineering sample preserved CONDITIONAL after observed Guest drift")


if __name__ == "__main__":
    main()
