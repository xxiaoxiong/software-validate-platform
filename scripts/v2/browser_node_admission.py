"""Verify the admin admission switch against the isolated KVM scheduler and audit log."""
import json
import os
import re
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_egress_matrix import NODE, Guest, docker
from guest_profile import wait_job
from managed_deployment import STAGE, create_assets, post


def admission(page, card, node_id, enabled):
    short = "恢复准入" if enabled else "暂停准入"
    title = "恢复节点准入" if enabled else "暂停节点准入"
    card.get_by_role("button", name=short, exact=True).click()
    modal = page.get_by_role("dialog", name=title, exact=True)
    with page.expect_response(lambda reply: reply.url.endswith(f"/execution-nodes/{node_id}/admission")) as changed:
        modal.get_by_role("button", name=title, exact=True).click()
    assert changed.value.status == 200 and changed.value.json()["enabled"] is enabled
    expect(page.get_by_text(title + "已生效", exact=True)).to_be_visible()


def sandbox(client, scope, template, name, paths):
    created = post(client, scope + "sandboxes", name=name, template_id=template, ttl_hours=1)
    path = f"{scope}sandboxes/{created['sandbox']['id']}"
    paths.append(path)
    return path, wait_job(client, created["job_id"], timeout=235)


def exercise(client, page, scope, template, node, evidence, paths):
    active_path, active_job = sandbox(client, scope, template, "reservation-before-pause", paths)
    assert active_job["status"] == "SUCCEEDED", active_job["error"]
    nav = page.get_by_role("navigation", name="系统管理栏目", exact=True)
    nav.get_by_role("button", name="执行节点", exact=True).click()
    card = page.locator("article.admin-node").filter(has=page.get_by_role("heading", name=NODE, exact=True))
    expect(card.get_by_text("可用", exact=True).first).to_be_visible()
    admission(page, card, node["id"], False)
    evidence["paused"] = screenshot(page, "1440x900", "node-paused-admission")
    active = Guest(client.get(active_path).raise_for_status().json())
    try:
        assert active.run("uname -m", timeout=15).strip() == "x86_64"
    finally:
        active.close()
    rejected_path, rejected = sandbox(client, scope, template, "reservation-blocked-during-pause", paths)
    assert rejected["status"] == "FAILED" and rejected["error"].get("error_code") == "NO_NODE", rejected["error"]
    assert not client.get(rejected_path).raise_for_status().json()["domain_name"]
    evidence["while_paused"] = {"existing_guest_ssh": True, "new_job": rejected["id"], "new_job_error": "NO_NODE"}
    admission(page, card, node["id"], True)
    with page.expect_response(lambda reply: reply.url.endswith(f"/execution-nodes/{node['id']}/sync")) as synced:
        card.get_by_role("button", name="同步能力", exact=True).click()
    assert synced.value.status == 200 and synced.value.json()["capabilities"]["kvm"] is True
    fresh_path, fresh = sandbox(client, scope, template, "reservation-after-resume", paths)
    assert fresh["status"] == "SUCCEEDED" and client.get(fresh_path).raise_for_status().json()["node_id"] == node["id"]
    audit = client.get(scope + "audit-logs", params={"action": "node.admission"}).raise_for_status().json()["items"]
    actions = [item for item in audit if item["object_id"] == str(node["id"])][:2]
    assert [item["detail"]["enabled"] for item in actions] == [True, False]
    evidence.update(resumed_job=fresh["id"], audited=[item["id"] for item in actions])
    with page.expect_response(lambda reply: "/audit-logs?" in reply.url) as refreshed:
        nav.get_by_role("button", name="审计日志", exact=True).click()
    assert refreshed.value.ok
    records = page.get_by_role("region", name="审计记录", exact=True)
    for item in actions:
        row = records.get_by_role("row").filter(has=page.get_by_role("cell", name=str(item["id"]), exact=True))
        expect(row.get_by_role("cell", name="node.admission", exact=True)).to_be_visible()
    no_overflow(page)
    evidence["audit_view"] = screenshot(page, "1440x900", "node-admission-audit")
    pagination = page.get_by_role("navigation", name="审计分页", exact=True)
    with page.expect_response(lambda reply: "/audit-logs?" in reply.url
                              and parse_qs(urlsplit(reply.url).query).get("page") == ["2"]) as older:
        pagination.get_by_role("button", name="下一页", exact=True).click()
    assert older.value.ok
    first_ids = {item["id"] for item in refreshed.value.json()["items"]}
    older_ids = {item["id"] for item in older.value.json()["items"]}
    assert older_ids and first_ids.isdisjoint(older_ids)
    expect(pagination.get_by_text(re.compile("第 2 页"))).to_be_visible()
    evidence["older_audit_rows"] = len(older_ids)
    verify_settings(client, page, nav, evidence)


def verify_settings(client, page, nav, evidence):
    with page.expect_response(lambda reply: reply.url.endswith("/system/settings")) as read:
        nav.get_by_role("button", name="平台设置", exact=True).click()
    assert read.value.ok
    values = read.value.json()
    assert set(values) == {"storage", "execution", "access"}
    expected_bytes = int(os.environ["VVP_DISK_ALERT_FREE_BYTES"])
    assert values["storage"]["disk_alert_free_bytes"] == expected_bytes
    storage = page.get_by_role("region", name="制品与存储", exact=True)
    expect(storage.get_by_text("磁盘剩余空间告警阈值", exact=True)).to_be_visible()
    expect(storage.get_by_text(f"{expected_bytes // 1024**3} GiB", exact=True)).to_be_visible()
    no_overflow(page)
    evidence.update(settings=values, settings_view=screenshot(page, "1440x900", "effective-platform-settings"))

    password = secrets.token_urlsafe(24)
    username = "v2-settings-viewer-" + secrets.token_hex(4)
    viewer = post(client, "users", username=username, password=password, display_name="验收只读账号", role="viewer")
    try:
        login = post(client, "auth/login", username=username, password=password)
        denied = client.get("system/settings", headers={"Authorization": "Bearer " + login["access_token"]})
        assert denied.status_code == 403 and denied.json()["error_code"] == "FORBIDDEN"
        evidence["viewer_settings_denial"] = denied.status_code
    finally:
        retired = client.patch(f"users/{viewer['id']}", json={"is_active": False}).raise_for_status().json()
        assert retired["is_active"] is False


def main():
    assert BASE == "http://127.0.0.1:18188"
    assert docker("inspect", NODE, "--format", '{{index .Config.Labels "vvp.owner"}}') == "vvp-v2-recovery"
    os.environ["VVP_BACKEND_CONTAINER"] = "vvpv2recovery-backend-1"
    os.environ["VVP_NODE_CONTAINER"] = NODE
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=90, trust_env=False) as client:
            authority = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + authority["access_token"]
            scope, template, _, _, _, probe = create_assets(client, settings)
            paths = []
            evidence.update(project=scope, probe=probe, cleaned=[])
            try:
                nodes = client.get("execution-nodes").raise_for_status().json()
                assert [entry["name"] for entry in nodes if entry["enabled"] and entry["capabilities"].get("kvm")] == [NODE]
                node = next(entry for entry in nodes if entry["name"] == NODE)
                evidence["node"] = node["id"]
                try:
                    with sync_playwright() as automation:
                        browser = automation.chromium.launch(channel="chrome")
                        page = browser.new_page(viewport={"width": 1440, "height": 900})
                        login(page, settings["admin"], "1440x900", project_id=int(scope.split("/")[1]))
                        page.goto(f"{BASE}/{scope}admin")
                        exercise(client, page, scope, template, node, evidence, paths)
                        browser.close()
                finally:
                    current = client.get("execution-nodes").raise_for_status().json()
                    if not next(entry for entry in current if entry["id"] == node["id"])["enabled"]:
                        client.patch(f"execution-nodes/{node['id']}/admission", json={"enabled": True}).raise_for_status()
            finally:
                for path in paths:
                    removed = client.delete(path).raise_for_status().json()
                    assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
                    evidence["cleaned"].append(int(path.rsplit("/", 1)[1]))
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "browser-node-admission.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"PASS node {evidence['node']}, audited admission and cleaned {evidence['cleaned']}")


if __name__ == "__main__":
    main()
