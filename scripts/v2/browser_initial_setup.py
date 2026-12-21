"""Prepare an empty, isolated control plane through the normal browser UI."""
import json
import os
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_workbench import EVIDENCE, ROOT, screenshot

BASE = "http://127.0.0.1:18188"
NODE = "vvp-v2-recovery-node"
SIZE = "1440x900"


def main():
    credentials_path = Path(os.environ.get("VVP_SETUP_CREDENTIALS", ROOT / "artifacts/v2/recovery-lab/credentials.json"))
    credentials = json.loads(credentials_path.read_text(encoding="utf8"))
    known = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
    image_name = "ubuntu-22.04-amd64"
    result = {"base": BASE, "checks": {}, "screenshots": {}}
    checks, images = result["checks"], result["screenshots"]

    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(BASE)
        page.get_by_label("用户名", exact=True).fill("admin")
        page.get_by_label("密码", exact=True).fill(credentials["admin"])
        page.get_by_role("button", name="登录", exact=True).click()
        expect(page.get_by_text("暂无可访问项目", exact=True)).to_be_visible()
        checks["empty_platform"] = True
        images["empty_platform"] = screenshot(page, SIZE, "initial-empty-platform")

        page.get_by_role("button", name="新建项目", exact=True).click()
        dialog = page.get_by_role("dialog", name="新建项目")
        dialog.get_by_label("项目名称").fill("全新工作台准备实测")
        dialog.get_by_label("项目标识").fill("browser-clean-workbench")
        with page.expect_response(re.compile(r"/api/v1/projects$")) as receipt:
            dialog.get_by_role("button", name="创建项目").click()
        assert receipt.value.status == 201
        project = receipt.value.json()["id"]
        result["project"] = project
        expect(page.get_by_role("heading", level=1, name="总览")).to_be_visible()
        page.get_by_role("link", name="系统管理", exact=True).click()
        nav = page.get_by_role("navigation", name="系统管理栏目")
        expect(page.get_by_text("暂无执行节点", exact=True)).to_be_visible()
        checks["real_project_created"] = True

        page.get_by_role("button", name="登记执行节点", exact=True).click()
        dialog = page.get_by_role("dialog", name="登记执行节点")
        dialog.get_by_label("节点名称").fill(NODE)
        dialog.get_by_label("已配置的 Agent 端点").fill(f"tcp://{NODE}:22200")
        dialog.get_by_label("授权中继地址（可选）").fill(NODE)
        dialog.get_by_label("Agent 令牌（TCP 必填）").fill(credentials["agent"])
        with page.expect_response(re.compile(r"/execution-nodes$")) as receipt:
            dialog.get_by_role("button", name="登记节点").click()
        assert receipt.value.status == 201
        node_id = receipt.value.json()["id"]
        result["node"] = node_id
        node = page.locator(".admin-node").filter(has=page.get_by_role("heading", name=NODE, exact=True))
        with page.expect_response(re.compile(rf"/execution-nodes/{node_id}/sync$")) as receipt:
            node.get_by_role("button", name="同步能力").click()
        assert receipt.value.status == 200
        capabilities = receipt.value.json()["capabilities"]
        assert capabilities["kvm"] and "jammy-server-cloudimg-amd64.img" in capabilities["allowed_images"]
        expect(node.get_by_text("可用", exact=True)).to_be_visible()
        checks["live_agent_registered_and_synchronized"] = True
        images["synchronized_node"] = screenshot(page, SIZE, "initial-synchronized-node")

        nav.get_by_role("button", name="系统镜像", exact=True).click()
        expect(page.get_by_text("暂无系统镜像", exact=True)).to_be_visible()
        page.get_by_role("button", name="登记镜像", exact=True).click()
        dialog = page.get_by_role("dialog", name="登记镜像", exact=True)
        dialog.get_by_label("镜像名称", exact=True).fill(image_name)
        dialog.get_by_label("系统版本", exact=True).fill("22.04.5")
        dialog.get_by_label("节点镜像文件名", exact=True).fill("jammy-server-cloudimg-amd64.img")
        dialog.get_by_label("镜像来源", exact=True).fill("https://cloud-images.ubuntu.com/jammy/")
        dialog.get_by_label("镜像许可", exact=True).fill("Ubuntu cloud image")
        dialog.get_by_label("镜像 SHA-256", exact=True).fill(known["actual_sha256"])
        with page.expect_response(lambda res: res.request.method == "POST" and res.url.endswith("/os-images")) as receipt:
            dialog.get_by_role("button", name="提交登记", exact=True).click()
        assert receipt.value.status == 201
        image = receipt.value.json()
        result["image"] = image["id"]
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=image_name, exact=True))
        expect(row.get_by_text("未验证", exact=True)).to_be_visible()
        row.get_by_role("button", name="运行实测").click()
        dialog = page.get_by_role("dialog", name="实测系统镜像")
        expect(dialog.get_by_label("执行节点")).to_have_value(str(node_id))
        with page.expect_response(re.compile(r"/os-images/\d+/probe$")) as receipt:
            dialog.get_by_role("button", name="运行镜像实测").click()
        assert receipt.value.status == 202
        job_id = receipt.value.json()["job_id"]
        page.get_by_role("link", name=f"打开镜像实测任务 #{job_id}").click()
        expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
        expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=180000)
        images["image_probe"] = screenshot(page, SIZE, "initial-image-probe")
        result["probe_job"] = job_id

        page.get_by_role("link", name="系统管理", exact=True).click()
        nav.get_by_role("button", name="系统镜像", exact=True).click()
        expect(row.get_by_text("系统验证记录", exact=True)).to_be_visible()
        token = page.evaluate("localStorage.getItem('vvp_token')")
        stored = page.request.get(f"{BASE}/api/v1/projects/{project}/os-images", headers={"Authorization": f"Bearer {token}"})
        assert stored.ok
        proof = next(item["verification"] for item in stored.json() if item["id"] == image["id"])
        assert proof["job_id"] == job_id and proof["node_id"] == node_id and proof["method"] == "agent_boot"
        assert proof["actual_sha256"] == known["actual_sha256"] and all(proof["checks"].values())
        result["verification"] = proof
        checks["registered_image_actually_booted_collected_and_cleaned"] = True

        nav.get_by_role("button", name="环境模板", exact=True).click()
        expect(page.get_by_text("暂无环境模板", exact=True)).to_be_visible()
        page.get_by_label("模板名称", exact=True).fill("已验证 Jammy 数据盘基线")
        page.get_by_label("模板系统镜像").select_option(str(image["id"]))
        page.get_by_text("Guest 系统参数与数据盘", exact=True).click()
        page.get_by_label("数据盘文件系统").select_option("ext4")
        with page.expect_response(re.compile(r"/sandbox-templates$")) as receipt:
            page.get_by_role("button", name="创建模板", exact=True).click()
        assert receipt.value.status == 201
        template = receipt.value.json()
        assert template["os_image_id"] == image["id"] and template["init"]["data_disk"] == {"fs_type": "ext4", "gib": 5, "mount_point": "/data"}
        expect(page.get_by_role("cell", name=template["name"], exact=True)).to_be_visible()
        result["template"] = template["id"]
        checks["template_bound_to_verified_image"] = True
        images["template"] = screenshot(page, SIZE, "initial-verified-template")
        browser.close()

    (EVIDENCE / "browser-initial-setup.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"Verified empty workbench preparation through Chrome, project {project}, image probe {job_id}")


if __name__ == "__main__":
    main()
