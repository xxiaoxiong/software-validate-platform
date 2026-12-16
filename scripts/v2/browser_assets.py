"""Create a dedicated sample project through the UI and verify immutable recipe revisions."""
import hashlib
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

from browser_workbench import EVIDENCE, ROOT, login, screenshot

ENV_REPORT = ROOT / "artifacts/test-evidence/p0-collector/repeat-1.json"
ARM_REPORT = ROOT / "artifacts/test-evidence/p0-04-arm64-tcg/guest-environment-report.json"


def main():
    run_key = f"v2-assets-{time.time_ns() // 1_000_000}"
    result = {"project_key": run_key, "report_sha256": hashlib.sha256(ENV_REPORT.read_bytes()).hexdigest()}
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors = []
        page.on("pageerror", lambda exc: page_errors.append(type(exc).__name__))
        login(page, os.environ["VVP_ADMIN_PASSWORD"], "1440x900")
        page.get_by_label(re.compile("账号菜单")).click()
        page.get_by_role("button", name="新建项目").click()
        dialog = page.get_by_role("dialog", name="新建项目")
        dialog.get_by_label("项目名称").fill("第二轮样例验证 " + run_key[-6:])
        dialog.get_by_label("项目标识").fill(run_key)
        with page.expect_response(re.compile(r"/api/v1/projects$")) as resp:
            dialog.get_by_role("button", name="创建项目").click()
        assert resp.value.status == 201
        project = resp.value.json()["id"]
        result["project_id"] = project
        expect(page).to_have_url(re.compile(rf"/projects/{project}/dashboard$"))

        page.get_by_role("navigation", name="主导航").get_by_role("link", name="客户环境").click()
        page.get_by_role("button", name="导入报告").click()
        dialog = page.get_by_role("dialog", name="导入环境报告")
        dialog.get_by_label("环境报告 JSON").set_input_files(ENV_REPORT)
        dialog.get_by_label("主机别名（可选）").fill("v2-amd64-collector")
        with page.expect_response("**/environment-reports/import") as resp:
            dialog.get_by_role("button", name="导入报告").click()
        assert resp.value.status in (200, 201)
        snapshot = resp.value.json()
        assert snapshot["id"] and snapshot["summary"]["fact_count"] > 0
        result["snapshot_id"] = snapshot["id"]
        expect(page.get_by_text("报告已导入", exact=True)).to_be_visible()
        expect(dialog).to_be_hidden()

        def import_again(upload):
            page.get_by_role("button", name="导入报告").click()
            form = page.get_by_role("dialog", name="导入环境报告")
            form.get_by_label("环境报告 JSON").set_input_files(upload)
            with page.expect_response("**/environment-reports/import") as received:
                form.get_by_role("button", name="导入报告").click()
            return form, received.value

        dialog, repeated = import_again(ENV_REPORT)
        assert repeated.ok and repeated.json()["duplicate"] and repeated.json()["id"] == snapshot["id"]
        expect(dialog).to_be_hidden()
        result["duplicate_reuses_snapshot"] = True
        dialog, arm = import_again(ARM_REPORT)
        assert arm.ok and arm.json()["id"] != snapshot["id"]
        result["arm_snapshot_id"] = arm.json()["id"]
        expect(dialog).to_be_hidden()
        dialog, invalid = import_again({"name": "invalid.json", "mimeType": "application/json", "buffer": b"invalid JSON"})
        assert invalid.status in (400, 422)
        expect(dialog).to_be_visible()
        result["invalid_report_status"] = invalid.status
        result["invalid_upload_image"] = screenshot(page, "1440x900", "import-invalid-report")
        dialog.get_by_role("button", name="取消").click()

        page.get_by_role("button", name="快照差异", exact=True).click()
        page.get_by_label("基准快照", exact=True).select_option(str(snapshot["id"]))
        page.get_by_label("目标快照", exact=True).select_option(str(result["arm_snapshot_id"]))
        with page.expect_response("**/environment-diffs") as comparison:
            page.get_by_role("button", name="比较", exact=True).click()
        assert comparison.value.ok
        delta = comparison.value.json()
        assert delta["summary"]["changed"] > 0
        assert any(fact["fact_key"] == "cpu.arch" for fact in delta["changed"])
        expect(page.get_by_role("cell", name="cpu.arch", exact=True).first).to_be_visible()
        result["diff"] = delta["summary"]
        result["diff_image"] = screenshot(page, "1440x900", "environment-architecture-diff")

        page.get_by_role("navigation", name="主导航").get_by_role("link", name="产品与制品").click()
        page.get_by_role("button", name="新建产品").click()
        dialog = page.get_by_role("dialog", name="新建产品")
        dialog.get_by_label("产品名称").fill("原生离线样例")
        with page.expect_response(re.compile(rf"/projects/{project}/products$")) as resp:
            dialog.get_by_role("button", name="新建产品").click()
        assert resp.value.status == 201
        product = resp.value.json()["id"]
        result["product_id"] = product
        page.get_by_role("link", name="管理产品").click()
        page.get_by_role("button", name="新增版本").click()
        dialog = page.get_by_role("dialog", name="新增版本")
        dialog.get_by_label("版本号").fill("1.0.0")
        with page.expect_response(re.compile(rf"/products/{product}/versions$")) as resp:
            dialog.get_by_role("button", name="新增版本").click()
        assert resp.value.status == 201
        version = resp.value.json()["id"]
        result["version_id"] = version

        page.get_by_role("button", name="部署契约", exact=True).click()
        page.get_by_role("button", name="新建草稿").click()
        editor = page.get_by_role("dialog", name="创建契约草稿")
        editor.get_by_label("规则标识").fill("AMD64-SAMPLE")
        editor.get_by_label("规则名称").fill("采集环境的 CPU 架构")
        editor.get_by_label("事实键", exact=True).fill("cpu.arch")
        editor.get_by_label("期望值").fill("x86_64")
        assert editor.bounding_box()["width"] >= 700
        assert editor.get_by_label("规则名称").bounding_box()["x"] > editor.get_by_label("规则标识").bounding_box()["x"]
        result["contract_image"] = screenshot(page, "1440x900", "contract-editor")
        editor.get_by_role("button", name="高级 JSON").click()
        assert json.loads(editor.get_by_label("规则 JSON").input_value())[0]["expected"] == "x86_64"
        editor.get_by_role("button", name="返回可视化编辑").click()
        with page.expect_response(re.compile(rf"/product-versions/{version}/contracts$")) as resp:
            editor.get_by_role("button", name="保存草稿").click()
        assert resp.value.status == 201
        contract = resp.value.json()
        page.get_by_role("button", name="编辑草稿").click()
        editor = page.get_by_role("dialog", name="编辑契约草稿")
        editor.get_by_label("严重级别").select_option("blocker")
        with page.expect_response(re.compile(rf"/contracts/{contract['id']}$")) as resp:
            editor.get_by_role("button", name="保存草稿").click()
        assert resp.value.status == 200
        page.get_by_role("button", name="发布", exact=True).click()
        dialog = page.get_by_role("dialog", name="发布契约 v1")
        with page.expect_response(re.compile(rf"/contracts/{contract['id']}/publish$")) as resp:
            dialog.get_by_role("button", name="发布契约").click()
        assert resp.value.ok
        published = resp.value.json()
        assert published["rules"][0]["severity"] == "blocker" and len(published["content_sha256"]) == 64
        result["contract"] = {key: published[key] for key in ("id", "version", "state", "content_sha256")}

        page.get_by_role("button", name="部署配方", exact=True).click()
        page.get_by_role("button", name="新建配方").click()
        dialog = page.get_by_role("dialog", name="新建部署配方")
        dialog.get_by_label("配方名称").fill("Python 运行时验证")
        dialog.get_by_label("步骤名称").fill("核对 Python 运行时")
        dialog.get_by_label("Guest 命令").fill("python3 -V")
        dialog.get_by_role("button", name="添加检查").click()
        dialog.get_by_label("检查名称").fill("磁盘余量")
        dialog.get_by_label("类型").select_option("disk")
        dialog.get_by_label("最小余量（MiB）").fill("256")
        result["recipe_image"] = screenshot(page, "1440x900", "recipe-editor")
        with page.expect_response(re.compile(rf"/product-versions/{version}/recipes$")) as resp:
            dialog.get_by_role("button", name="发布配方").click()
        assert resp.value.status == 201
        first = resp.value.json()
        result["recipe_ids"] = [first["id"]]
        assert first["spec"]["checks"] == [{"type": "disk", "name": "磁盘余量", "required": True, "min_free_mb": 256}]
        page.get_by_role("button", name="编辑为新版本").click()
        dialog = page.get_by_role("dialog", name="发布配方新版本")
        dialog.get_by_label("最小余量（MiB）").fill("512")
        with page.expect_response(re.compile(rf"/recipes/{first['id']}$")) as resp:
            dialog.get_by_role("button", name="发布配方").click()
        assert resp.value.status == 200
        second = resp.value.json()
        result["recipe_ids"].append(second["id"])
        assert second["id"] != first["id"] and second["version"] == first["version"] + 1
        expect(page.get_by_text(re.compile(r"配方 #" + str(first["id"]))).first).to_be_visible()
        expect(page.get_by_text(re.compile(r"配方 #" + str(second["id"]))).first).to_be_visible()

        page.get_by_role("button", name="制品", exact=True).click()
        upload = page.locator(".card").filter(has=page.get_by_role("heading", name="上传制品", exact=True))
        docker_asset = ROOT / "artifacts/bin/nginx-1.27-alpine.tar"
        upload.get_by_label("选择制品文件").set_input_files(docker_asset)
        upload.locator("select").nth(0).select_option("docker-archive")
        upload.locator("select").nth(1).select_option("docker")
        upload.locator("select").nth(2).select_option(str(version))
        with page.expect_response(re.compile(r"/upload-sessions/.+/complete$"), timeout=120000) as published_asset:
            upload.get_by_role("button", name="上传", exact=True).click()
        assert published_asset.value.status == 201
        saved = published_asset.value.json()
        source = hashlib.sha256(docker_asset.read_bytes()).hexdigest()
        assert saved["sha256"] == source and saved["analysis"]["architecture"] in {"x86_64", "amd64"}
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=docker_asset.name, exact=True))
        row.get_by_role("button", name="查看分析").click()
        expect(page.get_by_role("heading", name=re.compile(r"制品分析.*" + re.escape(docker_asset.name)))).to_be_visible()
        result["docker_artifact"] = {"id": saved["id"], "sha256": source, "architecture": saved["analysis"]["architecture"],
                                     "image": screenshot(page, "1440x900", "docker-artifact-analysis")}

        page.get_by_role("button", name="人工验收清单", exact=True).click()
        page.get_by_role("button", name="新建清单", exact=True).click()
        checklist = page.get_by_role("dialog", name="编辑验收清单")
        for label, value in (("检查项标识", "nginx-page"), ("检查项名称", "确认样例首页"),
                             ("操作步骤", "浏览器打开样例预览并刷新"), ("预期结果", "返回 HTTP 200 并显示 Welcome to nginx!")):
            checklist.get_by_label(label, exact=True).fill(value)
        with page.expect_response(re.compile(r"/acceptance-checklists$")) as released:
            checklist.get_by_role("button", name="发布清单", exact=True).click()
        assert released.value.status == 201 and released.value.json()["items"][0]["required"]
        result["checklist_id"] = released.value.json()["id"]
        browser.close()
    assert not page_errors, page_errors
    output = EVIDENCE / "browser-assets.json"
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"Created project {project}, imported real snapshot {snapshot['id']}, published recipe IDs {result['recipe_ids']}")


if __name__ == "__main__":
    main()
