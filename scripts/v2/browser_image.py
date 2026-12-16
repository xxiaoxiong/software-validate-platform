"""Run the workbench's real image probe against the lab's registered Jammy image."""
import json
import os
import re

from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, screenshot


def main():
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, os.environ["VVP_ADMIN_PASSWORD"], "1440x900")
        page.goto(f"{BASE}/projects/{PROJECT}/admin")
        page.get_by_role("navigation", name="系统管理栏目").get_by_role("button", name="系统镜像").click()
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name="ubuntu-22.04-amd64", exact=True))
        row.get_by_role("button", name="运行实测", exact=True).click()
        modal = page.get_by_role("dialog", name="实测系统镜像")
        expect(modal.get_by_label("执行节点")).to_have_value("1")
        with page.expect_response(re.compile(r"/os-images/\d+/probe$")) as response:
            modal.get_by_role("button", name="运行镜像实测").click()
        assert response.value.status == 202
        job_id = response.value.json()["job_id"]
        page.get_by_role("link", name=re.compile("打开镜像实测任务")).click()
        expect(page.get_by_role("heading", name="事件时间线")).to_be_visible()
        expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=180000)
        screenshot(page, "1440x900", "image-probe-timeline")
        page.goto(f"{BASE}/projects/{PROJECT}/admin")
        page.get_by_role("navigation", name="系统管理栏目").get_by_role("button", name="系统镜像").click()
        expect(row.get_by_text("系统验证记录")).to_be_visible()
        platform = page.request.get(BASE + f"/api/v1/projects/{PROJECT}/os-images", headers={
            "Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')"),
        })
        assert platform.ok
        record = next(image["verification"] for image in platform.json() if image["name"] == "ubuntu-22.04-amd64")
        assert record["job_id"] == job_id and record["method"] == "agent_boot"
        assert record["guest_facts"]["cpu.arch"] in {"x86_64", "amd64"}
        assert all(record["checks"].values()) and record["guest_snapshot_id"] and record["actual_sha256"]
        path = EVIDENCE / "browser-image.json"
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        browser.close()
        print("Image probe", job_id, "snapshot", record["guest_snapshot_id"], "cleanup verified")


if __name__ == "__main__":
    main()
