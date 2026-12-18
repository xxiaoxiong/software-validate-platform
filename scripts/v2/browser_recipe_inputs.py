"""Publish an offline Docker recipe in Chrome and exercise its inputs on real KVM Guests."""
import hashlib
import json
import re
import secrets
import subprocess
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_recipe_execution import deploy
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import DOCKER, STAGE, artifact, create_assets, post

FILES = ("docker-27.5.1.tgz", "docker-compose-linux-x86_64")
CREDENTIAL_STEP = "verify-project-credentials"
COMPOSE = 'services:\n  web:\n    image: nginx:1.27-alpine\n    ports: ["8080:80"]\n'


def provision(project_id, values):
    program = """import json, os, pathlib, pwd, sys
uid = pwd.getpwnam('vvp').pw_uid
os.umask(0o077)
directory = pathlib.Path(os.environ['VVP_RECIPE_CREDENTIALS_DIR']) / sys.argv[1]
directory.mkdir(mode=0o700, exist_ok=True)
os.chown(directory, uid, -1)
for name, value in json.load(sys.stdin).items():
    path = directory / name
    path.write_bytes(bytes.fromhex(value))
    os.chown(path, uid, -1)
"""
    subprocess.run(["docker", "exec", "--user", "0", "-i", "vvpv2recovery-worker-1", "python", "-c", program, str(project_id)],
                   input=json.dumps({name: value.hex() for name, value in values.items()}), text=True, check=True)


def publish(page, password, scope, product, version, dependencies, credential_command):
    login(page, password, "1440x900", project_id=int(scope.split("/")[1]))
    page.goto(f"{BASE}/{scope}products/{product}")
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署配方", exact=True).click()
    page.get_by_role("button", name="新建配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方")
    editor.get_by_label("配方名称", exact=True).fill("离线 Docker 依赖与项目凭据")
    editor.get_by_label("部署模式").select_option("docker")
    editor.get_by_label("制品在 Guest 的路径").fill("/opt/vvp-artifacts/nginx-1.27-alpine.tar")
    editor.get_by_label("要求隔离网络和离线安装", exact=True).check()
    editor.get_by_label("Compose 内容（可选）").fill(COMPOSE)
    editor.get_by_label("离线 Docker 安装命令（可选）").fill(DOCKER)
    editor.get_by_label("启动后等待秒数").fill("1")
    editor.get_by_text("离线依赖文件", exact=True).click()
    for index, item in enumerate(dependencies):
        editor.get_by_role("button", name="添加依赖", exact=True).click()
        editor.get_by_label("依赖文件名", exact=True).nth(index).fill(item["name"])
        editor.get_by_label("依赖 SHA-256", exact=True).nth(index).fill(item["sha256"])
    step = editor.get_by_role("group", name="步骤 1")
    step.get_by_label("步骤名称").fill(CREDENTIAL_STEP)
    step.get_by_label("Guest 命令").fill(credential_command)
    step.get_by_label("项目凭据名（可选）").fill("sample_access sample_blob")
    editor.get_by_role("button", name="添加步骤", exact=True).click()
    step = editor.get_by_role("group", name="步骤 2")
    step.get_by_label("步骤名称").fill("verify-credential-teardown")
    step.get_by_label("Guest 命令").fill(
        'set -e; test -z "${CREDENTIALS_DIRECTORY:-}"; '
        'test -z "$(sudo find /run -maxdepth 1 -name \'vvp-deploy-*.inputs\' -print -quit)"; '
        'test "$(cat /home/vvp/credential-observed)" = observed')
    editor.get_by_role("button", name="添加检查", exact=True).click()
    check = editor.get_by_role("group", name="检查 1")
    check.get_by_label("检查名称").fill("Docker HTTP 实测")
    check.get_by_label("Guest 可访问 URL").fill("http://127.0.0.1:8080/")
    editor.get_by_label("稳定性复测间隔（秒）").fill("1")
    no_overflow(page)
    editor.get_by_label("依赖 SHA-256", exact=True).first.scroll_into_view_if_needed()
    editor_capture = screenshot(page, "1440x900", "recipe-offline-dependencies")
    editor.get_by_label("项目凭据名（可选）").first.scroll_into_view_if_needed()
    credential_capture = screenshot(page, "1440x900", "recipe-credential-references")
    with page.expect_response(re.compile(rf"/product-versions/{version}/recipes$")) as saved:
        editor.get_by_role("button", name="发布配方", exact=True).click()
    assert saved.value.status == 201, saved.value.json()
    recipe = saved.value.json()
    assert recipe["spec"]["assets"] == dependencies
    assert recipe["spec"]["steps"][0]["credential_refs"] == ["sample_access", "sample_blob"]
    return recipe, [editor_capture, credential_capture]


def copy_and_reorder(page, version, original):
    page.get_by_role("button", name="复制配方", exact=True).click()
    editor = page.get_by_role("dialog", name="新建部署配方")
    expect(editor.get_by_label("配方名称", exact=True)).to_have_value(original["name"] + " 副本")
    editor.get_by_role("button", name="上移步骤 2", exact=True).click()
    expect(editor.get_by_role("group", name="步骤 1").get_by_label("步骤名称")).to_have_value("verify-credential-teardown")
    with page.expect_response(re.compile(rf"/product-versions/{version}/recipes$")) as saved:
        editor.get_by_role("button", name="发布配方", exact=True).click()
    assert saved.value.status == 201, saved.value.json()
    copy = saved.value.json()
    assert copy["id"] != original["id"] and copy["spec"]["steps"] == list(reversed(original["spec"]["steps"]))
    assert copy["spec"]["assets"] == original["spec"]["assets"]
    return copy["id"]


def confirmed_plan(client, scope, snapshot, version, contract, artifact_id):
    precheck = post(client, scope + "compatibility-runs", snapshot_id=snapshot, product_version_id=version,
                    contract_version_id=contract, artifact_id=artifact_id)
    plan = post(client, scope + "reproduction-plans", run_id=precheck["id"])
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="配方离线依赖的独立 Guest 回归")
    return {"plan_id": plan["id"], "contract_version_id": contract, "artifact_id": artifact_id}


def assert_blocked(client, scope, version, guest, delivery, name, spec, error):
    recipe = post(client, f"{scope}product-versions/{version}/recipes", name=name, spec=spec, mode="docker")
    outcome, run = deploy(client, scope, guest, recipe["id"], delivery)
    assert outcome["status"] == "FAILED" and outcome["error"].get("error_code") == error, outcome["error"]
    assert run["state"] == "FAILED" and not run["steps"], run
    return {"run_id": run["id"], "error_code": error, "executed_steps": len(run["steps"])}


def exercise(client, password, scope, template, snapshot, version, contract, evidence):
    guests = []
    project_id = int(scope.split("/")[1])
    other = post(client, "projects", key="credential-scope-" + uuid.uuid4().hex[:12], name="凭据作用域隔离检查")
    values = {"sample_access": secrets.token_urlsafe(32).encode() + b"\n", "sample_blob": secrets.token_bytes(32)}
    try:
        provision(project_id, values)
        provision(other["id"], {"other_project_access": secrets.token_bytes(32)})
        commands = ["set -e", 'test "$(id -un)" = vvp']
        for name, value in values.items():
            actual = hashlib.sha256(value).hexdigest()
            commands.append(f'test "$(sha256sum "$CREDENTIALS_DIRECTORY/{name}" | cut -d \' \' -f1)" = {actual}')
        commands.extend(('cat "$CREDENTIALS_DIRECTORY/sample_access"', 'cat "$CREDENTIALS_DIRECTORY/sample_access" >&2',
                         "printf observed > /home/vvp/credential-observed"))
        dependencies = []
        for name in FILES:
            with (ROOT / "artifacts/bin" / name).open("rb") as asset:
                dependencies.append({"name": name, "sha256": hashlib.file_digest(asset, "sha256").hexdigest()})
        product = next(row for row in client.get(scope + "products").raise_for_status().json() if row["name"] == "受控运行真实样例")
        artifact_id = artifact(client, scope, version, "docker-archive", "docker", ROOT / "artifacts/bin/nginx-1.27-alpine.tar")
        delivery = confirmed_plan(client, scope, snapshot, version, contract, artifact_id)
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            recipe, screenshots = publish(page, password, scope, product["id"], version, dependencies, "; ".join(commands))
            evidence.update(recipe=recipe["id"], screenshots=screenshots)
            evidence["copied_reordered_recipe"] = copy_and_reorder(page, version, recipe)
            assert client.get(f"{scope}recipes/{recipe['id']}").raise_for_status().json()["spec"] == recipe["spec"]
            guest = post(client, scope + "sandboxes", name="recipe-inputs-isolated", template_id=template,
                         plan_id=delivery["plan_id"], ttl_hours=1)
            guest_id = guest["sandbox"]["id"]
            guests.append(guest_id)
            assert wait_job(client, guest["job_id"], timeout=210)["status"] == "SUCCEEDED"

            spec = recipe["spec"]
            mismatch = {**spec, "assets": [{**dependencies[0], "sha256": "0" * 64}, dependencies[1]]}
            evidence["wrong_asset_digest"] = assert_blocked(client, scope, version, guest_id, delivery, "错误依赖摘要",
                                                           mismatch, "ASSET_DIGEST_MISMATCH")
            missing = {**spec, "assets": [{"name": "absent-asset.tgz", "sha256": dependencies[0]["sha256"]}]}
            evidence["missing_asset"] = assert_blocked(client, scope, version, guest_id, delivery, "缺少离线依赖",
                                                       missing, "ASSET_UNAVAILABLE")
            cross = {**spec, "steps": [{**spec["steps"][0], "credential_refs": ["other_project_access"]}, *spec["steps"][1:]]}
            evidence["other_project_credential"] = assert_blocked(client, scope, version, guest_id, delivery, "跨项目凭据引用",
                                                                  cross, "RECIPE_CREDENTIAL_UNAVAILABLE")
            outcome, run = deploy(client, scope, guest_id, recipe["id"], delivery)
            assert outcome["status"] == "SUCCEEDED" and run["state"] == "SUCCEEDED", outcome["error"]
            assert run["result"]["checks_summary"]["passed"] == 1
            steps = {step["name"]: step for step in run["steps"]}
            assert steps["verify-credential-teardown"]["exit_code"] == 0
            assert all(steps[f"upload-asset-{name}"]["exit_code"] == 0 for name in FILES)
            assert "--pull never --no-build" in steps["compose-up"]["command"]
            marker = values["sample_access"].strip()
            assert marker not in json.dumps({"run": run, "job": outcome, "recipe": recipe}).encode()
            page.goto(f"{BASE}/{scope}deployments/{run['id']}")
            table = page.get_by_role("region", name="部署步骤")
            entry = table.get_by_role("row").filter(has_text=CREDENTIAL_STEP)
            entry.get_by_role("button", name=f"查看日志 {CREDENTIAL_STEP}", exact=True).click()
            command_log = page.get_by_role("region", name="步骤日志").locator("pre")
            expect(command_log).to_contain_text("已隐藏项目凭据步骤的命令输出")
            assert marker not in command_log.inner_text().encode()
            evidence.update(run_id=run["id"], guest_id=guest_id, docker_version=run["result"]["facts"]["docker_version"],
                            verified_credentials=2, credential_files_cleaned=True, raw_output_absent=True,
                            checked_dependencies=dependencies, offline_compose=True)
            screenshots.append(screenshot(page, "1440x900", "recipe-credential-run"))
            browser.close()

        release = client.get(f"{scope}sandbox-templates").raise_for_status().json()
        image_id = next(row["os_image_id"] for row in release if row["id"] == template)
        allow = post(client, scope + "sandbox-templates", name="recipe-network-rejection", os_image_id=image_id,
                     vcpu=1, memory_mb=1536, disk_gb=16, backend="kvm",
                     network={"mode": "allowlist", "allowlist": [{"cidr": "192.0.2.5/32", "ports": [443]}]})
        restricted = post(client, scope + "sandboxes", name="recipe-inputs-allowlist", template_id=allow["id"], ttl_hours=1)
        restricted_id = restricted["sandbox"]["id"]
        guests.append(restricted_id)
        assert wait_job(client, restricted["job_id"], timeout=210)["status"] == "SUCCEEDED"
        rejected = client.post(scope + "deployment-runs", json={"sandbox_id": restricted_id, "recipe_id": recipe["id"],
                               "artifact_id": artifact_id, "diagnostic_mode": True})
        assert rejected.status_code == 409 and rejected.json()["error_code"] == "OFFLINE_NETWORK_REQUIRED", rejected.json()
        evidence["allowlist_guest_rejected"] = {"id": restricted_id, "http": rejected.status_code, "error": rejected.json()["error_code"]}
    finally:
        evidence["cleanup"] = {}
        for guest_id in guests:
            cleanup = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
            evidence["cleanup"][guest_id] = wait_job(client, cleanup["job_id"], timeout=210)["status"]
        for project in (project_id, other["id"]):
            client.patch(f"projects/{project}", json={"archived": True}).raise_for_status()
    assert guests and all(status == "SUCCEEDED" for status in evidence["cleanup"].values())


def main():
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=45, trust_env=False) as client:
            result = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + result["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, settings)
            evidence.update(scope=scope, image_probe_job=probe)
            exercise(client, settings["admin"], scope, template, snapshot, version, contract, evidence)
            evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-recipe-inputs.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
