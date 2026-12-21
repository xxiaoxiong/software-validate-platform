"""Read prioritized rule evidence from real customer snapshots and published contracts."""
import json
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post


def create_case(client, scope, binding, label, rules, verdict):
    version = binding["product_version_id"]
    contract = post(client, f"{scope}product-versions/{version}/contracts", rules=rules)
    post(client, f"{scope}contracts/{contract['id']}/publish")
    task = post(client, scope + "validation-tasks", title=label, request_key=uuid.uuid4().hex)
    created = post(client, f"{scope}validation-tasks/{task['id']}/attempts", **binding, revision=0,
                   contract_version_id=contract["id"], request_key=uuid.uuid4().hex)
    outcome = post(client, scope + "compatibility-runs", **{key: val for key, val in binding.items() if key != "recipe_id"},
                   contract_version_id=contract["id"], validation_attempt_id=created["id"])
    assert outcome["summary"]["conclusion"] == verdict
    return {"task": task["id"], "attempt": created["id"], "run": outcome["id"], "conclusion": verdict}


def inspect(page, scope, cases, evidence):
    urls = {key: f"{BASE}/{scope}wizard/{case['task']}" for key, case in cases.items()}
    page.goto(urls["BLOCKED"])
    panel = page.get_by_role("region", name="预检结果", exact=True)
    filters = panel.get_by_role("navigation", name="预检规则筛选")
    rules = panel.get_by_role("region", name="规则列表")
    expect(filters.get_by_role("button", name="阻断 1", exact=True)).to_have_attribute("aria-pressed", "true")
    crucial = rules.get_by_role("article").filter(has_text="交付架构要求")
    expect(crucial).to_contain_text("aarch64")
    expect(crucial).to_contain_text("x86_64")
    expect(rules.get_by_role("article")).to_have_count(1)
    expect(page.get_by_role("button", name="下一步：生成复现计划", exact=True)).to_be_disabled()
    crucial.get_by_text("依据与处理", exact=True).click()
    for text in ("cpu.arch", "采集来源", "判定器", "使用目标架构的正式交付包"):
        expect(crucial).to_contain_text(text)
    no_overflow(page)
    evidence["desktop"] = screenshot(page, "1440x900", "precheck-blocker-evidence")

    filters.get_by_role("button", name=re.compile(r"^未验证 \d+")).click()
    expect(rules.get_by_role("article").filter(has_text="Docker 版本待复采")).to_be_visible()
    filters.get_by_role("button", name=re.compile(r"^风险与告警 \d+")).click()
    expect(rules.get_by_role("article").filter(has_text="附加架构要求")).to_be_visible()
    filters.get_by_role("button", name=re.compile(r"^通过 \d+")).click()
    expect(rules.get_by_role("article").filter(has_text="已确认架构")).to_be_visible()
    filters.get_by_role("button", name=re.compile(r"^不适用 \d+")).click()
    expect(rules.get_by_role("article").filter(has_text="仅 ARM64 启用")).to_be_visible()

    page.set_viewport_size({"width": 412, "height": 840})
    page.goto(urls["UNVERIFIED"])
    expect(filters.get_by_role("button", name=re.compile(r"^未验证 \d+")).first).to_have_attribute("aria-pressed", "true")
    expect(rules.get_by_role("article").filter(has_text="Docker 版本待复采")).to_be_visible()
    no_overflow(page)
    evidence["mobile"] = screenshot(page, "412x840", "precheck-unknown-evidence")
    page.get_by_role("button", name="下一步：生成复现计划", exact=True).click()
    with page.expect_response(re.compile(r"/reproduction-plans$")) as planned:
        page.get_by_role("button", name="生成复现计划", exact=True).click()
    plan = planned.value.json()
    assert planned.value.status == 201 and plan["state"] == "DRAFT_MANUAL_REVIEW", plan.get("state")
    assert "docker-uncertain" in plan["plan"]["blocking_reasons"]
    evidence["manual_plan"] = {"id": plan["id"], "state": plan["state"]}

    page.set_viewport_size({"width": 1280, "height": 720})
    page.goto(urls["PASS_WITH_RISK"])
    expect(filters.get_by_role("button", name=re.compile(r"^风险与告警 \d+")).first).to_have_attribute("aria-pressed", "true")
    expect(panel.get_by_text("通过，有风险", exact=True)).to_be_visible()
    no_overflow(page)
    evidence["warning"] = screenshot(page, "1280x720", "precheck-warning")


def verify_diagnostic(client, page, scope, template, binding, contract, unknown, evidence):
    plan_id = evidence["manual_plan"]["id"]
    attempt = {"validation_attempt_id": unknown["attempt"]}
    endpoint = f"{scope}reproduction-plans/{plan_id}/confirm"
    denied = client.post(endpoint, json={**attempt, "note": ""})
    assert denied.status_code == 409 and denied.json()["error_code"] == "PLAN_BLOCKING_REQUIRES_ACK"
    post(client, endpoint, **attempt, note="已核对缺少客户 Docker 版本。仅执行独立样例诊断。")
    evidence["unknown_requires_review_note"] = True
    created = post(client, scope + "sandboxes", **attempt, name="precheck-diagnostic", plan_id=plan_id, template_id=template, ttl_hours=1)
    guest = created["sandbox"]["id"]
    try:
        assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
        formal = client.post(scope + "deployment-runs", json={
            **attempt, "sandbox_id": guest, "plan_id": plan_id, "contract_version_id": contract,
            "artifact_id": binding["artifact_id"], "recipe_id": binding["recipe_id"], "diagnostic_mode": False,
        })
        assert formal.status_code == 409 and formal.json()["error_code"] == "PRECHECK_BLOCKED"
        page.goto(f"{BASE}/{scope}wizard/{unknown['task']}")
        page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name=re.compile(r"创建沙箱$")).click()
        page.get_by_role("button", name="下一步：执行部署", exact=True).click()
        expect(page.get_by_role("heading", name="正式部署受限", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="执行部署", exact=True)).to_have_count(0)
        trigger = page.get_by_role("button", name="仅运行诊断", exact=True)
        trigger.click()
        confirmation = page.get_by_role("dialog", name="确认诊断运行", exact=True)
        expect(confirmation.get_by_text(re.compile("无法提交正式签验"))).to_be_visible()
        evidence["diagnostic_confirmation"] = screenshot(page, "1280x720", "diagnostic-confirmation")
        page.keyboard.press("Escape")
        expect(confirmation).not_to_be_visible()
        expect(trigger).to_be_focused()
        trigger.click()
        with page.expect_response(re.compile(r"/deployment-runs$")) as deployment:
            confirmation.get_by_role("button", name="确认并运行", exact=True).click()
        assert deployment.value.status == 202
        active = deployment.value.json()
        run_id = active["deployment_run"]["id"]
        assert wait_job(client, active["job_id"], timeout=240)["status"] == "SUCCEEDED"
        run = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()
        assert run["result"]["diagnostic_mode"] is True and run["result"]["checks_summary"]["passed"] == 1
        report = post(client, f"{scope}deployment-runs/{run_id}/reports")
        assert report["verdict"] == "INCOMPLETE"
        evidence["diagnostic"] = {"sandbox": guest, "deployment": run_id, "report": report["report_id"],
                                  "verdict": report["verdict"], "formal_denial": formal.json()["error_code"]}
    finally:
        removal = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
        assert wait_job(client, removal["job_id"], timeout=210)["status"] == "SUCCEEDED"
        evidence["cleaned"] = guest


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    document = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=90, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            scope, template, snapshot, version, _, probe = create_assets(client, credentials)
            try:
                installed = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
                recipe = post(client, f"{scope}product-versions/{version}/recipes", name="预检制品准备", mode="native",
                              spec={"steps": [{"name": "启动样例服务", "command": LAUNCH}],
                                    "checks": [{"name": "实际 HTTP", "type": "http", "url": "http://127.0.0.1:18080/"}]})
                binding = {"snapshot_id": snapshot, "product_version_id": version, "artifact_id": installed, "recipe_id": recipe["id"]}
                architecture = {"fact_key": "cpu.arch", "operator": "eq", "fidelity": "EXACT"}
                good = {**architecture, "id": "arch-pass", "title": "已确认架构", "expected": "x86_64", "severity": "blocker"}
                bad = {**architecture, "id": "arch-block", "title": "交付架构要求", "expected": "aarch64", "severity": "blocker",
                       "remediation": "使用目标架构的正式交付包"}
                warn = {**architecture, "id": "arch-warning", "title": "附加架构要求", "expected": "aarch64", "severity": "warn"}
                unknown = {"id": "docker-uncertain", "title": "Docker 版本待复采", "fact_key": "container.docker.version",
                           "operator": "version_eq", "expected": "27.5.1", "severity": "blocker"}
                irrelevant = {"id": "only-arm64", "title": "仅 ARM64 启用", "fact_key": "os.id", "operator": "exists",
                              "condition": {"fact_key": "cpu.arch", "operator": "eq", "expected": "aarch64"}}
                specifications = {"BLOCKED": [good, bad, warn, unknown, irrelevant],
                                  "UNVERIFIED": [good, unknown], "PASS_WITH_RISK": [good, warn]}
                cases = {conclusion: create_case(client, scope, binding, f"预检规则判定 {conclusion}", rules, conclusion)
                         for conclusion, rules in specifications.items()}
                denied = client.post(scope + "reproduction-plans", json={"run_id": cases["BLOCKED"]["run"],
                                                                        "validation_attempt_id": cases["BLOCKED"]["attempt"]})
                assert denied.status_code == 409 and denied.json()["error_code"] == "BLOCKED_BY_PRECHECK"
                project = int(scope.split("/")[1])
                document.update(project=project, snapshot=snapshot, image_probe=probe, cases=cases, plan_denial=denied.json()["error_code"])
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    login(page, credentials["admin"], "1440x900", project_id=project)
                    inspect(page, scope, cases, document)
                    unknown_case = cases["UNVERIFIED"]
                    contract_id = client.get(f"{scope}compatibility-runs/{unknown_case['run']}").raise_for_status().json()["contract_version_id"]
                    verify_diagnostic(client, page, scope, template, binding, contract_id, unknown_case, document)
                    browser.close()
                document["status"] = "PASS"
            finally:
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        (EVIDENCE / "browser-precheck-evidence.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS blockers, missing facts and risk presentation, rule provenance, responsive layout and plan gating")


if __name__ == "__main__":
    main()
