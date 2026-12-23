"""Verify scheduled reconciliation with two workers and a real Agent outage."""

import json
import time
from datetime import datetime

import httpx
from browser_interrupted_creation import owned_resources
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import wait_job
from managed_deployment import API, NODE, STAGE, create_assets, post
from playwright.sync_api import expect, sync_playwright
from recovery_faults import DATABASE, WORKER, confirm_stack, docker


def latest_scheduled(client, scope, after_id, status):
    deadline = time.monotonic() + 110
    while time.monotonic() < deadline:
        page = client.get(scope + "jobs", params={"job_type": "node.reconcile", "page_size": 50}).raise_for_status().json()
        rows = [row for row in page["items"] if row["id"] > after_id and row.get("source") == "scheduled" and row["status"] == status]
        if rows:
            return client.get(f"jobs/{rows[0]['id']}").raise_for_status().json()
        time.sleep(1)
    raise TimeoutError(f"No actual scheduled reconciliation reached {status}")


def check_browser(settings, scope, failed, recovered):
    results = {}
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        login(page, settings["admin"], "1440x900", project_id=int(scope.split("/")[1]))
        for name, job, status in (("failed", failed, "失败"), ("recovered", recovered, "执行成功")):
            page.goto(f"{BASE}/{scope}jobs/{job['id']}")
            summary = page.get_by_role("region", name="任务摘要", exact=True)
            expect(summary.get_by_text("定期对账", exact=True)).to_be_visible()
            expect(summary.get_by_text(status, exact=True)).to_be_visible()
            no_overflow(page)
            results[name] = screenshot(page, "1440x900", f"scheduled-node-{name}")
        browser.close()
    return results


def main():
    assert BASE == "http://127.0.0.1:18188"
    confirm_stack()
    interval = int(docker("exec", WORKER, "printenv", "VVP_NODE_RECONCILE_INTERVAL_SECONDS"))
    assert interval == 8
    workers = docker("ps", "--filter", "label=com.docker.compose.project=vvpv2recovery",
                     "--filter", "label=com.docker.compose.service=worker", "--format", "{{.Names}}").splitlines()
    assert len(workers) == 2
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    settings = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE", "workers": workers, "interval": interval}
    try:
        with httpx.Client(base_url=API, timeout=45, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=settings["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, *_ = create_assets(client, settings)
            evidence["project"] = scope
            sandbox = None
            try:
                created = post(client, scope + "sandboxes", name="scheduled-reconciliation-control", template_id=template, ttl_hours=1)
                sandbox = created["sandbox"]["id"]
                assert wait_job(client, created["job_id"], timeout=240)["status"] == "SUCCEEDED"
                path = f"{scope}sandboxes/{sandbox}"
                box = client.get(path).raise_for_status().json()
                initial = latest_scheduled(client, scope, created["job_id"], "SUCCEEDED")
                resources = owned_resources(sandbox, box["domain_name"], box["ssh_port"])
                assert resources["domains"] == [box["domain_name"]] and resources["reservations"] == ["RESERVED"]
                docker("exec", NODE, "systemctl", "stop", "vvp-agent")
                try:
                    failed = latest_scheduled(client, scope, initial["id"], "FAILED")
                    assert failed["attempts"] == 1
                    assert client.get(path).raise_for_status().json()["state"] == "RUNNING"
                    assert owned_resources(sandbox, box["domain_name"], box["ssh_port"]) == resources
                finally:
                    docker("exec", NODE, "systemctl", "start", "vvp-agent")
                recovered = latest_scheduled(client, scope, failed["id"], "SUCCEEDED")
                assert recovered["result"]["node_id"] == box["node_id"] and not recovered["result"]["missing"]
                assert client.get(path).raise_for_status().json()["state"] == "RUNNING"
                assert owned_resources(sandbox, box["domain_name"], box["ssh_port"]) == resources
                node_id, first_id = int(box["node_id"]), int(initial["id"])
                sql = (f"select id, created_at from jobs where type = 'node.reconcile' and id >= {first_id} "
                       f"and payload->>'node_id' = '{node_id}' and payload->>'scheduled' = 'true' order by id")
                rows = [line.split("|") for line in docker("exec", DATABASE, "psql", "-U", "vvp", "-d", "vvp", "-tAc", sql).splitlines()]
                times = [datetime.fromisoformat(stamp) for _, stamp in rows]
                spacing = [(right - left).total_seconds() for left, right in zip(times, times[1:], strict=False)]
                assert len(spacing) >= 2 and min(spacing) >= interval
                evidence.update(sandbox=sandbox, initial=initial, failure=failed, recovery=recovered,
                                scheduled_ids=[int(row[0]) for row in rows], spacing_seconds=spacing,
                                guest_resources_preserved=True, browser=check_browser(settings, scope, failed, recovered))
            finally:
                if sandbox:
                    url = f"{scope}sandboxes/{sandbox}"
                    removed = client.delete(url).raise_for_status().json()
                    assert wait_job(client, removed["job_id"], timeout=210)["status"] == "SUCCEEDED"
                    assert client.get(url).raise_for_status().json()["cleanup_status"] == "DONE"
                    evidence["cleanup_job"] = removed["job_id"]
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
        evidence["status"] = "PASS"
    finally:
        (EVIDENCE / "scheduled-reconciliation.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                                                        encoding="utf8")


if __name__ == "__main__":
    main()
