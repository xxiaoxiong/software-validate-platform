"""Verify an actual ARM64 image from the browser on a disposable offline control plane."""
import hashlib
import re

import httpx
from playwright.sync_api import expect, sync_playwright


def exercise_image_probe(base, admin, agent, digest, evidence_dir):
    project = "projects/1"
    with httpx.Client(base_url=f"{base}/api/v1/", timeout=45, trust_env=False) as client:
        account = client.post("auth/login", json={"username": "admin", "password": admin}).raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + account["access_token"]
        node = client.post("execution-nodes", json={
            "name": "offline-arm", "endpoint": "tcp://arm-lab:22200", "relay_host": "arm-lab", "agent_token": agent,
        }).raise_for_status().json()
        node_id = node["id"]
        node = client.post(f"execution-nodes/{node_id}/sync").raise_for_status().json()
        assert node["capabilities"]["tcg_isolated"] and node["capabilities"]["tcg_arches"] == ["arm64"]
        assert not node["capabilities"]["kvm"]
        image_path = f"{project}/os-images"

        with sync_playwright() as play:
            browser = play.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(f"{base}/{project}/admin")
            page.get_by_label("用户名", exact=True).fill("admin")
            page.get_by_label("密码", exact=True).fill(admin)
            page.get_by_role("button", name="登录", exact=True).click()
            menu = page.get_by_role("navigation", name="系统管理栏目")
            menu.get_by_role("button", name="系统镜像", exact=True).click()
            page.get_by_role("button", name="登记镜像", exact=True).click()
            register = page.get_by_role("dialog", name="登记镜像", exact=True)
            register.get_by_label("镜像名称", exact=True).fill("ubuntu-22.04-arm64")
            register.get_by_label("执行后端", exact=True).select_option("tcg")
            expect(register.get_by_label("目标架构", exact=True)).to_have_value("aarch64")
            register.get_by_label("系统版本", exact=True).fill("22.04.5")
            register.get_by_label("镜像来源", exact=True).fill("https://cloud-images.ubuntu.com/jammy/")
            register.get_by_label("镜像许可", exact=True).fill("Ubuntu cloud image")
            register.get_by_label("节点镜像文件名", exact=True).fill("jammy-server-cloudimg-arm64.img")
            register.get_by_label("镜像 SHA-256", exact=True).fill(digest)
            page.screenshot(path=evidence_dir / "tcg-image-registration.jpg", type="jpeg", quality=87)
            with page.expect_response(lambda res: res.request.method == "POST" and res.url.endswith("/os-images")) as registered:
                register.get_by_role("button", name="提交登记", exact=True).click()
            assert registered.value.status == 201, (registered.value.status, registered.value.text()[:350])
            image = registered.value.json()
            assert not image["verified"] and image["boot_mode"] == "uefi" and image["backend"] == "tcg"
            probe_path = f"{image_path}/{image['id']}/probe"
            admission = f"execution-nodes/{node_id}/admission"
            client.patch(admission, json={"enabled": False}).raise_for_status()
            try:
                denied = client.post(probe_path, json={"node_id": node_id})
                assert denied.status_code == 409 and denied.json()["error_code"] == "IMAGE_PROBE_UNAVAILABLE"
            finally:
                client.patch(admission, json={"enabled": True}).raise_for_status()
            row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=image["name"], exact=True))
            row.get_by_role("button", name="运行实测", exact=True).click()
            dialog = page.get_by_role("dialog", name="实测系统镜像")
            expect(dialog.get_by_text(re.compile("实测结果仅用于功能诊断"))).to_be_visible()
            expect(dialog.get_by_label("执行节点", exact=True)).to_have_value(str(node_id))
            page.screenshot(path=evidence_dir / "tcg-probe-dialog.jpg", type="jpeg", quality=87)
            with page.expect_response(re.compile(r"/os-images/\d+/probe$")) as request:
                dialog.get_by_role("button", name="运行镜像实测", exact=True).click()
            assert request.value.status == 202, request.value.text()[:250]
            job_id = request.value.json()["job_id"]
            duplicate = client.post(probe_path, json={"node_id": node_id}).raise_for_status().json()
            assert duplicate == {"job_id": job_id, "duplicate": True}
            page.get_by_role("link", name=f"打开镜像实测任务 #{job_id}", exact=True).click()
            expect(page.get_by_role("heading", name="事件时间线", exact=True)).to_be_visible()
            expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=600_000)
            expect(page.get_by_text("临时 Guest 已清理，归档镜像实测证据", exact=True)).to_be_visible()
            page.screenshot(path=evidence_dir / "tcg-probe-finished.jpg", type="jpeg", quality=87)

            registered = next(item for item in client.get(image_path).raise_for_status().json() if item["id"] == image["id"])
            proof = registered["verification"]
            assert registered["verified"] and proof["method"] == "agent_boot"
            assert proof["scope"] == "diagnostic" and proof["backend"] == "tcg"
            assert proof["node_id"] == node_id and proof["job_id"] == job_id and proof["actual_sha256"] == digest
            assert proof["config"]["network"]["mode"] == "isolated" and all(proof["checks"].values())
            assert proof["config"]["cpu"]["model"] == "cortex-a72" and proof["collector_version"]
            assert proof["guest_facts"]["cpu.arch"] == "aarch64" and proof["guest_facts"]["os.id"] == "ubuntu"
            assert proof["guest_facts"]["os.version_id"] == "22.04" and proof["guest_facts"]["os.kernel_release"]
            sandbox = client.get(f"{project}/sandboxes/{proof['sandbox_id']}").raise_for_status().json()
            assert sandbox["state"] == "DELETED" and sandbox["cleanup_status"] == "DONE"
            snapshot_id = proof["guest_snapshot_id"]
            payload = client.get(f"{project}/environment-snapshots/{snapshot_id}/raw").raise_for_status().content
            assert hashlib.sha256(payload).hexdigest() == proof["guest_snapshot_sha256"]
            page.goto(f"{base}/{project}/admin")
            menu.get_by_role("button", name="系统镜像", exact=True).click()
            expect(row.get_by_text("仅限 ARM64 功能诊断", exact=True)).to_be_visible()
            row.get_by_role("link", name=f"实测快照 #{snapshot_id}", exact=True).click()
            expect(page).to_have_url(re.compile(rf"/environments/{snapshot_id}$"))
            browser.close()

        result = {"status": "PASS", "node": node, "image": image["id"], "proof": proof,
                  "sandbox_cleanup": sandbox["cleanup_status"], "disabled_node_denied": denied.json()["error_code"]}
        return result
