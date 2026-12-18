"""Validate the V2 workflow in Chrome using the real project-local delivery samples."""
import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import post


def verify_step_log(page, client, run_id, name=None):
    region = page.get_by_role("region", name="部署步骤", exact=True)
    button = region.get_by_role("button", name=f"查看日志 {name}" if name else re.compile(r"^查看日志 "), exact=bool(name)).first
    expect(button).to_be_visible(timeout=60000)
    with page.expect_response(re.compile(rf"/deployment-runs/{run_id}/steps/\d+/log$")) as receipt:
        button.click()
    assert receipt.value.status == 200 and receipt.value.headers["cache-control"] == "no-store"
    log = receipt.value.json()
    assert log["shown_bytes"] <= 65536 and len(log["sha256"]) == 64
    if not log["truncated"]:
        assert hashlib.sha256(log["text"].encode()).hexdigest() == log["sha256"]
    rendered = page.get_by_label("脱敏日志内容")
    expect(rendered).to_contain_text("--- stdout ---")
    page.get_by_role("button", name="复制脱敏日志").click()
    expect(page.get_by_text("已复制脱敏日志。", exact=True)).to_be_visible()
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.replace("\r\n", "\n").endswith(log["text"].replace("\r\n", "\n"))
    path = receipt.value.url.split("/api/v1/", 1)[1]
    other_project = next(p["id"] for p in client.get("projects").raise_for_status().json() if p["id"] != PROJECT)
    wrong_scope = path.replace(f"projects/{PROJECT}/", f"projects/{other_project}/", 1)
    assert client.get(wrong_scope).status_code == 404
    no_overflow(page)
    rendered.scroll_into_view_if_needed()
    view = screenshot(page, "1440x900", "deployment-failed-log" if name else "deployment-live-log")
    page.get_by_role("button", name="关闭日志").click()
    expect(button).to_be_focused()
    return {"stored_sha256": log["sha256"], "bytes": log["shown_bytes"], "exit_line": log["text"].splitlines()[-1],
            "wrong_project_http": 404, "copy_matches": True, "focus_restored": True, "screenshot": view}


def verify_deployment_workspace(page, client, run_id, job_id, task_url, docker):
    base = f"{BASE}/projects/{PROJECT}/deployments"
    mode = "docker" if docker else "native"
    page.goto(f"{base}?mode={mode}&state=SUCCEEDED")
    page.get_by_role("link", name=f"运行 #{run_id}", exact=True).click()
    assert urlsplit(page.url).path.endswith(f"/deployments/{run_id}")
    expect(page.get_by_role("heading", name=f"部署 #{run_id}", exact=True)).to_be_visible()
    run_path = f"projects/{PROJECT}/deployment-runs/{run_id}"
    before = client.get(run_path).raise_for_status().json()
    steps = before["steps"]
    if docker:
        probe = next(step for step in steps if step["name"] == "docker-presence")
        assert probe["status"] == "WARNING" and probe["exit_code"] == 3
        assert any(step["name"] == "install-docker" and step["status"] == "SUCCEEDED" for step in steps)
        expect(page.get_by_role("row").filter(has_text="docker-presence")).to_contain_text("需关注")
    recorded = client.get(f"jobs/{job_id}/events").raise_for_status().json()["items"]
    events = [event for event in recorded if event["type"] == "step_finished"]
    assert [event["payload"]["step_seq"] for event in events] == [step["seq"] for step in steps]
    nav = page.get_by_role("navigation", name="部署工作区")
    nav.get_by_role("link", name="自动检查").click()
    expect(nav.get_by_role("link", name="自动检查")).to_have_attribute("aria-current", "page")
    with page.expect_response(re.compile(rf"/deployment-runs/{run_id}/checks$")) as response:
        page.get_by_role("button", name="重新执行检查").click()
    assert response.value.status == 202
    checks_job = response.value.json()["job_id"]
    assert wait_job(client, checks_job)["status"] == "SUCCEEDED"
    expect(page.get_by_label("检查轮次", exact=True)).to_be_visible(timeout=20000)
    after = client.get(run_path).raise_for_status().json()
    assert after["job_id"] == before["job_id"] and after["steps"] == steps
    assert len(after["check_runs"]) == len(before["check_runs"]) + 1
    table = page.get_by_role("region", name="自动检查结果")
    expect(table.get_by_role("columnheader", name="Guest 实测")).to_be_visible()
    page.get_by_label("检查轮次", exact=True).select_option(str(before["check_runs"][0]["id"]))
    expect(table.get_by_text("通过", exact=True).first).to_be_visible()
    nav.get_by_role("link", name="环境漂移").click()
    page.reload()
    expect(page.get_by_role("navigation", name="部署工作区").get_by_role("link", name="环境漂移")).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("region", name="部署前后环境漂移")).to_be_visible()
    no_overflow(page)
    view = screenshot(page, "1440x900", "deployment-detail-drift")
    page.get_by_role("link", name="返回部署列表").click()
    expect(page.get_by_label("执行模式")).to_have_value(mode)
    expect(page.get_by_label("部署状态")).to_have_value("SUCCEEDED")
    page.goto(task_url)
    page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="人工验收").click()
    return {"run": run_id, "step_events": len(events), "checks_job": checks_job, "check_rounds": len(after["check_runs"]),
            "original_deployment_unchanged": True, "checks_and_drift_tabs": True, "list_filters_restored": True,
            "workspace_screenshot": view, "offline_docker_probe_warned": docker}


def publish_optional_probe(client, scope, sample):
    path = f"{scope}product-versions/{sample['product_version_id']}/recipes"
    choices = client.get(path).raise_for_status().json()
    title = "V2 工程样例 · 可选文件检查"
    existing = next((choice for choice in choices if choice["name"] == title), None)
    if existing:
        return existing["id"]
    original = next(choice for choice in choices if choice["id"] == sample["recipe_id"])
    spec = original["spec"]
    spec["checks"].append({"name": "optional-sample-file", "type": "file", "required": False, "path": "/opt/vvp-app/app.py"})
    return post(client, path, name=title, mode="native", spec=spec)["id"]


def publish_capture(workbench, name, image):
    workbench.get_by_role("button", name="选择证据制品", exact=True).click()
    picker = workbench.get_by_role("dialog", name="选择证据制品")
    with workbench.expect_popup() as opened:
        picker.get_by_role("link", name="打开制品库", exact=True).click()
    page = opened.value
    try:
        page.wait_for_url(re.compile(r"/products\?tab=artifacts$"))
        page.get_by_label("选择制品文件").set_input_files({"name": name, "mimeType": "image/png", "buffer": image})
        with page.expect_response(re.compile(r"/artifacts/upload-sessions/[^/]+/complete$")) as completed:
            page.get_by_role("button", name="上传", exact=True).click()
        assert completed.value.status == 201
        artifact = completed.value.json()
        assert artifact["sha256"] == hashlib.sha256(image).hexdigest()
        return artifact
    finally:
        page.close()
        picker.get_by_role("button", name="取消", exact=True).click()


def pick_evidence(page, artifact):
    page.get_by_role("button", name="选择证据制品", exact=True).click()
    dialog = page.get_by_role("dialog", name="选择证据制品")
    dialog.get_by_label("查找制品", exact=True).fill(artifact["name"])
    dialog.get_by_role("button", name="搜索", exact=True).click()
    expect(dialog.get_by_text(artifact["sha256"], exact=True)).to_be_visible()
    dialog.get_by_role("button", name=f"关联制品 #{artifact['id']}", exact=True).click()
    expect(dialog).to_be_hidden()


def main(mode, record_video=False, sample_path=None, template_id=1, step_logs=False, check_types=False, acceptance_evidence=False):
    native = mode == "native"
    tests = [
        ("page-load", "样例页面加载", "打开受控预览", "Delivery check 页面显示"),
        ("persistence", "样例写入持久化", "写入一次并刷新", "计数增加 1，刷新后保留"),
    ] if native else [
        ("page-load", "样例站点加载", "打开受控预览", "显示 Welcome to nginx!"),
        ("reload", "样例站点刷新", "刷新页面并读取主标题", "刷新返回 HTTP 200 且页面标题保持"),
    ]
    if acceptance_evidence:
        tests.append(("optional-tour", "选测扩展界面", "访问另一个授权浏览器", "核对辅助操作入口"))
    sample_name = "native-after-fix-run.json" if native else "docker-ok-run.json"
    sample_path = sample_path or ROOT / "artifacts/test-evidence/p5-deployment" / sample_name
    sample = json.loads(sample_path.read_text("utf8"))
    scope = f"projects/{PROJECT}/"
    client = httpx.Client(base_url=BASE + "/api/v1/", timeout=45, trust_env=False)
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    auth = client.post("auth/login", json={"username": "admin", "password": secret}).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + auth["access_token"]
    if check_types:
        sample["recipe_id"] = publish_optional_probe(client, scope, sample)
    version_id = sample["product_version_id"]
    product_id = next(product["id"] for product in client.get(scope + "products").raise_for_status().json()
                      if any(row["id"] == version_id for row in client.get(scope + "products/" + str(product["id"])).json()["versions"]))
    evidence = {"mode": mode, "checks": {}}
    guest_id = None
    deployment_job = None
    run_id = None

    def save_archive(record, contents):
        if "project_id" not in sample:
            return
        archive = EVIDENCE / "browser-empty-delivery-reports"
        archive.mkdir(exist_ok=True)
        file = archive / f"report-{record['report_id']}-v{record['version']}.html"
        file.write_bytes(contents)
        evidence.setdefault("report_archives", []).append({
            "path": file.relative_to(ROOT).as_posix(), "sha256": record["sha256"], "verdict": record["verdict"],
        })

    try:
        with sync_playwright() as automation:
            browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
            layout = {"width": 1440, "height": 900}
            video_options = {} if not record_video else {
                "record_video_dir": ROOT / "artifacts/v2/videos" / f"{mode}-{time.time_ns() // 1_000_000}",
                "record_video_size": layout,
            }
            context = browser.new_context(viewport=layout, **video_options)
            if step_logs:
                context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
            page = context.new_page()
            login(page, secret, "1440x900")
            page.goto(BASE + "/" + scope + f"products/{product_id}")
            page.get_by_label("当前版本").select_option(str(version_id))
            page.get_by_role("button", name="人工验收清单").click()
            page.wait_for_load_state("networkidle")
            first = page.get_by_role("button", name="新建清单", exact=True)
            if first.is_visible():
                first.click()
            else:
                page.get_by_role("button", name="发布新版本", exact=True).click()
            edit = page.get_by_role("dialog", name="编辑验收清单")
            while edit.locator("fieldset").count() > 1:
                edit.get_by_role("button", name=re.compile("删除验收项")).last.click()
            for _ in tests[1:]:
                edit.get_by_role("button", name="添加验收项").click()
            for index, item in enumerate(tests):
                group = edit.locator("fieldset").nth(index)
                for label, value in zip(("检查项标识", "检查项名称", "操作步骤", "预期结果"), item):
                    group.get_by_label(label, exact=True).fill(value)
                group.get_by_label("必测", exact=True).set_checked(item[0] != "optional-tour")
                group.get_by_label("要求证据制品", exact=True).set_checked(acceptance_evidence and item[0] == "persistence")
            with page.expect_response(re.compile(r"/acceptance-checklists$")) as reply:
                edit.get_by_role("button", name="发布清单", exact=True).click()
            assert reply.value.status == 201
            evidence["checklist_id"] = reply.value.json()["id"]
            page.goto(f"{BASE}/projects/{PROJECT}/wizard?snapshot={sample['snapshot_id']}")
            dialog = page.get_by_role("dialog", name="新建验证任务")
            title = f"V2 样例 · {'原生' if native else 'Docker'} 部署 {time.strftime('%H%M%S')}"
            dialog.get_by_label("任务名称").fill(title)
            with page.expect_response(re.compile(r"/validation-tasks$")) as reply:
                dialog.get_by_role("button", name="创建并准备资产").click()
            assert reply.value.status == 201
            task_id = reply.value.json()["id"]
            evidence["task_id"] = task_id
            expect(page.get_by_role("heading", level=1, name=title)).to_be_visible()
            task_url = page.url.split("?")[0]
            page.get_by_role("button", name="加载快照事实").click()
            expect(page.get_by_role("heading", name="关键事实")).to_be_visible()
            page.get_by_role("button", name="下一步：产品与制品").click()
            page.get_by_label("产品", exact=True).select_option(str(product_id))
            page.get_by_label("产品版本").select_option(str(version_id))
            page.get_by_label("软件制品", exact=True).select_option(str(sample["artifact_id"]))
            page.get_by_label("部署配方").select_option(str(sample["recipe_id"]))
            page.get_by_label("已发布契约").select_option(str(sample["contract_version_id"]))
            page.get_by_role("button", name="下一步：兼容性预检").click()
            page.get_by_role("button", name="执行兼容性预检").click()
            page.get_by_role("button", name="下一步：生成复现计划").click()
            page.get_by_role("button", name="生成复现计划", exact=True).click()
            page.get_by_placeholder("确认说明").fill(f"V2 {mode} 样例实测")
            page.get_by_role("button", name="确认计划", exact=True).click()
            page.get_by_role("button", name="下一步：创建沙箱").click()
            page.get_by_label("沙箱模板").select_option(str(template_id))
            page.get_by_placeholder("沙箱名称（可选）").fill(f"v2-{mode}-workflow-" + time.strftime("%H%M%S"))
            with page.expect_response(re.compile(r"/api/v1/projects/\d+/sandboxes$")) as reply:
                page.get_by_role("button", name="创建沙箱", exact=True).click()
            assert reply.value.status == 202, reply.value.json().get("error_code")
            created = reply.value.json()
            guest_id = created["sandbox"]["id"]
            evidence["sandbox_id"] = guest_id
            page.reload()
            page.wait_for_load_state("networkidle")
            current = client.get(scope + f"validation-tasks/{task_id}").raise_for_status().json()["current_attempt"]
            assert current["sandbox_id"] == guest_id
            assert current["jobs"][0]["id"] == created["job_id"]
            evidence["attempt_id"] = current["id"]
            evidence["checks"]["sandbox_job_survives_refresh"] = True
            for _ in range(150):
                status = client.get(f"jobs/{created['job_id']}").raise_for_status().json()["status"]
                if status not in {"RUNNING", "QUEUED", "CLAIMED"}:
                    break
                time.sleep(1)
            assert status == "SUCCEEDED"
            page.goto(task_url)
            page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="执行部署").click()
            with page.expect_response(re.compile(r"/api/v1/projects/\d+/deployment-runs$")) as deploying:
                page.get_by_role("button", name="执行部署", exact=True).last.click()
            assert deploying.value.status == 202
            deployment_job = deploying.value.json()["job_id"]
            run_id = deploying.value.json()["deployment_run"]["id"]
            if step_logs:
                expect(page.get_by_role("region", name="部署步骤", exact=True)).to_be_visible(timeout=120000)
                state_at_first_step = client.get(f"jobs/{deployment_job}").raise_for_status().json()["status"]
                assert state_at_first_step == "RUNNING", state_at_first_step
                evidence["live_step_log"] = verify_step_log(page, client, run_id)
                evidence["live_step_log"].update(run_id=run_id, job=deployment_job, job_state_on_first_step=state_at_first_step)
            page.get_by_role("button", name="下一步：查看自动检查").click(timeout=210000)
            if check_types:
                table = page.get_by_role("region", name="自动检查结果", exact=True)
                optional = table.get_by_role("row").filter(has_text="optional-sample-file")
                expect(optional.get_by_text("可选", exact=True)).to_be_visible()
                expect(optional.get_by_text("通过", exact=True)).to_be_visible()
                expect(table.get_by_text("必需", exact=True).first).to_be_visible()
                recorded = client.get(f"{scope}deployment-runs/{run_id}").raise_for_status().json()["check_runs"][0]["items"]
                assert next(check for check in recorded if check["name"] == "optional-sample-file")["required"] is False
                assert all(check["required"] is True for check in recorded if check["name"] != "optional-sample-file")
                evidence["check_requirements"] = {"run": run_id, "checks": len(recorded),
                                                   "screenshot": screenshot(page, "1440x900", "deployment-check-types")}
            page.get_by_role("button", name="下一步：人工验收").click()
            if step_logs:
                evidence["deployment_workspace"] = verify_deployment_workspace(page, client, run_id, deployment_job, task_url, not native)
            expect(page.get_by_text("0/2 项必测", exact=False)).to_be_visible()
            expect(page.get_by_role("button", name="提交签验")).to_be_disabled()
            deployed = client.get(scope + f"validation-tasks/{task_id}").raise_for_status().json()["current_attempt"]
            run_id = deployed["deployment_run_id"]
            acceptance_url = f"{scope}deployment-runs/{run_id}/acceptance"
            rejected = client.post(acceptance_url, json={"sign": True})
            assert rejected.status_code == 422 and rejected.json()["error_code"] == "ACCEPTANCE_INCOMPLETE"
            evidence["checks"]["required_items_reject_direct_signature"] = True

            def record_result(key, result, note, artifact=None):
                page.get_by_label("验收项", exact=True).select_option(key)
                page.get_by_label("实测结论").select_option(result)
                page.get_by_label("跳过原因" if result == "NOT_TESTED" and key == "optional-tour" else "实测备注").fill(note)
                if artifact:
                    pick_evidence(page, artifact)
                with page.expect_response(re.compile(r"/deployment-runs/\d+/acceptance$")) as reply:
                    page.get_by_role("button", name="保存记录").click()
                assert reply.value.status == 201

            def generate_report(expected):
                page.get_by_role("button", name="下一步：生成报告").click()
                with page.expect_response(re.compile(r"/deployment-runs/\d+/reports$")) as reply:
                    page.get_by_role("button", name="生成报告", exact=True).last.click()
                assert reply.value.status == 201
                data = reply.value.json()
                assert data["verdict"] == expected
                return {key: data[key] for key in ("report_id", "version", "verdict", "sha256")}

            if native:
                page.get_by_role("link", name="打开沙箱预览").click()
                page.get_by_label("Guest 端口").fill("18081")
                page.get_by_role("button", name="创建预览", exact=True).click()
                broken = page.get_by_role("link", name="打开预览", exact=True).get_attribute("href")
                response = page.request.get(broken, timeout=30000)
                assert response.status == 502 and "无法连接 Guest 应用" in response.text()
                page.goto(task_url)
                page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="人工验收").click()
                record_result("page-load", "FAIL", "实际访问 18081 的预览返回 502，该端口没有样例服务。")
                evidence["failed_revision"] = generate_report("FAILED")
                page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="人工验收").click()

            page.get_by_role("link", name="打开沙箱预览").click()
            page.wait_for_url(re.compile(r"/sandboxes/\d+\?panel=preview$"))
            page.get_by_label("Guest 端口").fill("18080" if native else "8080")
            page.get_by_role("button", name="创建预览", exact=True).click()
            with page.expect_popup() as popup:
                page.get_by_role("link", name="打开预览", exact=True).click()
            app = popup.value
            if native:
                expect(app.get_by_role("heading", name="Delivery check")).to_be_visible()
                out = app.locator("output")
                expect(out).to_have_text("0")
                app.get_by_role("button", name="Record a request").click()
                expect(out).to_have_text("1")
                app.reload()
                expect(out).to_have_text("1")
                evidence["checks"]["real_guest_app_persists_write"] = True
            else:
                heading = app.get_by_role("heading", name="Welcome to nginx!")
                expect(heading).to_be_visible()
                assert app.reload().status == 200
                expect(heading).to_be_visible()
                evidence["checks"]["real_guest_nginx_serves_after_reload"] = True
            preview_video = app.video
            capture = app.screenshot() if acceptance_evidence else None
            app.close()

            page.goto(task_url)
            page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="人工验收").click()
            for key, _, _, _ in tests:
                if key == "optional-tour":
                    continue
                record_result(key, "PASS", "按清单在实际 Guest 应用完成操作并检查结果。")
                if key == "page-load":
                    expect(page.get_by_role("button", name="提交签验")).to_be_disabled()
                    if native:
                        evidence["incomplete_revision"] = generate_report("INCOMPLETE")
                        page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name="人工验收").click()
            if acceptance_evidence:
                expect(page.get_by_role("button", name="提交签验")).to_be_disabled()
                incomplete = client.post(acceptance_url, json={"sign": True})
                assert incomplete.status_code == 422 and "persistence" in incomplete.json()["details"]["missing"]
                empty_reason = client.post(acceptance_url, json={"items": [{"item": "optional-tour", "status": "NOT_TESTED"}]})
                assert empty_reason.status_code == 422 and empty_reason.json()["error_code"] == "SKIP_REASON_REQUIRED"
                attached = publish_capture(page, f"v2-acceptance-guest-{guest_id}.png", capture)
                record_result("persistence", "PASS", "实际写入后刷新，计数仍为 1。已归档当时的应用页面。", attached)
                record_result("optional-tour", "NOT_TESTED", "本次工程样例覆盖当前 Chrome 与持久化路径。扩展浏览器留待业务签验。")
                evidence["manual_evidence"] = {"artifact": attached["id"], "sha256": attached["sha256"],
                                               "missing_evidence_denied": 422, "skip_without_reason_denied": 422}
            expect(page.get_by_role("button", name="提交签验")).to_be_enabled()
            page.get_by_role("button", name="提交签验").click()
            page.get_by_role("dialog", name="确认签验").get_by_role("button", name="提交签验").click()
            expect(page.get_by_text("已签验", exact=True)).to_be_visible()
            if acceptance_evidence:
                with page.expect_download() as attachment:
                    page.get_by_role("button", name=f"下载证据 #{attached['id']}", exact=True).click()
                assert hashlib.sha256(attachment.value.path().read_bytes()).hexdigest() == attached["sha256"]
                evidence["manual_evidence"]["download_matches_capture"] = True
                evidence["manual_evidence"]["screenshot"] = screenshot(page, "1440x900", "acceptance-signed-evidence")
            evidence["checks"]["mandatory_checklist_and_sample_signature"] = True
            evidence["signature_scope"] = "Sample engineering browser exercise only"
            screenshot(page, "1440x900", f"{mode}-checklist-completed")
            evidence["report"] = generate_report("PASS_IN_SCOPE")
            with page.expect_download() as download:
                page.get_by_role("button", name="打开报告", exact=True).click()
            report_bytes = Path(download.value.path()).read_bytes()
            report_digest = hashlib.sha256(report_bytes).hexdigest()
            assert report_digest == evidence["report"]["sha256"]
            if acceptance_evidence:
                assert attached["sha256"].encode("ascii") in report_bytes
                archived = client.get(f"{scope}reports/{evidence['report']['report_id']}").raise_for_status().json()["content"]["acceptance"]
                recorded = next(item for item in archived if item["item"] == "persistence")
                assert recorded["evidence_artifact_id"] == attached["id"] and recorded["evidence_sha256"] == attached["sha256"]
                skipped = next(item for item in archived if item["item"] == "optional-tour")
                assert skipped["status"] == "NOT_TESTED" and skipped["note"]
                evidence["manual_evidence"]["archive_preserves_capture_and_skip_reason"] = True
            evidence["checks"]["browser_report_download_matches_digest"] = True
            if native:
                for key in ("failed_revision", "incomplete_revision"):
                    previous = evidence[key]
                    contents = client.get(f"{scope}reports/{previous['report_id']}/download").raise_for_status().content
                    assert hashlib.sha256(contents).hexdigest() == previous["sha256"]
                    save_archive(previous, contents)
                detail = client.get(f"{scope}reports/{evidence['report']['report_id']}").raise_for_status().json()
                revisions = [evidence[key]["report_id"] for key in ("report", "incomplete_revision", "failed_revision")]
                assert [row["id"] for row in detail["revisions"]] == revisions and detail["validation_task_id"] == task_id
                evidence["checks"]["archived_versions_are_immutable_and_traceable"] = True
            save_archive(evidence["report"], report_bytes)
            if step_logs:
                recovery = json.loads((EVIDENCE / "validation-recovery.json").read_text("utf8"))["failed"]
                failed_id = recovery["deployment_id"]
                page.goto(f"{BASE}/projects/{PROJECT}/deployments?run={failed_id}")
                expect(page.get_by_text(re.compile(rf"失败步骤 {recovery['failed_step']}"))).to_be_visible()
                evidence["historical_failed_step_log"] = verify_step_log(page, client, failed_id, recovery["failed_step"])
                evidence["historical_failed_step_log"]["run_id"] = failed_id
                assert evidence["historical_failed_step_log"]["exit_line"] != "exit=0"
            if check_types:
                historical_run = json.loads((EVIDENCE / "browser-deployment-step-logs.json").read_text("utf8"))["deployment_workspace"]["run"]
                page.goto(f"{BASE}/projects/{PROJECT}/deployments/{historical_run}?tab=checks")
                expect(page.get_by_role("button", name="重新执行检查", exact=True)).to_be_disabled()
                expect(page.get_by_text("自动检查需要运行中的沙箱。", exact=True)).to_be_visible()
                evidence["historical_run_button_disabled"] = historical_run
            if "project_id" in sample:
                task = client.get(scope + f"validation-tasks/{task_id}").raise_for_status().json()
                attempt = task["current_attempt"]
                keys = ("snapshot_id", "artifact_id", "product_version_id", "contract_version_id", "recipe_id")
                binding = {key: attempt["binding"][key] for key in keys}
                assert task["project_id"] == sample["project_id"] == PROJECT
                assert binding == {key: sample[key] for key in keys}
                assert attempt["report_id"] == evidence["report"]["report_id"] and attempt["report_verdict"] == "PASS_IN_SCOPE"
                assert attempt["precheck"] == "PASS" and attempt["deployment_state"] == "SUCCEEDED"
                assert attempt["reproduction"] == "VERIFIED" and attempt["acceptance_signed_at"]
                evidence["checks"]["created_assets_match_final_persisted_attempt"] = True
                evidence["persisted_chain"] = {"project_id": PROJECT, "template_id": template_id, "input_bindings": binding,
                                               **{key: attempt[key] for key in ("compatibility_run_id", "plan_id", "deployment_run_id",
                                                                               "acceptance_signed_at", "reproduction", "deployment_state",
                                                                               "report_id", "report_verdict")}}
            workbench_video = page.video
            context.close()
            if record_video:
                evidence["interaction_videos"] = {}
                for kind, video in (("workbench", workbench_video), ("guest_preview", preview_video)):
                    file = video.path()
                    assert file.stat().st_size > 1024
                    with file.open("rb") as stream:
                        evidence["interaction_videos"][kind] = {
                            "path": file.relative_to(ROOT).as_posix(), "bytes": file.stat().st_size,
                            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                        }
            browser.close()
    finally:
        if guest_id:
            if deployment_job:
                wait_job(client, deployment_job, timeout=240)
            outcome = client.delete(scope + f"sandboxes/{guest_id}").raise_for_status().json()
            for _ in range(90):
                terminal = client.get(f"jobs/{outcome['job_id']}").raise_for_status().json()["status"]
                if terminal not in {"RUNNING", "QUEUED", "CLAIMED"}:
                    break
                time.sleep(1)
            evidence["cleanup"] = terminal
            if check_types and run_id:
                stopped = client.post(f"{scope}deployment-runs/{run_id}/checks")
                assert stopped.status_code == 409 and stopped.json()["error_code"] == "SANDBOX_NOT_RUNNING"
                evidence["check_after_guest_deleted_http"] = 409
            if "persisted_chain" in evidence:
                box = client.get(scope + f"sandboxes/{guest_id}").raise_for_status().json()
                evidence["persisted_chain"]["sandbox_state"] = box["state"]
                evidence["persisted_chain"]["cleanup_status"] = box["cleanup_status"]
        client.close()
        dest = "browser-acceptance-evidence.json" if acceptance_evidence else "browser-deployment-check-types.json" if check_types else "browser-deployment-step-logs.json" if step_logs else (
            "browser-empty-native-delivery.json" if "project_id" in sample else ("browser-validation.json" if native else "browser-docker.json"))
        (EVIDENCE / dest).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    assert evidence.get("cleanup") == "SUCCEEDED"
    if "persisted_chain" in evidence:
        assert evidence["persisted_chain"]["cleanup_status"] == "DONE"
    print(mode, "workflow", evidence["task_id"], evidence["report"]["verdict"], "cleanup", evidence["cleanup"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("native", "docker"), nargs="?", default="native")
    parser.add_argument("--record-video", action="store_true", help="Save workbench and preview viewport recordings")
    parser.add_argument("--sample", type=Path, help="Use the asset binding produced by browser_assets.py")
    parser.add_argument("--template", type=int, default=1)
    parser.add_argument("--verify-step-logs", action="store_true", help="Read live and historical logs in the prepared local project")
    parser.add_argument("--verify-check-types", action="store_true", help="Verify required and optional checks in the local native sample")
    parser.add_argument("--verify-acceptance-evidence", action="store_true", help="Attach an actual Guest browser capture and verify signing and archival")
    arguments = parser.parse_args()
    if (arguments.verify_check_types or arguments.verify_acceptance_evidence) and (
        arguments.mode != "native" or arguments.sample or arguments.verify_step_logs or
        (arguments.verify_check_types and arguments.verify_acceptance_evidence)
    ):
        parser.error("Use one verification mode with the prepared local native sample")
    main(arguments.mode, arguments.record_video, arguments.sample, arguments.template, arguments.verify_step_logs,
         arguments.verify_check_types, arguments.verify_acceptance_evidence)
