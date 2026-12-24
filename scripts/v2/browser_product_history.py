"""Verify the product workspace against real KVM deployments and fixed attempt revisions."""
import hashlib
import json
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_oci_analysis import ARCHIVE
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post

TITLE = "跨产品版本的真实验证"
RENAMED = "多版本交付验证"


def prepare_guest(client, scope, template, binding, guest_ids, attempt_id=None):
    attempt = {"validation_attempt_id": attempt_id} if attempt_id else {}
    check = post(client, scope + "compatibility-runs", **{key: binding[key] for key in (
        "snapshot_id", "product_version_id", "artifact_id", "contract_version_id",
    )}, **attempt)
    plan = post(client, scope + "reproduction-plans", run_id=check["id"], **attempt)
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="真实历史关联验证", **attempt)
    created = post(client, scope + "sandboxes", name="product-history-bound" if attempt_id else "product-history-standalone",
                   template_id=template, plan_id=plan["id"], ttl_hours=1, **attempt)
    guest = created["sandbox"]["id"]
    guest_ids.append(guest)
    assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
    deployment = post(client, scope + "deployment-runs", sandbox_id=guest, plan_id=plan["id"], **attempt,
                      **{key: binding[key] for key in ("artifact_id", "recipe_id", "contract_version_id")})
    outcome = wait_job(client, deployment["job_id"], timeout=240)
    assert outcome["status"] == "SUCCEEDED", outcome["error"]
    run = client.get(f"{scope}deployment-runs/{deployment['deployment_run']['id']}").raise_for_status().json()
    assert run["state"] == "SUCCEEDED" and run["result"]["checks_summary"]["passed"] == 1
    return run["id"]


def inspect_workbench(password, project, product, original, latest, task, prior, run, report, evidence):
    scope = f"projects/{project}"
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, password, "1440x900", project_id=project)
        page.goto(f"{BASE}/{scope}/products")
        lookup = page.get_by_label("查找产品", exact=True)
        lookup.fill(product["name"])
        lookup.press("Enter")
        row = page.get_by_role("row").filter(has=page.get_by_role("rowheader", name=product["name"], exact=True))
        expect(row).to_contain_text("1.1.0")
        expect(row).to_contain_text("aarch64、x86_64")
        expect(row).to_contain_text("Docker")
        expect(row).to_contain_text("预检")
        expect(row.get_by_role("cell", name="2", exact=True)).to_be_visible()
        no_overflow(page)
        evidence["inventory"] = screenshot(page, "1440x900", "products-version-summary")
        row.get_by_role("link", name="管理产品", exact=True).click()
        expect(page.get_by_label("当前版本", exact=True)).to_have_value(str(latest))
        page.get_by_role("button", name="编辑产品", exact=True).click()
        form = page.get_by_role("dialog", name="编辑产品")
        form.get_by_label("产品名称").fill(RENAMED)
        form.get_by_label("描述（可选）").fill("按产品版本回查实际部署、预检及报告。")
        with page.expect_response(lambda resp: resp.request.method == "PUT" and resp.url.endswith(f"/products/{product['id']}")) as updated:
            form.get_by_role("button", name="保存产品", exact=True).click()
        assert updated.value.status == 200 and updated.value.json()["name"] == RENAMED
        expect(page.get_by_role("heading", level=1, name=RENAMED)).to_be_visible()
        page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="历史验证", exact=True).click()
        history = page.get_by_role("region", name="当前版本的验证记录")
        newest = history.get_by_role("row").filter(has_text=TITLE)
        expect(newest).to_contain_text("尝试 2")
        expect(newest).to_contain_text("预检")
        expect(history.get_by_role("link", name=re.compile(r"报告 #"))).to_have_count(0)
        page.get_by_label("当前版本", exact=True).select_option(str(original))
        first = history.get_by_role("row").filter(has_text=TITLE)
        expect(first).to_contain_text("尝试 1")
        expect(first.get_by_role("link", name=re.compile(rf"^报告 #{report}\b"))).to_be_visible()
        expect(history.get_by_role("link", name=f"独立部署 #{run}", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_label("当前版本", exact=True)).to_have_value(str(original))
        expect(first).to_contain_text("尝试 1")
        evidence["history"] = screenshot(page, "1440x900", "products-version-history")
        first.get_by_role("link", name=TITLE, exact=True).click()
        expect(page).to_have_url(re.compile(rf"/wizard/{task}/attempts/{prior}$"))
        expect(page.get_by_role("heading", level=1, name=f"验证尝试 #{prior}")).to_be_visible()
        expect(page.get_by_role("region", name="固定资产")).to_contain_text(product["name"] + " · 1.0.0")
        expect(page.get_by_role("region", name="执行与证据").get_by_role("link", name=f"报告 #{report}")).to_be_visible()
        no_overflow(page)
        evidence["archived_attempt"] = screenshot(page, "1440x900", "products-attempt-detail")
        page.get_by_role("link", name="返回版本历史", exact=True).click()
        expect(first).to_contain_text("尝试 1")
        verify_knowledge_origin(page, scope, task, prior, report, evidence)
        browser.close()


def verify_knowledge_origin(page, scope, task, attempt, report, evidence):
    title = "配方记录关联历史验证证据"
    page.goto(f"{BASE}/{scope}/knowledge")
    page.get_by_role("button", name="新建记录").click()
    editor = page.get_by_role("dialog", name="新建问题记录")
    editor.get_by_label("问题标题").fill(title)
    editor.get_by_label("标签", exact=True).fill("历史验证")
    editor.get_by_label("修复步骤").fill("打开已归档的验证尝试，核对实际部署证据。")
    editor.get_by_label("关联报告").select_option(str(report))
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/knowledge-notes")) as created:
        editor.get_by_role("button", name="保存问题").click()
    assert created.value.status == 201, created.value.json()
    note_id = created.value.json()["id"]
    origin = page.get_by_role("link", name=f"验证任务 #{task} · 尝试 #{attempt}", exact=True)
    expect(origin).to_have_count(1)
    image = screenshot(page, "1440x900", "knowledge-historical-validation")
    origin.click()
    expect(page).to_have_url(re.compile(rf"/wizard/{task}/attempts/{attempt}$"))
    expect(page.get_by_role("heading", name=f"验证尝试 #{attempt}", exact=True)).to_be_visible()
    expect(page.get_by_role("region", name="执行与证据").get_by_role("link", name=f"报告 #{report}", exact=True)).to_be_visible()
    page.go_back()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    page.get_by_role("button", name="删除记录", exact=True).click()
    page.get_by_role("dialog", name="删除问题记录").get_by_role("button", name="删除记录", exact=True).click()
    expect(page.get_by_text("问题记录已删除", exact=True)).to_be_visible()
    evidence["knowledge_origin"] = {"note": note_id, "report": report, "task": task, "attempt": attempt,
                                    "screenshot": image, "deleted": True}


def inspect_reports(client, secret, scope, product, version, snapshot, run, original, evidence):
    reports = [original]
    for _ in range(21):
        reports.append(post(client, f"{scope}deployment-runs/{run}/reports"))
    assert [item["version"] for item in reports] == list(range(1, 23))
    assert {item["verdict"] for item in reports} == {"INCOMPLETE"}
    source = client.get(f"{scope}environment-snapshots/{snapshot}", params={"include_facts": False}).raise_for_status().json()
    profile = client.get(f"{scope}environment-profiles/{source['profile_id']}").raise_for_status().json()
    customer = profile["customer_id"]
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900", project_id=int(scope.split("/")[1]))
        page.goto(f"{BASE}/{scope}reports")
        page.get_by_label("客户", exact=True).select_option(str(customer))
        page.get_by_label("产品", exact=True).select_option(str(product))
        page.get_by_label("产品版本", exact=True).select_option(str(version))
        page.get_by_label("最终结论", exact=True).select_option("INCOMPLETE")
        table = page.get_by_role("region", name="报告列表")
        expect(table.get_by_role("row")).to_have_count(21)
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(table.get_by_role("row")).to_have_count(3)
        expect(page.get_by_text("共 22 条 · 第 2 页", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_text("共 22 条 · 第 2 页", exact=True)).to_be_visible()
        expect(page.get_by_label("客户", exact=True)).to_have_value(str(customer))
        expect(page.get_by_label("产品", exact=True)).to_have_value(str(product))
        expect(page.get_by_label("产品版本", exact=True)).to_have_value(str(version))
        expect(page.get_by_label("最终结论", exact=True)).to_have_value("INCOMPLETE")
        page.locator(f'a[href$="report={original["report_id"]}"]').click()
        expect(page.get_by_role("heading", name=f'报告 #{original["report_id"]}', exact=True)).to_be_visible()
        with page.expect_download() as downloaded:
            page.get_by_role("button", name="下载 HTML", exact=True).click()
        with downloaded.value.path().open("rb") as content:
            assert hashlib.file_digest(content, "sha256").hexdigest() == original["sha256"]
        revision = page.get_by_role("link", name=re.compile(r"^v22\b"))
        revision.click()
        expect(page.get_by_role("heading", name=f'报告 #{reports[-1]["report_id"]}', exact=True)).to_be_visible()
        expect(revision).to_have_attribute("aria-current", "page")
        no_overflow(page)
        evidence["report_versions"] = {
            "count": len(reports), "first_sha256": original["sha256"], "customer": customer,
            "first": original["report_id"], "latest": reports[-1]["report_id"],
            "versions_view": screenshot(page, "1440x900", "report-actual-version-history"),
        }
        page.get_by_role("link", name="返回报告", exact=True).click()
        expect(page.get_by_text("共 22 条 · 第 2 页", exact=True)).to_be_visible()
        evidence["report_versions"]["preserved_list_view"] = screenshot(page, "1440x900", "report-filtered-page-two")
        browser.close()


def verify(client, settings, evidence):
    scope, template, snapshot, original, contract, probe = create_assets(client, settings)
    project = int(scope.split("/")[1])
    guest_ids = []
    evidence.update(project=project, image_probe=probe)
    try:
        product = next(row for row in client.get(scope + "products").raise_for_status().json() if row["name"] == "受控运行真实样例")
        first_asset = artifact(client, scope, original, "script", "native", ROOT / "testdata/smoke/app.py")
        first_recipe = post(client, f"{scope}product-versions/{original}/recipes", name="实际 HTTP 部署", mode="native", spec={
            "offline_only": True, "steps": [{"name": "launch-actual-http", "command": LAUNCH}],
            "checks": [{"name": "native-http", "type": "http", "url": "http://127.0.0.1:18080/"}],
        })["id"]
        task = post(client, scope + "validation-tasks", title=TITLE, request_key=uuid.uuid4().hex)["id"]
        task_url = f"{scope}validation-tasks/{task}"
        first_binding = {"snapshot_id": snapshot, "product_version_id": original, "artifact_id": first_asset,
                         "contract_version_id": contract, "recipe_id": first_recipe}
        first = post(client, task_url + "/attempts", revision=0, request_key=uuid.uuid4().hex, **first_binding)
        bound_run = prepare_guest(client, scope, template, first_binding, guest_ids, first["id"])
        report = post(client, f"{scope}deployment-runs/{bound_run}/reports")
        assert report["verdict"] == "INCOMPLETE", report["verdict"]
        direct_run = prepare_guest(client, scope, template, first_binding, guest_ids)

        latest = post(client, f"{scope}products/{product['id']}/versions", version="1.1.0")["id"]
        second_asset = artifact(client, scope, latest, "oci-image", "docker", ARCHIVE)
        second_recipe = post(client, f"{scope}product-versions/{latest}/recipes", name="容器交付配方", mode="docker", spec={
            "offline_only": True, "artifact_path": f"/opt/vvp-artifacts/{ARCHIVE.name}",
            "steps": [{"name": "guest-architecture", "command": "uname -m"}],
        })["id"]
        second_contract = post(client, f"{scope}product-versions/{latest}/contracts", rules=[{
            "id": "measured-architecture", "fact_key": "cpu.arch", "operator": "exists", "severity": "blocker",
        }])["id"]
        post(client, f"{scope}contracts/{second_contract}/publish")
        second_binding = {"snapshot_id": snapshot, "product_version_id": latest, "artifact_id": second_asset,
                          "contract_version_id": second_contract, "recipe_id": second_recipe}
        second = post(client, task_url + "/attempts", revision=1, request_key=uuid.uuid4().hex, **second_binding)
        current = post(client, scope + "compatibility-runs", validation_attempt_id=second["id"],
                       **{key: value for key, value in second_binding.items() if key != "recipe_id"})
        assert next(item for item in current["items"] if item["rule_id"] == "BUILTIN-ARCH")["result"] == "PASS"

        history_url = f"{scope}products/{product['id']}/versions"
        original_list = client.get(f"{history_url}/{original}/validation-history").raise_for_status().json()["items"]
        latest_list = client.get(f"{history_url}/{latest}/validation-history").raise_for_status().json()["items"]
        assert len(original_list) == 2 and len(latest_list) == 1
        archived = next(row for row in original_list if row["source"] == "attempt")
        standalone = next(row for row in original_list if row["source"] == "deployment")
        assert archived["record_id"] == first["id"] and archived["report_id"] == report["report_id"] and archived["status"] == "INCOMPLETE"
        assert standalone["record_id"] == direct_run and standalone["deployment_id"] == direct_run
        assert latest_list[0]["record_id"] == second["id"] and latest_list[0]["phase"] == "precheck"
        other_task = post(client, scope + "validation-tasks", title="尝试作用域核查", request_key=uuid.uuid4().hex)["id"]
        denied = client.get(f"{scope}validation-tasks/{other_task}/attempts/{first['id']}")
        assert denied.status_code == 404
        evidence.update(task=task, original_version=original, latest_version=latest, first_attempt=first["id"],
                        second_attempt=second["id"], report=report["report_id"], report_verdict=report["verdict"],
                        actual_bound_deployment=bound_run, actual_independent_deployment=direct_run,
                        original_history=original_list, latest_history=latest_list, wrong_task_http=denied.status_code)
        inspect_workbench(settings["admin"], project, product, original, latest, task, first["id"], direct_run, report["report_id"], evidence)
        inspect_reports(client, settings["admin"], scope, product["id"], original, snapshot, bound_run, report, evidence)
    finally:
        evidence["cleanup"] = {}
        for guest in guest_ids:
            removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
            evidence["cleanup"][guest] = wait_job(client, removed["job_id"], timeout=210)["status"]
        evidence["project_archived"] = client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status().json()["archived"]
    assert len(guest_ids) == 2 and all(status == "SUCCEEDED" for status in evidence["cleanup"].values())


def main():
    assert BASE == "http://127.0.0.1:18188"
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=45, trust_env=False) as client:
            session = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + session["access_token"]
            verify(client, settings, evidence)
            evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-product-history.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
