"""Verify real PASS, FAIL, SKIP, and UNKNOWN rounds without repeating installation."""
import copy
import json
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post

CONDITION = "/opt/vvp-check-condition/marker"
INAPPLICABLE = "/opt/vvp-check-optional-not-present"


def publish_recipe(page, client, scope, version):
    product = client.get(scope + "products").raise_for_status().json()[0]["id"]
    page.goto(f"{BASE}/{scope}products/{product}")
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署配方", exact=True).click()
    page.get_by_role("button", name="新建配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方")
    editor.get_by_label("配方名称", exact=True).fill("自动检查结果与环境漂移实测")
    editor.get_by_label("稳定性复测间隔（秒）").fill("8")
    step = editor.get_by_role("group", name="步骤 1", exact=True)
    step.get_by_label("步骤名称").fill("安装原生样例并记录环境变化")
    step.get_by_label("Guest 命令").fill(
        LAUNCH + "; sudo install -d -m 0700 /opt/vvp-check-condition; "
        f"sudo touch {CONDITION}; sudo timedatectl set-timezone Etc/GMT+3"
    )
    for index, (name, port, condition) in enumerate((
        ("主服务 HTTP", 18080, ""),
        ("补充服务 HTTP", 18777, ""),
        ("未安装附加模块", 18080, INAPPLICABLE),
        ("权限待核对模块", 18080, CONDITION),
    ), start=1):
        editor.get_by_role("button", name="添加检查", exact=True).click()
        item = editor.get_by_role("group", name=f"检查 {index}", exact=True)
        item.get_by_label("检查名称").fill(name)
        item.get_by_label("Guest 可访问 URL").fill(f"http://127.0.0.1:{port}/")
        if index > 1:
            item.get_by_label("必需检查", exact=True).uncheck()
        if condition:
            item.get_by_label("仅在此 Guest 路径存在时检查（可选）", exact=True).fill(condition)
    with page.expect_response(re.compile(rf"/product-versions/{version}/recipes$")) as published:
        editor.get_by_role("button", name="发布配方", exact=True).click()
    assert published.value.status == 201, published.value.json()
    recipe = published.value.json()
    assert [item.get("when_path_exists") for item in recipe["spec"]["checks"]] == [None, None, INAPPLICABLE, CONDITION]
    invalid = copy.deepcopy(recipe["spec"])
    invalid["checks"][0]["when_path_exists"] = INAPPLICABLE
    blocked = client.post(f"{scope}product-versions/{version}/recipes",
                          json={"name": "不可跳过的必需检查", "mode": "native", "spec": invalid})
    assert blocked.status_code == 422 and blocked.json()["error_code"] == "INVALID_RECIPE"
    return recipe


def assert_round(page, expected):
    table = page.get_by_role("region", name="自动检查结果")
    for name, (requirement, status, measured) in expected.items():
        row = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name=name, exact=True))
        expect(row.get_by_role("cell", name=requirement, exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name=status, exact=True)).to_be_visible()
        expect(row.get_by_role("cell").nth(3)).to_have_text(measured)
    no_overflow(page)


def verify_layout(page, evidence):
    evidence["layout"] = {}
    for width, height in ((1440, 900), (1280, 720), (412, 892)):
        size = f"{width}x{height}"
        page.set_viewport_size({"width": width, "height": height})
        table = page.get_by_role("region", name="自动检查结果")
        no_overflow(page)
        sizes = table.evaluate("""el => ({
          table: el.querySelector('table').offsetWidth, region: el.clientWidth,
          requirement: el.querySelector('thead th:nth-child(2)').offsetWidth
        })""")
        assert sizes["requirement"] >= 60, sizes
        if width == 412:
            assert sizes["table"] > sizes["region"], sizes
        else:
            assert sizes["table"] <= sizes["region"] + 1, sizes
        evidence["layout"][size] = {"sizes": sizes, "image": screenshot(page, size, "automatic-checks-history")}
    page.set_viewport_size({"width": 1440, "height": 900})


def run_in_guest(page, scope, guest_id, command):
    terminal = page.context.new_page()
    terminal.goto(f"{BASE}/{scope}sandboxes/{guest_id}?panel=terminal")
    terminal.get_by_role("button", name="连接终端", exact=True).click()
    expect(terminal.locator(".xterm-helper-textarea")).to_be_focused(timeout=30_000)
    terminal.keyboard.type(command + " && echo CHECK_CONDITIONS_READY")
    terminal.keyboard.press("Enter")
    expect(terminal.locator(".xterm-rows").get_by_text("CHECK_CONDITIONS_READY", exact=True)).to_be_visible(timeout=30_000)
    terminal.close()


def check_report(client, scope, run_path, expected_auto):
    report = post(client, run_path + "/reports")
    archive = client.get(f"{scope}reports/{report['report_id']}").raise_for_status().json()["content"]
    automatic = next(stage for stage in archive["conclusions"] if stage["stage"] == "自动检查")
    assert automatic["result"] == expected_auto
    return {"id": report["report_id"], "verdict": report["verdict"], "sha256": report["sha256"], "auto": expected_auto}


def rerun_checks(client, page, path, run_id, *, verify_duplicate=False):
    with page.expect_response(re.compile(rf"/deployment-runs/{run_id}/checks$")) as request:
        page.get_by_role("button", name="重新执行检查", exact=True).click()
    assert request.value.status == 202
    job_id = request.value.json()["job_id"]
    if verify_duplicate:
        assert post(client, path + "/checks") == {"job_id": job_id, "duplicate": True}
    assert wait_job(client, job_id, timeout=150)["status"] == "SUCCEEDED"
    expect(page.get_by_role("button", name="重新执行检查", exact=True)).to_be_enabled(timeout=30_000)
    return job_id, client.get(path).raise_for_status().json()


def run_workflow(client, page, scope, guest_id, snapshot, version, contract, recipe, delivery, plan, evidence):
    launched = post(client, scope + "deployment-runs", sandbox_id=guest_id, artifact_id=delivery, recipe_id=recipe["id"],
                    plan_id=plan["id"], contract_version_id=contract)
    run_id = launched["deployment_run"]["id"]
    evidence["deployment"] = run_id
    assert wait_job(client, launched["job_id"], timeout=240)["status"] == "SUCCEEDED"
    path = f"{scope}deployment-runs/{run_id}"
    first = client.get(path).raise_for_status().json()
    assert first["state"] == "CHECKS_FAILED", first["state"]
    original = first["check_runs"][0]
    assert original["summary"] == {"passed": 1, "failed": 1, "skipped": 1, "unknown": 1, "total": 4}
    first_states = {
        "主服务 HTTP": ("必需", "通过", "200"),
        "补充服务 HTTP": ("可选", "失败", "000"),
        "未安装附加模块": ("可选", "已跳过", "路径不存在"),
        "权限待核对模块": ("可选", "未知", "无法确认路径状态"),
    }
    page.goto(f"{BASE}/{scope}deployments/{run_id}?tab=checks")
    assert_round(page, first_states)
    evidence["initial_round"] = original
    evidence["initial_image"] = screenshot(page, "1440x900", "automatic-checks-mixed-results")
    evidence["failed_report"] = check_report(client, scope, path, "FAIL")

    run_in_guest(page, scope, guest_id,
                 "sudo systemd-run --unit=vvp-check-secondary --uid=vvp /usr/bin/python3 /opt/vvp-app/app.py 18777")
    job_id, partial = rerun_checks(client, page, path, run_id, verify_duplicate=True)
    evidence["deduplicated_job"] = job_id
    remaining = partial["check_runs"][0]
    assert remaining["state"] == "UNKNOWN"
    assert remaining["summary"] == {"passed": 2, "failed": 0, "skipped": 1, "unknown": 1, "total": 4}
    evidence["unknown_report"] = check_report(client, scope, path, "INCOMPLETE")
    assert evidence["unknown_report"]["verdict"] == "INCOMPLETE"
    run_in_guest(page, scope, guest_id, "sudo chmod 0755 /opt/vvp-check-condition")
    _, second = rerun_checks(client, page, path, run_id)
    expect(page.get_by_label("检查轮次", exact=True)).to_be_visible(timeout=30_000)
    assert second["state"] == "SUCCEEDED" and second["job_id"] == first["job_id"]
    assert second["check_runs"][1:] == [remaining, original] and second["steps"] == first["steps"] and second["drift"] == first["drift"]
    assert second["check_runs"][0]["summary"] == {"passed": 3, "failed": 0, "skipped": 1, "unknown": 0, "total": 4}
    evidence["rerun"] = second["check_runs"][0]
    evidence["unknown_round"] = remaining
    evidence["rerun_report"] = check_report(client, scope, path, "PASS")
    archived = client.get(f"{scope}reports/{evidence['failed_report']['id']}").raise_for_status().json()
    assert archived["sha256"] == evidence["failed_report"]["sha256"]
    page.get_by_label("检查轮次", exact=True).select_option(str(original["id"]))
    assert_round(page, first_states)
    verify_layout(page, evidence)
    page.get_by_role("navigation", name="部署工作区").get_by_role("link", name="环境漂移", exact=True).click()
    drift = page.get_by_role("region", name="环境漂移明细")
    timezone = drift.get_by_role("row").filter(has=page.get_by_role("rowheader", name="param.timezone", exact=True))
    expect(timezone.get_by_role("cell", name="Etc/GMT+3", exact=True)).to_be_visible()
    observed = next(value for value in first["drift"]["changes"] if value["fact_key"] == "param.timezone")
    assert observed["before"] != observed["after"] and observed["after"] == "Etc/GMT+3"
    evidence.update(drift=observed, original_steps_unchanged=True, snapshot=snapshot,
                    drift_image=screenshot(page, "1440x900", "automatic-checks-environment-drift"))


def main():
    assert BASE == "http://127.0.0.1:18188"
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=120, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, settings)
            evidence.update(project=scope, probe=probe)
            guest_id = None
            try:
                delivery = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
                compatibility = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                                     contract_version_id=contract, artifact_id=delivery)
                plan = post(client, scope + "reproduction-plans", run_id=compatibility["id"])
                post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="自动检查实机复验")
                guest = post(client, scope + "sandboxes", name="automatic-checks", template_id=template, plan_id=plan["id"], ttl_hours=1)
                guest_id = guest["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, guest["job_id"], timeout=240)["status"] == "SUCCEEDED"
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    context = browser.new_context(viewport={"width": 1440, "height": 900})
                    page = context.new_page()
                    login(page, settings["admin"], "1440x900", project_id=int(scope.split("/")[1]))
                    recipe = publish_recipe(page, client, scope, version)
                    evidence["recipe"] = recipe["id"]
                    run_workflow(client, page, scope, guest_id, snapshot, version, contract, recipe, delivery, plan, evidence)
                    browser.close()
                evidence["status"] = "PASS"
            finally:
                if guest_id:
                    removed = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
                    assert evidence["cleanup"] == "SUCCEEDED"
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        print(f"{evidence['status']} Guest {evidence['guest']}, cleanup {evidence['cleanup']}")
    finally:
        (EVIDENCE / "browser-automatic-checks.json").write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
