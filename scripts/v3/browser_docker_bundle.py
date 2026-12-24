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
DELIVERY = Path(os.environ.get("VVP_V3_DOCKER_DELIVERY", str(ROOT / "artifacts" / "v3" / "fixtures" / "delivery-v2.1")))
ENV_REPORT = ROOT / "testdata" / "v3" / "environment" / "customer-a-ubuntu2204-docker.json"
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))
EVIDENCE.mkdir(parents=True, exist_ok=True)
TASK_FILE = EVIDENCE / "docker_run.json"

ROLE_BY_PATH = {
    "compose.yaml": "compose", ".env.example": "env", "README.md": "docs",
    "config/app.yaml": "config", "web/nginx.conf": "config",
}
KIND_BY_PATH = {
    "compose.yaml": "compose", ".env.example": "config", "config/app.yaml": "config",
    "README.md": "config", "web/nginx.conf": "config", "web/html/index.html": "config",
    "web/html/app.js": "config", "web/html/styles.css": "config",
}


def role_for(rel: str) -> str:
    if rel in ROLE_BY_PATH:
        return ROLE_BY_PATH[rel]
    if rel.startswith("images/"):
        return "image"
    if rel.startswith("web/html/"):
        return "config"
    return "other"


def kind_for(rel: str) -> str:
    if rel in KIND_BY_PATH:
        return KIND_BY_PATH[rel]
    if rel.startswith("images/") and rel.endswith(".tar"):
        return "docker-archive"
    return "binary"


def api_get(page, path: str) -> dict:
    token = page.evaluate("localStorage.getItem('vvp_token')")
    request = urllib.request.Request(BASE + "/api/v1" + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def main() -> int:
    files = [p for p in sorted(DELIVERY.rglob("*")) if p.is_file()]
    relative = {p.name: str(p.relative_to(DELIVERY)).replace("\\", "/") for p in files}
    print("delivery files:", list(relative.items()))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = context.new_page()
        console_errors = []
        page.on("pageerror", lambda exc: console_errors.append(str(exc)))
        page.goto(BASE + "/")
        page.locator("#login-username").fill("admin")
        page.locator("#login-password").fill(PASSWORD)
        page.get_by_role("button", name="登录").click()
        page.wait_for_url("**/projects/1/dashboard", timeout=30000)
        expect(page.get_by_role("heading", name="验证工作台")).to_be_visible()
        page.screenshot(path=str(EVIDENCE / "01-workbench.png"), full_page=True)
        print("workbench ready")

        page.get_by_role("link", name="新建部署验证").first.click()
        page.wait_for_url("**/validation/new?task=*", timeout=30000)
        expect(page.locator("#nv-title")).to_be_visible()
        print("new validation opened:", page.url)

        # 1. 就地导入客户采集报告
        page.locator('input[type="file"][accept*="json"]').set_input_files(str(ENV_REPORT))
        expect(page.get_by_text("已导入客户环境采集报告")).to_be_visible(timeout=30000)
        print("env imported")

        # 2. 选择并上传交付文件
        file_input = page.locator('input[type="file"][multiple]:not([webkitdirectory])')
        file_input.set_input_files([str(p) for p in files])
        rows = page.locator(".queue tbody tr")
        expect(rows).to_have_count(len(files), timeout=15000)
        for index in range(rows.count()):
            row = rows.nth(index)
            name = row.locator("input").first.input_value()
            rel = relative.get(name)
            if rel is None:
                raise RuntimeError(f"unknown queued file {name}")
            row.locator("input").first.fill(rel)
            row.locator("select").nth(0).select_option(kind_for(rel))
            row.locator("select").nth(1).select_option(role_for(rel))
        page.locator("#nv-product").fill("客户资产登记系统")
        page.locator("#nv-version").fill("2.1")
        page.screenshot(path=str(EVIDENCE / "02-bundle-queue.png"), full_page=True)
        page.get_by_role("button", name="上传并解析所选文件").click()
        expect(page.locator(".bundle-panel")).to_be_visible(timeout=300000)
        expect(page.get_by_text("已解析")).to_have_count(len(files), timeout=300000)
        print("bundle uploaded & draft saved")
        page.screenshot(path=str(EVIDENCE / "03-bundle-uploaded.png"), full_page=True)

        # 3. 选择安装方式
        page.locator(".mode-card", has_text="使用 Docker Compose").click()
        expect(page.locator("#nv-compose")).not_to_have_value("", timeout=10000)
        compose_value = page.locator("#nv-compose").input_value()
        env_value = page.locator("#nv-envfile").input_value()
        print("compose file:", compose_value, "env file:", env_value)

        # 4. 就绪检查
        with page.expect_response(lambda r: "/preflight" in r.url, timeout=60000) as response_info:
            page.get_by_role("button", name="检查就绪状态").click()
        preflight = response_info.value.json()
        (EVIDENCE / "04-preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")
        print("preflight ready:", preflight.get("ready"), "blockers:", [b["code"] + ":" + b["message"] for b in preflight.get("blockers", [])])
        page.screenshot(path=str(EVIDENCE / "05-preflight.png"), full_page=True)
        if not preflight.get("ready"):
            print(json.dumps(preflight.get("blockers"), ensure_ascii=False, indent=2))
            return 2

        # 5. 一次确认 → 后台编排
        with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=60000) as orch_info:
            page.get_by_role("button", name="确认方案并开始部署验证").click()
        orch = orch_info.value.json()
        print("orchestrate:", orch.get("attempt_id"), "job", orch.get("job_id"))
        page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)
        task_id = int(page.url.rstrip("/").split("/")[-1])
        EVIDENCE.joinpath("docker_task_id.txt").write_text(str(task_id), encoding="utf-8")
        time.sleep(2)
        page.screenshot(path=str(EVIDENCE / "06-workspace-started.png"), full_page=True)

        # 6. 观察后台推进
        deadline = time.time() + 1800
        last = None
        workspace = None
        while time.time() < deadline:
            workspace = api_get(page, f"/projects/1/validation-tasks/{task_id}/workspace")
            stages = {row["stage"]: row["state"] for row in workspace.get("stages", [])}
            attempt = workspace.get("attempt") or {}
            jobs = attempt.get("jobs") or []
            job = jobs[-1] if jobs else {}
            signature = (job.get("status"), tuple(sorted(stages.items())), attempt.get("deployment_state"))
            if signature != last:
                print(time.strftime("%H:%M:%S"), "job", job.get("status"), job.get("stage"), job.get("progress"), "stages", stages, "deploy", attempt.get("deployment_state"))
                last = signature
                page.screenshot(path=str(EVIDENCE / f"07-progress-{int(time.time())}.png"), full_page=True)
            terminal = job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}
            if terminal and not any(state in {"RUNNING"} for state in stages.values()):
                break
            if any(state in {"FAILED", "BLOCKED"} for state in stages.values()) and terminal:
                break
            time.sleep(5)
        (EVIDENCE / "08-workspace.json").write_text(json.dumps(workspace, ensure_ascii=False, indent=2), encoding="utf-8")
        print("final stages:", {row["stage"]: row["state"] for row in (workspace or {}).get("stages", [])})
        print("deployment state:", ((workspace or {}).get("attempt") or {}).get("deployment_state"))
        errors = [row for row in (workspace or {}).get("stages", []) if row.get("error")]
        for row in errors:
            print("stage error", row["stage"], json.dumps(row["error"], ensure_ascii=False))
        page.screenshot(path=str(EVIDENCE / "09-workspace-final.png"), full_page=True)
        if console_errors:
            print("page errors:", console_errors[:5])
        TASK_FILE.write_text(json.dumps({"task_id": task_id}, indent=2), encoding="utf-8")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
