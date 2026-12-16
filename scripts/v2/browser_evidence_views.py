"""Verify compatibility cells and knowledge evidence links using recorded sample runs."""
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, ROOT, login, no_overflow, screenshot


def matrix(page, sample):
    page.goto(f"{BASE}/projects/{PROJECT}/compatibility")
    page.get_by_label("产品版本").select_option(str(sample["product_version_id"]))
    actual = page.get_by_role("button", name=f"查看快照 {sample['snapshot_id']} 与制品 {sample['artifact_id']} 的证据", exact=True)
    def locate_cell():
        for _ in range(12):
            expect(page.get_by_role("region", name="环境与制品兼容性矩阵")).to_be_visible()
            if actual.is_visible():
                break
            next_page = page.get_by_role("button", name="下页环境")
            assert next_page.is_enabled()
            next_page.click()
        expect(actual).to_be_visible()

    locate_cell()
    no_overflow(page)
    grid_image = screenshot(page, "1440x900", "compatibility-grid")
    actual.click()
    detail = page.get_by_role("dialog", name="单元格证据")
    expect(detail.get_by_text("报告结论", exact=True).first).to_be_visible()
    expect(detail.get_by_role("link", name=re.compile(r"报告 #\d+")).first).to_be_visible()
    detail_image = screenshot(page, "1440x900", "compatibility-cell")
    detail.get_by_role("button", name="打开预检证据").first.click()
    expect(page.get_by_role("heading", name="判定明细")).to_be_visible()
    page.get_by_role("button", name="矩阵", exact=True).click()
    page.get_by_label("复现后端").select_option("tcg")
    locate_cell()
    actual.click()
    expect(detail.get_by_text("尚未验证", exact=True)).to_be_visible()
    detail.get_by_role("button", name="关闭", exact=True).click()
    return {"grid": grid_image, "detail": detail_image, "record_and_filtered_unknown": True}


def knowledge(page, report_id, sample_run):
    title = "V2 样例复测记录 · " + str(time.time_ns() // 1_000_000)
    text = "打开部署日志，核对实际服务检查，再用受控预览刷新样例页面。"
    page.goto(f"{BASE}/projects/{PROJECT}/knowledge")
    page.get_by_role("button", name="新建记录").click()
    dialog = page.get_by_role("dialog", name="新建问题记录")
    dialog.get_by_label("问题标题").fill(title)
    dialog.get_by_label("标签", exact=True).fill("离线样例，真实复测")
    dialog.get_by_label("症状").fill("部署状态已结束，需要复核实际证据。")
    dialog.get_by_label("修复步骤").fill(text)
    dialog.get_by_label("关联报告").select_option(str(report_id))
    dialog.get_by_label("关联部署").select_option(str(sample_run))
    with page.expect_response(re.compile(r"/knowledge-notes$")) as created:
        dialog.get_by_role("button", name="保存问题").click()
    assert created.value.status == 201
    note_id = created.value.json()["id"]
    expect(page.get_by_role("heading", name=title)).to_be_visible()
    page.get_by_role("button", name="复制步骤").click()
    expect(page.get_by_text("修复步骤已复制", exact=True)).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == text
    page.get_by_role("button", name="编辑", exact=True).click()
    editing = page.get_by_role("dialog", name="编辑问题记录")
    editing.get_by_label("原因").fill("记录关联了实测报告与部署运行。")
    editing.get_by_role("button", name="保存问题").click()
    expect(page.get_by_text("记录关联了实测报告与部署运行。", exact=True)).to_be_visible()
    page.get_by_role("button", name="按标签筛选 真实复测").first.click()
    expect(page.get_by_label("标签", exact=True).first).to_have_value("真实复测")
    expect(page.get_by_role("link", name=re.compile(title)).first).to_be_visible()
    image = screenshot(page, "1440x900", "knowledge-evidence")
    page.get_by_role("link", name=f"部署 #{sample_run}", exact=True).click()
    expect(page.get_by_role("heading", name="部署与检查", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name=re.compile(rf"^运行 #{sample_run} ·"))).to_be_visible()
    page.go_back()
    expect(page.get_by_role("heading", name=title)).to_be_visible()
    page.get_by_role("button", name="删除记录", exact=True).click()
    page.get_by_role("dialog", name="删除问题记录").get_by_role("button", name="删除记录", exact=True).click()
    expect(page.get_by_text("问题记录已删除", exact=True)).to_be_visible()
    return {"id": note_id, "report_id": report_id, "deployment_id": sample_run, "image": image, "deleted": True}


def reports(page, docker, attempt):
    report_id = docker["report"]["report_id"]
    page.goto(f"{BASE}/projects/{PROJECT}/reports")
    page.get_by_label("最终结论").select_option("PASS_IN_SCOPE")
    page.get_by_label("产品", exact=True).select_option(str(attempt["binding"]["product_id"]))
    page.get_by_label("产品版本").select_option(str(attempt["binding"]["product_version_id"]))
    page.locator(f'a[href$="?report={report_id}"]').click()
    expect(page.get_by_role("heading", name=f"报告 #{report_id}", exact=True)).to_be_visible()
    expect(page.get_by_text("2 / 2 项必测 · 已签验", exact=True)).to_be_visible()
    evidence = screenshot(page, "1440x900", "report-coverage")
    page.get_by_role("link", name=f"验证任务 #{docker['task_id']}", exact=True).click()
    expect(page.get_by_role("heading", name=re.compile(r"V2 样例 · Docker 部署"))).to_be_visible()
    expect(page.locator('.validation-history [aria-current="true"]')).to_be_visible()
    recovery = json.loads((EVIDENCE / "validation-recovery.json").read_text(encoding="utf8"))
    incomplete = recovery["recovered"]["report_id"]
    page.goto(f"{BASE}/projects/{PROJECT}/reports?report={incomplete}")
    page.get_by_role("link", name="打开验收步骤").click()
    expect(page.get_by_role("heading", name=re.compile(r"8\. 人工验收"))).to_be_visible()
    expect(page.get_by_role("button", name="提交签验")).to_be_disabled()
    return {"report": report_id, "task": docker["task_id"], "archive_coverage_and_task_link": True,
            "incomplete_report": incomplete, "incomplete_returns_to_acceptance": True, "image": evidence}


def main():
    sample = json.loads((ROOT / "artifacts/test-evidence/p5-deployment/docker-ok-run.json").read_text(encoding="utf8"))
    docker = json.loads((EVIDENCE / "browser-docker.json").read_text(encoding="utf8"))
    with sync_playwright() as automation:
        chromium = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        context = chromium.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda failure: errors.append(type(failure).__name__))
        login(page, os.environ["VVP_ADMIN_PASSWORD"], "1440x900")
        auth = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')")}
        task = page.request.get(f"{BASE}/api/v1/projects/{PROJECT}/validation-tasks/{docker['task_id']}", headers=auth)
        assert task.ok
        attempt = task.json()["current_attempt"]
        run_id = attempt["deployment_run_id"]
        results = {"matrix": matrix(page, sample), "knowledge": knowledge(page, docker["report"]["report_id"], run_id)}
        results["reports"] = reports(page, docker, attempt)
        assert not errors, errors
        chromium.close()
    (EVIDENCE / "browser-evidence-views.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("Browser verified compatibility cell evidence and knowledge create, edit, copy, evidence link, and cleanup")


if __name__ == "__main__":
    main()
