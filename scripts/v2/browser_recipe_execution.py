"""Publish managed step options in Chrome and verify real native KVM execution."""
import json
import os
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import LAUNCH, artifact, post

VARIABLE = "VVP_SAMPLE_CHANNEL"
VALUE = "release candidate 2026"
ROOT_STEP = "verify-guest-root"
GUEST_STEP = "verify-guest-user"


def setup(client):
    project = post(client, "projects", name="配方执行身份实测", key=f"managed-recipe-ui-{uuid.uuid4().hex[:9]}")
    scope = f"projects/{project['id']}/"
    proof = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
    node = next(entry for entry in client.get("execution-nodes").raise_for_status().json() if entry["name"] == "lab-node-1")
    image = post(client, scope + "os-images", name="ubuntu-22.04-amd64", arch="x86_64", os_version="22.04.5",
                 path="jammy-server-cloudimg-amd64.img", format="qcow2", sha256=proof["actual_sha256"],
                 source="https://cloud-images.ubuntu.com/jammy/", license="Ubuntu cloud image", machine="q35")
    probe = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
    checked = wait_job(client, probe["job_id"], timeout=210)
    assert checked["status"] == "SUCCEEDED"
    template = post(client, scope + "sandbox-templates", name="managed-recipe-jammy", os_image_id=image["id"],
                    backend="kvm", network={"mode": "isolated"})
    measured = checked["result"]["guest_snapshot_id"]
    real = client.get(f"{scope}environment-snapshots/{measured}/raw").raise_for_status().content
    target = client.post(scope + "environment-reports/import", files={"file": ("measured-jammy.json", real, "application/json")},
                         data={"host_alias": "recipe-execution-jammy"}).raise_for_status().json()
    product = post(client, scope + "products", name="执行身份和退出码")
    version = post(client, f"{scope}products/{product['id']}/versions", version="1.0")
    release = post(client, f"{scope}product-versions/{version['id']}/contracts",
                   rules=[{"id": "architecture", "fact_key": "cpu.arch", "operator": "eq", "expected": "x86_64", "severity": "blocker"}])
    post(client, f"{scope}contracts/{release['id']}/publish")
    app = artifact(client, scope, version["id"], "script", "native", ROOT / "fixtures/smoke/app.py")
    precheck = post(client, scope + "compatibility-runs", snapshot_id=target["id"], product_version_id=version["id"],
                    contract_version_id=release["id"], artifact_id=app)
    plan = post(client, scope + "reproduction-plans", run_id=precheck["id"])
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="真实同镜像配方操作")
    return scope, product["id"], version["id"], template["id"], {"plan_id": plan["id"], "artifact_id": app,
                                                                "contract_version_id": release["id"]}


def publish_recipe(page, scope, product, version, secret):
    login(page, secret, "1440x900")
    page.goto(f"{BASE}/{scope}products/{product}")
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署配方", exact=True).click()
    page.get_by_role("button", name="新建配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方")
    editor.get_by_label("配方名称", exact=True).fill("实际 Guest 身份与退出码")
    editor.get_by_label("要求隔离网络和离线安装", exact=True).check()
    editor.get_by_text("非敏感环境变量", exact=True).click()
    editor.get_by_role("button", name="添加变量", exact=True).click()
    editor.get_by_label("变量名", exact=True).fill(VARIABLE)
    editor.get_by_label("变量值", exact=True).fill(VALUE)
    root = editor.get_by_role("group", name="步骤 1")
    root.get_by_label("步骤名称").fill(ROOT_STEP)
    root.get_by_label("执行身份").select_option("root")
    root.get_by_label("预期退出码").fill("17")
    root.get_by_label("Guest 命令").fill(
        f'set -e; test "$(id -u)" = 0; test "${VARIABLE}" = "{VALUE}"; id -u; exit 17')
    editor.get_by_role("button", name="添加步骤", exact=True).click()
    guest = editor.get_by_role("group", name="步骤 2")
    guest.get_by_label("步骤名称").fill(GUEST_STEP)
    guest.get_by_label("Guest 命令").fill(
        f'set -e; test "$(id -un)" = vvp; test "${VARIABLE}" = "{VALUE}"; id -un; ' + LAUNCH)
    editor.get_by_role("button", name="添加检查", exact=True).click()
    check = editor.get_by_role("group", name="检查 1")
    check.get_by_label("检查名称").fill("real-http")
    check.get_by_label("Guest 可访问 URL").fill("http://127.0.0.1:18080/")
    capture = screenshot(page, "1440x900", "recipe-execution-editor")
    with page.expect_response(re.compile(rf"/product-versions/{version}/recipes$")) as saved:
        editor.get_by_role("button", name="发布配方", exact=True).click()
    assert saved.value.status == 201, saved.value.json()
    recipe = saved.value.json()
    assert recipe["spec"]["variables"] == {VARIABLE: VALUE}
    assert recipe["spec"]["offline_only"] is True
    return recipe, capture


def deploy(client, scope, guest, recipe, delivery):
    launched = post(client, scope + "deployment-runs", sandbox_id=guest, recipe_id=recipe, **delivery)
    outcome = wait_job(client, launched["job_id"], timeout=210)
    run = client.get(f"{scope}deployment-runs/{launched['deployment_run']['id']}").raise_for_status().json()
    return outcome, run


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    evidence = {}
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        auth = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + auth["access_token"]
        scope, product, version, template, delivery = setup(client)
        project = int(scope.split("/")[1])
        evidence["project"] = project
        guest = None
        try:
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel="chrome")
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                recipe, capture = publish_recipe(page, scope, product, version, secret)
                evidence.update(recipe=recipe["id"], capture=capture)
                created = post(client, scope + "sandboxes", name="recipe-controls-real-guest", template_id=template,
                               plan_id=delivery["plan_id"], ttl_hours=1)
                guest = created["sandbox"]["id"]
                evidence["guest"] = guest
                assert wait_job(client, created["job_id"], timeout=210)["status"] == "SUCCEEDED"
                positive, run = deploy(client, scope, guest, recipe["id"], delivery)
                assert positive["status"] == "SUCCEEDED" and run["state"] == "SUCCEEDED", positive["error"]
                assert run["result"]["checks_summary"]["passed"] == 1
                steps = {step["name"]: step for step in run["steps"]}
                root = steps[ROOT_STEP]
                assert (root["run_as"], root["expected_exit_code"], root["exit_code"], root["status"]) == ("root", 17, 17, "SUCCEEDED")
                assert steps[GUEST_STEP]["run_as"] == "guest" and steps[GUEST_STEP]["exit_code"] == 0
                page.goto(f"{BASE}/{scope}deployments/{run['id']}")
                table = page.get_by_role("region", name="部署步骤")
                row = table.get_by_role("row").filter(has_text=ROOT_STEP)
                expect(row).to_contain_text("预期 17")
                expect(row).to_contain_text("Guest root")
                row.get_by_role("button", name=f"查看日志 {ROOT_STEP}", exact=True).click()
                expect(page.get_by_role("region", name="步骤日志").locator("pre")).to_contain_text("exit=17")
                no_overflow(page)
                evidence["runtime_capture"] = screenshot(page, "1440x900", "recipe-execution-result")
                replacement = {**recipe["spec"], "steps": [{**recipe["spec"]["steps"][0], "expected_exit_code": 0},
                                                             *recipe["spec"]["steps"][1:]]}
                updated = client.put(f"{scope}recipes/{recipe['id']}", json={
                    "name": recipe["name"], "mode": "native", "spec": replacement,
                }).raise_for_status().json()
                negative, denied = deploy(client, scope, guest, updated["id"], delivery)
                assert denied["state"] == "FAILED" and denied["result"]["failed_step"] == ROOT_STEP, negative["error"]
                assert GUEST_STEP not in {s["name"] for s in denied["steps"]}
                old = client.get(f"{scope}recipes/{recipe['id']}").raise_for_status().json()
                assert old["spec"] == recipe["spec"]
                evidence.update(run=run["id"], root_exit=17, guest_exit=0, negative_run=denied["id"], preserved_recipe=old["id"])
                browser.close()
        finally:
            if guest:
                removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
                evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
            evidence["archived"] = client.patch(f"projects/{project}", json={"archived": True}).raise_for_status().json()["archived"]
            (EVIDENCE / "browser-recipe-execution.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    assert evidence["cleanup"] == "SUCCEEDED"


if __name__ == "__main__":
    main()
