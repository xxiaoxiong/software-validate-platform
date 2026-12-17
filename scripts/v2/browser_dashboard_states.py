"""Check dashboard work queues and resource labels against the live API in Chrome."""
import json
import os
import re
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, PROJECT, login, no_overflow, screenshot
from managed_deployment import post


def record_architecture_block(client, scope):
    source = json.loads((EVIDENCE / "browser-docker.json").read_text("utf8"))
    completed = client.get(f"{scope}validation-tasks/{source['task_id']}").raise_for_status().json()["current_attempt"]["binding"]
    snapshots = client.get(scope + "environment-snapshots", params={"page_size": 200, "origin": "customer"}).raise_for_status().json()["items"]
    target = next(item for item in snapshots if item["summary"].get("key_facts", {}).get("cpu.arch", {}).get("value") in {"arm64", "aarch64"})
    task = post(client, scope + "validation-tasks", title="V2 工程样例 · ARM64 与 AMD64 制品冲突", request_key="dashboard-arch-block-v2")
    bindings = {key: completed[key] for key in ("product_version_id", "artifact_id", "contract_version_id", "recipe_id")}
    if task["revision"] == 0:
        attempt = post(client, f"{scope}validation-tasks/{task['id']}/attempts", revision=0, request_key="dashboard-bind-arch-v2",
                       snapshot_id=target["id"], **bindings)
    else:
        attempt = client.get(f"{scope}validation-tasks/{task['id']}").raise_for_status().json()["current_attempt"]
    check = post(client, scope + "compatibility-runs", validation_attempt_id=attempt["id"], snapshot_id=attempt["binding"]["snapshot_id"],
                 **{key: attempt["binding"][key] for key in ("product_version_id", "artifact_id", "contract_version_id")})
    assert check["summary"]["conclusion"] == "BLOCKED"
    return {"id": task["id"], "title": task["title"], "precheck_id": check["id"], "snapshot": attempt["binding"]["snapshot_id"]}


def main():
    secret = os.environ["VVP_ADMIN_PASSWORD"]
    evidence = {"project": PROJECT}
    with httpx.Client(base_url=BASE + "/api/v1/", timeout=30, trust_env=False) as client:
        access = post(client, "auth/login", username="admin", password=secret)
        client.headers["Authorization"] = "Bearer " + access["access_token"]
        scope = f"projects/{PROJECT}/"
        architecture = record_architecture_block(client, scope)
        dashboard = client.get("dashboard", params={"project_id": PROJECT}).raise_for_status().json()
        pending = client.get(f"projects/{PROJECT}/validation-tasks", params={"pending_acceptance": True}).raise_for_status().json()
        blocked = client.get(f"projects/{PROJECT}/validation-tasks", params={"status": "BLOCKED"}).raise_for_status().json()
        assert dashboard["validation_counts"] == {"pending_acceptance": pending["total"], "blocked": blocked["total"]}
        assert pending["total"] > 0 and all(item["pending_acceptance"] for item in pending["items"])
        assert architecture["id"] in {item["id"] for item in blocked["items"]}
        archived_without_signature = next(item for item in pending["items"] if item["status"] == "INCOMPLETE")
        assert archived_without_signature["current_attempt"]["acceptance_signed_at"] is None
        evidence.update(counts=dashboard["validation_counts"], unsigned_archived_task=archived_without_signature["id"], blocked_task=architecture,
                        published_recipes=dashboard["counts"]["published_recipes"], dashboard_updated_at=dashboard["updated_at"])

        empty = post(client, "projects", key=f"v2-dashboard-{time.time_ns() // 1_000_000}", name="总览配额复测")
        quota = {"count": 3, "vcpu": 6, "memory_mb": 4096, "disk_gb": 40}
        try:
            assert client.put(f"projects/{empty['id']}/sandbox-quota", json=quota).raise_for_status().json()["sandbox_quota"] == quota
            with sync_playwright() as automation:
                browser = automation.chromium.launch(channel=os.environ.get("VVP_BROWSER", "chrome"))
                page = browser.new_page(viewport={"width": 1280, "height": 720})
                login(page, secret, "1280x720")
                metrics = page.get_by_label("项目任务统计")
                expect(metrics.get_by_role("link", name=f"待验收 {pending['total']}")).to_be_visible()
                expect(metrics.get_by_role("link", name=f"阻断验证 {blocked['total']}")).to_be_visible()
                expect(page.get_by_text(f"{evidence['published_recipes']} 个已发布配方", exact=True)).to_be_visible()
                nodes = page.get_by_role("region", name="执行节点", exact=True)
                expect(nodes.get_by_role("columnheader", name="上次同步采样")).to_be_visible()
                node = next(row for row in client.get("execution-nodes").raise_for_status().json() if row["capabilities"].get("logical_cpus"))
                row = nodes.get_by_role("row").filter(has_text=node["name"])
                expect(row).to_contain_text(f"{node['capabilities']['logical_cpus']} 逻辑 CPU")
                expect(row).to_contain_text(f"{node['capabilities']['limits']['max_vcpu']} vCPU")
                expect(row).to_contain_text(f"可用内存 {node['capabilities']['mem_available_mib']} MiB")
                assert row.locator("time").get_attribute("datetime") == node["capabilities"]["capabilities_synced_at"]
                no_overflow(page)
                evidence["dashboard_screenshot"] = screenshot(page, "1280x720", "dashboard-validation-counts")

                metrics.get_by_role("link", name=f"待验收 {pending['total']}").click()
                page.wait_for_url(re.compile(r"/wizard\?pending_acceptance=true$"))
                expect(page.get_by_label("验收", exact=True)).to_have_value("true")
                table = page.get_by_role("region", name="验证任务列表", exact=True)
                expect(table.get_by_role("link", name=f"{archived_without_signature['title']} #{archived_without_signature['id']}", exact=True)).to_be_visible()
                no_overflow(page)
                evidence["pending_screenshot"] = screenshot(page, "1280x720", "dashboard-pending-list")

                page.goto(f"{BASE}/projects/{PROJECT}/dashboard")
                metrics.get_by_role("link", name=f"阻断验证 {blocked['total']}").click()
                expect(page.get_by_label("状态", exact=True)).to_have_value("BLOCKED")
                expect(table.get_by_role("link", name=f"{architecture['title']} #{architecture['id']}", exact=True)).to_be_visible()

                page.goto(f"{BASE}/projects/{PROJECT}/deployments")
                deployments = page.get_by_role("region", name="部署运行列表")
                first_run = deployments.get_by_role("link", name=re.compile(r"^运行 #")).first.inner_text()
                page.get_by_role("button", name="下一页").click()
                expect(page.get_by_text(re.compile(r"第 2 / \d+ 页"))).to_be_visible()
                assert deployments.get_by_role("link", name=first_run, exact=True).count() == 0
                page.reload()
                expect(page.get_by_text(re.compile(r"第 2 / \d+ 页"))).to_be_visible()
                evidence["deployment_page_persists"] = True

                sample = json.loads((EVIDENCE / "browser-deployment-step-logs.json").read_text("utf8"))
                run = sample["deployment_workspace"]["run"]
                page.goto(f"{BASE}/projects/{PROJECT}/deployments/{run}")
                sections = page.get_by_role("navigation", name="部署工作区")
                expect(page.get_by_role("link", name=f"验证任务 #{sample['task_id']}")).to_be_visible()
                expect(page.get_by_role("link", name=f"沙箱 #{sample['sandbox_id']}")).to_be_visible()
                sections.get_by_role("link", name="执行事件").click()
                expect(page.get_by_role("listitem").filter(has_text="docker-presence")).to_contain_text("退出码 3")
                sections.get_by_role("link", name="人工验收").click()
                expect(page.get_by_text("已签验", exact=True)).to_be_visible()
                evidence["deployment_events_and_signed_acceptance"] = run

                page.goto(f"{BASE}/projects/{empty['id']}/dashboard")
                expect(metrics.get_by_role("link", name="待验收 0")).to_be_visible()
                expect(metrics.get_by_role("link", name="阻断验证 0")).to_be_visible()
                expect(page.get_by_text("0 个已发布配方", exact=True)).to_be_visible()
                expect(page.get_by_text("项目上限 4096 MiB", exact=True)).to_be_visible()
                expect(page.get_by_text("项目上限 6", exact=True)).to_be_visible()
                evidence["empty_project_screenshot"] = screenshot(page, "1280x720", "dashboard-empty-project-quota")
                zero = client.get("dashboard", params={"project_id": empty["id"]}).raise_for_status().json()
                assert zero["reservations"] == {"vcpu": 0, "memory_mb": 0, "disk_gb": 0}
                assert zero["reserved_sandboxes"] == 0 and zero["project_quota"] == quota
                evidence.update(temporary_project=empty["id"], empty_project_quota=zero["project_quota"],
                                empty_project_reservations=zero["reservations"], sampled_node=node["id"],
                                node_sample_at=node["capabilities"]["capabilities_synced_at"])
                browser.close()
        finally:
            evidence["temporary_project_archived"] = client.patch(f"projects/{empty['id']}", json={"archived": True}).raise_for_status().json()["archived"]
    assert evidence["temporary_project_archived"]
    (EVIDENCE / "browser-dashboard-states.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print("Dashboard counts, pending acceptance links, node samples and independent project quotas match live records")


if __name__ == "__main__":
    main()
