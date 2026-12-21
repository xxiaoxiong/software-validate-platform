"""Validate stale image proof and recovery on a disposable KVM node."""
import json
import subprocess
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_reproduction_revision import SECOND_NODE, prepare_other_node
from browser_workbench import BASE, EVIDENCE, ROOT, login, screenshot
from guest_profile import wait_job
from managed_deployment import STAGE, post

IMAGE = "/var/lib/libvirt/images/jammy-server-cloudimg-amd64.img"


def node_command(*args):
    return subprocess.check_output(["docker", "exec", SECOND_NODE, *args], cwd=ROOT, text=True, timeout=30).strip()


def registered_image(client, scope):
    images = client.get(scope + "os-images").raise_for_status().json()
    return next(item for item in images if item["name"] == "ubuntu-22.04-second-kvm")


def check_browser(project, image, password):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, password, "1440x900", project_id=project)
        page.goto(f"{BASE}/projects/{project}/admin")
        page.get_by_role("navigation", name="系统管理栏目").get_by_role("button", name="系统镜像", exact=True).click()
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=image["name"], exact=True))
        expect(row.get_by_text("实测证据已失效", exact=True)).to_be_visible()
        expect(row.get_by_text("节点文件摘要与登记不一致", exact=False)).to_be_visible()
        row.scroll_into_view_if_needed()
        return screenshot(page, "1440x900", "image-proof-invalidated")


def main():
    assert BASE == "http://127.0.0.1:18188"
    evidence = {"status": "INCOMPLETE"}
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
        account = post(client, "auth/login", username="admin", password=credentials["admin"])
        client.headers["Authorization"] = "Bearer " + account["access_token"]
        name = f"{SECOND_NODE}-proof-{uuid.uuid4().hex[:8]}"
        project = post(client, "projects", name=name, key=name)["id"]
        scope = f"projects/{project}/"
        try:
            node, _, probe, _ = prepare_other_node(client, scope, name)
            image = registered_image(client, scope)
            proof = image["verification"]
            assert image["verified"] and proof["node_id"] == node and proof["job_id"] == probe
            path = f"{scope}os-images/{image['id']}"
            original = node_command("sha256sum", IMAGE).split()[0]
            assert original == image["sha256"]
            original_size = node_command("stat", "-c", "%s", IMAGE)
            try:
                node_command("truncate", "-s", "+512", IMAGE)
                observed = node_command("sha256sum", IMAGE).split()[0]
                assert observed != original
                changed = post(client, path + "/probe", node_id=node)["job_id"]
                result = wait_job(client, changed, timeout=180)
                assert result["status"] == "FAILED"
                stale = registered_image(client, scope)
                assert not stale["verified"] and stale["verification"]["previous_proof"] == proof
                assert stale["verification"]["reason"] == "IMAGE_DIGEST_MISMATCH"
                assert stale["verification"]["observed"]["actual_sha256"] == observed
                manual = client.post(path + "/verify", json={
                    "evidence_ref": f"previous-image-probe-{probe}", "checks": proof["checks"],
                })
                assert manual.status_code == 409 and manual.json()["error_code"] == "SYSTEM_EVIDENCE_FIXED"
                assert not node_command("virsh", "list", "--all", "--name")
                evidence.update(project=project, node=node, original=proof, invalidated=stale["verification"])
                evidence["browser"] = check_browser(project, image, credentials["admin"])
            finally:
                node_command("truncate", "-s", original_size, IMAGE)
            assert node_command("sha256sum", IMAGE).split()[0] == original
            recovery = post(client, path + "/probe", node_id=node)["job_id"]
            assert wait_job(client, recovery, timeout=220)["status"] == "SUCCEEDED"
            replacement = registered_image(client, scope)
            assert replacement["verified"] and replacement["verification"]["job_id"] == recovery
            assert replacement["verification"]["guest_snapshot_id"] != proof["guest_snapshot_id"]
            assert not node_command("virsh", "list", "--all", "--name")
            evidence.update(status="PASS", recovered=replacement["verification"])
        finally:
            for item in client.get("execution-nodes").raise_for_status().json():
                if item["name"] == name and item["enabled"]:
                    client.patch(f"execution-nodes/{item['id']}/admission", json={"enabled": False}).raise_for_status()
            client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
            (EVIDENCE / "image-probe-invalidation.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("PASS actual KVM image digest mismatch, proof invalidation and revalidation")


if __name__ == "__main__":
    main()
