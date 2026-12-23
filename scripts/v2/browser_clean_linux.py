"""Use Chrome against the V2 workbench forwarded from a clean Linux Guest."""
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_oci_analysis import open_analysis, upload
from browser_workbench import ROOT, VIEWS, no_overflow


def verify_account_directory(page, nav, project_id, destination):
    nav.get_by_role("link", name="系统管理", exact=True).click()
    tabs = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    tabs.get_by_role("button", name="用户", exact=True).click()
    page.get_by_role("button", name="新建账号", exact=True).click()
    dialog = page.get_by_role("dialog", name="新建平台账号", exact=True)
    dialog.get_by_label("用户名", exact=True).fill("offline-directory-viewer")
    dialog.get_by_label("初始密码", exact=True).fill(secrets.token_urlsafe(24))
    with page.expect_response(lambda response: response.url.endswith("/users") and response.request.method == "POST") as created:
        dialog.get_by_role("button", name="创建账号", exact=True).click()
    assert created.value.status == 201
    account = created.value.json()["id"]
    base = page.url.split("/projects/", 1)[0] + "/api/v1"
    headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')")}
    try:
        search = page.get_by_label("查找账号", exact=True)
        search.fill(f"#{account}")
        search.press("Enter")
        expect(page).to_have_url(re.compile("users_q="))
        page.reload()
        directory = page.get_by_role("region", name="平台账号列表", exact=True)
        expect(directory.locator("tbody tr")).to_have_count(1)
        expect(directory.get_by_role("rowheader", name="offline-directory-viewer", exact=True)).to_be_visible()
        tabs.get_by_role("button", name="项目与成员", exact=True).click()
        page.get_by_role("button", name="添加成员", exact=True).click()
        picker = page.get_by_role("dialog", name="添加项目成员", exact=True)
        lookup = picker.get_by_label("查找可添加账号", exact=True)
        lookup.fill(f"#{account}")
        with page.expect_response(re.compile(r"/member-candidates\?.*q=%23")) as candidate:
            lookup.press("Enter")
        assert candidate.value.ok and candidate.value.json()["total"] == 1
        picker.get_by_label("账号", exact=True).select_option(str(account))
        picker.get_by_role("button", name="保存成员", exact=True).click()
        grid = page.get_by_role("region", name="项目成员列表", exact=True)
        expect(grid.get_by_text("offline-directory-viewer", exact=True).first).to_be_visible()
        page.screenshot(path=destination / "clean-workbench-account-directory.jpg", quality=87, animations="disabled")
    finally:
        path = f"{base}/projects/{project_id}/members/{account}"
        assert page.request.delete(path, headers=headers).status in (204, 404)
        assert page.request.patch(f"{base}/users/{account}", headers=headers, data={"is_active": False}).status == 200


def verify_job_workspace(page, nav, project_id, destination):
    base = page.url.split("/projects/", 1)[0]
    headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')")}
    summary = page.request.get(f"{base}/api/v1/dashboard", headers=headers).json()
    assert summary["counts"]["sandboxes"] == 0, "Only exercise cleanup on the disposable, empty control plane"
    nav.get_by_role("link", name="系统管理", exact=True).click()
    page.get_by_role("navigation", name="系统管理栏目").get_by_role("button", name="项目资源", exact=True).click()
    page.get_by_role("button", name="立即清理过期沙箱", exact=True).click()
    with page.expect_response(lambda response: response.request.method == "POST" and
                              urlsplit(response.url).path.endswith("/system/reap")) as submitted:
        page.get_by_role("dialog").get_by_role("button", name="确认执行", exact=True).click()
    assert submitted.value.status == 202
    job_id = submitted.value.json()["job_id"]
    page.get_by_role("link", name="任务中心", exact=True).click()
    page.get_by_label("任务编号", exact=True).fill(str(job_id))
    page.get_by_label("任务类型", exact=True).select_option("sandbox.reap")
    expect(page).to_have_url(re.compile(r"type=sandbox\.reap(?:&|$)"))
    expect(page.get_by_label("任务编号", exact=True)).to_have_value(str(job_id))
    page.get_by_role("button", name="查找任务", exact=True).click()
    table = page.get_by_role("region", name="项目任务列表", exact=True)
    table.get_by_role("link", name=f"清理过期沙箱 #{job_id}", exact=True).click()
    expect(page.get_by_role("heading", name=f"任务 #{job_id}", exact=True)).to_be_visible()
    expect(page.get_by_text("执行成功", exact=True).first).to_be_visible(timeout=30_000)
    actual = page.request.get(f"{base}/api/v1/projects/{project_id}/jobs/{job_id}", headers=headers).json()
    assert actual["project_id"] == project_id and actual["type"] == "sandbox.reap" and actual["status"] == "SUCCEEDED"
    page.get_by_role("link", name="返回列表", exact=True).click()
    expect(page.get_by_label("任务编号", exact=True)).to_have_value(str(job_id))
    expect(page.get_by_label("任务类型", exact=True)).to_have_value("sandbox.reap")
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-job-workspace.jpg", quality=87, animations="disabled")
    return {"id": job_id, "type": actual["type"], "project": project_id, "status": actual["status"]}


def verify_knowledge_workspace(page, nav, project_id, destination):
    nav.get_by_role("link", name="常见问题", exact=True).click()
    page.get_by_role("button", name="新建记录", exact=True).click()
    dialog = page.get_by_role("dialog", name="新建问题记录")
    title = "离线部署重启后浏览器实际写入"
    dialog.get_by_label("问题标题").fill(title)
    dialog.get_by_label("标签").fill("离线验收")
    path = f"/api/v1/projects/{project_id}/knowledge-notes"
    with page.expect_response(lambda res: res.request.method == "POST" and res.url.endswith(path)) as created:
        dialog.get_by_role("button", name="保存问题").click()
    assert created.value.status == 201
    note_id = created.value.json()["id"]
    heading = page.get_by_role("heading", name=title, exact=True)
    expect(heading).to_be_visible()
    page.get_by_role("textbox", name="标签", exact=True).fill("离线验收")
    page.get_by_role("button", name="搜索", exact=True).click()
    page.get_by_label("创建顺序").select_option("oldest")
    expect(page).to_have_url(re.compile(r"sort=oldest(?:&|$)"))
    page.reload()
    expect(heading).to_be_visible()
    close = page.get_by_role("button", name="关闭详情", exact=True)
    close.click()
    note = page.get_by_role("link", name=re.compile(re.escape(title)))
    expect(note).to_be_focused()
    expect(page.get_by_label("创建顺序")).to_have_value("oldest")
    expect(page.get_by_role("textbox", name="标签", exact=True)).to_have_value("离线验收")
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-knowledge-workspace.jpg", quality=87, animations="disabled")
    return {"id": note_id, "project": project_id, "post_status": created.value.status}


def verify_empty_report_workspace(page, nav, project_id, destination):
    nav.get_by_role("link", name="报告与验收", exact=True).click()
    expect(page.get_by_text("暂无归档报告", exact=True)).to_be_visible()
    verdict = page.get_by_label("最终结论", exact=True)
    verdict.select_option("CONDITIONAL")
    expect(verdict.locator("option:checked")).to_have_text("有条件通过")
    expect(page).to_have_url(re.compile(rf"/projects/{project_id}/reports\?verdict=CONDITIONAL$"))
    expect(page.get_by_text("暂无匹配的归档报告", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("暂无匹配的归档报告", exact=True)).to_be_visible()
    expect(verdict).to_have_value("CONDITIONAL")
    if os.environ.get("AT14_REPORT_SEARCH") == "1":
        find = page.get_by_label("报告编号", exact=True)
        order = page.get_by_label("生成顺序", exact=True)
        find.fill("1")
        order.select_option("oldest")
        expect(page).to_have_url(re.compile("sort=oldest"))
        with page.expect_response(re.compile(rf"/projects/{project_id}/reports\?.*report_id=1")) as result:
            find.press("Enter")
        assert result.value.status == 200 and result.value.json()["total"] == 0
        assert "verdict=CONDITIONAL" in result.value.url and "sort=oldest" in result.value.url
        page.reload()
        expect(find).to_have_value("1")
        expect(order).to_have_value("oldest")
        expect(page.get_by_text("暂无匹配的归档报告", exact=True)).to_be_visible()
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-report-filter.jpg", quality=87, animations="disabled")


def verify_empty_deployment_workspace(page, nav, project_id, destination):
    nav.get_by_role("link", name="部署与检查", exact=True).click()
    expect(page.get_by_text("暂无部署运行", exact=True)).to_be_visible()
    page.get_by_label("部署编号", exact=True).fill("1")
    page.get_by_label("排序", exact=True).select_option("oldest")
    expect(page).to_have_url(re.compile("sort=oldest"))
    expect(page.get_by_label("部署编号", exact=True)).to_have_value("1")
    with page.expect_response(re.compile(rf"/projects/{project_id}/deployment-runs\?.*deployment_id=1")) as query:
        page.get_by_role("button", name="查找部署", exact=True).click()
    assert query.value.status == 200
    matches = query.value.json()["total"]
    assert matches == 0
    expect(page.get_by_text("暂无匹配的部署运行", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("暂无匹配的部署运行", exact=True)).to_be_visible()
    expect(page.get_by_label("部署编号", exact=True)).to_have_value("1")
    status = page.evaluate(
        """async (url) => {
          const headers = { Authorization: 'Bearer ' + localStorage.getItem('vvp_token') }
          const response = await fetch(url, { headers })
          return response.status
        }""",
        f"/api/v1/projects/{project_id}/deployment-runs?deployment_id=2147483648",
    )
    assert status == 422
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-deployment-filter.jpg", quality=87, animations="disabled")
    return {"project_id": project_id, "exact_id": 1, "matches": matches, "out_of_range_status": status}


def check_oci(page, nav, archive, destination):
    nav.get_by_role("link", name="产品与制品", exact=True).click()
    page.get_by_role("button", name="新建产品", exact=True).click()
    product = page.get_by_role("dialog", name="新建产品")
    product.get_by_label("产品名称").fill("离线候选 OCI 核对")
    product.get_by_role("button", name="新建产品", exact=True).click()
    page.get_by_role("link", name="管理产品", exact=True).click()
    page.get_by_role("button", name="新增版本", exact=True).click()
    dialog = page.get_by_role("dialog", name="新增版本")
    dialog.get_by_label("版本号").fill("1.0.0")
    with page.expect_response(re.compile(r"/products/\d+/versions$")) as created:
        dialog.get_by_role("button", name="新增版本", exact=True).click()
    assert created.value.status == 201
    version = created.value.json()["id"]
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="制品", exact=True).click()
    artifact = upload(page, version, archive)
    assert artifact["analysis"]["architectures"] == ["aarch64", "x86_64"]
    assert artifact["analysis"]["status"] == "OK"
    details = open_analysis(page, artifact)
    expect(details).to_contain_text("aarch64、x86_64")
    expect(details).to_contain_text("OCI 镜像布局")
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-oci.jpg", quality=87, animations="disabled")
    if os.environ.get("AT14_ASSET_INVENTORY") == "1":
        details.get_by_role("button", name="关闭分析", exact=True).click()
        field = page.get_by_label("查找制品", exact=True)
        field.fill(f"#{artifact['id']}")
        with page.expect_response(lambda response: "/artifacts?" in response.url and "q=%23" in response.url and "summary=true" in response.url) as matched:
            field.press("Enter")
        assert matched.value.ok and matched.value.json()["total"] == 1
        row, = matched.value.json()["items"]
        assert row["product_version_id"] == version and row["sha256"] == artifact["sha256"]
        assert "details" not in row["analysis"]
        page.reload()
        expect(field).to_have_value(f"#{artifact['id']}")
        expect(open_analysis(page, artifact)).to_contain_text("OCI 镜像布局")
    return {"sha256": artifact["sha256"], "architectures": artifact["analysis"]["architectures"], "version_id": version}


def check_recipe_draft(page, destination):
    page.get_by_role("navigation", name="产品版本资产").get_by_role("button", name="部署配方", exact=True).click()
    page.get_by_role("button", name="新建配方", exact=True).click()
    recipe = page.get_by_role("dialog", name="新建部署配方")
    recipe.get_by_label("配方名称", exact=True).fill("离线配方草稿核对")
    recipe.get_by_label("步骤名称").fill("核对受控制品")
    with page.expect_response(lambda reply: reply.request.method == "POST" and reply.url.endswith("/recipes")) as created:
        recipe.get_by_role("button", name="保存草稿", exact=True).click()
    assert created.value.status == 201
    draft = created.value.json()
    assert draft["state"] == "draft"
    page.reload()
    page.get_by_role("button", name="编辑草稿", exact=True).click()
    editor = page.get_by_role("dialog", name="编辑配方草稿", exact=True)
    expect(editor.get_by_label("配方名称", exact=True)).to_have_value("离线配方草稿核对")
    editor.get_by_label("Guest 命令", exact=True).fill("test -s /opt/vvp-artifacts/app.py")
    with page.expect_response(lambda reply: reply.request.method == "PUT" and reply.url.endswith(f"/recipes/{draft['id']}")) as saved:
        editor.get_by_role("button", name="发布配方", exact=True).click()
    assert saved.value.status == 200
    published = saved.value.json()
    assert published["state"] == "published" and published["id"] == draft["id"]
    expect(page.get_by_text("已发布", exact=True)).to_be_visible()
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-recipe.jpg", quality=87, animations="disabled")
    return {"recipe_id": published["id"], "state": published["state"]}


def check_asset_context(page, destination, version, snapshot):
    page.get_by_role("link", name="用此版本发起验证", exact=True).click()
    form = page.get_by_role("dialog", name="新建验证任务", exact=True)
    expect(form).to_contain_text(f"产品版本 #{version}")
    form.get_by_label("任务名称", exact=True).fill("离线部署后的版本来源核对")
    with page.expect_response(re.compile(r"/validation-tasks$")) as created:
        form.get_by_role("button", name="创建并准备资产", exact=True).click()
    assert created.value.status == 201 and created.value.json()["revision"] == 0
    page.get_by_label("客户环境快照", exact=True).select_option(str(snapshot))
    page.get_by_role("button", name="加载快照事实", exact=True).click()
    page.get_by_role("button", name="下一步：产品与制品", exact=True).click()
    expect(page.get_by_label("产品版本", exact=True)).to_have_value(str(version))
    expect(page.get_by_label("软件制品", exact=True)).to_have_value("")
    no_overflow(page)
    page.screenshot(path=destination / "clean-workbench-version-context.jpg", quality=87, animations="disabled")
    return {"task_id": created.value.json()["id"], "version_id": version, "snapshot_id": snapshot}


def main():
    destination = Path(sys.argv[1])
    browser_base = os.environ["VVP_TEST_PAGE"]
    result = {"checks": {}}
    checks = result["checks"]
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda failure: errors.append(type(failure).__name__))
        page.on("requestfailed", lambda request: print(
            f"Browser request failed: {request.method} {urlsplit(request.url).path} {request.failure}", flush=True,
        ) if request.failure != "net::ERR_ABORTED" else None)
        page.goto(browser_base)
        expect(page.get_by_role("heading", name="登录工作台")).to_be_visible()
        result["frontend_entry"] = page.locator('script[type="module"][src^="/assets/index-"]').get_attribute("src")
        page.get_by_label("用户名", exact=True).fill("admin")
        page.get_by_label("密码", exact=True).fill(os.environ["VVP_ADMIN_PASSWORD"])
        page.get_by_role("button", name="登录", exact=True).click()
        expect(page.get_by_role("heading", level=1, name="总览", exact=True)).to_be_visible()
        checks["login_to_rebooted_linux_workbench"] = True
        nav = page.get_by_role("navigation", name="主导航")
        for _, title in VIEWS:
            nav.get_by_role("link", name=title, exact=True).click()
            expect(page.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
            no_overflow(page)
        checks["all_sections_on_packaged_frontend"] = len(VIEWS)
        if os.environ.get("AT14_ADMIN_SETTINGS") == "1":
            with page.expect_response("**/system/settings") as loaded:
                page.get_by_role("button", name="平台设置", exact=True).click()
            assert loaded.value.status == 200
            settings = loaded.value.json()
            assert settings["storage"]["disk_alert_free_bytes"] == 5 * 1024**3
            expect(page.get_by_role("region", name="制品与存储")).to_contain_text("5 GiB")
            if os.environ.get("AT14_UPLOAD_RELIABILITY") == "1":
                assert settings["storage"]["project_upload_pending_bytes"] == 0
                expect(page.get_by_role("region", name="制品与存储")).to_contain_text("项目上传暂存配额")
            no_overflow(page)
            result["packaged_storage_settings"] = settings["storage"]
            checks["packaged_platform_settings_show_effective_config"] = True
            page.screenshot(path=destination / "clean-workbench-settings.jpg", quality=87, animations="disabled")

        page.get_by_label(re.compile("账号菜单")).click()
        page.get_by_role("button", name="新建项目").click()
        dialog = page.get_by_role("dialog", name="新建项目")
        dialog.get_by_label("项目名称").fill("干净 Linux 浏览器验收")
        dialog.get_by_label("项目标识").fill("v2-clean-linux-browser")
        with page.expect_response(re.compile(r"/api/v1/projects$")) as created:
            dialog.get_by_role("button", name="创建项目").click()
        assert created.value.status == 201
        result["project_id"] = created.value.json()["id"]
        nav.get_by_role("link", name="客户环境").click()
        manifest_path = os.environ.get("AT14_COLLECTOR_MANIFEST")
        if manifest_path:
            expected = json.loads(Path(manifest_path).read_text("utf8"))
            page.get_by_role("button", name="下载采集器", exact=True).click()
            collectors = page.get_by_role("dialog", name="Linux 离线采集器")
            digests = {}
            for architecture, release in expected.items():
                expect(collectors.get_by_text(release["sha256"], exact=True)).to_be_visible()
                with page.expect_download(timeout=45000) as downloaded:
                    collectors.get_by_role("button", name=f"下载 {architecture} 采集器").click()
                with downloaded.value.path().open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                assert digest == release["sha256"]
                digests[architecture] = digest
            collectors.get_by_role("button", name="关闭", exact=True).click()
            result["packaged_collectors"] = digests
            checks["packaged_collector_downloads_match_release"] = True
        page.get_by_role("button", name="导入报告").click()
        dialog = page.get_by_role("dialog", name="导入环境报告")
        measured = ROOT / "artifacts/test-evidence/p0-collector/repeat-1.json"
        dialog.get_by_label("环境报告 JSON").set_input_files(measured)
        with page.expect_response("**/environment-reports/import") as imported:
            dialog.get_by_role("button", name="导入报告").click()
        assert imported.value.status in (200, 201)
        imported_snapshot = imported.value.json()["id"]
        result["fact_count"] = imported.value.json()["summary"]["fact_count"]
        assert result["fact_count"] > 0
        expect(dialog).to_be_hidden()
        expect(page.get_by_text("报告已导入", exact=True)).to_be_visible()
        page.screenshot(path=destination / "clean-workbench-import.jpg", quality=87, animations="disabled")
        if os.environ.get("AT14_SNAPSHOT_DETAIL") == "1":
            snapshot = imported_snapshot
            page.get_by_role("link", name="查看快照", exact=True).click()
            expect(page.get_by_role("heading", name=f"环境快照 #{snapshot}", exact=True)).to_be_visible()
            expect(page.get_by_role("region", name="关键环境信息")).to_be_visible()
            with page.expect_download() as received:
                page.get_by_role("button", name="下载报告 JSON", exact=True).click()
            expected_digest = hashlib.sha256(measured.read_bytes()).hexdigest()
            assert hashlib.sha256(received.value.path().read_bytes()).hexdigest() == expected_digest
            no_overflow(page)
            result["snapshot_digest"] = expected_digest
            checks["packaged_snapshot_detail_and_verified_download"] = True
            page.screenshot(path=destination / "clean-workbench-snapshot.jpg", quality=87, animations="disabled")
        if os.environ.get("AT14_PROFILE_INVENTORY") == "1":
            profile = imported.value.json()["profile_id"]
            nav.get_by_role("link", name="客户环境", exact=True).click()
            page.get_by_role("button", name="环境档案", exact=True).click()
            search = page.get_by_label("查找主机", exact=True)
            search.fill(f"#{profile}")
            report_path = f"/projects/{result['project_id']}/environment-profiles"
            with page.expect_response(lambda response: report_path in response.url and "q=%23" in response.url) as matched:
                search.press("Enter")
            assert matched.value.status == 200 and matched.value.json()["total"] == 1
            assert matched.value.json()["items"][0]["id"] == profile
            table = page.get_by_role("region", name="环境档案列表", exact=True)
            table.get_by_role("button", name="查看画像", exact=True).click()
            latest = page.get_by_role("link", name=f"打开最新快照 #{imported_snapshot}", exact=True)
            expect(latest).to_be_visible()
            page.reload()
            expect(latest).to_be_visible()
            page.get_by_role("link", name="返回环境档案列表", exact=True).click()
            expect(search).to_have_value(f"#{profile}")
            checks["packaged_profile_search_and_latest_snapshot"] = True
            result["packaged_profile_id"] = profile
            page.screenshot(path=destination / "clean-workbench-profile-search.jpg", quality=87, animations="disabled")
        archive = os.environ.get("AT14_OCI_ARTIFACT")
        if archive:
            result["packaged_oci_analysis"] = check_oci(page, nav, Path(archive), destination)
            checks["packaged_oci_reports_both_architectures"] = True
            if os.environ.get("AT14_ASSET_INVENTORY") == "1":
                checks["packaged_asset_inventory_scopes_version_and_search"] = True
        if os.environ.get("AT14_RECIPE_DRAFT") == "1":
            assert archive, "Recipe verification needs the product version prepared for OCI verification"
            result["packaged_recipe"] = check_recipe_draft(page, destination)
            checks["packaged_recipe_draft_reopened_and_published"] = True
        if os.environ.get("AT14_ASSET_CONTEXT") == "1":
            assert archive, "Asset context verification needs the actual product version prepared by OCI verification"
            result["packaged_asset_context"] = check_asset_context(page, destination, result["packaged_oci_analysis"]["version_id"], imported_snapshot)
            checks["packaged_validation_starts_from_asset_version"] = True
        if os.environ.get("AT14_ACCOUNT_DIRECTORY") == "1":
            verify_account_directory(page, nav, result["project_id"], destination)
            checks["packaged_account_search_and_membership"] = True
        if os.environ.get("AT14_JOB_WORKSPACE") == "1":
            assert archive, "The project version must be prepared before submitting the lab cleanup job"
            result["packaged_job_workspace"] = verify_job_workspace(page, nav, result["project_id"], destination)
            checks["packaged_job_workspace_preserves_scope_and_filters"] = True
        if os.environ.get("AT14_KNOWLEDGE_WORKSPACE") == "1":
            result["packaged_knowledge_workspace"] = verify_knowledge_workspace(page, nav, result["project_id"], destination)
            checks["packaged_knowledge_workspace_persists_note_and_filters"] = True
        if os.environ.get("AT14_REPORT_WORKSPACE") == "1":
            verify_empty_report_workspace(page, nav, result["project_id"], destination)
            checks["packaged_report_workspace_filters_empty_project"] = True
            if os.environ.get("AT14_REPORT_SEARCH") == "1":
                checks["packaged_archive_exact_search"] = True
        if os.environ.get("AT14_DEPLOYMENT_WORKSPACE") == "1":
            result["packaged_deployment_workspace"] = verify_empty_deployment_workspace(page, nav, result["project_id"], destination)
            checks["packaged_deployment_workspace_persists_exact_search"] = True
        if os.environ.get("AT14_DEPLOYMENT_RECOVERY") == "1":
            base = page.url.split("/projects/", 1)[0]
            headers = {"Authorization": "Bearer " + page.evaluate("localStorage.getItem('vvp_token')")}
            response = page.request.get(f"{base}/api/v1/projects/{result['project_id']}/deployment-runs/1/recovery", headers=headers)
            assert response.status == 404 and response.json()["message"] == "部署运行不存在"
            checks["packaged_deployment_recovery_is_scoped"] = True
        assert not errors, errors
        browser.close()
    result.update(status="PASS", detail="Packaged workbench opened through local SSH forwarding after the Guest reboot")
    (destination / "web-e2e-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
