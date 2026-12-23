"""Generate the V2 acceptance index and retain traceability to historical V1 results."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRESS = ROOT / "docs/v2/PROGRESS.md"
DELIVERY = ROOT / "docs/v2/FINAL_DELIVERY.md"
TASKBOOK = ROOT / "docs/software-validate-platform_Codex改造任务书_v2.0.md"
OUT = ROOT / "artifacts/v2/acceptance-index.json"
V1 = ROOT / "artifacts/test-evidence/p8-acceptance/acceptance-index.json"
V2_EVIDENCE = ROOT / "artifacts/v2/test-evidence"
ROW = re.compile(r"^\|(V2-\d{2})\|([A-Z_]+)\|([^|]+)\|([^|]+)\|$", re.MULTILINE)
PHASE_ROW = re.compile(r"^\|(R[0-6]-\d{2}|11\.1 [^|]+|11\.2 [^|]+|12\.1 [^|]+)\|([A-Z_]+)\|([^|]+)\|([^|]+)\|$", re.MULTILINE)
TASKBOOK_ITEM = re.compile(r"^- \[[ xX]\] (R[0-6]-\d{2})\b", re.MULTILINE)
GATE_ROW = re.compile(r"^\|([ABC]) ([^|]+)\|([A-Z_]+)\|([^|]+)\|$", re.MULTILINE)
LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
STATUSES = {"PASS", "FAIL", "BLOCKED", "TODO", "IN_PROGRESS"}


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def file_reference(path):
    result = {"path": path.relative_to(ROOT).as_posix(), "present": path.is_file()}
    if result["present"]:
        result["sha256"] = sha256(path)
    return result


def ledger_items(pattern):
    items = []
    for item, status, detail, links in pattern.findall(PROGRESS.read_text(encoding="utf8")):
        if status not in STATUSES:
            raise ValueError(f"Unknown acceptance status for {item}")
        evidence = [file_reference((PROGRESS.parent / path).resolve()) for path in LINK.findall(links)]
        if status == "PASS" and (not evidence or not all(ref["present"] for ref in evidence)):
            status = "FAIL"
            detail += "；索引未找到通过所需的证据文件"
        items.append({"id": item, "status": status, "detail": detail, "evidence": evidence})
    return items


def read_phases():
    rows = ledger_items(PHASE_ROW)
    numbered = [row["id"] for row in rows if row["id"].startswith("R")]
    taskbook = (TASKBOOK_ITEM.findall(TASKBOOK.read_text(encoding="utf8")) if TASKBOOK.is_file() else
                [f"R{phase}-{item:02}" for phase, count in enumerate((4, 8, 34, 13, 11, 8, 20)) for item in range(1, count + 1)])
    if numbered != taskbook or [row["id"].split()[0] for row in rows if not row["id"].startswith("R")] != ["11.1", "11.2", "12.1"]:
        raise ValueError("The numbered ledger does not match the R0–R7 task baseline")
    return [{"id": f"R{phase}", "items": [row for row in rows if (
        row["id"].startswith(f"R{phase}-") or (phase == 7 and not row["id"].startswith("R"))
    )]} for phase in range(8)]


def read_v2():
    items = ledger_items(ROW)
    if [row["id"] for row in items] != [f"V2-{number:02}" for number in range(1, 20)]:
        raise ValueError("Expected exactly V2-01 through V2-19 in the progress ledger")
    return items


def read_v1():
    previous = {row["id"]: row for row in json.loads(V1.read_text(encoding="utf8"))["items"]} if V1.is_file() else {}
    items = []
    for number in range(1, 15):
        item = f"AT-{number:02}"
        history = previous.get(item, {})
        historical_evidence = [file_reference((ROOT / path).resolve()) for path in history.get("evidence", [])]
        updated, current_evidence = regression_evidence(item)
        items.append({"id": item, "title": history.get("title"), "v2_full_regression_status": updated,
                      "v2_evidence": current_evidence, "v1_status": history.get("status"), "v1_evidence": historical_evidence})
    return items


def regression_evidence(item):
    known = {
        "AT-01": ("v1-core-current/result.json", "v1-core-current/repeat-diff.json", "browser-assets.json", "browser-snapshot-diff.json"),
        "AT-02": ("v1-core-current/result.json", "v1-core-current/artifacts.json", "browser-assets.json"),
        "AT-03": ("v1-core-current/result.json", "v1-core-current/compatibility-unmeasured.json"),
        "AT-04": ("cpu-baselines.json",),
        "AT-05": ("arm64-tcg/result.json", "arm64-tcg/outer-cleanup.json"),
        "AT-06": ("planned-profile.json", "guest-system-profile.json", "v1-deployment-regression/docker-ok-run.json"),
        "AT-07": ("browser-docker.json",),
        "AT-08": ("browser-validation.json",),
        "AT-09": ("v1-deployment-regression/result.json", "validation-recovery.json"),
        "AT-10": ("browser-guest.json", "browser-validation.json"),
        "AT-11": ("template-report-regression.json", "browser-evidence-views.json"),
        "AT-12": ("recovery-inspection/recovery-faults.json", "managed-deployment.json", "recovery-cleanup.json",
                  "recovery-enospc.json", "interrupted-validation-replay/browser-interrupted-validation.json",
                  "interrupted-creation-final/interrupted-creation.json",
                  "node-reconcile-release/interrupted-creation-ttl.json", "node-domain-drift-final/node-domain-drift.json",
                  "scheduled-reconciliation/scheduled-reconciliation.json"),
        "AT-13": ("browser-admin.json", "browser-guest.json", "preview-expiry.json", "project-policy-matrix.json", "guest-egress-matrix.json"),
        "AT-14": (
            "offline-inventory-e1-asset-inventory.json", "asset-inventory-build-binding.json",
            "clean-linux-e1-asset-inventory-jammy/result.json", "clean-linux-e1-asset-inventory-jammy/web-e2e-result.json",
            "clean-linux-e1-asset-inventory-noble/result.json", "clean-linux-e1-asset-inventory-noble/web-e2e-result.json",
        ),
    }
    paths = [V2_EVIDENCE / name for name in known.get(item, ())]
    evidence = [file_reference(path) for path in paths]
    if item in {"AT-07", "AT-08", "AT-10"}:
        return "BLOCKED", evidence
    if not paths or not all(ref["present"] for ref in evidence):
        return "IN_PROGRESS", evidence
    records = [json.loads(path.read_text(encoding="utf8")) for path in paths]
    core_checks = {
        "AT-01": ("two_real_reports_imported", "duplicate_import_idempotent", "same_linux_two_offline_collections", "diff_separates_unknown"),
        "AT-02": ("artifact_analysis_amd64", "artifact_analysis_arm64", "compat_x86_pass"),
        "AT-03": ("compat_amd_on_arm_blocked", "required_unmeasured_fact_rejects_pass"),
    }
    if item in core_checks:
        passed = records[0].get("status") == "PASS" and all(records[0]["checks"].get(key) for key in core_checks[item])
        if item == "AT-01":
            repeat = records[-1]["repeat_collection"]
            passed = passed and repeat["base"] != repeat["target"] and repeat["summary"]["unknown"] > 0 and repeat["measured_architecture_remained_equal"]
    elif item == "AT-04":
        v2, v3 = records[0]["v2"], records[0]["v3"]
        passed = (v2["avx2"]["executed"] is False and v2["aes"]["advertised"] is False
                  and v2["aes"]["executed"] is True and v3["avx2"]["executed"] is True
                  and v2["cleanup"] == v3["cleanup"] == "SUCCEEDED")
    elif item == "AT-05":
        passed = (records[0].get("status") == "PASS" and records[0].get("reproduction") == "DEGRADED"
                  and records[1].get("cleanup") == "DONE")
    elif item == "AT-06":
        planned, profile, runtime = records
        matches = planned["image_matching"]
        facts = {row["key"]: row for row in planned["success"]["application"]["items"]}
        passed = (matches["exact"]["grade"] == "EXACT" and matches["approximate"]["match"]["grade"] == "APPROXIMATE"
                  and matches["mismatch"]["create_denial"] == "PLAN_IMAGE_OS_MISMATCH"
                  and planned["imported_snapshot"] != planned["source_snapshot"]
                  and planned["success"]["reproduction"] == "VERIFIED" and planned["failure"]["reproduction"] == "BLOCKED"
                  and facts["filesystem.data_disk"]["measured"]["fs_type"] == "ext4"
                  and facts["security.apparmor"]["measured"] == "enabled"
                  and facts["os.kernel_release"]["status"] == "MATCH"
                  and profile["stop"] == profile["start"] == profile["cleanup"] == "SUCCEEDED"
                  and bool(runtime["result"]["facts"]["docker_version"])
                  and "container.docker.version" in runtime["drift"]["expected_changes"] and not runtime["drift"]["unexpected"])
    elif item == "AT-09":
        deployment, attempts = records
        passed = (deployment["passed"] and all(deployment["checks"].get(key) for key in (
            "negative_failures", "native_step_failure_detected", "native_check_failure_detected", "new_attempt_after_failures",
        )) and attempts["failed"]["verdict"] == "FAILED" and attempts["failed"]["attempt_id"] != attempts["recovered"]["attempt_id"])
    elif item == "AT-11":
        replay = records[0]
        first, second = replay["guests"]
        passed = (first["template"] == second["template"] and first["id"] != second["id"] and first["plan"] != second["plan"]
                  and first["cleanup"] == second["cleanup"] == "DONE" and first["artifact_sha256"] == second["artifact_sha256"]
                  and len({row["sha256"] for row in replay["report_versions"]}) == 3
                  and [row["verdict"] for row in replay["report_versions"]] == ["FAILED", "INCOMPLETE", "PASS_IN_SCOPE"]
                  and replay["report_links"]["traceable_differences_and_limitations"] is True)
    elif item == "AT-12":
        faults, steps, cleanup, disk, workflow, startup, ttl, drift, scheduled = records
        recovery = faults["checks"]["recovery_readback"]
        startup_resources = startup["cleanup"]["resources"]
        retained = ttl["reconcile_before_ttl"]["result"]
        released = ttl["reconcile_after_ttl"]["result"]
        before_drift = drift["initial_reconcile"]["result"]
        after_drift = drift["final_reconcile"]["result"]
        passed = (faults["checks"].get("worker_loss_does_not_replay_managed_step") is True
                  and faults["deployment"]["attempts"] == 1 and recovery["active"]["state"] == "active"
                  and recovery["stopped"]["state"] in {"stopped", "not_present"}
                  and recovery["active"]["unit"] == recovery["stopped"]["unit"]
                  and faults["checks"]["same_guest_redeployment_denied_after_verification"] == 409
                  and workflow["status"] == "PASS" and workflow["recovered"]["new_attempt_waited_for_restore"]
                  and workflow["old"]["sandbox"] != workflow["recovered"]["sandbox"]
                  and workflow["stale_attempt_replay"]["error"] == "STALE_ATTEMPT"
                  and len(workflow["archives"]) == 2 and all(row["file_hash_matches"] for row in workflow["archives"])
                  and startup["status"] == "PASS" and startup["overlay_observed_before_worker_kill"]
                  and startup["after_interrupt"]["attempts"] == 1 and startup["after_interrupt"]["state"] == "ERROR"
                  and startup["cleanup"]["job"] == startup["browser_cleanup_job"]
                  and startup_resources["reservations"] == ["RELEASED"]
                  and not any(startup_resources[key] for key in ("domains", "overlays", "relay_rules", "terminal_sessions", "preview_sessions"))
                  and ttl["status"] == "PASS" and ttl["retained_before_ttl"] and ttl["periodic_worker_logged"]
                  and ttl["after_ttl"]["reservations"] == ["RELEASED"] and ttl["other_project_control"]["unchanged"]
                  and not (retained["orphans"] or retained["missing"] or released["pending_cleanup"])
                  and len(retained["pending_cleanup"]) == 1 and retained["pending_cleanup"][0]["domain_present"]
                  and retained["pending_cleanup"][0]["sandbox_id"] == ttl["interrupted"]["sandbox"]
                  and drift["status"] == "PASS" and drift["credential_removed"] and drift["healthy_guest_preserved"]
                  and before_drift["missing"] == [drift["missing"]] and after_drift["missing"] == []
                  and before_drift["orphans"] == after_drift["orphans"] == [drift["orphan"]]
                  and drift["unregistered_domain_preserved"] and drift["after"]["reservations"] == ["RELEASED"]
                  and scheduled["status"] == "PASS" and len(scheduled["workers"]) == 2
                  and scheduled["failure"]["status"] == "FAILED" and scheduled["recovery"]["status"] == "SUCCEEDED"
                  and scheduled["failure"]["source"] == scheduled["recovery"]["source"] == "scheduled"
                  and min(scheduled["spacing_seconds"]) >= scheduled["interval"] and scheduled["guest_resources_preserved"]
                  and steps["cases"]["cancel"]["interruption"]["unit_stopped"] is True
                  and cleanup["failed_delete"]["reservation"] == "RESERVED" and cleanup["retry"]["overlay_removed"] is True
                  and disk["actual_filesystem_enospc"] is True and all(disk["restored"].values()))
    elif item == "AT-14":
        inventory, binding, jammy, jammy_browser, noble, noble_browser = records
        entry = binding.get("frontend_entry", "")
        agent_digest = inventory["go_binaries"]["vvp-host-agent-linux-amd64"]["sha256"]
        required_platform = ("offline_sha256", "agent_install", "backup_restore", "host_reboot_recovery", "web_e2e", "guest_removed")
        required_browser = ("packaged_snapshot_detail_and_verified_download", "packaged_profile_search_and_latest_snapshot",
                            "packaged_asset_inventory_scopes_version_and_search",
                            "packaged_job_workspace_preserves_scope_and_filters",
                            "packaged_knowledge_workspace_persists_note_and_filters", "packaged_report_workspace_filters_empty_project",
                            "packaged_archive_exact_search", "packaged_deployment_workspace_persists_exact_search",
                            "packaged_deployment_recovery_is_scoped")
        passed = (
            binding["status"] == "PASS"
            and binding["bundle_sha256"] == inventory["artifacts"]["platform-bundle.tar.gz"]["sha256"]
            and binding["files"] == inventory.get("frontend_files_sha256")
            and entry.removeprefix("/") in binding["files"]
            and jammy["sandbox_id"] != noble["sandbox_id"]
            and all(
                os_name in release["scope"] and release["status"] == browser["status"] == "PASS"
                and release["summary"] == {"total": 29, "passed": 29, "failed": 0}
                and release.get("agent_install", {}).get("packaged_binary_sha256") == agent_digest
                and browser == release["web_e2e"] and browser.get("frontend_entry") == entry
                and browser.get("packaged_deployment_workspace", {}).get("out_of_range_status") == 422
                and all(release["checks"].get(check) is True for check in required_platform)
                and all(browser["checks"].get(check) is True for check in required_browser)
                for os_name, release, browser in (("Ubuntu 22.04", jammy, jammy_browser), ("Ubuntu 24.04", noble, noble_browser))
            )
        )
    else:
        passed = False
    return "PASS" if passed else "IN_PROGRESS", evidence


def main():
    v2 = read_v2()
    v1 = read_v1()
    phases = read_phases()
    gates = [{"id": gate, "title": title, "status": status, "detail": detail}
             for gate, title, status, detail in GATE_ROW.findall(DELIVERY.read_text(encoding="utf8"))]
    if [gate["id"] for gate in gates] != ["A", "B", "C"] or any(gate["status"] not in STATUSES for gate in gates):
        raise ValueError("Expected A, B and C delivery gates")
    requirements = [item for phase in phases for item in phase["items"]]
    report = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
              "ledger": file_reference(PROGRESS), "taskbook": file_reference(TASKBOOK), "delivery": file_reference(DELIVERY),
              "phases": phases, "phase_summary": {status: sum(row["status"] == status for row in requirements) for status in sorted(STATUSES)},
              "gates": gates, "v2": v2, "v1_regression": v1,
              "summary": {status: sum(row["status"] == status for row in v2) for status in sorted(STATUSES)}}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(report["summary"], ensure_ascii=False))
    if any(row["status"] == "FAIL" for row in [*v2, *requirements, *gates]):
        return 1
    return 0 if all(row["status"] == "PASS" for row in [*v2, *requirements, *gates]) and all(
        row["v2_full_regression_status"] == "PASS" for row in v1) else 2


if __name__ == "__main__":
    raise SystemExit(main())
