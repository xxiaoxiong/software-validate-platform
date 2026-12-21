"""Revise and confirm a plan against two actual isolated execution nodes."""
import hashlib
import json
import re
import subprocess
import uuid

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, ROOT, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import LAUNCH, NODE, STAGE, artifact, create_assets, post

SECOND_NODE = "vvp-v2-plan-node"
SECOND_TOKEN = ROOT / "artifacts/v2/plan-node-lab/agent.token"


def prepare_other_node(client, scope, name):
    enrolled = post(client, "execution-nodes", name=name, endpoint=f"tcp://{SECOND_NODE}:22200",
                    relay_host=SECOND_NODE, agent_token=SECOND_TOKEN.read_text(encoding="ascii").strip())
    node = post(client, f"execution-nodes/{enrolled['id']}/sync")
    assert node["status"] == "ONLINE" and node["capabilities"]["kvm"] is True
    proof = json.loads((EVIDENCE / "browser-image.json").read_text(encoding="utf8"))
    image = post(client, scope + "os-images", name="ubuntu-22.04-second-kvm", arch="x86_64", os_version="22.04.5",
                 path="jammy-server-cloudimg-amd64.img", format="qcow2", sha256=proof["actual_sha256"],
                 source="https://cloud-images.ubuntu.com/jammy/", license="Ubuntu cloud image", machine="q35")
    started = post(client, f"{scope}os-images/{image['id']}/probe", node_id=node["id"])
    assert wait_job(client, started["job_id"], timeout=210)["status"] == "SUCCEEDED"
    template = post(client, scope + "sandbox-templates", name="第二节点验证模板", os_image_id=image["id"],
                    backend="kvm", vcpu=1, memory_mb=1536, disk_gb=18, network={"mode": "isolated"})
    disk_limit = node["capabilities"]["max_disk_gib"]
    assert 18 <= disk_limit < 2048
    oversize = post(client, scope + "sandbox-templates", name="超过此节点磁盘配额的模板", os_image_id=image["id"],
                    backend="kvm", vcpu=1, memory_mb=1536, disk_gb=disk_limit + 1, network={"mode": "isolated"})
    return node["id"], template["id"], started["job_id"], {"id": oversize["id"], "disk_limit": disk_limit}


def prepare_plan(client, scope, binding, title):
    task = post(client, scope + "validation-tasks", title=title, request_key=uuid.uuid4().hex)
    attempt = post(client, f"{scope}validation-tasks/{task['id']}/attempts", revision=0, request_key=uuid.uuid4().hex, **binding)
    owner = {"validation_attempt_id": attempt["id"]}
    precheck = post(client, scope + "compatibility-runs", **{k: v for k, v in binding.items() if k != "recipe_id"}, **owner)
    return task["id"], owner, post(client, scope + "reproduction-plans", run_id=precheck["id"], **owner)


def error(response, code):
    status = getattr(response, "status_code", None) or response.status
    detail = response.text() if callable(response.text) else response.text
    assert status == 409 and response.json()["error_code"] == code, detail[:350]


def verify_report(client, page, scope, guest, controlled, evidence):
    page.get_by_role("button", name="下一步：执行部署", exact=True).click(timeout=30_000)
    expect(page.get_by_text(re.compile("已记录复现差异"))).to_be_visible()
    expect(page.get_by_role("button", name="仅运行诊断", exact=True)).to_have_count(0)
    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/deployment-runs")) as started:
        page.get_by_role("button", name="执行部署", exact=True).last.click()
    assert started.value.status == 202, started.value.text()[:300]
    launched = started.value.json()
    assert started.value.request.post_data_json["diagnostic_mode"] is False
    run = launched["deployment_run"]["id"]
    job = wait_job(client, launched["job_id"], timeout=240)
    assert job["status"] == "SUCCEEDED", job.get("error")
    path = f"{scope}deployment-runs/{run}"
    deployed = client.get(path).raise_for_status().json()
    assert deployed["state"] == "SUCCEEDED" and deployed["check_runs"][0]["summary"]["passed"] == 1
    observed = next(row for row in deployed["drift"]["changes"] if row["fact_key"] == "param.timezone")
    assert observed == {"fact_key": "param.timezone", "before": "Etc/UTC", "after": "Etc/GMT+3", "expected": True}
    assert deployed["drift"]["status"] == "STABLE" and deployed["drift"]["unexpected"] == []
    page.goto(f"{BASE}/{scope}deployments/{run}?tab=drift")
    drift = page.get_by_role("region", name="环境漂移明细")
    expect(drift.get_by_role("cell", name="预期变化", exact=True)).to_be_visible()

    generated = post(client, path + "/reports")
    report_id = generated["report_id"]
    archived = client.get(f"{scope}reports/{report_id}").raise_for_status().json()
    assert archived["verdict"] == "INCOMPLETE" and archived["content"]["drift"] == deployed["drift"]
    assert controlled in archived["content"]["reproduction"]["differences"]
    page.goto(f"{BASE}/{scope}reports?report={report_id}")
    difference = page.get_by_role("region", name="报告复现差异").get_by_role("row").filter(
        has=page.get_by_role("rowheader", name="param.sysctl.vm.swappiness", exact=True))
    for label in ("60", "27", "受控差异"):
        expect(difference.get_by_role("cell", name=label, exact=True)).to_be_visible()
    for label in ("Etc/UTC", "Etc/GMT+3", "预期变化"):
        expect(drift.get_by_role("cell", name=label, exact=True)).to_be_visible()
    no_overflow(page)
    drift.scroll_into_view_if_needed()
    image = screenshot(page, "1440x900", "archived-controlled-difference-and-drift")
    with page.expect_download() as received:
        page.get_by_role("button", name="下载 HTML", exact=True).click()
    html = received.value.path().read_bytes()
    sha = hashlib.sha256(html).hexdigest()
    assert sha == archived["sha256"] == generated["sha256"]
    assert b"<td>param.sysctl.vm.swappiness</td><td>60</td><td>27</td><td>CONTROLLED</td>" in html
    drift_text = '<td>param.timezone</td><td>Etc/UTC</td><td>Etc/GMT+3</td><td>预期变化</td>'
    assert drift_text.encode() in html
    (EVIDENCE / "revision-controlled-drift-report.html").write_bytes(html)
    evidence["archived_report"] = {"run": run, "job": launched["job_id"], "id": report_id, "sha256": sha,
                                   "verdict": archived["verdict"], "expected_drift": observed, "image": image}


def inspect_and_create(client, page, scope, task, owner, plan, primary, second, binding, oversize, evidence):
    first_node, first_template = primary
    node, template = second
    assert {entry["id"] for entry in plan["plan"]["node_candidates"] if entry["eligible"]} >= {first_node, node}
    assert plan["plan"]["selected_node_id"] == first_node
    raw = f"{scope}environment-snapshots/{binding['snapshot_id']}/raw"
    source_digest = hashlib.sha256(client.get(raw).raise_for_status().content).hexdigest()
    revision_url = f"{scope}reproduction-plans/{plan['id']}/revise"
    error(client.post(revision_url, json={**owner, "node_id": node, "template_id": first_template}), "PLAN_CANDIDATE_UNAVAILABLE")
    rejected = next(item for item in plan["plan"]["template_candidates"] if item["id"] == oversize["id"])
    assert rejected["disk_gb"] == oversize["disk_limit"] + 1 and rejected["node_ids"] == []
    error(client.post(revision_url, json={**owner, "node_id": node, "template_id": oversize["id"]}), "PLAN_CANDIDATE_UNAVAILABLE")
    evidence["oversized_template_denied"] = {"id": oversize["id"], "limit_gib": oversize["disk_limit"],
                                             "requested_gib": rejected["disk_gb"], "code": "PLAN_CANDIDATE_UNAVAILABLE"}

    page.goto(f"{BASE}/{scope}wizard/{task}")
    choices = page.get_by_role("region", name="节点与模板候选", exact=True)
    choices.get_by_label("执行节点候选", exact=True).select_option(str(node))
    selector = choices.get_by_label("环境模板候选", exact=True)
    expect(selector.get_by_role("option", name=re.compile(r"controlled-lifecycle"))).to_have_count(0)
    expect(selector.get_by_role("option", name=re.compile(r"超过此节点磁盘配额的模板"))).to_have_count(0)
    selector.select_option(str(template))
    resources = choices.get_by_role("term").filter(has_text="网络")
    expect(resources).to_be_visible()
    expect(choices.get_by_role("definition").filter(has_text="隔离")).to_be_visible()

    admission = f"execution-nodes/{node}/admission"
    client.patch(admission, json={"enabled": False}).raise_for_status()
    try:
        with page.expect_response(re.compile(r"/reproduction-plans/\d+/revise$")) as unavailable:
            choices.get_by_role("button", name="重新生成计划", exact=True).click()
        error(unavailable.value, "PLAN_CANDIDATE_UNAVAILABLE")
        expect(page.get_by_role("alert").filter(has_text="节点与模板的组合未能")).to_be_visible()
    finally:
        client.patch(admission, json={"enabled": True}).raise_for_status()
    choices.get_by_text("受控参数调整", exact=True).click()
    choices.get_by_label("调整后 vm.swappiness", exact=True).fill("27")
    choices.get_by_label("调整原因和适用范围", exact=True).fill("只在这个隔离诊断样例记录非关键内存参数")
    with page.expect_response(re.compile(r"/reproduction-plans/\d+/revise$")) as generated:
        choices.get_by_role("button", name="重新生成计划", exact=True).click()
    assert generated.value.status == 201, generated.value.text()[:300]
    revised = generated.value.json()
    revision = revised["id"]
    data = revised["plan"]
    assert data["supersedes_plan_id"] == plan["id"] and data["selected_node_id"] == node
    assert data["selected_template_id"] == template and data["compatible_node_ids"] == [node]
    assert data["controlled_adjustments"] == {"vm_swappiness": 27}
    retired = client.get(f"{scope}reproduction-plans/{plan['id']}").raise_for_status().json()
    assert retired["state"] == "SUPERSEDED" and retired["plan"] == plan["plan"]
    expect(choices.get_by_text(f"上一版计划 #{plan['id']} · 当前计划 #{revision}", exact=True)).to_be_visible()
    no_overflow(page)
    choices.scroll_into_view_if_needed()
    evidence["review_image"] = screenshot(page, "1440x900", "reproduction-plan-revision")
    page.set_viewport_size({"width": 412, "height": 892})
    no_overflow(page)
    choices.get_by_role("button", name="重新生成计划", exact=True).scroll_into_view_if_needed()
    evidence["mobile_image"] = screenshot(page, "412x892", "reproduction-plan-revision")
    page.set_viewport_size({"width": 1440, "height": 900})
    error(client.post(f"{scope}reproduction-plans/{plan['id']}/confirm", json={"note": "旧计划"}), "PLAN_NOT_CURRENT")
    error(client.post(f"{scope}reproduction-plans/{revision}/confirm", json={**owner, "note": ""}), "PLAN_BLOCKING_REQUIRES_ACK")
    page.get_by_placeholder("确认说明", exact=True).fill("确认仅在选定的 KVM Guest 应用非关键参数调整")
    with page.expect_response(re.compile(rf"/reproduction-plans/{revision}/confirm$")) as confirmed:
        page.get_by_role("button", name="确认计划", exact=True).click()
    assert confirmed.value.status == 200 and confirmed.value.json()["id"] == revision
    page.get_by_role("button", name="下一步：创建沙箱", exact=True).click()
    expect(page.get_by_label("沙箱模板", exact=True)).to_have_value(str(template))
    error(client.post(scope + "sandboxes", json={**owner, "name": "不匹配的模板", "plan_id": revision,
                                                  "template_id": first_template, "ttl_hours": 1}), "PLAN_TEMPLATE_MISMATCH")
    with page.expect_response(re.compile(r"/sandboxes$")) as built:
        page.get_by_role("button", name="创建沙箱", exact=True).click()
    assert built.value.status == 202
    guest = built.value.json()["sandbox"]["id"]
    try:
        assert wait_job(client, built.value.json()["job_id"], timeout=240)["status"] == "SUCCEEDED"
        result = client.get(f"{scope}sandboxes/{guest}").raise_for_status().json()
        assert result["node_id"] == node and result["template_id"] == template
        parameters = result["environment_config"]["items"]
        swappiness = next(item for item in parameters if item["key"] == "param.sysctl.vm.swappiness")
        assert swappiness["requested"] == swappiness["measured"] == "27" and swappiness["status"] == "MATCH"
        controlled = next(item for item in result["detail"]["reproduction"]["differences"]
                          if item["fact_key"] == "param.sysctl.vm.swappiness")
        assert controlled["fidelity"] == "CONTROLLED" and controlled["status"] == "DIFFERENT"
        assert str(controlled["target"]) != str(controlled["guest"]) == "27" and result["repro_status"] != "VERIFIED"
        domains = subprocess.check_output(["docker", "exec", SECOND_NODE, "virsh", "list", "--name"], cwd=ROOT, text=True, timeout=15)
        assert result["domain_name"] in domains.splitlines()
        assert hashlib.sha256(client.get(raw).raise_for_status().content).hexdigest() == source_digest
        evidence.update(primary_node=first_node, selected_node=node, template=template, original_plan=plan["id"], revised_plan=revision,
                        snapshot_unchanged=source_digest, actual_swappiness=swappiness["measured"], guest=guest,
                        controlled_difference={"target": controlled["target"], "guest": controlled["guest"], "fidelity": controlled["fidelity"]},
                        unavailable_pair="PLAN_CANDIDATE_UNAVAILABLE", wrong_template="PLAN_TEMPLATE_MISMATCH")
        verify_report(client, page, scope, guest, controlled, evidence)
    finally:
        removed = client.delete(f"{scope}sandboxes/{guest}").raise_for_status().json()
        assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
        evidence["cleaned"] = guest


def verify_critical(client, scope, binding, node, template, evidence):
    snapshot = client.get(f"{scope}environment-snapshots/{binding['snapshot_id']}").raise_for_status().json()
    fact = next(item for item in snapshot["facts"] if item["fact_key"] == "param.sysctl.vm.swappiness")
    assert fact["status"] == "COLLECTED" and int(fact["value"]) != 27
    contract = post(client, f"{scope}product-versions/{binding['product_version_id']}/contracts", rules=[{
        "id": "critical-swappiness", "fact_key": "param.sysctl.vm.swappiness", "operator": "eq",
        "expected": fact["value"], "severity": "blocker",
    }])
    post(client, f"{scope}contracts/{contract['id']}/publish")
    _, owner, base = prepare_plan(client, scope, {**binding, "contract_version_id": contract["id"]}, "关键内存参数保留")
    response = client.post(f"{scope}reproduction-plans/{base['id']}/revise", json={**owner, "node_id": node,
                            "template_id": template, "system_profile": {"vm_swappiness": 27}, "reason": "复核关键参数改写拒绝"})
    error(response, "PLAN_CRITICAL_OVERRIDE")
    preserved = client.get(f"{scope}reproduction-plans/{base['id']}").raise_for_status().json()
    assert preserved["state"] == base["state"] and preserved["plan"] == base["plan"]
    evidence["critical_parameter_denied"] = {"plan": base["id"], "code": "PLAN_CRITICAL_OVERRIDE", "source_value": fact["value"]}


def main():
    assert BASE == "http://127.0.0.1:18188"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=60, trust_env=False) as client:
            account = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + account["access_token"]
            scope, first_template, snapshot, version, contract, probe = create_assets(client, credentials)
            name = f"{SECOND_NODE}-{uuid.uuid4().hex[:8]}"
            try:
                second, template, other_probe, oversize = prepare_other_node(client, scope, name)
                nodes = client.get("execution-nodes").raise_for_status().json()
                first = next(node["id"] for node in nodes if node["name"] == NODE)
                native = artifact(client, scope, version, "script", "native", ROOT / "fixtures/smoke/app.py")
                recipe = post(client, f"{scope}product-versions/{version}/recipes", name="验证受控差异与预期漂移", mode="native",
                              spec={"steps": [{"name": "启动原生样例并设置配方已声明的时区",
                                               "command": LAUNCH + "; sudo timedatectl set-timezone Etc/GMT+3"}],
                                    "checks": [{"name": "原生样例 HTTP", "type": "http", "url": "http://127.0.0.1:18080/"}],
                                    "expected_environment_changes": ["param.timezone"]})
                binding = {"snapshot_id": snapshot, "product_version_id": version, "contract_version_id": contract,
                           "artifact_id": native, "recipe_id": recipe["id"]}
                task, owner, plan = prepare_plan(client, scope, binding, "选择执行节点并重新生成计划")
                project = int(scope.split("/")[1])
                evidence.update(project=project, image_probes=[probe, other_probe])
                with sync_playwright() as automation:
                    browser = automation.chromium.launch(channel="chrome")
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    login(page, credentials["admin"], "1440x900", project_id=project)
                    inspect_and_create(client, page, scope, task, owner, plan, (first, first_template), (second, template), binding, oversize, evidence)
                    browser.close()
                verify_critical(client, scope, binding, second, template, evidence)
                evidence["status"] = "PASS"
            finally:
                nodes = client.get("execution-nodes").raise_for_status().json()
                for item in nodes:
                    if item["name"] == name and item["enabled"]:
                        client.patch(f"execution-nodes/{item['id']}/admission", json={"enabled": False}).raise_for_status()
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        (EVIDENCE / "browser-reproduction-revision.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS actual selected KVM, measured controlled and expected drift, archived report download")


if __name__ == "__main__":
    main()
