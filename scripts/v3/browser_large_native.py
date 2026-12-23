"""E13：原生安装大交付包（真实 1 GiB / 5 GiB 资料库）从浏览器上传→脚本模式(root/参数/cwd/systemd/入口)→真实 KVM 部署→应用业务访问与数据校验→清理。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V3_BASE_URL", "http://127.0.0.1:18288")
API = BASE + "/api/v1"
PASSWORD = os.environ.get("VVP_V3_ADMIN_PASSWORD", "")
FIXTURE_DIR = Path(os.environ.get("VVP_V3_FIXTURE_DIR", str(ROOT / "artifacts" / "v3" / "fixtures")))
EVIDENCE = Path(os.environ.get("VVP_V3_EVIDENCE_DIR", str(ROOT / "artifacts" / "v3" / "evidence")))
EVIDENCE.mkdir(parents=True, exist_ok=True)
VARIANTS = {
    "1g": {"key": "native_1g", "delivery": "delivery-native-v1.0-1g", "product": "原生大包交付样例 1GiB", "files": 6, "gib": 1},
    "5g": {"key": "native_5g", "delivery": "delivery-native-v1.0-5g", "product": "原生大包交付样例 5GiB", "files": 10, "gib": 5},
}
KIND = {"install.sh": "script", "start.sh": "script", "app/app.py": "config", "config/app.yaml": "config",
        "README.md": "config"}
ROLE = {"install.sh": "script", "start.sh": "script", "app/app.py": "config", "config/app.yaml": "config",
        "README.md": "docs"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def summarize_metrics(path: Path) -> dict:
    if not path.exists():
        return {}
    samples = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    peak_mem, peak_cpu = {}, {}
    for sample in samples:
        for name, stat in (sample.get("containers") or {}).items():
            peak_mem[name] = max(peak_mem.get(name, 0), stat["mem_bytes"])
            try:
                peak_cpu[name] = max(peak_cpu.get(name, 0.0), float(str(stat.get("cpu", "0")).rstrip("%")))
            except ValueError:
                pass
    disk_free = [s["host_disk_free_bytes"] for s in samples if "host_disk_free_bytes" in s]
    storage = [s["storage_bytes"] for s in samples if s.get("storage_bytes", -1) >= 0]
    return {
        "samples": len(samples), "peak_container_mem_bytes": peak_mem, "peak_container_cpu_percent": peak_cpu,
        "host_disk_free_min_bytes": min(disk_free) if disk_free else None,
        "storage_bytes_max": max(storage) if storage else None,
    }


def poll_workspace(client: httpx.Client, task_id: int, timeout: int = 1800):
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
        time.sleep(5)
    return workspace


def run_variant(variant: str) -> int:
    meta = VARIANTS[variant]
    delivery = FIXTURE_DIR / meta["delivery"]
    manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))[meta["key"]]
    local_files = {item["path"]: item for item in manifest["files"]}
    files = [p for p in sorted(delivery.rglob("*")) if p.is_file()]
    assert len(files) == meta["files"], (len(files), meta["files"])
    # 原生应用启动后会对 *.bin 排序读取并计算合并 SHA-256，这里在宿主端独立计算期望值
    dataset_digest = hashlib.sha256()
    dataset_bytes = 0
    for path in sorted(delivery.glob("data/**/*.bin")):
        dataset_bytes += path.stat().st_size
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                dataset_digest.update(block)
    expected_dataset = {"files": meta["gib"], "total_bytes": meta["gib"] * 1024**3, "sha256": dataset_digest.hexdigest()}
    assert dataset_bytes == expected_dataset["total_bytes"], dataset_bytes
    metrics_path = EVIDENCE / f"r2_native_{variant}_metrics.jsonl"
    monitor = subprocess.Popen([sys.executable, str(ROOT / "artifacts" / "v3" / "monitor_metrics.py"), str(metrics_path)])
    result: dict = {
        "variant": variant, "delivery": meta["delivery"], "file_count": len(files),
        "manifest_total_bytes": manifest["total_bytes"], "manifest_files": meta["files"],
        "expected_dataset": expected_dataset,
    }
    screenshot_prefix = f"70-e13-native-{variant}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--enable-precise-memory-info"])
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", accept_downloads=True)
            page = context.new_page()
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
            page.locator('input[type="file"][multiple]:not([webkitdirectory])').set_input_files([str(p) for p in files])
            rows = page.locator(".queue tbody tr")
            expect(rows).to_have_count(len(files), timeout=15000)
            relative = {p.name: str(p.relative_to(delivery)).replace("\\", "/") for p in files}
            for index in range(rows.count()):
                row = rows.nth(index)
                name = row.locator("input").first.input_value()
                rel = relative[name]
                row.locator("input").first.fill(rel)
                row.locator("select").nth(0).select_option(KIND.get(rel, "binary"))
                row.locator("select").nth(1).select_option(ROLE.get(rel, "data"))
            page.locator("#nv-product").fill(meta["product"])
            page.locator("#nv-version").fill("1.0")
            upload_start = time.time()
            heap_peak = 0
            page.get_by_role("button", name="上传并解析所选文件").click()
            deadline = time.time() + 900
            while time.time() < deadline:
                page.wait_for_timeout(2000)
                heap = page.evaluate("performance.memory ? performance.memory.usedJSHeapSize : 0")
                heap_peak = max(heap_peak, heap or 0)
                if page.locator(".bundle-panel").count() and page.locator(".bundle-panel").is_visible() and \
                        page.locator(".queue tbody tr", has_text="已解析").count() == len(files):
                    break
                if page.locator(".inline-error").count() and "失败" in page.locator(".inline-error").first.inner_text():
                    raise AssertionError(page.locator(".inline-error").first.inner_text())
            upload_seconds = round(time.time() - upload_start, 1)
            expect(page.locator(".bundle-panel")).to_be_visible(timeout=120000)
            expect(page.locator(".queue tbody tr", has_text="已解析")).to_have_count(len(files), timeout=120000)
            result["upload"] = {"seconds": upload_seconds, "browser_heap_peak_bytes": heap_peak}
            page.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-upload.png"), full_page=True)

            with httpx.Client(base_url=API, headers={"Authorization": f"Bearer {token}"}, timeout=120) as client:
                bundle = None
                for _ in range(30):
                    task = client.get(f"/projects/1/validation-tasks/{task_id}").json()
                    bundle_id = (task.get("draft") or {}).get("bundle_id")
                    if bundle_id:
                        bundle = client.get(f"/projects/1/delivery-bundles/{bundle_id}").json()
                        break
                    time.sleep(1)
                assert bundle is not None, "draft.bundle_id 未保存"
                total = 0
                checks = []
                for item in bundle["files"]:
                    local = local_files.get(item["logical_path"])
                    total += item["size_bytes"]
                    checks.append({"path": item["logical_path"], "size": item["size_bytes"], "sha256": item["sha256"],
                                   "match": bool(local and local["sha256"] == item["sha256"] and local["bytes"] == item["size_bytes"]),
                                   "state": item.get("artifact_state")})
                assert len(checks) == len(files) and total == manifest["total_bytes"], (len(checks), total)
                assert all(row["match"] for row in checks), [row for row in checks if not row["match"]]
                assert all(row["state"] in {"READY", "ANALYZED_WITH_WARNINGS"} for row in checks), checks
                result["bundle_id"] = bundle["id"]
                result["upload"]["verified_files"] = len(checks)
                result["upload"]["total_bytes"] = total
                result["upload"]["total_gib"] = round(total / 1024**3, 3)
                result["upload"]["sha_matches_local_manifest"] = True
                result["upload"]["files"] = checks

                page.locator(".mode-card", has_text="运行安装脚本 / 命令").click()
                expect(page.locator("#nv-script")).not_to_have_value("", timeout=10000)
                assert page.locator("#nv-script").input_value().endswith("install.sh")
                page.locator("#nv-script").select_option("install.sh")
                page.locator("#nv-interp").select_option("bash")
                page.locator("#nv-args").fill("--non-interactive")
                page.locator("#nv-cwd").fill("config")
                page.locator("#nv-runas").select_option("root")
                page.locator("#nv-service").fill("vvp-native-demo.service")
                page.get_by_role("button", name="添加入口").click()
                ep = page.locator(".endpoint-row").first
                ep.locator("input").nth(0).fill("原生大页面")
                ep.locator("input").nth(1).fill("8081")
                ep.locator("input").nth(2).fill("/")
                page.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-config.png"), full_page=True)

                preflight_start = time.time()
                with page.expect_response(lambda r: "/preflight" in r.url, timeout=180000) as pref_info:
                    page.get_by_role("button", name="检查就绪状态").click()
                preflight = pref_info.value.json()
                result["preflight_seconds"] = round(time.time() - preflight_start, 1)
                (EVIDENCE / f"r2_native_{variant}_preflight.json").write_text(
                    json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8")
                if not preflight.get("ready"):
                    raise AssertionError(preflight.get("blockers"))
                result["preflight"] = {"ready": preflight["ready"], "estimate": preflight.get("estimate"),
                                       "blockers": preflight.get("blockers", []),
                                       "checks": [{k: row.get(k) for k in ("key", "status", "title", "detail")}
                                                  for row in preflight.get("checks", [])]}
                page.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-preflight.png"), full_page=True)

                deploy_start = time.time()
                with page.expect_response(lambda r: "/orchestrate" in r.url and r.request.method == "POST", timeout=120000) as orch_info:
                    page.get_by_role("button", name="确认方案并开始部署验证").click()
                orch = orch_info.value.json()
                result["orchestrate"] = {"attempt_id": orch["attempt_id"], "job_id": orch["job_id"]}
                page.wait_for_url(lambda url: "/validation/" in url and "/validation/new" not in url, timeout=30000)
                workspace = poll_workspace(client, task_id, timeout=2400)
                result["deploy_seconds"] = round(time.time() - deploy_start, 1)
                (EVIDENCE / f"r2_native_{variant}_workspace.json").write_text(
                    json.dumps(workspace, ensure_ascii=False, indent=2), encoding="utf-8")
                deploy_state = workspace["attempt"]["deployment_state"]
                result["deployment_state"] = deploy_state
                assert deploy_state == "SUCCEEDED", (deploy_state, workspace["stages"])
                deployment = workspace["deployment"]
                script_step = next(step for step in deployment["steps"] if step["name"].startswith("运行安装脚本"))
                log_text = client.get(f"/projects/1/deployment-runs/{deployment['id']}/steps/{script_step['id']}/log").json().get("text", "")
                assert "--non-interactive" in script_step["command"] and "/opt/vvp-app/config" in script_step["command"], script_step["command"]
                assert "install.sh args: --non-interactive" in log_text and "BASE_DIR=/opt/vvp-app" in log_text, log_text[:1000]
                check_items = [(item["name"], item["status"]) for item in (deployment.get("check_runs") or [{}])[0].get("items", [])]
                assert any("系统服务 vvp-native-demo.service" in name and status == "PASS" for name, status in check_items), check_items
                result["deployment"] = {
                    "run_id": deployment["id"], "state": deployment["state"],
                    "steps": [(step["name"], step["status"], step["exit_code"], round(step.get("duration_seconds") or 0, 2))
                              for step in deployment["steps"]],
                    "script_step": {"name": script_step["name"], "command": script_step["command"],
                                    "log_tail": log_text[-700:]},
                    "checks": check_items,
                    "endpoints": [(row["name"], row["port"], row["probe_status"]) for row in workspace["endpoints"]],
                }
                sandbox_id = workspace["attempt"]["sandbox_id"]
                result["sandbox_id"] = sandbox_id
                diag = subprocess.run(
                    ["docker", "exec", "-w", "/app", "-e", "PYTHONPATH=/app", "vvpv3-backend-1", "python", "/tmp/guest_diag.py",
                     str(sandbox_id), "df -h / | tail -2", "sudo du -sh /opt/vvp-app /var/lib/vvp-native-demo", "systemctl is-active vvp-native-demo.service"],
                    capture_output=True, text=True, timeout=90)
                result["guest_diag"] = {"stdout": diag.stdout[-1500:], "stderr": diag.stderr[-300:], "rc": diag.returncode}
                print("guest diag:", diag.stdout[-500:], flush=True)

                page.reload()
                expect(page.get_by_text("应用已通过就绪探测（不是最终通过）")).to_be_visible(timeout=30000)
                page.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-workspace.png"), full_page=True)
                page.get_by_role("tab", name="应用访问").click()
                with context.expect_page(timeout=30000) as popup_info:
                    page.get_by_role("button", name="打开应用").click()
                popup = popup_info.value
                popup.wait_for_url(lambda url: "verify-apps.localhost" in url, timeout=30000)
                app_url = popup.url
                expect(popup.locator("#login-form")).to_be_visible(timeout=20000)
                popup.locator("#username").fill("demo")
                popup.locator("#password").fill("Demo@12345")
                popup.get_by_test_id("login-submit").click()
                expect(popup.locator("#app-panel")).to_be_visible(timeout=20000)
                expect(popup.get_by_test_id("dataset-info")).to_contain_text(f"{meta['gib']} 个文件", timeout=180000)
                expect(popup.get_by_test_id("dataset-info")).to_contain_text(f"{meta['gib']}.000 GiB", timeout=180000)
                dataset = popup.evaluate("async () => (await fetch('/api/dataset')).json()")
                assert dataset["files"] == expected_dataset["files"], dataset
                assert dataset["total_bytes"] == expected_dataset["total_bytes"], dataset
                assert dataset["sha256"] == expected_dataset["sha256"], (dataset["sha256"], expected_dataset["sha256"])
                result["dataset"] = {**dataset, "sha_matches_host": True}
                record = f"原生{meta['gib']}GiB验收-" + time.strftime("%H%M%S")
                popup.locator("#record-title").fill(record)
                popup.get_by_test_id("record-submit").click()
                expect(popup.get_by_test_id("records")).to_contain_text(record, timeout=15000)
                popup.reload()
                expect(popup.locator("#app-panel")).to_be_visible(timeout=20000)
                expect(popup.get_by_test_id("records")).to_contain_text(record, timeout=15000)
                popup.get_by_test_id("logout").click()
                expect(popup.locator("#login-panel")).to_be_visible(timeout=10000)
                records_after_logout = popup.evaluate("async () => (await fetch('/api/records')).status")
                assert records_after_logout == 401, records_after_logout
                result["business"] = {"record": record, "persisted_after_reload": True, "logout_blocks_api": records_after_logout,
                                      "app_url": app_url}
                popup.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-app.png"), full_page=True)
                popup.close()
                page.screenshot(path=str(EVIDENCE / f"{screenshot_prefix}-workspace-access.png"), full_page=True)

                # 清理
                client.delete(f"/projects/1/sandboxes/{sandbox_id}")
                sb = None
                for _ in range(60):
                    sb = client.get(f"/projects/1/sandboxes/{sandbox_id}").json()
                    if sb["state"] == "DELETED" or sb.get("cleanup_status") == "DONE":
                        break
                    time.sleep(2)
                result["cleanup"] = {"sandbox_state": sb["state"]}
                virsh = subprocess.run(["docker", "exec", "vvp-lab", "virsh", "list", "--all"], capture_output=True, text=True, timeout=30)
                result["cleanup"]["virsh_after"] = [line for line in virsh.stdout.splitlines() if line.strip() and not line.strip().startswith("Id")]
            context.close()
            browser.close()
        result["metrics"] = summarize_metrics(metrics_path)
        (EVIDENCE / f"r2_native_{variant}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: result.get(k) for k in ("variant", "task_id", "bundle_id", "file_count", "upload", "preflight_seconds",
                                                      "deploy_seconds", "deployment", "dataset", "business", "guest_diag", "cleanup",
                                                      "metrics")}, ensure_ascii=False, indent=2)[:6000], flush=True)
        return 0
    finally:
        monitor.terminate()
        try:
            monitor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            monitor.kill()


if __name__ == "__main__":
    raise SystemExit(run_variant(sys.argv[1] if len(sys.argv) > 1 else "1g"))
