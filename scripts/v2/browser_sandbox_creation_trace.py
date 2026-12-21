"""Follow and recover a real sandbox creation and observe an actual admission failure."""
import json
import re
import subprocess
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import NODE, STAGE, artifact, create_assets, post

STAGES = ["sandbox_reserving", "sandbox_booting", "sandbox_ssh", "sandbox_configuring", "sandbox_collecting", "sandbox_verifying"]


def prepare(client, scope, binding, title):
    task = post(client, scope + "validation-tasks", title=title, request_key=uuid.uuid4().hex)
    attempt = post(client, f"{scope}validation-tasks/{task['id']}/attempts", revision=0, request_key=uuid.uuid4().hex, **binding)
    owner = {"validation_attempt_id": attempt["id"]}
    precheck = post(client, scope + "compatibility-runs", **{k: v for k, v in binding.items() if k != "recipe_id"}, **owner)
    plan = post(client, scope + "reproduction-plans", run_id=precheck["id"], **owner)
    post(client, f"{scope}reproduction-plans/{plan['id']}/confirm", note="验证真实创建阶段与刷新恢复", **owner)
    return task["id"]


def begin(page, scope, task, template):
    page.goto(f"{BASE}/{scope}wizard/{task}")
    page.get_by_role("navigation", name="验证操作步骤").get_by_role("button", name=re.compile(r"创建沙箱$")).click()
    page.get_by_label("沙箱模板", exact=True).select_option(str(template))
    with page.expect_response(re.compile(r"/sandboxes$")) as created:
        page.get_by_role("button", name="创建沙箱", exact=True).click()
    assert created.value.status == 202, created.value.text()[:300]
    record = created.value.json()
    return record["job_id"], record["sandbox"]["id"]


def observe(client, page, scope, template, binding, node, evidence, guests):
    complete = prepare(client, scope, binding, "真实创建时间线与刷新")
    failure = prepare(client, scope, binding, "节点暂停后的创建失败")
    posts = []
    page.on("request", lambda request: posts.append(request.url) if request.method == "POST" and request.url.endswith("/sandboxes") else None)
    job, guest = begin(page, scope, complete, template)
    guests.append(guest)
    trace = page.get_by_role("region", name="沙箱执行记录", exact=True)
    expect(trace.get_by_text("执行节点创建覆盖盘与虚拟机", exact=True)).to_be_visible(timeout=30_000)
    assert client.get(f"jobs/{job}").raise_for_status().json()["status"] == "RUNNING"
    page.reload()
    expect(trace.get_by_text("实测校验配置与复现门禁", exact=True)).to_be_visible(timeout=130_000)
    expect(trace.get_by_text("任务完成", exact=True)).to_be_visible(timeout=20_000)
    expect(page.get_by_role("link", name=f"任务 #{job} 的事件", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="创建沙箱", exact=True)).to_have_count(0)
    assert len(posts) == 1
    no_overflow(page)
    evidence["timeline"] = screenshot(page, "1440x900", "sandbox-creation-timeline")
    events = client.get(f"jobs/{job}/events").raise_for_status().json()["items"]
    stages = [item for item in events if item["type"] == "sandbox_stage_started"]
    assert [item["payload"]["stage"] for item in stages] == STAGES
    assert all(item["payload"]["sandbox_id"] == guest for item in stages)
    assert events[0]["type"] == "queued" and events[-1]["type"] == "succeeded"
    assert [item["seq"] for item in events] == list(range(1, len(events) + 1))
    binding_after = client.get(f"{scope}validation-tasks/{complete}").raise_for_status().json()["current_attempt"]
    assert binding_after["sandbox_id"] == guest and [entry["id"] for entry in binding_after["jobs"]] == [job]
    evidence["success"] = {"job": job, "guest": guest, "after_reload": True,
                           "stages": [{"key": item["payload"]["stage"], "time": item["created_at"]} for item in stages]}

    admission = f"execution-nodes/{node}/admission"
    client.patch(admission, json={"enabled": False}).raise_for_status()
    try:
        rejected, no_guest = begin(page, scope, failure, template)
        guests.append(no_guest)
        end = wait_job(client, rejected, timeout=90)
        assert end["status"] == "FAILED" and end["error"]["error_code"] == "NO_NODE"
        expect(trace.get_by_text("选择执行节点与预留资源", exact=True)).to_be_visible()
        expect(trace.get_by_text("执行节点创建覆盖盘与虚拟机", exact=True)).to_have_count(0)
        expect(trace.get_by_text(re.compile(r"没有 ONLINE 的执行节点"))).to_be_visible()
        early = client.get(f"jobs/{rejected}/events").raise_for_status().json()["items"]
        assert [row["payload"]["stage"] for row in early if row["type"] == "sandbox_stage_started"] == [STAGES[0]]
        evidence["failed"] = {"job": rejected, "sandbox_record": no_guest, "code": end["error"]["error_code"],
                              "timeline": screenshot(page, "1440x900", "sandbox-creation-no-node")}
    finally:
        client.patch(admission, json={"enabled": True}).raise_for_status()

    cancel_then_retry(client, page, scope, template, binding, evidence, guests)


def cancel_then_retry(client, page, scope, template, binding, evidence, guests):
    task = prepare(client, scope, binding, "创建期间取消与新尝试")
    job, guest = begin(page, scope, task, template)
    guests.append(guest)
    trace = page.get_by_role("region", name="沙箱执行记录", exact=True)
    expect(trace.get_by_text("执行节点创建覆盖盘与虚拟机", exact=True)).to_be_visible(timeout=30_000)
    domain = client.get(f"{scope}sandboxes/{guest}").raise_for_status().json()["domain_name"]
    assert domain
    page.get_by_role("link", name=f"任务 #{job} 的事件", exact=True).click()
    page.get_by_role("button", name="取消任务", exact=True).click()
    with page.expect_response(re.compile(rf"/jobs/{job}/cancel$")) as cancelled:
        page.get_by_role("dialog", name="取消任务", exact=True).get_by_role("button", name="请求取消", exact=True).click()
    assert cancelled.value.status == 200 and cancelled.value.json()["status"] == "CANCEL_REQUESTED"
    end = wait_job(client, job, timeout=210)
    assert end["status"] == "CANCELLED" and end["result"]["cleanup_status"] == "DONE", end["error"]
    cleaned = client.get(f"{scope}sandboxes/{guest}").raise_for_status().json()
    assert cleaned["state"] == "DELETED" and cleaned["cleanup_status"] == "DONE"
    domains = subprocess.check_output(["docker", "exec", NODE, "virsh", "list", "--all", "--name"], cwd=ROOT, text=True, timeout=15)
    assert domain not in domains.splitlines()
    cancelled_events = client.get(f"jobs/{job}/events").raise_for_status().json()["items"]
    assert any(event["type"] == "sandbox_cancel_cleanup" for event in cancelled_events)
    assert cancelled_events[-1]["type"] == "cancelled"
    expect(page.get_by_text("已取消创建并清理资源", exact=True).first).to_be_visible(timeout=18_000)
    expect(page.get_by_role("region", name="任务摘要", exact=True).get_by_text("已取消", exact=True)).to_be_visible()
    evidence["cancelled"] = {"job": job, "guest": guest, "domain_removed": True,
                             "image": screenshot(page, "1440x900", "sandbox-creation-cancelled")}

    page.goto(f"{BASE}/{scope}wizard/{task}")
    page.get_by_role("button", name="准备新尝试", exact=True).click()
    page.get_by_role("button", name="下一步：兼容性预检", exact=True).click()
    with page.expect_response(re.compile(r"/compatibility-runs$")) as precheck:
        page.get_by_role("button", name="执行兼容性预检", exact=True).click()
    assert precheck.value.status == 201
    page.get_by_role("button", name="下一步：生成复现计划", exact=True).click()
    with page.expect_response(re.compile(r"/reproduction-plans$")) as planned:
        page.get_by_role("button", name="生成复现计划", exact=True).click()
    assert planned.value.status == 201
    page.get_by_placeholder("确认说明", exact=True).fill("取消并清理后在全新 Guest 重试")
    with page.expect_response(re.compile(r"/reproduction-plans/\d+/confirm$")) as confirmed:
        page.get_by_role("button", name="确认计划", exact=True).click()
    assert confirmed.value.status == 200
    new_job, new_guest = begin(page, scope, task, template)
    guests.append(new_guest)
    assert new_job != job and new_guest != guest and wait_job(client, new_job, timeout=240)["status"] == "SUCCEEDED"
    history = client.get(f"{scope}validation-tasks/{task}").raise_for_status().json()
    assert history["revision"] == 2 and [row["sandbox_id"] for row in history["attempts"]] == [new_guest, guest]
    evidence["retried"] = {"task": task, "job": new_job, "guest": new_guest, "previous_guest": guest}


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
            guests = []
            try:
                all_nodes = client.get("execution-nodes").raise_for_status().json()
                active = [item for item in all_nodes if item["enabled"] and item["capabilities"].get("kvm")]
                node, = active
                assert node["name"] == NODE
                asset = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
                recipe = post(client, f"{scope}product-versions/{version}/recipes", name="创建阶段验证", mode="native",
                              spec={"steps": [{"name": "核对制品文件", "command": "test -s /opt/vvp-artifacts/app.py"}]})
                binding = {"snapshot_id": snapshot, "product_version_id": version, "contract_version_id": contract,
                           "artifact_id": asset, "recipe_id": recipe["id"]}
                project = int(scope.split("/")[1])
                evidence.update(project=project, image_probe=probe)
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    login(page, credentials["admin"], "1440x900", project_id=project)
                    observe(client, page, scope, template, binding, node["id"], evidence, guests)
                    browser.close()
            finally:
                evidence["cleaned"] = []
                for guest in guests:
                    removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
                    assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
                    evidence["cleaned"].append(guest)
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-sandbox-creation-trace.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                                                      encoding="utf8")
    print("PASS recorded KVM creation stages, live reload and actual no-node admission failure")


if __name__ == "__main__":
    main()
