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
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))


def api(page, method: str, path: str, body=None):
    token = page.evaluate("localStorage.getItem('vvp_token')")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + "/api/v1" + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read().decode()
        return json.loads(raw) if raw else None


def main() -> int:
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
        task_id = int(page.url.split("task=")[1])

        snapshots = api(page, "GET", "/projects/1/environment-snapshots?page=1&page_size=20&origin=customer")["items"]
        snapshot = next(row for row in snapshots if row["anonymous_host_alias"] == "customer-a-jammy-01")
        bundles = api(page, "GET", "/projects/1/delivery-bundles?state=published")["items"]
        bundle = next(row for row in bundles if row.get("product_name") == "原生安装样例系统")
        page.locator("#nv-snapshot").select_option(value=str(snapshot["id"]))
        page.locator("#nv-existing-bundle").select_option(value=str(bundle["id"]))
        expect(page.locator(".bundle-panel")).to_be_visible(timeout=15000)
        page.locator(".mode-card", has_text="手动安装 / 探索").click()
        with page.expect_response(lambda r: "/preflight" in r.url, timeout=60000) as response_info:
            page.get_by_role("button", name="检查就绪状态").click()
        preflight = response_info.value.json()
        (EVIDENCE / "30-manual-preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")
        print("manual preflight ready:", preflight.get("ready"), [b["code"] + ":" + b["message"] for b in preflight.get("blockers", [])])
        if not preflight.get("ready"):
            return 2
        page.screenshot(path=str(EVIDENCE / "31-manual-preflight.png"), full_page=True)
        with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=60000) as orch_info:
            page.get_by_role("button", name="确认方案并开始部署验证").click()
        orch = orch_info.value.json()
        print("manual orchestrate:", orch.get("attempt_id"), "job", orch.get("job_id"))
        page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)

        deadline = time.time() + 900
        workspace = None
        while time.time() < deadline:
            workspace = api(page, "GET", f"/projects/1/validation-tasks/{task_id}/workspace")
            stages = {r["stage"]: r["state"] for r in workspace.get("stages", [])}
            if stages.get("deploy") == "WAITING_MANUAL":
                break
            job = (workspace.get("attempt") or {}).get("jobs") or [{}]
            if job[-1].get("status") in {"FAILED", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
                print("manual failed:", stages, job[-1])
                return 3
            time.sleep(4)
        else:
            print("timeout waiting WAITING_MANUAL", stages)
            return 4
        print("manual waiting state reached; endpoints:", [(e["name"], e["port"], e["probe_status"]) for e in workspace["endpoints"]])
        page.reload()
        expect(page.get_by_text("等待手工安装").first).to_be_visible(timeout=20000)
        page.screenshot(path=str(EVIDENCE / "32-manual-waiting.png"), full_page=True)

        # 手工模式在任务工作区声明应用入口（不预先暴露）
        page.get_by_role("tab", name="应用访问").click()
        page.get_by_role("button", name="声明入口").first.click()
        page.locator("#ep-name").fill("手工应用入口")
        page.locator("#ep-port").fill("8081")
        page.locator("#ep-path").fill("/")
        with page.expect_response(lambda r: r.url.endswith("/application-endpoints") and r.request.method == "POST", timeout=20000):
            page.get_by_role("button", name="保存入口").click()
        expect(page.locator(".endpoint-card").first).to_contain_text("手工应用入口", timeout=10000)
        print("manual endpoint declared")

        # 真实 PTY 安装
        page.get_by_role("tab", name="终端").click()
        page.get_by_role("button", name="连接终端").click()
        expect(page.locator(".xterm-host")).to_be_visible(timeout=20000)
        page.wait_for_timeout(3000)
        page.locator(".xterm-host").click()
        page.keyboard.type("sudo bash /opt/vvp-app/delivery-native-v1.0/install.sh", delay=5)
        page.keyboard.press("Enter")
        page.wait_for_timeout(12000)
        page.screenshot(path=str(EVIDENCE / "33-manual-terminal.png"), full_page=True)
        print("terminal install command sent")

        # 复检
        page.get_by_role("tab", name="验收").click()
        expect(page.get_by_text("手工安装与探索").first).to_be_visible(timeout=10000)
        with page.expect_response(lambda r: "/verify" in r.url and r.request.method == "POST", timeout=120000) as verify_info:
            page.get_by_role("button", name="安装完成，检查当前应用").click()
        verified = verify_info.value.json()
        print("manual verify state:", verified.get("state"), "endpoints:", [(e["name"], e["probe_status"]) for e in verified.get("conclusion", {}).get("endpoints", [])])
        expect(page.get_by_text("复检通过（探索记录）")).to_be_visible(timeout=15000)
        page.screenshot(path=str(EVIDENCE / "34-manual-verified.png"), full_page=True)
        assert verified.get("state") == "VERIFIED", verified

        # 记录步骤并转配方草稿
        page.get_by_placeholder("步骤名称，如：安装依赖").fill("安装原生样例服务")
        page.get_by_placeholder("命令，如：sudo dpkg -i packages/*.deb").fill("sudo bash /opt/vvp-app/delivery-native-v1.0/install.sh")
        page.get_by_placeholder("备注").fill("真实 PTY 手工执行 systemd 安装脚本")
        page.get_by_role("button", name="添加步骤").click()
        page.get_by_role("button", name="保存步骤与备注").click()
        page.wait_for_timeout(1500)
        page.locator("#convert-service").fill("vvp-native-demo.service")
        with page.expect_response(lambda r: "/convert" in r.url and r.request.method == "POST", timeout=30000) as convert_info:
            page.get_by_role("button", name="生成配方草稿（需在干净 Guest 重放）").click()
        converted = convert_info.value.json()
        print("recipe draft:", converted)
        expect(page.get_by_text("已生成配方草稿").first).to_be_visible(timeout=15000)
        page.screenshot(path=str(EVIDENCE / "35-manual-converted.png"), full_page=True)
        (EVIDENCE / "manual_result.json").write_text(json.dumps({
            "task_id": task_id, "attempt_id": orch.get("attempt_id"), "verify_state": verified.get("state"),
            "recipe_draft": converted, "page_errors": errors[:5],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print("page errors:", errors[:3])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
