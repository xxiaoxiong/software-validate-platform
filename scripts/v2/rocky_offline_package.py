"""Apply a signed Rocky RPM in a fresh KVM Guest using a browser-created template."""
import hashlib
import json
import re

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import API, EVIDENCE, LAUNCH, ROOT, STAGE, artifact, post
from rocky_guest import SOURCE

PACKAGE = "tree-1.8.0-10.el9"
REPOSITORY = "https://download.rockylinux.org/pub/rocky/9/BaseOS"


def register_rpm(client, scope, arch):
    path = SOURCE.parent / f"{PACKAGE}.{arch}.rpm"
    aid = artifact(client, scope, None, "rpm", "", path)
    result = client.get(f"{scope}artifacts/{aid}").raise_for_status().json()
    fields = result["analysis"]["details"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["state"] == "READY" and result["sha256"] == digest
    assert fields["arch"] == arch and fields["name"] == "tree"
    return {"artifact_id": aid, "sha256": digest, "source": f"{REPOSITORY}/{arch}/os/Packages/t/{path.name}",
            "license": "GPL-2.0-or-later AND LGPL-2.0-or-later"}


def create_template(project, image, asset, password):
    assert BASE == "http://127.0.0.1:18188", BASE
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, password, "1440x900")
        page.goto(f"{BASE}/projects/{project}/admin")
        page.get_by_role("button", name="环境模板", exact=True).click()
        page.get_by_label("模板名称", exact=True).fill("Rocky 9.9 · 签名 RPM 与 SELinux")
        page.get_by_label("模板系统镜像").select_option(str(image))
        page.get_by_text("Guest 系统参数与数据盘", exact=True).click()
        page.get_by_label("要求 SELinux Enforcing", exact=True).check()
        page.get_by_text("Rocky Linux 离线依赖", exact=True).click()
        page.get_by_label("查找离线 RPM").fill(f"#{asset['artifact_id']}")
        page.get_by_role("button", name="查找离线制品").click()
        page.get_by_label("环境依赖制品").select_option(str(asset["artifact_id"]))
        page.get_by_label("离线依赖来源").fill(asset["source"])
        page.get_by_label("离线依赖许可证").fill(asset["license"])
        page.get_by_role("button", name="加入离线清单").click()
        selected = page.get_by_role("button", name=f"移除 {PACKAGE}.x86_64.rpm")
        expect(selected).to_be_visible()
        selected.scroll_into_view_if_needed()
        no_overflow(page)
        capture = screenshot(page, "1440x900", "offline-rocky-dependency")
        with page.expect_response(re.compile(r"/sandbox-templates$")) as response:
            page.get_by_role("button", name="创建模板", exact=True).click()
        assert response.value.status == 201, response.value.json().get("error_code")
        template = response.value.json()
        assert template["init"] == {"security": {"selinux_mode": "enforcing"}, "offline_packages": {
            "version": 1, "rocky_release": "9.9", "packages": [asset]}}
        browser.close()
    return template, capture


def prepare_delivery(client, scope, target):
    raw = client.get(f"{scope}environment-snapshots/{target}/raw").raise_for_status().content
    uploaded = client.post(scope + "environment-reports/import", files={"file": ("rocky-guest-baseline.json", raw, "application/json")},
                           data={"host_alias": "measured-rocky-9.9-target"}).raise_for_status().json()
    product = post(client, scope + "products", name="Rocky 原生依赖实测")
    version = post(client, f"{scope}products/{product['id']}/versions", version="1.0")
    contract = post(client, f"{scope}product-versions/{version['id']}/contracts", rules=[
        {"id": "release", "fact_key": "os.id", "operator": "eq", "expected": "rocky", "severity": "blocker"},
        {"id": "selinux", "fact_key": "security.selinux_mode", "operator": "eq", "expected": "enforcing", "severity": "blocker"},
    ])
    post(client, f"{scope}contracts/{contract['id']}/publish")
    app = artifact(client, scope, version["id"], "script", "native", ROOT / "fixtures/smoke/app.py")
    recipe = post(client, f"{scope}product-versions/{version['id']}/recipes", name="使用固定 RPM 的实际 HTTP 服务", mode="native",
                  spec={"steps": [{"name": "measured-rpm-and-enforcing", "command":
                                   "set -e; tree --version | grep -F 'tree v1.8.0'; test \"$(getenforce)\" = Enforcing; " + LAUNCH}],
                        "checks": [{"name": "native-http", "type": "http", "url": "http://127.0.0.1:18080/"}]})
    precheck = post(client, scope + "compatibility-runs", snapshot_id=uploaded["id"], product_version_id=version["id"],
                    contract_version_id=contract["id"], artifact_id=app)
    plan = post(client, scope + "reproduction-plans", run_id=precheck["id"])
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="签名 RPM 与 SELinux 实测")
    return {"artifact_id": app, "plan_id": plan["id"], "contract_version_id": contract["id"], "recipe_id": recipe["id"]}


def view_guest(project, guest, password):
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, password, "1440x900")
        page.goto(f"{BASE}/projects/{project}/sandboxes/{guest}?panel=diff")
        expect(page.get_by_text("runtime.package.tree", exact=True)).to_be_visible()
        expect(page.get_by_text("security.selinux_mode", exact=True)).to_be_visible()
        page.get_by_text("离线依赖安装记录", exact=True).click()
        page.get_by_text("校验签名与元数据", exact=True).click()
        expect(page.locator("pre").filter(has_text=re.compile(r"Signature, key ID [0-9a-f]+: OK"))).to_be_visible()
        no_overflow(page)
        capture = screenshot(page, "1440x900", "offline-rocky-runtime")
        browser.close()
    return capture


def exercise(client, scope, template, delivery, browser_session, evidence):
    created = post(client, scope + "sandboxes", name="rocky-signed-rpm", template_id=template, plan_id=delivery["plan_id"], ttl_hours=1)
    guest = created["sandbox"]["id"]
    path = f"{scope}sandboxes/{guest}"
    evidence.update(guest=guest, job=created["job_id"])
    try:
        job = wait_job(client, created["job_id"], timeout=720)
        assert job["status"] == "SUCCEEDED", job["error"]
        running = client.get(path).raise_for_status().json()
        assert running["network_config"]["mode"] == "isolated"
        config = running["environment_config"]
        evidence["initial"] = config
        application = config["offline_package_application"]
        assert config["status"] == "APPLIED" and application["staging_cleaned"] is True, application
        assert application["before"][0]["measured"]["state"] != "installed"
        assert application["after"][0]["measured"] == {"state": "installed", "version": "1.8.0-10.el9"}
        assert any("Signature, key ID 350d275d: OK" in action["stdout"] for action in application["actions"])
        assert all(action["exit_code"] == 0 and "unshare --net" in action["command"] for action in application["actions"])
        project, password = browser_session
        evidence["runtime_capture"] = view_guest(project, guest, password)
        for action in ("stop", "start"):
            job = post(client, f"{path}/{action}")
            assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
        restarted = client.get(path).raise_for_status().json()["environment_config"]
        evidence["after_restart"] = restarted
        assert all(next(row for row in restarted["items"] if row["key"] == key)["status"] == "MATCH"
                   for key in ("security.selinux_mode", "runtime.package.tree"))
        deploy = post(client, scope + "deployment-runs", sandbox_id=guest, **delivery)
        assert wait_job(client, deploy["job_id"], timeout=240)["status"] == "SUCCEEDED"
        run = client.get(f"{scope}deployment-runs/{deploy['deployment_run']['id']}").raise_for_status().json()
        assert run["state"] == "SUCCEEDED" and run["result"]["checks_summary"]["passed"] == 1
        evidence["native_http"] = {"run": run["id"], "checks": run["result"]["checks_summary"]}
    finally:
        cleanup = client.delete(path).raise_for_status().json()
        evidence["cleanup"] = wait_job(client, cleanup["job_id"])["status"]
        assert evidence["cleanup"] == "SUCCEEDED"


def main():
    verified = json.loads((EVIDENCE / "rocky-9.9-guest.json").read_text(encoding="utf8"))
    credentials = json.loads(STAGE.read_text(encoding="utf-8-sig"))
    scope = f"projects/{verified['project']}/"
    evidence = {"image": verified["image"], "preflight": {}}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            token = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + token["access_token"]
            x86 = register_rpm(client, scope, "x86_64")
            arm = register_rpm(client, scope, "aarch64")
            evidence["rpm"] = x86
            for package, release, error in ((arm, "9.9", "OFFLINE_PACKAGE_ARCH_MISMATCH"),
                    ({**x86, "sha256": "0" * 64}, "9.9", "OFFLINE_ASSET_HASH_MISMATCH"),
                    (x86, "9.8", "OFFLINE_IMAGE_PROOF_REQUIRED")):
                response = client.post(scope + "sandbox-templates", json={"name": error, "os_image_id": verified["image"],
                    "init": {"offline_packages": {"version": 1, "rocky_release": release, "packages": [package]}}})
                assert response.status_code == 409 and response.json()["error_code"] == error
                evidence["preflight"][error] = response.status_code
            template, capture = create_template(verified["project"], verified["image"], x86, credentials["admin"])
            evidence.update(browser_template=template["id"], capture=capture)
            delivery = prepare_delivery(client, scope, verified["verification"]["guest_snapshot_id"])
            exercise(client, scope, template["id"], delivery, (verified["project"], credentials["admin"]), evidence)
            evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "rocky-9.9-rpm.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
