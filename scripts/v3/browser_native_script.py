"""V3 真实 KVM 浏览器验收脚本（需先启动隔离栈并准备管理员/项目 1；密码通过 VVP_V3_ADMIN_PASSWORD 提供）。"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V3_BASE_URL", "http://127.0.0.1:18288")
PASSWORD = os.environ.get("VVP_V3_ADMIN_PASSWORD", "")
DELIVERY = Path(os.environ.get("VVP_V3_NATIVE_DELIVERY", str(ROOT / "artifacts" / "v3" / "fixtures" / "delivery-native-v1.0")))
ENV_REPORT = ROOT / "testdata" / "v3" / "environment" / "customer-a-ubuntu2204-docker.json"
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))

KIND = {"install.sh": "script", "start.sh": "script", "app/app.py": "config", "config/app.yaml": "config", "README.md": "config"}
ROLE = {"install.sh": "script", "start.sh": "script", "app/app.py": "config", "config/app.yaml": "config", "README.md": "docs"}


def api_get(page, path: str) -> dict:
    token = page.evaluate("localStorage.getItem('vvp_token')")
    request = urllib.request.Request(BASE + "/api/v1" + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def main() -> int:
    files = [p for p in sorted(DELIVERY.rglob("*")) if p.is_file()]
    relative = {p.name: str(p.relative_to(DELIVERY)).replace("\\", "/") for p in files}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(BASE + "/")
        page.locator("#login-username").fill("admin")
        page.locator("#login-password").fill(PASSWORD)
        page.get_by_role("button", name="登录").click()
        page.wait_for_url("**/projects/1/dashboard", timeout=30000)
        page.get_by_role("link", name="新建部署验证").first.click()
        page.wait_for_url("**/validation/new?task=*", timeout=30000)
        page.locator('input[type="file"][accept*="json"]').set_input_files(str(ENV_REPORT))
        expect(page.get_by_text("已导入客户环境采集报告")).to_be_visible(timeout=30000)
        page.locator('input[type="file"][multiple]:not([webkitdirectory])').set_input_files([str(p) for p in files])
        rows = page.locator(".queue tbody tr")
        expect(rows).to_have_count(len(files), timeout=15000)
        for index in range(rows.count()):
            row = rows.nth(index)
            name = row.locator("input").first.input_value()
            rel = relative[name]
            row.locator("input").first.fill("delivery-native-v1.0/" + rel)
            row.locator("select").nth(0).select_option(KIND[rel])
            row.locator("select").nth(1).select_option(ROLE[rel])
        page.locator("#nv-product").fill("原生安装样例系统")
        page.locator("#nv-version").fill("1.0")
        page.get_by_role("button", name="上传并解析所选文件").click()
        expect(page.locator(".bundle-panel")).to_be_visible(timeout=120000)
        expect(page.get_by_text("已解析")).to_have_count(len(files), timeout=120000)
        print("native bundle uploaded")
        page.screenshot(path=str(EVIDENCE / "20-native-bundle.png"), full_page=True)

        page.locator(".mode-card", has_text="运行安装脚本 / 命令").click()
        expect(page.locator("#nv-script")).not_to_have_value("", timeout=10000)
        script_path = page.locator("#nv-script").input_value()
        print("script path:", script_path)
        assert script_path.endswith("install.sh"), script_path
        page.locator("#nv-runas").select_option("root")
        page.locator("#nv-service").fill("vvp-native-demo.service")
        page.get_by_role("button", name="添加入口").click()
        ep = page.locator(".endpoint-row").first
        ep.locator("input").nth(0).fill("原生页面")
        ep.locator("input").nth(1).fill("8081")
        ep.locator("input").nth(2).fill("/")
        page.screenshot(path=str(EVIDENCE / "21-native-config.png"), full_page=True)

        with page.expect_response(lambda r: "/preflight" in r.url, timeout=60000) as response_info:
            page.get_by_role("button", name="检查就绪状态").click()
        preflight = response_info.value.json()
        (EVIDENCE / "22-native-preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")
        print("native preflight ready:", preflight.get("ready"), [b["code"] + ":" + b["message"] for b in preflight.get("blockers", [])])
        page.screenshot(path=str(EVIDENCE / "23-native-preflight.png"), full_page=True)
        if not preflight.get("ready"):
            return 2
        with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=60000) as orch_info:
            page.get_by_role("button", name="确认方案并开始部署验证").click()
        orch = orch_info.value.json()
        print("orchestrate:", orch.get("attempt_id"), "job", orch.get("job_id"))
        page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)
        task_id = int(page.url.rstrip("/").split("/")[-1])
        (EVIDENCE / "native_task_id.txt").write_text(str(task_id), encoding="utf-8")

        deadline = time.time() + 1800
        workspace = None
        last = None
        while time.time() < deadline:
            workspace = api_get(page, f"/projects/1/validation-tasks/{task_id}/workspace")
            stages = {row["stage"]: row["state"] for row in workspace.get("stages", [])}
            attempt = workspace.get("attempt") or {}
            jobs = attempt.get("jobs") or []
            job = jobs[-1] if jobs else {}
            sig = (job.get("status"), job.get("stage"), tuple(sorted(stages.items())), attempt.get("deployment_state"))
            if sig != last:
                print(time.strftime("%H:%M:%S"), job.get("status"), job.get("stage"), job.get("progress"), stages, "deploy", attempt.get("deployment_state"))
                last = sig
            if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"} and not any(v == "RUNNING" for v in stages.values()):
                break
            time.sleep(5)
        (EVIDENCE / "24-native-workspace.json").write_text(json.dumps(workspace, ensure_ascii=False, indent=2), encoding="utf-8")
        print("native final stages:", {r["stage"]: r["state"] for r in workspace["stages"]}, "deploy", workspace["attempt"]["deployment_state"])
        for row in workspace["stages"]:
            if row.get("error"):
                print("stage error", row["stage"], row["error"])
        page.screenshot(path=str(EVIDENCE / "25-native-workspace.png"), full_page=True)
        dep = workspace.get("deployment") or {}
        print("steps:", [(s["name"], s["status"]) for s in dep.get("steps", [])])
        print("checks:", [(i["name"], i["status"]) for i in (dep.get("check_runs") or [{}])[0].get("items", [])])
        print("endpoints:", [(e["name"], e["port"], e["probe_status"]) for e in workspace.get("endpoints", [])])
        if workspace["attempt"]["deployment_state"] != "SUCCEEDED":
            return 3

        # 浏览器访问原生应用：真实 Cookie 登录 + 记录写入 + 注销
        page.get_by_role("tab", name="应用访问").click()
        with context.expect_page(timeout=20000) as popup_info:
            page.get_by_role("button", name="打开应用").click()
        popup = popup_info.value
        popup.wait_for_url(lambda url: "verify-apps.localhost" in url, timeout=20000)
        expect(popup.locator("#login-form")).to_be_visible(timeout=15000)
        popup.locator("#username").fill("demo")
        popup.locator("#password").fill("Demo@12345")
        popup.get_by_test_id("login-submit").click()
        expect(popup.locator("#app-panel")).to_be_visible(timeout=15000)
        title = "原生验收-" + time.strftime("%H%M%S")
        popup.locator("#record-title").fill(title)
        popup.get_by_test_id("record-submit").click()
        expect(popup.get_by_test_id("records")).to_contain_text(title, timeout=10000)
        popup.reload()
        expect(popup.get_by_test_id("records")).to_contain_text(title, timeout=10000)
        popup.get_by_test_id("logout").click()
        expect(popup.locator("#login-panel")).to_be_visible(timeout=10000)
        print("native app login/write/refresh/logout ok:", title)
        popup.screenshot(path=str(EVIDENCE / "26-native-app.png"), full_page=True)
        popup.close()
        print("page errors:", errors[:3])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
