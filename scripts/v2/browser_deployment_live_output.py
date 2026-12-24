"""Check current output, disconnect recovery, and archived logs on a real KVM deployment."""
import json
import subprocess
import time
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.sync_api import expect, sync_playwright

from browser_recipe_inputs import confirmed_plan
from browser_workbench import BASE, EVIDENCE, login, no_overflow, screenshot
from guest_profile import ROOT, wait_job
from managed_deployment import LAUNCH, STAGE, artifact, create_assets, post

STEP = "actual-long-running-command"
FIRST = "离线安装开始"
SECOND = "实际安装仍在运行"
STDERR = "Guest stderr 实时输出"
GATEWAY = "vvpv2recovery-gateway-1"
WORKER = "vvpv2recovery-worker-1"
COMMAND = f'''set -e
value=$(cat /proc/sys/kernel/random/uuid)
printf '%s\\n' "$value" > /home/vvp/live-output-check
printf '%s\\n' '{FIRST}'
sleep 8
printf 'api_to'
sleep 2
printf 'ken=%s\\n' "$value"
printf '%s\\n' '{STDERR}' >&2
printf '%s\\n' '{SECOND}'
sleep 12
printf '%s\\n' '执行步骤即将结束'
'''


def alter_sample(project_id, artifact_id, restore=False):
    program = """import hashlib, sys
from app.db import SessionLocal
from app.models import Artifact
from app.storage.local import storage
with SessionLocal() as session:
    row = session.get(Artifact, int(sys.argv[2]))
    assert row.project_id == int(sys.argv[1]) and row.name == 'app.py'
    path = storage.object_path(row.storage_path)
    assert path.stat().st_nlink == 1
    original = path.read_bytes()
    mutated = bytes([original[0] ^ 1]) + original[1:]
    if sys.argv[3] == 'restore':
        assert hashlib.sha256(mutated).hexdigest() == row.sha256
    else:
        assert hashlib.sha256(original).hexdigest() == row.sha256
    path.write_bytes(mutated)
"""
    subprocess.run(["docker", "exec", WORKER, "python", "-c", program, str(project_id), str(artifact_id),
                    "restore" if restore else "corrupt"], check=True, capture_output=True)


def verify_artifact_gate(client, scope, guest, recipe_id, delivery):
    project_id = int(scope.split("/")[1])
    alter_sample(project_id, delivery["artifact_id"])
    try:
        launched = post(client, scope + "deployment-runs", sandbox_id=guest, recipe_id=recipe_id, **delivery)
        outcome = wait_job(client, launched["job_id"], timeout=180)
        run = client.get(f"{scope}deployment-runs/{launched['deployment_run']['id']}").raise_for_status().json()
        assert outcome["error"].get("error_code") == "ARTIFACT_CORRUPTED" and run["state"] == "FAILED", outcome["error"]
        assert run["result"]["failed_step"] == "verify-artifact"
        assert [(step["name"], step["status"]) for step in run["steps"]] == [("verify-artifact", "FAILED")]
        return {"id": run["id"], "failed_step": "verify-artifact", "error_code": "ARTIFACT_CORRUPTED", "transferred": False}
    finally:
        alter_sample(project_id, delivery["artifact_id"], restore=True)


def verify(client, scope, guest, delivery, version, password, evidence):
    project_id = int(scope.split("/")[1])
    recipe = post(client, f"{scope}product-versions/{version}/recipes", name="长步骤实时输出实测", mode="native", spec={
        "offline_only": True,
        "steps": [{"name": STEP, "command": COMMAND, "timeout_seconds": 120}, {"name": "launch-http-app", "command": LAUNCH}],
        "checks": [{"name": "actual-http", "type": "http", "url": "http://127.0.0.1:18080/"}],
        "observe_seconds": 9,
    })
    evidence["real_checksum_failure"] = verify_artifact_gate(client, scope, guest, recipe["id"], delivery)
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        login(page, password, "1440x900", project_id=project_id)
        launched = post(client, scope + "deployment-runs", sandbox_id=guest, recipe_id=recipe["id"], **delivery)
        run = launched["deployment_run"]["id"]
        job = launched["job_id"]
        evidence.update(run_id=run, job_id=job, browser=browser.version)
        stream_opens = []
        page.on("request", lambda request: stream_opens.append(request.url) if f"/jobs/{job}/stream?" in request.url else None)
        page.goto(f"{BASE}/{scope}deployments/{run}")
        live = page.get_by_role("region", name="实时步骤日志")
        current = live.get_by_role("heading", name=f"正在执行 · {STEP}")
        expect(current).to_be_visible(timeout=90_000)
        output = live.get_by_label("实时脱敏日志内容")
        expect(output).to_contain_text(FIRST, timeout=15_000)
        earlier = client.get(f"jobs/{job}").raise_for_status().json()
        assert earlier["status"] == "RUNNING"
        in_progress = client.get(f"{scope}deployment-runs/{run}").raise_for_status().json()
        assert STEP not in {step["name"] for step in in_progress["steps"]}
        no_overflow(page)
        evidence["first_live_screenshot"] = screenshot(page, "1440x900", "deployment-live-output-running")

        # Drop the actual SSE connection at the isolated gateway while the Guest keeps executing.
        original_open_count = len(stream_opens)
        subprocess.run(["docker", "stop", "--time", "1", GATEWAY], check=True, capture_output=True)
        try:
            expect(page.get_by_text("正在恢复实时日志连接。", exact=True)).to_be_visible(timeout=10_000)
            deadline = time.monotonic() + 15
            with httpx.Client(base_url="http://127.0.0.1:18100/api/v1/", headers={"Authorization": client.headers["Authorization"]},
                              timeout=10, trust_env=False) as direct:
                while time.monotonic() < deadline:
                    current_events = direct.get(f"jobs/{job}/events").raise_for_status().json()["items"]
                    if any(event["type"] == "step_output" and SECOND in event["payload"].get("stdout", "") for event in current_events):
                        break
                    time.sleep(0.4)
                else:
                    raise TimeoutError("The active Guest did not emit its next actual message")
        finally:
            subprocess.run(["docker", "start", GATEWAY], check=True, capture_output=True)
        expect(output).to_contain_text(SECOND, timeout=15_000)
        expect(output).to_contain_text(STDERR)
        expect(output).to_contain_text("api_token=[REDACTED]")
        assert len(stream_opens) > original_open_count
        assert any(int(parse_qs(urlparse(url).query)["last_seq"][0]) > 0 for url in stream_opens[original_open_count:])
        assert output.inner_text().count(FIRST) == output.inner_text().count(SECOND) == 1
        marker = client.get(f"{scope}sandboxes/{guest}/files/content", params={"path": "/home/vvp/live-output-check"})
        private_value = marker.raise_for_status().json()["content"].strip()
        assert private_value and private_value not in output.inner_text()
        evidence["reconnect_screenshot"] = screenshot(page, "1440x900", "deployment-live-output-recovered")
        expect(live.get_by_role("heading", name="正在执行 · 运行自动检查")).to_be_visible(timeout=30_000)
        expect(output).to_contain_text("actual-http · PASS", timeout=5_000)
        evidence["automatic_checks_screenshot"] = screenshot(page, "1440x900", "deployment-automatic-checks-running")

        ended = wait_job(client, job, timeout=180)
        assert ended["status"] == "SUCCEEDED", ended["error"]
        result = client.get(f"{scope}deployment-runs/{run}").raise_for_status().json()
        assert result["state"] == "SUCCEEDED" and result["result"]["checks_summary"]["passed"] == 1
        events = client.get(f"jobs/{job}/events").raise_for_status().json()["items"]
        steps = {step["name"]: step for step in result["steps"]}
        asset = client.get(f"{scope}artifacts/{delivery['artifact_id']}").raise_for_status().json()
        measured = {}
        for step_name, kind in (("verify-artifact", "verify"), ("transfer-artifact", "upload")):
            step = steps[step_name]
            assert step["kind"] == kind and step["status"] == "SUCCEEDED" and step["duration_seconds"] is not None
            records = [event["payload"] for event in events if event["type"] == "step_progress" and event["payload"]["step_seq"] == step["seq"]]
            assert records and records[-1]["bytes_processed"] == records[-1]["total_bytes"] == asset["size_bytes"]
            log = client.get(f"{scope}deployment-runs/{run}/steps/{step['id']}/log").raise_for_status().json()
            assert asset["sha256"] in log["text"]
            measured[step_name] = {"bytes": asset["size_bytes"], "sha256": asset["sha256"], "duration_seconds": step["duration_seconds"]}
        checks = steps["automatic-checks"]
        assert checks["kind"] == "check" and checks["status"] == "SUCCEEDED" and checks["duration_seconds"] >= 9
        assert any("actual-http（复查） · PASS" in event["payload"].get("stdout", "") for event in events if event["type"] == "step_output")
        evidence.update(measured_stages=measured, automatic_check_seconds=checks["duration_seconds"], actual_recheck=True)
        target = next(event for event in events if event["type"] == "step_started" and event["message"] == STEP)
        sequence = target["payload"]["step_seq"]
        updates = [event for event in events if event["type"] == "step_output" and event["payload"]["step_seq"] == sequence]
        finish = next(event for event in events if event["type"] == "step_finished" and event["message"] == STEP)
        assert len(updates) >= 2 and target["seq"] < updates[0]["seq"] < updates[-1]["seq"] < finish["seq"]
        assert private_value not in json.dumps(events)
        page.get_by_role("button", name=f"查看日志 {STEP}", exact=True).click(timeout=15_000)
        archived = page.get_by_role("region", name="步骤日志").get_by_label("脱敏日志内容")
        expect(archived).to_contain_text("exit=0")
        expect(archived).to_contain_text("api_token=[REDACTED]")
        assert private_value not in archived.inner_text()
        evidence.update(updates=len(updates), first_output_before_exit=True, ordered_recovery=True,
                        secret_absent_from_events_and_archive=True, http_check="PASS")
        browser.close()


def main():
    owner = subprocess.run(["docker", "inspect", GATEWAY, "--format", '{{index .Config.Labels "com.docker.compose.project"}}'],
                           capture_output=True, check=True, text=True).stdout.strip()
    assert BASE == "http://127.0.0.1:18188" and owner == "vvpv2recovery"
    credentials = json.loads(STAGE.read_text(encoding="utf8"))
    evidence = {"status": "INCOMPLETE"}
    try:
        with httpx.Client(base_url=f"{BASE}/api/v1/", timeout=45, trust_env=False) as client:
            auth = post(client, "auth/login", username="admin", password=credentials["admin"])
            client.headers["Authorization"] = "Bearer " + auth["access_token"]
            scope, template, snapshot, version, contract, probe = create_assets(client, credentials)
            evidence.update(project=scope, image_probe_job=probe)
            guest_id = None
            try:
                sample = artifact(client, scope, version, "script", "native", ROOT / "testdata/smoke/app.py")
                delivery = confirmed_plan(client, scope, snapshot, version, contract, sample)
                box = post(client, scope + "sandboxes", name="real-time-output-guest", template_id=template,
                           plan_id=delivery["plan_id"], ttl_hours=1)
                guest_id = box["sandbox"]["id"]
                evidence["guest"] = guest_id
                assert wait_job(client, box["job_id"], timeout=210)["status"] == "SUCCEEDED"
                verify(client, scope, guest_id, delivery, version, credentials["admin"], evidence)
                evidence["status"] = "PASS"
            finally:
                if guest_id:
                    removed = client.delete(f"{scope}sandboxes/{guest_id}").raise_for_status().json()
                    evidence["cleanup"] = wait_job(client, removed["job_id"], timeout=210)["status"]
                    assert evidence["cleanup"] == "SUCCEEDED"
                client.patch(scope.rstrip("/"), json={"archived": True}).raise_for_status()
    finally:
        (EVIDENCE / "browser-deployment-phase-output.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
