"""Exercise checksum-bound Ubuntu DEB configuration on real isolated KVM Guests."""
import hashlib
import json
import os
import re
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot
from guest_profile import wait_job
from managed_deployment import LAUNCH, artifact, post

ASSETS = ROOT / "artifacts/v2/offline-dependencies"


def register_deb(client, scope, metadata_name, origin, license_id):
    fields = dict(re.findall(r"^(Filename|SHA256|Package|Architecture|Version): (.+)$",
                             (ASSETS / metadata_name).read_text(encoding="utf8"), flags=re.MULTILINE))
    package = ASSETS / fields["Filename"].rsplit("/", 1)[-1]
    with package.open("rb") as handle:
        assert hashlib.file_digest(handle, "sha256").hexdigest() == fields["SHA256"]
    artifact_id = artifact(client, scope, None, "deb", "", package)
    registered = client.get(f"{scope}artifacts/{artifact_id}").raise_for_status().json()
    details = registered["analysis"]["details"]
    assert registered["state"] == "READY" and details["package"] == fields["Package"] and details["version"] == fields["Version"]
    assert details["architecture"] == fields["Architecture"]
    return {"artifact_id": artifact_id, "sha256": fields["SHA256"], "source": origin + fields["Filename"], "license": license_id}


def browser_template(project, image, assets, secret):
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, secret, "1440x900")
        page.goto(f"{BASE}/projects/{project}/admin")
        page.get_by_role("button", name="环境模板", exact=True).click()
        page.get_by_label("模板名称", exact=True).fill("Ubuntu Jammy 固定离线依赖")
        page.get_by_label("模板系统镜像").select_option(str(image))
        page.get_by_text("Guest 系统参数与数据盘", exact=True).click()
        page.get_by_label("数据盘文件系统").select_option("xfs")
        page.get_by_label("数据盘大小（GiB）").fill("5")
        page.get_by_label("数据盘挂载点").fill("/data")
        page.get_by_text("Ubuntu 离线依赖", exact=True).click()
        for asset in assets:
            page.get_by_label("查找离线 DEB").fill(f"#{asset['artifact_id']}")
            page.get_by_role("button", name="查找离线制品").click()
            page.get_by_label("环境依赖制品").select_option(str(asset["artifact_id"]))
            page.get_by_label("离线依赖来源").fill(asset["source"])
            page.get_by_label("离线依赖许可证").fill(asset["license"])
            page.get_by_role("button", name="加入离线清单").click()
        expect(page.get_by_role("button", name="移除 tree_2.0.2-1_amd64.deb")).to_be_visible()
        image_path = screenshot(page, "1440x900", "offline-ubuntu-dependency")
        with page.expect_response(re.compile(r"/sandbox-templates$")) as receipt:
            page.get_by_role("button", name="创建模板", exact=True).click()
        assert receipt.value.status == 201, receipt.value.json().get("error_code")
        result = receipt.value.json()
        assert result["init"]["offline_packages"]["packages"] == assets
        assert result["init"]["data_disk"] == {"fs_type": "xfs", "mount_point": "/data", "gib": 5}
        browser.close()
    return result, image_path


def verify_environment(client, scope, template_id, plan, base_deploy, label):
    created = post(client, scope + "sandboxes", name=f"offline-{label}", template_id=template_id, plan_id=plan, ttl_hours=1)
    sid = created["sandbox"]["id"]
    path = f"{scope}sandboxes/{sid}"
    evidence = {"sandbox": sid, "creation_job": created["job_id"]}
    try:
        job = wait_job(client, created["job_id"], timeout=220)
        assert job["status"] == "SUCCEEDED", job["error"]
        sandbox = client.get(path).raise_for_status().json()
        assert sandbox["network_config"]["mode"] == "isolated"
        config = sandbox["environment_config"]
        evidence.update(config=config, reproduction=sandbox["repro_status"])
        application = config["offline_package_application"]
        if label == "missing-dependency":
            assert config["status"] == "FAILED" and sandbox["repro_status"] == "BLOCKED", application
            assert any(action["exit_code"] != 0 for action in application["actions"])
            assert any("libx" in action["stderr"] for action in application["actions"])
            result = client.post(scope + "deployment-runs", json={**base_deploy, "sandbox_id": sid})
            assert result.status_code == 409 and result.json()["error_code"] == "REPRO_GATE_BLOCKED"
            evidence["deployment_denial"] = result.json()["error_code"]
        else:
            assert config["status"] == "APPLIED" and application["staging_cleaned"] is True, application
            assert application["before"][0]["measured"]["state"] != "installed"
            assert application["after"][0]["measured"] == {"state": "installed", "version": "2.0.2-1"}
            assert all(action["exit_code"] == 0 and "unshare --net" in action["command"] for action in application["actions"])
            disk = next(item for item in config["items"] if item["key"] == "filesystem.data_disk")
            assert disk["status"] == "MATCH" and disk["measured"]["size_bytes"] == 5 * 1024**3
            assert disk["measured"]["fs_type"] == "xfs" and disk["measured"]["target"] == "/data"
            assert application["data_disk_provision"]["exit_code"] == 0
            for action in ("stop", "start"):
                job = post(client, f"{path}/{action}")
                assert wait_job(client, job["job_id"])["status"] == "SUCCEEDED"
            restarted = client.get(path).raise_for_status().json()["environment_config"]
            assert any(row["key"] == "runtime.package.tree" and row["status"] == "MATCH" for row in restarted["items"])
            assert any(row["key"] == "filesystem.data_disk" and row["status"] == "MATCH" for row in restarted["items"])
            evidence["measured_after_start"] = restarted["measured_at"]
            reset = post(client, f"{path}/reset")
            assert wait_job(client, reset["job_id"], timeout=220)["status"] == "SUCCEEDED"
            reset_config = client.get(path).raise_for_status().json()["environment_config"]
            assert reset_config["status"] == "APPLIED"
            reset_application = reset_config["offline_package_application"]
            assert reset_application["before"][0]["measured"]["state"] != "installed"
            assert reset_application["after"][0]["measured"] == application["after"][0]["measured"]
            evidence["reset"] = {"job": reset["job_id"], "config": reset_config}
            run = post(client, scope + "deployment-runs", **base_deploy, sandbox_id=sid)
            assert wait_job(client, run["job_id"], timeout=175)["status"] == "SUCCEEDED"
            confirmed = client.get(f"{scope}deployment-runs/{run['deployment_run']['id']}").raise_for_status().json()
            assert confirmed["state"] == "SUCCEEDED" and confirmed["result"]["checks_summary"]["passed"] == 1
            evidence["native_http_deployment"] = confirmed["id"]
    finally:
        deleted = client.delete(path).raise_for_status().json()
        assert wait_job(client, deleted["job_id"])["status"] == "SUCCEEDED"
        assert client.get(path).raise_for_status().json()["cleanup_status"] == "DONE"
        evidence["cleanup_job"] = deleted["job_id"]
        (EVIDENCE / f"offline-deb-{label}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return evidence


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False) as client:
        credential = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + credential["access_token"]
        project = post(client, "projects", key=f"v2-offline-debs-{int(time.time())}", name="离线环境依赖实测")
        scope = f"projects/{project['id']}/"
        known = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
        image = post(client, scope + "os-images", name="ubuntu-22.04-amd64", arch="x86_64", os_version="22.04.5",
                     path="jammy-server-cloudimg-amd64.img", format="qcow2", sha256=known["actual_sha256"],
                     source="https://cloud-images.ubuntu.com/jammy/", license="Ubuntu cloud image", machine="q35")
        node = next(row for row in client.get("execution-nodes").raise_for_status().json() if row["name"] == "lab-node-1")
        probe = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
        image_job = wait_job(client, probe["job_id"], timeout=180)
        assert image_job["status"] == "SUCCEEDED"
        archive = "https://archive.ubuntu.com/ubuntu/"
        deb = register_deb(client, scope, "tree-jammy-index.txt", archive, "GPL-2.0-or-later")
        arm = register_deb(client, scope, "tree-jammy-arm64-index.txt", "https://ports.ubuntu.com/ubuntu-ports/", "GPL-2.0-or-later")
        missing = register_deb(client, scope, "x11-utils-jammy-index.txt", archive, "LicenseRef-Ubuntu-Package-Copyright")
        xfs = register_deb(client, scope, "xfsprogs-jammy-index.txt", archive, "LicenseRef-Ubuntu-Package-Copyright")
        template, capture = browser_template(project["id"], image["id"], [deb, xfs], secret)

        def profile_template(name, asset, release="22.04"):
            return client.post(scope + "sandbox-templates", json={"name": name, "os_image_id": image["id"],
                               "init": {"offline_packages": {"version": 1, "ubuntu_release": release, "packages": [asset]}}})

        rejects = {}
        for name, asset, release, code, status in (
            ("wrong-arch", arm, "22.04", "OFFLINE_PACKAGE_ARCH_MISMATCH", 409),
            ("wrong-sha", {**deb, "sha256": "0" * 64}, "22.04", "OFFLINE_ASSET_HASH_MISMATCH", 409),
            ("missing-asset", {**deb, "artifact_id": 2**31 - 1}, "22.04", "OFFLINE_ASSET_MISSING", 404),
            ("wrong-release", deb, "24.04", "OFFLINE_IMAGE_PROOF_REQUIRED", 409),
        ):
            rejected = profile_template(name, asset, release)
            assert rejected.status_code == status and rejected.json()["error_code"] == code
            rejects[name] = code
        fail_template = profile_template("missing-library-sample", missing).raise_for_status().json()
        measured = image_job["result"]["guest_snapshot_id"]
        source = client.get(f"{scope}environment-snapshots/{measured}/raw").raise_for_status().content
        snapshot = client.post(scope + "environment-reports/import",
                               files={"file": ("measured-jammy.json", source, "application/json")},
                               data={"host_alias": "measured-jammy-target"}).raise_for_status().json()
        product = post(client, scope + "products", name="使用离线 tree 依赖的原生样例")
        version = post(client, f"{scope}products/{product['id']}/versions", version="1.0")
        contract = post(client, f"{scope}product-versions/{version['id']}/contracts", rules=[
            {"id": "amd64", "fact_key": "cpu.arch", "operator": "eq", "expected": "x86_64", "severity": "blocker"}])
        post(client, f"{scope}contracts/{contract['id']}/publish")
        app = artifact(client, scope, version["id"], "script", "native", ROOT / "testdata/smoke/app.py")
        recipe = post(client, f"{scope}product-versions/{version['id']}/recipes", name="tree version with actual service", mode="native",
                      spec={"steps": [{"name": "verify-bind-and-start", "command": "set -e; tree --version | grep -F 'tree v2.0.2'; " + LAUNCH}],
                            "checks": [{"name": "http", "type": "http", "url": "http://127.0.0.1:18080/"}]})
        checked = post(client, scope + "compatibility-runs", snapshot_id=snapshot["id"], product_version_id=version["id"],
                       contract_version_id=contract["id"], artifact_id=app)
        plan = post(client, scope + "reproduction-plans", run_id=checked["id"])
        post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="Ubuntu DEB 离线实机部署")
        deployment = {"artifact_id": app, "recipe_id": recipe["id"], "plan_id": plan["id"], "contract_version_id": contract["id"]}
        positive = verify_environment(client, scope, template["id"], plan["id"], deployment, "success")
        negative = verify_environment(client, scope, fail_template["id"], plan["id"], deployment, "missing-dependency")
        evidence = {"project": project["id"], "image_probe": probe["job_id"], "target_source_snapshot": measured,
                    "plan": plan["id"], "negative_preflight": rejects,
                    "template_screenshot": capture, "actual_install": positive, "actual_failure": negative}
        (EVIDENCE / "offline-deb-provisioning.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("Signed Ubuntu DEBs: real isolated installation, restart, deployment, and negative authorization gates verified")


if __name__ == "__main__":
    main()
