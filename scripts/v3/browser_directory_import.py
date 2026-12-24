"""E03：新项目首次导入——同任务导入客户环境报告 + 目录选择交付包（自动相对路径/类型推断）→ 安装方式 → 预检就绪 → 一次确认真实部署。"""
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
DELIVERY = Path(os.environ.get("VVP_V3_DOCKER_DELIVERY", str(ROOT / "artifacts" / "v3" / "fixtures" / "delivery-v2.1")))
ENV_REPORT = Path(os.environ.get("VVP_V3_ENV_REPORT", str(ROOT / "testdata" / "v3" / "environment" / "customer-a-ubuntu2204-docker.json")))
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
        time.sleep(4)
    return workspace


def main() -> int:
    actions: list[str] = []
    result: dict = {"actions": actions}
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
        actions.append("打开新建部署验证")
        page.get_by_role("link", name="新建部署验证").first.click()
        page.wait_for_url(lambda url: "/validation/new" in url and "task=" in url, timeout=30000)
        task_id = int(page.url.split("task=")[1])
        result["task_id"] = task_id

        # 1) 就地导入客户环境采集报告（无需离开新建页）
        actions.append("选择客户采集报告 JSON")
        page.locator('input[type="file"][accept*="json"]').set_input_files(str(ENV_REPORT))
        expect(page.get_by_text("已导入客户环境采集报告")).to_be_visible(timeout=30000)

        # 2) 目录选择交付目录：浏览器携带 webkitRelativePath，自动恢复相对路径与类型/角色
        actions.append("选择交付目录")
        page.locator('input[webkitdirectory]').set_input_files(str(DELIVERY))
        rows = page.locator(".queue tbody tr")
        expect(rows).not_to_have_count(0, timeout=15000)
        queued = []
        for index in range(rows.count()):
            row = rows.nth(index)
            name = row.locator("input").first.input_value()
            k = row.locator("select").nth(0).input_value()
            r = row.locator("select").nth(1).input_value()
            queued.append({"logical_path": name, "kind": k, "role": r})
        result["queued_files"] = queued
        assert any(item["logical_path"].endswith("compose.yaml") and item["kind"] == "compose" for item in queued), queued
        assert any(item["logical_path"].endswith("config/app.yaml") and item["kind"] == "config" and item["role"] == "config" for item in queued), queued
        assert any(item["logical_path"].endswith(".env.example") and item["role"] == "env" for item in queued), queued
        assert any(item["logical_path"].endswith("README.md") and item["role"] == "docs" for item in queued), queued
        assert len(queued) == 11, queued
        page.screenshot(path=str(EVIDENCE / "71-e03-directory-queue.png"), full_page=True)

        actions.append("点击上传并解析所选文件")
        page.get_by_role("button", name="上传并解析所选文件").click()
        expect(page.locator(".bundle-panel")).to_be_visible(timeout=180000)
        expect(page.locator(".queue tbody tr", has_text="已解析")).to_have_count(len(queued), timeout=180000)
        page.screenshot(path=str(EVIDENCE / "72-e03-directory-uploaded.png"), full_page=True)

        actions.append("选择 Docker Compose 安装方式")
        page.locator(".mode-card", has_text="使用 Docker Compose").click()
        expect(page.locator("#nv-compose")).not_to_have_value("", timeout=15000)
        compose_value = page.locator("#nv-compose").input_value()
        env_value = page.locator("#nv-envfile").input_value()
        result["hints"] = {"compose_file": compose_value, "env_file": env_value}
        assert compose_value.endswith("delivery-v2.1/compose.yaml"), compose_value
        assert env_value.endswith("delivery-v2.1/.env.example"), env_value

        actions.append("点击检查就绪状态")
        with page.expect_response(lambda r: "/preflight" in r.url, timeout=120000) as pref_info:
            page.get_by_role("button", name="检查就绪状态").click()
        preflight = pref_info.value.json()
        (EVIDENCE / "72-e03-preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")
        result["preflight"] = {
            "ready": preflight.get("ready"), "blockers": preflight.get("blockers", []),
            "mode": (preflight.get("deploy") or {}).get("mode"),
            "checks": [(row.get("name"), row.get("type")) for row in ((preflight.get("deploy") or {}).get("checks") or [])],
            "suggested_endpoints": [(row.get("name"), row.get("port")) for row in ((preflight.get("endpoints") or {}).get("suggested") or [])],
        }
        assert preflight.get("ready") is True, preflight.get("blockers")
        page.screenshot(path=str(EVIDENCE / "73-e03-preflight.png"), full_page=True)

        actions.append("点击确认方案并开始部署验证")
        started = time.time()
        with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=120000) as orch_info:
            page.get_by_role("button", name="确认方案并开始部署验证").click()
        orch = orch_info.value.json()
        result["orchestrate"] = {"attempt_id": orch["attempt_id"], "job_id": orch["job_id"]}
        page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)
        with httpx.Client(base_url=API, headers={"Authorization": f"Bearer {token}"}, timeout=120) as client:
            workspace = wait_workspace(client, task_id, timeout=900)
            (EVIDENCE / "74-e03-workspace.json").write_text(json.dumps(workspace, ensure_ascii=False, indent=2), encoding="utf-8")
            result["duration_s"] = round(time.time() - started, 1)
            result["state"] = workspace["attempt"]["deployment_state"]
            assert result["state"] == "SUCCEEDED", (result["state"], workspace["stages"])
            deployment = workspace["deployment"]
            result["steps"] = [(step["name"], step["status"]) for step in deployment["steps"]]
            result["checks"] = [(item["name"], item["status"]) for item in (deployment.get("check_runs") or [{}])[0].get("items", [])]
            result["endpoints"] = [(row["name"], row["port"], row["probe_status"]) for row in workspace["endpoints"]]
            assert any(row[2] == "REACHABLE" for row in result["endpoints"]), result["endpoints"]
            expect(page.get_by_text("应用已通过就绪探测（不是最终通过）")).to_be_visible(timeout=30000)
            page.screenshot(path=str(EVIDENCE / "75-e03-workspace.png"), full_page=True)
            sandbox_id = workspace["attempt"]["sandbox_id"]
            client.delete(f"/projects/1/sandboxes/{sandbox_id}")
            sb = None
            for _ in range(60):
                sb = client.get(f"/projects/1/sandboxes/{sandbox_id}").json()
                if sb["state"] == "DELETED" or sb.get("cleanup_status") == "DONE":
                    break
                time.sleep(2)
            result["cleanup"] = sb["state"]
        result["actions_count"] = len(actions)
        result["input_panels"] = ["目标环境", "软件交付", "安装方式"]
        result["page_errors"] = errors[:5]
        (EVIDENCE / "r2_e03.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: result.get(k) for k in ("task_id", "actions_count", "input_panels", "actions", "hints", "preflight",
                                                      "duration_s", "state", "checks", "endpoints", "cleanup", "page_errors")},
                         ensure_ascii=False, indent=2)[:3500], flush=True)
        context.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
