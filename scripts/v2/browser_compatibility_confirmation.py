"""Write-path probe for the compatibility history candidate in the isolated lab."""
import json
import re
import uuid

import httpx
from browser_validation_context import ARM_REPORT
from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot
from managed_deployment import STAGE, artifact, post
from playwright.sync_api import expect, sync_playwright

assert BASE == "http://127.0.0.1:18188"
secret = json.loads(STAGE.read_text(encoding="utf8"))["admin"]
evidence = {"status": "INCOMPLETE"}
with httpx.Client(base_url=BASE + "/api/v1/", trust_env=False, timeout=30) as client:
    account = post(client, "auth/login", username="admin", password=secret)
    client.headers["Authorization"] = "Bearer " + account["access_token"]
    project = post(client, "projects", key="compat-history-" + uuid.uuid4().hex[:12], name="历史计划确认实测")["id"]
    scope = f"projects/{project}/"
    evidence["project"] = project
    try:
        with ARM_REPORT.open("rb") as report:
            snapshot = client.post(scope + "environment-reports/import", files={"file": (ARM_REPORT.name, report, "application/json")},
                                   data={"host_alias": "isolated-real-arm64"}).raise_for_status().json()["id"]
        product = post(client, scope + "products", name="真实制品确认测试")["id"]
        version = post(client, f"{scope}products/{product}/versions", version="1.0.0")["id"]
        binary = artifact(client, scope, version, "binary", "native", ROOT / "artifacts/bin/vvp-collector-linux-arm64")
        contract = post(client, f"{scope}product-versions/{version}/contracts", rules=[{
            "id": "require-arm64", "fact_key": "cpu.arch", "operator": "eq", "expected": "aarch64", "severity": "blocker",
        }])["id"]
        post(client, f"{scope}contracts/{contract}/publish")
        check = post(client, scope + "compatibility-runs", snapshot_id=snapshot, artifact_id=binary,
                     product_version_id=version, contract_version_id=contract)
        assert check["summary"]["conclusion"] == "PASS"
        plan = post(client, scope + "reproduction-plans", run_id=check["id"])
        assert plan["state"] == "DRAFT_MANUAL_REVIEW" and plan["plan"]["blocking_reasons"]
        plan_id = plan["id"]
        note = "已核对真实 ARM64 快照及制品，继续保留镜像或执行条件的阻断。"
        with sync_playwright() as automation, automation.chromium.launch(channel="chrome") as browser:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, secret, "1440x900", project_id=project)
            page.goto(f"{BASE}/{scope}compatibility?tab=plans&number={plan_id}")
            page.get_by_placeholder("确认说明（必填）").fill(note)
            page.get_by_role("button", name="确认计划", exact=True).click()
            dialog = page.get_by_role("dialog", name="确认复现计划", exact=True)
            with page.expect_response(re.compile(rf"/reproduction-plans/{plan_id}/confirm$")) as response:
                dialog.get_by_role("button", name="确认计划", exact=True).click()
            confirmation_status = response.value.status
            assert confirmation_status == 200
            expect(page.get_by_role("status").filter(has_text=f"计划 #{plan_id} 已确认")).to_be_visible()
            page.reload()
            table = page.get_by_role("region", name="复现计划历史", exact=True)
            expect(table).to_contain_text(note)
            expect(table).to_contain_text("已确认")
            shot = screenshot(page, "1440x900", "persisted-confirmation")
        actual = client.get(f"{scope}reproduction-plans/{plan_id}").raise_for_status().json()
        assert actual["state"] == "CONFIRMED" and actual["confirm_note"] == note
        assert actual["plan"]["blocking_reasons"] == plan["plan"]["blocking_reasons"]
        assert client.get(f"{scope}compatibility-runs/{check['id']}").raise_for_status().json()["summary"]["conclusion"] == "PASS"
        evidence.update(plan=plan_id, run=check["id"], snapshot=snapshot, artifact=binary, http=confirmation_status,
                        stored_state=actual["state"], preserved_blocking=actual["plan"]["blocking_reasons"], screenshot=shot)
    finally:
        client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["archived"] = True
evidence["status"] = "PASS"
EVIDENCE.mkdir(parents=True, exist_ok=True)
(EVIDENCE / "isolated-compatibility-plan-confirmation.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
