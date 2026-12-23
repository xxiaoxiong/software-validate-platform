"""E16：慢启动实际服务在就绪总时限内变就绪（间隔重试+退避）并完成观察窗口复查，记录实际等待测量。"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V3_BASE_URL", "http://127.0.0.1:18288")
API = BASE + "/api/v1"
PASSWORD = os.environ.get("VVP_V3_ADMIN_PASSWORD", "")
DELIVERY = Path(os.environ.get("VVP_V3_FAIL_DELIVERY", str(ROOT / "artifacts" / "v3" / "fixtures" / "delivery-native-fail")))
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))
EVIDENCE.mkdir(parents=True, exist_ok=True)


def wait_workspace(client: httpx.Client, task_id: int, timeout: int = 900):
    deadline = time.time() + timeout
    workspace = None
    last = None
    while time.time() < deadline:
        workspace = client.get(f"/projects/1/validation-tasks/{task_id}/workspace").json()
        stages = {row["stage"]: row["state"] for row in workspace["stages"]}
        jobs = workspace["attempt"]["jobs"] or []
        job = jobs[-1] if jobs else {}
        signature = (job.get("status"), job.get("stage"), job.get("progress"), tuple(sorted(stages.items())),
                     workspace["attempt"].get("deployment_state"))
        if signature != last:
            print(time.strftime("%H:%M:%S"), "job", job.get("status"), job.get("stage"), job.get("progress"), stages,
                  "deploy", workspace["attempt"].get("deployment_state"), flush=True)
            last = signature
        if job.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED", "NEEDS_MANUAL_RECOVERY"} and not any(v == "RUNNING" for v in stages.values()):
            break
        time.sleep(3)
    return workspace


def main() -> int:
    result: dict = {}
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
        token = page.evaluate("localStorage.getItem('vvp_token')")
        page.get_by_role("link", name="新建部署验证").first.click()
        page.wait_for_url(lambda url: "/validation/new" in url and "task=" in url, timeout=30000)
        task_id = int(page.url.split("task=")[1])
        result["task_id"] = task_id
        page.locator("#nv-snapshot").select_option(value="4")
        page.locator('input[webkitdirectory]').set_input_files(str(DELIVERY))
        rows = page.locator(".queue tbody tr")
        expect(rows).to_have_count(4, timeout=15000)
        inferred = []
        for index in range(rows.count()):
            row = rows.nth(index)
            inferred.append({"logical_path": row.locator("input").first.input_value(),
                             "kind": row.locator("select").nth(0).input_value(),
                             "role": row.locator("select").nth(1).input_value()})
        result["queued_files"] = inferred
        assert any(i["logical_path"].endswith("slow-start.sh") and i["kind"] == "script" and i["role"] == "script" for i in inferred), inferred
        page.locator("#nv-product").fill("慢启动健康等待样例")
        page.locator("#nv-version").fill("1.0")
        page.get_by_role("button", name="上传并解析所选文件").click()
        expect(page.locator(".bundle-panel")).to_be_visible(timeout=120000)
        expect(page.locator(".queue tbody tr", has_text="已解析")).to_have_count(4, timeout=120000)
        page.locator(".mode-card", has_text="运行安装脚本 / 命令").click()
        expect(page.locator("#nv-script")).not_to_have_value("", timeout=10000)
        script_value = next(value for value in page.locator("#nv-script option").evaluate_all("els => els.map(e => e.value)")
                            if value.endswith("slow-start.sh"))
        page.locator("#nv-script").select_option(script_value)
        page.locator("#nv-runas").select_option("root")
        page.locator("#nv-service").fill("vvp-slow-demo.service")
        page.get_by_role("button", name="添加入口").click()
        ep = page.locator(".endpoint-row").first
        ep.locator("input").nth(0).fill("慢启动页面")
        ep.locator("input").nth(1).fill("8081")
        ep.locator("input").nth(2).fill("/")
        with page.expect_response(lambda r: "/preflight" in r.url, timeout=120000) as pref_info:
            page.get_by_role("button", name="检查就绪状态").click()
        preflight = pref_info.value.json()
        assert preflight.get("ready") is True, preflight.get("blockers")
        result["preflight_checks"] = [(row.get("name"), row.get("type")) for row in ((preflight.get("deploy") or {}).get("checks") or [])]
        started = time.time()
        with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=120000) as orch_info:
            page.get_by_role("button", name="确认方案并开始部署验证").click()
        result["orchestrate"] = orch_info.value.json()
        page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)
        with httpx.Client(base_url=API, headers={"Authorization": f"Bearer {token}"}, timeout=120) as client:
            workspace = wait_workspace(client, task_id, timeout=900)
            result["duration_s"] = round(time.time() - started, 1)
            result["state"] = workspace["attempt"]["deployment_state"]
            assert result["state"] == "SUCCEEDED", (result["state"], workspace["stages"])
            deployment = workspace["deployment"]
            check_run = (deployment.get("check_runs") or [{}])[0]
            items = check_run.get("items", [])
            result["check_run"] = {
                "id": check_run.get("id"), "state": check_run.get("state"), "started_at": check_run.get("started_at"),
                "finished_at": check_run.get("finished_at"),
                "items": [{"name": row["name"], "status": row["status"], "evidence": row.get("evidence") or {}, "detail": row.get("detail")}
                          for row in items],
            }
            port_item = next(row for row in items if row["name"].startswith("端口"))
            http_item = next(row for row in items if row["name"].startswith("HTTP"))
            readiness = port_item.get("evidence", {}).get("readiness") or {}
            readiness_http = http_item.get("evidence", {}).get("readiness") or {}
            assert readiness.get("ready") is True and readiness.get("attempts", 0) >= 2, readiness
            assert readiness.get("waited_seconds", 0) > 0, readiness
            assert port_item.get("evidence", {}).get("observed_seconds") == 5, port_item.get("evidence")
            assert readiness_http.get("ready") is True, readiness_http
            result["slow_start_measurement"] = {"port": readiness, "http": readiness_http,
                                                "observed_seconds": port_item.get("evidence", {}).get("observed_seconds")}
            result["steps"] = [(step["name"], step["status"], round(step.get("duration_seconds") or 0, 2))
                               for step in deployment["steps"]]
            result["endpoints"] = [(row["name"], row["port"], row["probe_status"]) for row in workspace["endpoints"]]
            page.reload()
            expect(page.get_by_text("应用已通过就绪探测（不是最终通过）")).to_be_visible(timeout=30000)
            page.get_by_role("tab", name="应用访问").click()
            page.screenshot(path=str(EVIDENCE / "76-e16-slow-workspace.png"), full_page=True)
            with context.expect_page(timeout=30000) as popup_info:
                page.get_by_role("button", name="打开应用").click()
            popup = popup_info.value
            popup.wait_for_url(lambda url: "verify-apps.localhost" in url, timeout=30000)
            expect(popup.locator("body")).to_contain_text("slow-start-ready", timeout=20000)
            result["app_body"] = popup.locator("body").inner_text()[:120]
            popup.screenshot(path=str(EVIDENCE / "77-e16-slow-app.png"), full_page=True)
            popup.close()
            sandbox_id = workspace["attempt"]["sandbox_id"]
            client.delete(f"/projects/1/sandboxes/{sandbox_id}")
            sb = None
            for _ in range(60):
                sb = client.get(f"/projects/1/sandboxes/{sandbox_id}").json()
                if sb["state"] == "DELETED" or sb.get("cleanup_status") == "DONE":
                    break
                time.sleep(2)
            result["cleanup"] = sb["state"]
        result["page_errors"] = errors[:5]
        (EVIDENCE / "r2_e16_slow.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: result.get(k) for k in ("task_id", "state", "duration_s", "slow_start_measurement", "steps",
                                                      "endpoints", "app_body", "cleanup", "page_errors")},
                         ensure_ascii=False, indent=2)[:4000], flush=True)
        context.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
