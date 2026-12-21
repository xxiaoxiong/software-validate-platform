"""Exercise real image registration, browser accessibility, and KVM evidence links."""
import json
import hashlib
import os
import re
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from managed_deployment import NODE, STAGE, post


def register_image(page, base, project, title, digest, evidence):
    page.goto(f"{base}/projects/{project}/admin")
    menu = page.get_by_role("navigation", name="系统管理栏目")
    menu.get_by_role("button", name="系统镜像", exact=True).click()
    expect(page).to_have_url(re.compile(r"/admin\?section=images$"))
    page.reload()
    expect(page.get_by_text("暂无系统镜像", exact=True)).to_be_visible()
    trigger = page.get_by_role("button", name="登记镜像", exact=True)
    trigger.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="登记镜像", exact=True)
    title_field = dialog.get_by_label("镜像名称", exact=True)
    expect(title_field).to_be_focused()
    for _ in range(12):
        page.keyboard.press("Tab")
        assert dialog.evaluate("(node) => node.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(trigger).to_be_focused()
    trigger.click()
    title_field.fill(title)
    backend = dialog.get_by_label("执行后端", exact=True)
    arch = dialog.get_by_label("目标架构", exact=True)
    backend.select_option("tcg")
    expect(arch).to_have_value("aarch64")
    expect(arch.locator("option")).to_have_count(1)
    backend.select_option("kvm")
    arch.select_option("x86_64")
    path = dialog.get_by_label("节点镜像文件名", exact=True)
    path.fill("a/b.img")
    dialog.get_by_role("button", name="提交登记", exact=True).click()
    expect(path).to_be_focused()
    assert not path.evaluate("(node) => node.validity.valid")
    path.fill("jammy-server-cloudimg-amd64.img")
    dialog.get_by_label("系统版本", exact=True).fill("22.04.5")
    dialog.get_by_label("镜像来源", exact=True).fill("https://cloud-images.ubuntu.com/jammy/")
    dialog.get_by_label("镜像许可", exact=True).fill("Ubuntu cloud image")
    dialog.get_by_label("镜像 SHA-256", exact=True).fill(digest.upper())
    for width, height in ((1280, 720), (1440, 900), (1920, 1080), (412, 892)):
        page.set_viewport_size({"width": width, "height": height})
        no_overflow(page)
        assert dialog.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1")
        size = f"{width}x{height}"
        evidence.setdefault("screenshots", {})[size] = screenshot(page, size, "image-registration-dialog")
    page.set_viewport_size({"width": 1440, "height": 900})
    with page.expect_response(lambda res: res.request.method == "POST" and res.url.endswith("/os-images")) as created:
        dialog.get_by_role("button", name="提交登记", exact=True).click()
    assert created.value.status == 201, created.value.text()[:250]
    expect(trigger).to_be_focused()
    image = created.value.json()
    assert image["sha256"] == digest and image["arch"] == "x86_64" and not image["verified"]
    search = page.get_by_label("搜索镜像", exact=True)
    search.fill("没有这个名称或文件")
    expect(page.get_by_text("没有匹配的镜像", exact=True)).to_be_visible()
    page.get_by_role("button", name="清除搜索", exact=True).click()
    expect(search).to_have_value("")
    search.fill(str(image["id"]))
    table = page.get_by_role("region", name="系统镜像记录", exact=True)
    row = table.get_by_role("row").filter(has=page.get_by_role("cell", name=title, exact=True))
    expect(row.get_by_text("未验证", exact=True)).to_be_visible()
    return image, row


def main():
    assert BASE == "http://127.0.0.1:18188"
    browser_channel = os.environ.get("VVP_BROWSER", "chrome")
    suffix = "" if browser_channel == "chrome" else "-edge"
    assert browser_channel in {"chrome", "msedge"}
    evidence = {"status": "INCOMPLETE", "browser": browser_channel}
    admin = json.loads(STAGE.read_text(encoding="utf8"))["admin"]
    prior = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
    digest = prior["actual_sha256"]
    with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=40, trust_env=False) as client:
        account = post(client, "auth/login", username="admin", password=admin)
        client.headers["Authorization"] = "Bearer " + account["access_token"]
        node = next(item for item in client.get("execution-nodes").raise_for_status().json() if item["name"] == NODE)
        node = post(client, f"execution-nodes/{node['id']}/sync")
        key = "image-workbench-" + uuid.uuid4().hex[:10]
        project = post(client, "projects", key=key, name="系统镜像工作台复测")["id"]
        scope = f"projects/{project}"
        title = "隔离原生部署兼容性验证工作台 Ubuntu 22.04 系统基础镜像"
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch(channel=browser_channel)
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                login(page, admin, "1440x900", project_id=project)
                img, row = register_image(page, BASE, project, title, digest, evidence)
                legacy = post(client, f"{scope}/os-images/{img['id']}/verify",
                              evidence_ref=f"artifacts/v2/test-evidence/browser-image.json#job-{prior['job_id']}",
                              checks={key: prior["checks"][key] for key in ("boot", "ssh", "collector")})
                assert legacy["verification"]["method"] == "legacy_manual"
                assert "guest_snapshot_id" not in legacy["verification"]
                page.reload()
                expect(page.get_by_role("button", name="系统镜像", exact=True)).to_have_attribute("aria-pressed", "true")
                expect(row.get_by_text("历史人工记录", exact=True)).to_be_visible()
                expect(row.get_by_role("link", name=re.compile(r"实测快照 #"))).to_have_count(0)
                evidence["legacy_marker"] = legacy["verification"]["method"]
                evidence["legacy_screen"] = screenshot(page, "1440x900", "image-record-legacy")
                row.get_by_role("button", name="运行实测", exact=True).click()
                probe = page.get_by_role("dialog", name="实测系统镜像", exact=True)
                expect(probe.get_by_label("执行节点", exact=True)).to_have_value(str(node["id"]))
                with page.expect_response(re.compile(r"/os-images/\d+/probe$")) as request:
                    probe.get_by_role("button", name="运行镜像实测", exact=True).click()
                assert request.value.status == 202
                job = request.value.json()["job_id"]
                page.get_by_role("link", name=f"打开镜像实测任务 #{job}", exact=True).click()
                expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=180_000)
                expect(page.get_by_text("临时 Guest 已清理，归档镜像实测证据", exact=True)).to_be_visible()
                events = client.get(f"jobs/{job}/events").raise_for_status().json()["items"]
                stages = [event["payload"]["stage"] for event in events if event["type"] == "image_probe_stage"]
                assert stages == ["image_identifying", "image_hashing", "sandbox_reserving", "sandbox_booting",
                                  "sandbox_ssh", "sandbox_configuring", "sandbox_collecting", "sandbox_verifying", "image_archiving"]
                stored = next(item for item in client.get(f"{scope}/os-images").raise_for_status().json()
                              if item["id"] == img["id"])
                proof = stored["verification"]
                assert stored["verified"] and proof["backend"] == "kvm" and proof["node_id"] == node["id"]
                assert proof["actual_sha256"] == digest and proof["job_id"] == job and all(proof["checks"].values())
                assert proof["config"]["cpu"]["baseline"].startswith("x86-64-v") and proof["collector_version"]
                snapshot_id = proof["guest_snapshot_id"]
                payload = client.get(f"{scope}/environment-snapshots/{snapshot_id}/raw").raise_for_status().content
                assert hashlib.sha256(payload).hexdigest() == proof["guest_snapshot_sha256"]
                sandbox = client.get(f"{scope}/sandboxes/{proof['sandbox_id']}").raise_for_status().json()
                assert sandbox["state"] == "DELETED" and sandbox["cleanup_status"] == "DONE"
                page.go_back()
                expect(page).to_have_url(re.compile(r"/admin\?section=images$"))
                expect(row.get_by_role("link", name=f"实测快照 #{snapshot_id}", exact=True)).to_be_visible()
                expect(page.get_by_text("加载中...", exact=True)).not_to_be_visible()
                action = row.get_by_role("button", name="运行实测", exact=True)
                assert action.evaluate("(node) => getComputedStyle(node).whiteSpace") == "nowrap"
                page.set_viewport_size({"width": 412, "height": 892})
                no_overflow(page)
                image_table = page.get_by_role("region", name="系统镜像记录", exact=True)
                assert image_table.evaluate("(node) => node.scrollWidth > node.clientWidth")
                evidence["narrow_list"] = screenshot(page, "412x892", "image-registration-proof")
                page.set_viewport_size({"width": 1440, "height": 900})
                evidence["verified_screen"] = screenshot(page, "1440x900", "image-registration-proof")
                row.get_by_role("link", name=f"实测快照 #{snapshot_id}", exact=True).click()
                expect(page).to_have_url(re.compile(rf"/environments/{snapshot_id}$"))
                evidence.update(status="PASS", project=project, image=img["id"], proof=proof, trace=stages)
                browser.close()
        finally:
            client.patch(scope, json={"archived": True}).raise_for_status()
            (EVIDENCE / f"browser-image-registration{suffix}.json").write_text(
                json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print("PASS keyboard registration, image search, actual KVM probe, raw snapshot and cleanup")


if __name__ == "__main__":
    main()
