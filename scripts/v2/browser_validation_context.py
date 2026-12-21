"""Open validation from a product version and a historical attempt using measured assets."""
import json
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from managed_deployment import STAGE, artifact, post

ARM_REPORT = ROOT / "artifacts/test-evidence/p0-04-arm64-tcg/guest-environment-report.json"


def create_from_dialog(page, title, context_text=None):
    dialog = page.get_by_role("dialog", name="新建验证任务", exact=True)
    expect(dialog).to_be_visible()
    if context_text:
        expect(dialog).to_contain_text(context_text)
    dialog.get_by_label("任务名称", exact=True).fill(title)
    with page.expect_response(re.compile(r"/validation-tasks$")) as request:
        dialog.get_by_role("button", name="创建并准备资产", exact=True).click()
    assert request.value.status == 201
    task = request.value.json()
    assert task["revision"] == 0
    return task["id"]


def load_target(page, snapshot, choose=False):
    source = page.get_by_label("客户环境快照", exact=True)
    if choose:
        source.select_option(str(snapshot))
    expect(source).to_have_value(str(snapshot))
    page.get_by_role("button", name="加载快照事实", exact=True).click()
    expect(page.get_by_role("heading", name="关键事实", exact=True)).to_be_visible()
    page.get_by_role("button", name="下一步：产品与制品", exact=True).click()


def exercise(client, page, scope, foreign_scope, assets, evidence):
    product, version, empty, snapshot, binary, recipe, contract = [assets[field] for field in (
        "product", "version", "empty_version", "snapshot", "artifact", "recipe", "contract",
    )]
    page.goto(f"{BASE}/{scope}products/{product}?version={version}")
    page.get_by_role("link", name="用此版本发起验证", exact=True).click()
    task = create_from_dialog(page, "从产品版本发起验证", f"产品版本 #{version}")
    load_target(page, snapshot, choose=True)
    release = page.get_by_label("产品版本", exact=True)
    expect(release).to_have_value(str(version))
    release.select_option(str(empty))
    expect(page.get_by_text("此版本还没有已登记制品。", exact=True)).to_be_visible()
    expect(page.get_by_text("该版本暂无已发布配方。", exact=True)).to_be_visible()
    advance = page.get_by_role("button", name="下一步：兼容性预检", exact=True)
    expect(advance).to_be_disabled()
    release.select_option(str(version))
    artifacts = page.get_by_label("软件制品", exact=True)
    recipes = page.get_by_label("部署配方", exact=True)
    contracts = page.get_by_label("已发布契约", exact=True)
    expect(artifacts.get_by_role("option", name=re.compile("与目标架构不同"))).to_be_attached()
    artifacts.select_option(str(binary))
    expect(page.get_by_text(re.compile("客户目标架构 aarch64"))).to_be_visible()
    expect(recipes.get_by_role("option", name=re.compile("正式原生配方"))).to_be_attached()
    expect(recipes.get_by_role("option", name=re.compile("草稿|Docker"))).to_have_count(0)
    expect(contracts).to_have_value("")
    expect(advance).to_be_disabled()
    recipes.select_option(str(recipe))
    contracts.select_option(str(contract))
    no_overflow(page)
    evidence["selection"] = screenshot(page, "1440x900", "validated-context-selection")
    advance.click()
    with page.expect_response(re.compile(r"/compatibility-runs$")) as checked:
        page.get_by_role("button", name="执行兼容性预检", exact=True).click()
    result = checked.value.json()
    assert checked.value.status == 201 and result["summary"]["conclusion"] == "BLOCKED" and result["snapshot_id"] == snapshot
    initial = client.get(f"{scope}validation-tasks/{task}").raise_for_status().json()["current_attempt"]
    original = initial["id"]
    page.goto(f"{BASE}/{scope}wizard/{task}/attempts/{original}")
    page.get_by_role("link", name="用此上下文发起验证", exact=True).click()
    recreated = create_from_dialog(page, "继承历史上下文", f"快照 #{snapshot}")
    load_target(page, snapshot)
    expect(release).to_have_value(str(version))
    expect(artifacts).to_have_value("")
    expect(recipes).to_have_value("")
    expect(contracts).to_have_value("")
    old = client.get(f"{scope}validation-tasks/{task}").raise_for_status().json()["current_attempt"]
    new = client.get(f"{scope}validation-tasks/{recreated}").raise_for_status().json()
    assert old == initial and new["current_attempt"] is None and new["revision"] == 0
    evidence.update(original={"task": task, "attempt": original, "compatibility": result["id"], "verdict": result["summary"]["conclusion"]},
                    copied={"task": recreated, "snapshot": snapshot, "version": version, "binding": None},
                    unavailable_version={"id": empty, "advanced": False})

    page.goto(f"{BASE}/{foreign_scope}wizard?new=1&snapshot={snapshot}&source_product={product}&source_version={version}")
    unrelated = create_from_dialog(page, "跨项目来源校验")
    expect(page.get_by_text("部分来源资产在当前项目不可用，请重新选择。", exact=True)).to_be_visible()
    expect(page.get_by_label("客户环境快照", exact=True)).to_have_value("")
    row = client.get(f"{foreign_scope}validation-tasks/{unrelated}").raise_for_status().json()
    assert row["project_id"] != int(scope.split("/")[1]) and row["current_attempt"] is None
    evidence["foreign_project_did_not_load_assets"] = unrelated


def create_assets(client, scope):
    with ARM_REPORT.open("rb") as report:
        measured = client.post(scope + "environment-reports/import", files={"file": (ARM_REPORT.name, report, "application/json")},
                               data={"host_alias": "arm64-actual-source"}).raise_for_status().json()
    product = post(client, scope + "products", name="发行资产范围校验")["id"]
    version = post(client, f"{scope}products/{product}/versions", version="1.0.0")["id"]
    empty = post(client, f"{scope}products/{product}/versions", version="2.0.0")["id"]
    binary = artifact(client, scope, version, "binary", "native", ROOT / "artifacts/bin/vvp-collector-linux-amd64")
    recipes = f"{scope}product-versions/{version}/recipes"
    step = {"steps": [{"name": "核对已登记制品", "command": "test -s /opt/vvp-artifacts/vvp-collector-linux-amd64"}]}
    native = post(client, recipes, name="正式原生配方", mode="native", spec=step)["id"]
    post(client, recipes, name="草稿原生配方", mode="native", save_as_draft=True, spec=step)
    post(client, recipes, name="正式 Docker 配方", mode="docker", spec={
        "steps": [{"name": "核对 Guest 架构", "command": "uname -m"}],
        "artifact_path": "/opt/vvp-artifacts/nginx-1.27-alpine.tar",
        "compose_content": ("services:\n  web:\n    image: nginx:1.27-alpine\n"
                            "    pull_policy: never\n    ports: [\"8080:80\"]\n"),
        "checks": [{"name": "HTTP", "type": "http", "url": "http://127.0.0.1:8080/"}],
    })
    for rule in ("verified-arm-one", "verified-arm-two"):
        created = post(client, f"{scope}product-versions/{version}/contracts", rules=[{
            "id": rule, "fact_key": "cpu.arch", "operator": "eq", "expected": "aarch64", "severity": "blocker",
        }])
        post(client, f"{scope}contracts/{created['id']}/publish")
    return {"product": product, "version": version, "empty_version": empty, "snapshot": measured["id"],
            "artifact": binary, "recipe": native, "contract": created["id"]}


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            projects = [post(client, "projects", name=name, key="validation-context-" + uuid.uuid4().hex[:12])["id"]
                        for name in ("来源资产验证", "隔离来源验证")]
            scope, foreign = (f"projects/{ident}/" for ident in projects)
            try:
                inputs = create_assets(client, scope)
                evidence.update(project=projects[0], assets=inputs)
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    login(page, credentials["admin"], "1440x900", project_id=projects[0])
                    exercise(client, page, scope, foreign, inputs, evidence)
                    browser.close()
                evidence["status"] = "PASS"
            finally:
                for name in (scope, foreign):
                    client.patch(name.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        (EVIDENCE / "browser-validation-context.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                                                  encoding="utf8")
    print("PASS product and historical entrances, architecture mismatch, published assets and cross-project isolation")


if __name__ == "__main__":
    main()
