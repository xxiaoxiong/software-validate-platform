"""P8 验收索引：逐条核对 AT-01~AT-14 的真实证据文件与内容，输出统一证据索引。

规则：
  - 只有文件存在且内容断言成立才记 PASS；
  - 无法在现有环境完成的场景记 BLOCKED 并写明原因，不伪造证据；
  - 不把样例/自动检查当作真实业务验收。

用法（仓库根目录或任意位置）：
  .venv\\Scripts\\python.exe scripts\\p8\acceptance_index.py
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EVID_ROOT = ROOT / "artifacts/test-evidence"
OUT_DIR = EVID_ROOT / "p8-acceptance"

MACHINE = "Windows 11 26100 开发机（Docker Desktop / WSL2 嵌套虚拟化）+ vvp-lab-node 容器"


def load(rel: str) -> Any:
    path = EVID_ROOT / rel
    return json.loads(path.read_text(encoding="utf-8"))


def exists(rel: str) -> bool:
    return (EVID_ROOT / rel).is_file()


def read(rel: str) -> str:
    return (EVID_ROOT / rel).read_text(encoding="utf-8", errors="replace")


def probe_map(data: dict) -> dict[str, dict]:
    return {p["name"]: p for p in data.get("probes") or []}


def at01() -> tuple[bool, str]:
    report = load("p0-collector/report-amd64.json")
    snapshots = load("p8-acceptance/snapshots.json")
    diff = load("p8-acceptance/diff.json")
    facts = report.get("facts") or []
    statuses = {f.get("status") for f in facts}
    changed = diff.get("changed") or []
    ok = (
        len(facts) >= 50
        and "COLLECTED" in statuses
        and snapshots["amd64"]["facts"] > 20
        and snapshots["arm64"]["facts"] > 20
        and bool(changed)
        and diff["summary"]["changed"] >= 10
        and "unknown" in diff
        and exists("p6-workbench-ui/02-customer-environment.jpg")
    )
    return ok, f"facts={len(facts)} statuses={sorted(statuses)} changed={len(changed)} unknown={diff['summary']['unknown']}"


def at02() -> tuple[bool, str]:
    artifacts = load("p8-acceptance/artifacts.json")
    compat = load("p8-acceptance/compatibility.json")
    a1 = str((artifacts["amd64"].get("analysis") or {}).get("architecture") or "")
    a2 = str((artifacts["arm64"].get("analysis") or {}).get("architecture") or "")
    run = compat["amd_vs_amd"]
    items = run.get("items") or []
    versions = {(i.get("comparator"), i.get("comparator_version")) for i in items if i.get("comparator_version")}
    ok = (
        a1.lower() in {"amd64", "x86_64"}
        and a2.lower() in {"arm64", "aarch64"}
        and run.get("engine_version")
        and bool(versions)
        and bool(artifacts["amd64"].get("sha256"))
        and exists("p6-workbench-ui/03-product-artifacts.jpg")
    )
    return ok, f"arch={a1}/{a2} engine={run.get('engine_version')} comparators={sorted(versions)}"


def at03() -> tuple[bool, str]:
    compat = load("p8-acceptance/compatibility.json")
    blocked = compat["amd_vs_arm"]["summary"]["conclusion"]
    blocked_item = next((i for i in compat["amd_vs_arm"]["items"] if i["rule_id"] == "BUILTIN-ARCH"), {})
    missing = load("p8-acceptance/missing-fact.json")
    missing_conclusion = missing["run"]["conclusion"]
    ok = (
        blocked == "BLOCKED"
        and blocked_item.get("result") == "FAIL"
        and missing_conclusion == "UNVERIFIED"
        and missing["run"]["builtin_arch"].get("result") == "UNVERIFIED"
    )
    return ok, f"amd_on_arm={blocked} missing_fact={missing_conclusion}"


def at04() -> tuple[bool, str]:
    v3 = probe_map(load("p0-02-kvm-v3/guest-probe-suite.json"))
    v2 = probe_map(load("p0-03-kvm-v2/guest-probe-suite.json"))
    v3_xml = read("p0-02-kvm-v3/domain.xml")
    v2_xml = read("p0-03-kvm-v2/domain.xml")
    avx2_ok = v3["avx2"]["executed"] is True
    avx2_sigill = v2["avx2"]["executed"] is False and v2["avx2"].get("exit_code") == 2
    hidden_not_banned = v2["aes"]["advertised"] is False and v2["aes"]["executed"] is True
    different_cpu = ("<cpu" in v3_xml and "<cpu" in v2_xml and v3_xml != v2_xml)
    ok = avx2_ok and avx2_sigill and hidden_not_banned and different_cpu
    return ok, f"v3_avx2={v3['avx2']['executed']} v2_avx2={v2['avx2']['executed']} v2_aes_advertised={v2['aes']['advertised']}/executed={v2['aes']['executed']}"


def at05() -> tuple[bool, str]:
    report = load("p0-04-arm64-tcg/guest-environment-report.json")
    facts = {f["fact_key"]: f for f in report.get("facts") or []}
    arch = str((facts.get("cpu.arch") or {}).get("value") or "")
    kernel = str((facts.get("os.kernel_release") or {}).get("value") or "")
    xml = read("p0-04-arm64-tcg/domain.xml")
    disasm = read("p0-04-arm64-tcg/probe-disassembly.txt")
    tcg = load("p4-tcg-arm64/result.json")
    tcg_summary = tcg.get("summary") or {}
    tcg_ok = (
        tcg.get("status") == "PASS"
        and int(tcg_summary.get("total") or 0) >= 19
        and int(tcg_summary.get("failed") or 0) == 0
    )
    lifecycle = load("p4-tcg-lifecycle/result.json")
    lc_summary = lifecycle.get("summary") or {}
    lc_checks = lifecycle.get("checks") or {}
    lc_ok = (
        lifecycle.get("status") == "PASS"
        and int(lc_summary.get("total") or 0) >= 7
        and int(lc_summary.get("failed") or 0) == 0
        and all(
            lc_checks.get(name) is True
            for name in (
                "create_running",
                "stopped",
                "start_running",
                "reset_running",
                "deleted_clean",
            )
        )
    )
    ok = (
        arch == "aarch64"
        and bool(kernel)
        and "aarch64" in xml
        and len(facts) >= 50
        and bool(disasm.strip())
        and tcg_ok
        and lc_ok
    )
    return ok, (
        f"arch={arch} kernel={kernel} facts={len(facts)} platform_tcg={tcg_summary} "
        f"lifecycle={lc_summary}"
    )


def at06() -> tuple[bool, str]:
    gate = load("p4-07-gate/result.json")
    scenarios = gate.get("scenarios") or {}
    ok = (
        gate.get("passed") is True
        and scenarios["degraded"]["repro_status"] == "DEGRADED"
        and scenarios["degraded"].get("degraded_facts")
        and scenarios["blocked"]["repro_status"] == "BLOCKED"
        and scenarios["verified"]["repro_status"] == "VERIFIED"
        and exists("p4-07-gate/snapshot-real.json")
        and exists("p4-07-gate/snapshot-reference.json")
    )
    return ok, f"degraded_facts={scenarios['degraded'].get('degraded_facts')} blocked={scenarios['blocked'].get('blocked_facts')}"


def at07() -> tuple[bool, str]:
    run = load("p5-deployment/docker-ok-run.json")
    checks = (run.get("check_runs") or [{}])
    latest = checks[-1] if checks else {}
    items = latest.get("items") or []
    ok = (
        run.get("state") == "SUCCEEDED"
        and run.get("mode") == "docker"
        and bool(re.fullmatch(r"[a-f0-9]{64}", str(run.get("artifact_sha256") or "")))
        and bool(items)
        and all(item.get("status") == "PASS" for item in items)
        and any("http" in str(item.get("name")) for item in items)
    )
    return ok, f"state={run.get('state')} checks={[i.get('name') for i in items]}"


def at08() -> tuple[bool, str]:
    fresh = load("p8-at08-fresh-guest/result.json")
    run = load("p8-at08-fresh-guest/fresh-guest-native-run.json")
    docker_run = load("p5-deployment/docker-ok-run.json")
    detail = run.get("run") or {}
    items = [item for cr in detail.get("check_runs") or [] for item in cr.get("items") or []]
    ok = (
        fresh.get("status") == "PASS"
        and run.get("job_status") == "SUCCEEDED"
        and detail.get("state") == "SUCCEEDED"
        and detail.get("mode") == "native"
        and bool(re.fullmatch(r"[a-f0-9]{64}", str(run.get("artifact_sha256") or "")))
        and len(items) >= 5
        and all(item.get("status") == "PASS" for item in items)
        and int(run.get("sandbox_id") or 0) != int(docker_run.get("sandbox_id") or 0)
    )
    return ok, (
        f"fresh_sandbox={run.get('sandbox_id')}(docker={docker_run.get('sandbox_id')}) "
        f"state={detail.get('state')} checks={len(items)}"
    )


def at09() -> tuple[bool, str]:
    exit_run = load("p5-deployment/native-exit-run.json")
    bad_run = load("p5-deployment/native-bad-check-run.json")
    ok = (
        exit_run.get("state") == "FAILED"
        and bool(exit_run.get("result", {}).get("failed_step") or exit_run.get("result", {}).get("failed_check"))
        and bad_run.get("state") == "CHECKS_FAILED"
        and exists("p5-deployment/native-ok-rerun-checks.json")
    )
    return ok, f"exit={exit_run.get('state')}/{exit_run.get('result', {}).get('failed_step')} bad_check={bad_run.get('state')}"


def at10() -> tuple[bool, str]:
    e2e = load("p4-e2e/result.json")
    term = load("p4-09-terminal-ws/result.json")
    gateway = load("p6-workbench-gateway/result.json")
    report = load("p8-acceptance/report-detail.json")
    ok = (
        e2e.get("file_write_status") == 200
        and e2e.get("file_read_ok") is True
        and e2e.get("denied_status") == 403
        and term.get("passed") is True
        and gateway.get("passed") is True
        and report.get("verdict") == "INCOMPLETE"
        and report.get("stages", {}).get("人工验收") == "INCOMPLETE"
    )
    return ok, f"file={e2e.get('file_write_status')}/{e2e.get('file_read_ok')} terminal={term.get('passed')} preview={gateway.get('passed')} acceptance={report.get('stages', {}).get('人工验收')}"


def at11() -> tuple[bool, str]:
    download = load("p8-acceptance/report-download.json")
    rebuild = load("p8-acceptance/template-rebuild.json")
    repeat = load("p8-acceptance/repeat-validation.json")
    ok = (
        download.get("status") == 200
        and download.get("sha256") == download.get("catalog_sha256")
        and rebuild.get("job", {}).get("status") == "SUCCEEDED"
        and int(rebuild["sandbox"].get("template_id") or 0) == int(rebuild["new_template"]["id"])
        and int(rebuild["new_template"].get("version") or 0) >= 2
        and repeat["first"]["conclusion"] == repeat["repeat"]["conclusion"]
        and repeat["first"]["items"] == repeat["repeat"]["items"]
    )
    return ok, f"report_sha={str(download.get('sha256'))[:12]} template=v{rebuild['new_template'].get('version')} sandbox={rebuild['sandbox'].get('id')} repeat={repeat['repeat']['conclusion']}"


def at12() -> tuple[bool, str]:
    rel = load("p7-03-reliability/result.json")
    ok = rel.get("status") == "PASS" and rel["summary"]["passed"] == rel["summary"]["total"] >= 40
    return ok, f"{rel['summary']['passed']}/{rel['summary']['total']}"


def at13() -> tuple[bool, str]:
    sec = load("p7-01-security/result.json")
    iso_files = [
        "p0-06-isolation/b-to-a.txt",
        "p0-06-isolation/a-to-host-mgmt.txt",
        "p0-06-isolation/a-egress-internet.txt",
        "p0-06-isolation/iptables-rules.txt",
    ]
    ok = (
        sec.get("passed") is True
        and len(sec.get("checks") or {}) >= 90
        and all(exists(name) for name in iso_files)
        and exists("p7-01-security/evidence-findings.md")
    )
    return ok, f"negative_checks={len(sec.get('checks') or {})} isolation_files={len(iso_files)}"


def _at14_run(prefix: str) -> tuple[bool, dict, dict]:
    """校验一次 AT-14 干净 Guest 离线部署的完整证据（宿主 OS 不同，断言一致）。"""
    result = load(f"{prefix}/result.json")
    sandbox = load(f"{prefix}/guest.json")
    cleanup = load(f"{prefix}/cleanup.json")
    base = read(f"{prefix}/guest-base.txt")
    images = read(f"{prefix}/docker-images.txt")
    head = read(f"{prefix}/alembic-current.txt")
    summary = result.get("summary") or {}
    checks = result.get("checks") or {}
    key_checks = [
        "clean_guest_created",
        "guest_is_clean_linux",
        "docker_engine_installed",
        "docker_service_enabled",
        "offline_images_loaded",
        "compose_config_ok",
        "backend_healthz",
        "backend_readyz",
        "admin_login",
        "gateway_ui",
        "gateway_api_proxy",
        "metrics_endpoint",
        "stack_running",
        "no_restart_loops",
        "migration_head",
        "image_runtime_deps",
        "backup_restore",
        "container_log_rotation",
        "alternate_ports",
        "host_reboot_recovery",
        "web_e2e",
        "guest_removed",
    ]
    ok = (
        result.get("status") == "PASS"
        and int(summary.get("passed") or 0) == int(summary.get("total") or 0) >= 25
        and bool(checks)
        and all(checks.values())
        and all(checks.get(name) for name in key_checks)
        and "NO_DOCKER" in base
        and sandbox.get("backend") == "kvm"
        and all(tag in images for tag in ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine"))
        and "d4e6f8a1b2c3" in head
        and cleanup.get("state") == "DELETED"
        and (result.get("offline_deploy_script") or {}).get("ok") is True
        and exists(f"{prefix}/offline-deploy-script.txt")
        and (result.get("backup_restore") or {}).get("healthz_after_restore") == 200
        and exists(f"{prefix}/backup.txt")
        and exists(f"{prefix}/restore.txt")
        and (result.get("web_e2e") or {}).get("status") == "PASS"
        and exists(f"{prefix}/web-e2e-result.json")
        and (result.get("reboot_recovery") or {}).get("healthz") == 200
        and (result.get("alternate_ports") or {}).get("healthz") == 200
        and exists(f"{prefix}/alt-ports.txt")
        and exists(f"{prefix}/container-log-config.txt")
        and exists(f"{prefix}/reboot-after.txt")
        and exists(f"{prefix}/docker-service.txt")
    )
    return ok, result, sandbox


def at14() -> tuple[bool, str]:
    """干净 Linux Host 部署：必须在两个不同宿主发行版上各跑通一次（22.04 与 24.04）。"""
    ok2204, result2204, sandbox2204 = _at14_run("at14-clean-guest")
    ok2404, result2404, sandbox2404 = _at14_run("at14-ubuntu2404")
    ok = (
        ok2204
        and ok2404
        and int(sandbox2204.get("id") or 0) != int(sandbox2404.get("id") or 0)
        and "Ubuntu 22.04" in (result2204.get("scope") or "")
        and "Ubuntu 24.04" in (result2404.get("scope") or "")
    )
    return ok, (
        f"2204 sandbox={sandbox2204.get('id')} {result2204.get('summary', {}).get('passed')}/"
        f"{result2204.get('summary', {}).get('total')}；2404 sandbox={sandbox2404.get('id')} "
        f"{result2404.get('summary', {}).get('passed')}/{result2404.get('summary', {}).get('total')}"
    )


TASKS: list[dict[str, Any]] = [
    {
        "id": "AT-01",
        "title": "Linux 采集、离线导出、导入与两次快照比较",
        "verify": at01,
        "evidence": [
            "artifacts/test-evidence/p0-collector/report-amd64.json",
            "artifacts/test-evidence/p8-acceptance/snapshots.json",
            "artifacts/test-evidence/p8-acceptance/diff.json",
            "artifacts/test-evidence/p6-workbench-ui/02-customer-environment.jpg",
        ],
        "command": "python scripts/p8/acceptance_core.py",
    },
    {
        "id": "AT-02",
        "title": "产品制品识别、契约发布及兼容性预检",
        "verify": at02,
        "evidence": [
            "artifacts/test-evidence/p8-acceptance/artifacts.json",
            "artifacts/test-evidence/p8-acceptance/compatibility.json",
            "artifacts/test-evidence/p6-workbench-ui/03-product-artifacts.jpg",
        ],
        "command": "python scripts/p8/acceptance_core.py",
    },
    {
        "id": "AT-03",
        "title": "AMD64 制品对 ARM64 目标硬性冲突；关键事实缺失",
        "verify": at03,
        "evidence": [
            "artifacts/test-evidence/p8-acceptance/compatibility.json",
            "artifacts/test-evidence/p8-acceptance/missing-fact.json",
        ],
        "command": "python scripts/p8/acceptance_core.py; python scripts/p8/acceptance_extras.py",
    },
    {
        "id": "AT-04",
        "title": "x86 同架构 KVM + 不同可用 CPU model/feature",
        "verify": at04,
        "evidence": [
            "artifacts/test-evidence/p0-02-kvm-v3/guest-probe-suite.json",
            "artifacts/test-evidence/p0-03-kvm-v2/guest-probe-suite.json",
            "artifacts/test-evidence/p0-02-kvm-v3/domain.xml",
            "artifacts/test-evidence/p0-03-kvm-v2/domain.xml",
        ],
        "command": "scripts/p0/guest_lifecycle.sh（v3/v2 两次配置）",
    },
    {
        "id": "AT-05",
        "title": "x86 Host → ARM64 TCG 完整 Guest",
        "verify": at05,
        "evidence": [
            "artifacts/test-evidence/p0-04-arm64-tcg/guest-environment-report.json",
            "artifacts/test-evidence/p0-04-arm64-tcg/domain.xml",
            "artifacts/test-evidence/p0-04-arm64-tcg/probe-disassembly.txt",
            "artifacts/test-evidence/p4-tcg-arm64/result.json",
            "artifacts/test-evidence/p4-tcg-arm64/domain.xml",
            "artifacts/test-evidence/p4-tcg-arm64/egress-internet.txt",
            "artifacts/test-evidence/p4-tcg-arm64/cross-guest.txt",
            "artifacts/test-evidence/p4-tcg-lifecycle/result.json",
            "artifacts/test-evidence/p4-tcg-lifecycle/timeline.log",
            "artifacts/test-evidence/p4-tcg-lifecycle/create.json",
            "artifacts/test-evidence/p4-tcg-lifecycle/stop.json",
            "artifacts/test-evidence/p4-tcg-lifecycle/start.json",
            "artifacts/test-evidence/p4-tcg-lifecycle/reset.json",
            "artifacts/test-evidence/p4-tcg-lifecycle/delete.json",
        ],
        "command": "scripts/p0/guest_lifecycle.sh（TCG aarch64）；python scripts/p4/arm64_tcg_isolation_evidence.py（平台级 TCG 隔离/资源）；python scripts/p4/arm64_tcg_lifecycle_evidence.py（平台级 TCG 生命周期）",
    },
    {
        "id": "AT-06",
        "title": "OS/内核/文件系统/安全策略/容器环境复核",
        "verify": at06,
        "evidence": [
            "artifacts/test-evidence/p4-07-gate/result.json",
            "artifacts/test-evidence/p4-07-gate/snapshot-real.json",
            "artifacts/test-evidence/p4-07-gate/snapshot-reference.json",
        ],
        "command": "python scripts/p4/reproduction_gate_evidence.py",
    },
    {
        "id": "AT-07",
        "title": "真实 Docker Compose 产品部署",
        "verify": at07,
        "evidence": [
            "artifacts/test-evidence/p5-deployment/docker-ok-run.json",
        ],
        "command": "python scripts/p5/deployment_evidence.py",
    },
    {
        "id": "AT-08",
        "title": "真实原生产品部署（不同干净 Guest）",
        "verify": at08,
        "evidence": [
            "artifacts/test-evidence/p8-at08-fresh-guest/result.json",
            "artifacts/test-evidence/p8-at08-fresh-guest/fresh-guest-native-run.json",
            "artifacts/test-evidence/p8-at08-fresh-guest/fresh-sandbox.json",
        ],
        "command": "python scripts/p8/at08_native_fresh_guest.py",
    },
    {
        "id": "AT-09",
        "title": "失败路径：缺依赖、端口冲突、服务退出、健康检查失败",
        "verify": at09,
        "evidence": [
            "artifacts/test-evidence/p5-deployment/native-exit-run.json",
            "artifacts/test-evidence/p5-deployment/native-bad-check-run.json",
            "artifacts/test-evidence/p5-deployment/native-ok-rerun-checks.json",
        ],
        "command": "python scripts/p5/deployment_evidence.py",
    },
    {
        "id": "AT-10",
        "title": "Guest 文件/终端/浏览器访问与人工验收",
        "verify": at10,
        "evidence": [
            "artifacts/test-evidence/p4-e2e/result.json",
            "artifacts/test-evidence/p4-09-terminal-ws/result.json",
            "artifacts/test-evidence/p6-workbench-gateway/result.json",
            "artifacts/test-evidence/p8-acceptance/report-detail.json",
        ],
        "command": "python scripts/p4/e2e_sandbox.py; python scripts/p4/terminal_ws_evidence.py; python scripts/p6/workbench_gateway_evidence.py; python scripts/p8/acceptance_extras.py",
    },
    {
        "id": "AT-11",
        "title": "报告、环境模板、重复验证",
        "verify": at11,
        "evidence": [
            "artifacts/test-evidence/p8-acceptance/report-download.json",
            "artifacts/test-evidence/p8-acceptance/report-download.html",
            "artifacts/test-evidence/p8-acceptance/template-rebuild.json",
            "artifacts/test-evidence/p8-acceptance/repeat-validation.json",
        ],
        "command": "python scripts/p8/acceptance_extras.py",
    },
    {
        "id": "AT-12",
        "title": "Worker 异常恢复、取消、磁盘不足与资源清理",
        "verify": at12,
        "evidence": [
            "artifacts/test-evidence/p7-03-reliability/result.json",
            "artifacts/test-evidence/p7-03-reliability/worker-kill-recovery.json",
            "artifacts/test-evidence/p7-03-reliability/disk-quota.json",
            "artifacts/test-evidence/p7-03-reliability/cancel.json",
        ],
        "command": "python scripts/p7/reliability_fault_injection.py",
    },
    {
        "id": "AT-13",
        "title": "两项目隔离、Guest 越权、预览 SSRF 与宿主机注入",
        "verify": at13,
        "evidence": [
            "artifacts/test-evidence/p7-01-security/result.json",
            "artifacts/test-evidence/p7-01-security/evidence-findings.md",
            "artifacts/test-evidence/p0-06-isolation/b-to-a.txt",
            "artifacts/test-evidence/p0-06-isolation/a-to-host-mgmt.txt",
            "artifacts/test-evidence/p0-06-isolation/a-egress-internet.txt",
            "artifacts/test-evidence/p0-06-isolation/iptables-rules.txt",
        ],
        "command": "python scripts/p7/security_negative_evidence.py; scripts/p0/isolation_test.sh",
    },
    {
        "id": "AT-14",
        "title": "从干净 Linux Host 按 README 部署平台（两个宿主发行版）",
        "verify": at14,
        "evidence": [
            "artifacts/test-evidence/at14-clean-guest/result.json",
            "artifacts/test-evidence/at14-clean-guest/timeline.log",
            "artifacts/test-evidence/at14-clean-guest/guest-base.txt",
            "artifacts/test-evidence/at14-clean-guest/docker-images.txt",
            "artifacts/test-evidence/at14-clean-guest/compose-ps.json",
            "artifacts/test-evidence/at14-clean-guest/alembic-current.txt",
            "artifacts/test-evidence/at14-clean-guest/offline-deploy-script.txt",
            "artifacts/test-evidence/at14-clean-guest/backup.txt",
            "artifacts/test-evidence/at14-clean-guest/restore.txt",
            "artifacts/test-evidence/at14-clean-guest/docker-service.txt",
            "artifacts/test-evidence/at14-clean-guest/container-log-config.txt",
            "artifacts/test-evidence/at14-clean-guest/alt-ports.txt",
            "artifacts/test-evidence/at14-clean-guest/reboot-before.txt",
            "artifacts/test-evidence/at14-clean-guest/reboot-after.txt",
            "artifacts/test-evidence/at14-clean-guest/reboot-compose-ps.json",
            "artifacts/test-evidence/at14-clean-guest/web-e2e-result.json",
            "artifacts/test-evidence/at14-clean-guest/cleanup.json",
            "artifacts/test-evidence/at14-ubuntu2404/result.json",
            "artifacts/test-evidence/at14-ubuntu2404/timeline.log",
            "artifacts/test-evidence/at14-ubuntu2404/guest-base.txt",
            "artifacts/test-evidence/at14-ubuntu2404/docker-images.txt",
            "artifacts/test-evidence/at14-ubuntu2404/compose-ps.json",
            "artifacts/test-evidence/at14-ubuntu2404/alembic-current.txt",
            "artifacts/test-evidence/at14-ubuntu2404/offline-deploy-script.txt",
            "artifacts/test-evidence/at14-ubuntu2404/backup.txt",
            "artifacts/test-evidence/at14-ubuntu2404/restore.txt",
            "artifacts/test-evidence/at14-ubuntu2404/docker-service.txt",
            "artifacts/test-evidence/at14-ubuntu2404/container-log-config.txt",
            "artifacts/test-evidence/at14-ubuntu2404/alt-ports.txt",
            "artifacts/test-evidence/at14-ubuntu2404/reboot-before.txt",
            "artifacts/test-evidence/at14-ubuntu2404/reboot-after.txt",
            "artifacts/test-evidence/at14-ubuntu2404/reboot-compose-ps.json",
            "artifacts/test-evidence/at14-ubuntu2404/web-e2e-result.json",
            "artifacts/test-evidence/at14-ubuntu2404/cleanup.json",
            "artifacts/test-evidence/at14-ubuntu2404/image-verify/guest-collect.log",
        ],
        "command": "python scripts/p8/at14_clean_guest_deploy.py（新建干净 KVM Guest → 离线 bundle/镜像 → compose up → 健康检查/登录/网关/迁移；VVP_TEMPLATE_ID/AT14_EXPECT_OS 切换宿主发行版）",
    },
]


def evidence_missing(task: dict) -> list[str]:
    """证据清单里的每个路径都必须真实存在（`#` 之后为 JSON 子键说明，不参与路径校验）。"""
    missing = []
    for name in task["evidence"]:
        path = ROOT / name.split("#")[0]
        if not path.exists():
            missing.append(name)
    return missing


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    all_missing: list[str] = []
    for task in TASKS:
        ok, detail = task["verify"]()
        status = "PASS" if ok else "FAIL"
        missing = evidence_missing(task)
        if missing:
            all_missing.extend(f"{task['id']}:{name}" for name in missing)
            if status == "PASS":
                status = "FAIL"
                detail += f" 缺失证据={missing}"
        rows.append(
            {
                "id": task["id"],
                "title": task["title"],
                "status": status,
                "detail": detail,
                "command": task["command"],
                "machine": MACHINE,
                "evidence": task["evidence"],
            }
        )
        print(f"{status:7s} {task['id']} {task['title']} :: {detail}")

    passed = sum(1 for row in rows if row["status"] == "PASS")
    blocked = sum(1 for row in rows if row["status"] == "BLOCKED")
    failed = [row["id"] for row in rows if row["status"] == "FAIL"]
    index = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "machine": MACHINE,
        "release_status": "工程闭环已验证（样例），真实业务验收待完成" if not failed else "存在失败项",
        "summary": {"total": len(rows), "passed": passed, "blocked": blocked, "failed": failed},
        "evidence_integrity": {
            "checked": sum(len(task["evidence"]) for task in TASKS),
            "missing": all_missing,
        },
        "limitations": [
            "AT-10 的人工验收记录需真实业务方提供，本轮报告固定为 INCOMPLETE（符合‘未人工验收不得通过’规则）。",
            "AT-14 在干净 KVM Guest 完成离线部署（Ubuntu 22.04.5 与 24.04.5 两个宿主发行版，宿主为 WSL2 嵌套虚拟化的 lab-node）；"
            "未验证物理 Linux 服务器、客户硬件与在线拉取，长期运行稳定性需在目标环境复核。",
            "AT-07/AT-08 使用的是样例制品（nginx 镜像、/bin 脚本），不代表公司真实交付包。",
        ],
        "items": rows,
    }
    out = OUT_DIR / "acceptance-index.json"
    out.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n索引已写入 {out}")
    print(f"汇总：{passed}/{len(rows)} PASS，{blocked} BLOCKED，失败={failed}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
