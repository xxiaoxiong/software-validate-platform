"""Write-path probe for the compatibility history candidate in the isolated lab."""
import json
import re
import secrets
import uuid

import httpx
from browser_validation_context import ARM_REPORT
from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot
from managed_deployment import STAGE, artifact, post
from playwright.sync_api import expect, sync_playwright


def verify_read_only_plan(client, browser, scope, plan_id):
    username = f"plans-viewer-{uuid.uuid4().hex[:12]}"
    password = secrets.token_urlsafe(24)
    viewer = post(client, "users", username=username, password=password, role="viewer")["id"]
    membership = False
    try:
        post(client, scope + "members", user_id=viewer, role="viewer")
        membership = True
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        try:
            page.goto(f"{BASE}/{scope}compatibility?tab=plans&number={plan_id}")
            page.get_by_label("用户名", exact=True).fill(username)
            page.get_by_label("密码", exact=True).fill(password)
            page.get_by_role("button", name="登录", exact=True).click()
            history = page.get_by_role("region", name="复现计划历史", exact=True)
            expect(history.get_by_role("button", name=f"复制计划编号 {plan_id}", exact=True)).to_be_visible()
            expect(history).to_contain_text("待具备权限的成员确认")
            expect(history.get_by_role("button", name="确认计划", exact=True)).to_have_count(0)
        finally:
            page.close()
        with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as member:
            authenticated = post(member, "auth/login", username=username, password=password)
            member.headers["Authorization"] = "Bearer " + authenticated["access_token"]
            path = f"{scope}reproduction-plans/{plan_id}/confirm"
            assert member.post(path, json={"note": "仅验证项目查看者权限"}).status_code == 403
    finally:
        if membership:
            client.delete(scope + f"members/{viewer}").raise_for_status()
        client.patch(f"users/{viewer}", json={"is_active": False}).raise_for_status()
    return 403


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
        previous_id = plan["id"]
        plan = post(client, f"{scope}reproduction-plans/{previous_id}/revise", reason="核对计划历史权限与当前版本")
        assert plan["plan"]["supersedes_plan_id"] == previous_id
        plan_id = plan["id"]
        note = "已核对真实 ARM64 快照及制品，继续保留镜像或执行条件的阻断。"
        with sync_playwright() as automation, automation.chromium.launch(channel="chrome") as browser:
            evidence["viewer_confirmation_status"] = verify_read_only_plan(client, browser, scope, plan_id)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            login(page, secret, "1440x900", project_id=project)
            page.goto(f"{BASE}/{scope}compatibility?tab=plans&number={previous_id}")
            page.get_by_label("计划状态", exact=True).select_option("SUPERSEDED")
            old = page.get_by_role("region", name="复现计划历史", exact=True)
            expect(old.get_by_role("button", name=f"复制计划编号 {previous_id}", exact=True)).to_be_visible()
            expect(old).to_contain_text("已替换")
            expect(old.get_by_role("button", name="确认计划", exact=True)).to_have_count(0)
            expect(old.get_by_placeholder("确认说明（必填）")).to_have_count(0)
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
        superseded = client.get(f"{scope}reproduction-plans", params={"state": "SUPERSEDED"}).raise_for_status().json()
        assert superseded["total"] == 1 and superseded["items"][0]["id"] == previous_id
        assert actual["plan"]["blocking_reasons"] == plan["plan"]["blocking_reasons"]
        assert client.get(f"{scope}compatibility-runs/{check['id']}").raise_for_status().json()["summary"]["conclusion"] == "PASS"
        evidence.update(plan=plan_id, superseded_plan=previous_id, run=check["id"], snapshot=snapshot, artifact=binary, http=confirmation_status,
                        stored_state=actual["state"], preserved_blocking=actual["plan"]["blocking_reasons"], screenshot=shot)
    finally:
        client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["archived"] = True
evidence["status"] = "PASS"
EVIDENCE.mkdir(parents=True, exist_ok=True)
(EVIDENCE / "isolated-compatibility-plan-confirmation.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
