"""P8 端到端验收（AT-01/AT-02/AT-03 核心链路）真实数据取证。

用真实采集报告与真实二进制：
  1) 导入 AMD64 与 ARM64 两份真实采集报告，重复导入验证幂等；
  2) 两个快照做差异比较，确认架构/OS 差异与 unknown 分离；
  3) 上传两个真实 ELF 二进制并检查静态分析架构；
  4) 发布契约（arch=amd64 为 blocker），三种组合：
     amd64 制品 + amd64 快照 → PASS；amd64 制品 + arm64 快照 → BLOCKED；arm64 制品 + arm64 快照 → PASS。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p8\\acceptance_core.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ["VVP_ADMIN_PASSWORD"]
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p8-acceptance")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")

REPORT_AMD64 = Path(os.environ.get("VVP_REPORT_AMD64", ROOT / "artifacts/test-evidence/p0-collector/report-amd64.json")).resolve()
REPORT_ARM64 = ROOT / "artifacts/test-evidence/p0-04-arm64-tcg/guest-environment-report.json"
REPORT_REPEAT = Path(os.environ["VVP_REPORT_REPEAT"]).resolve() if "VVP_REPORT_REPEAT" in os.environ else None
BIN_AMD64 = ROOT / "artifacts/bin/vvp-collector-linux-amd64"
BIN_ARM64 = ROOT / "artifacts/bin/vvp-collector-linux-arm64"

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def login() -> httpx.Client:
    client = httpx.Client(timeout=180, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    if resp.status_code != 200:
        raise RuntimeError(f"登录失败 {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def import_report(client: httpx.Client, path: Path, alias: str) -> dict:
    raw = path.read_bytes()
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/environment-reports/import",
        files={"file": (path.name, raw, "application/json")},
        data={"host_alias": alias},
    )
    if resp.status_code not in {200, 201}:
        raise RuntimeError(f"导入报告失败 {path.name} {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def upload_binary(client: httpx.Client, path: Path, version_id: int) -> dict:
    content = path.read_bytes()
    session = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions",
        json={"filename": path.name, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
    ).json()
    chunk = int(session["chunk_size"])
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"上传分片失败 {resp.status_code}: {resp.text[:300]}")
    done = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "binary", "product_version_id": version_id},
    )
    if done.status_code not in {200, 201}:
        raise RuntimeError(f"完成上传失败 {done.status_code}: {done.text[:400]}")
    return done.json()


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P8 开始，证据目录={EVID}")
    for path in (REPORT_AMD64, REPORT_ARM64, BIN_AMD64, BIN_ARM64):
        if not path.exists():
            raise RuntimeError(f"缺少真实输入文件: {path}")
    client = login()

    log("=== 1) 导入两份真实采集报告（含幂等）===")
    snap_amd = import_report(client, REPORT_AMD64, f"p8-amd-{STAMP}")
    snap_arm = import_report(client, REPORT_ARM64, f"p8-arm-{STAMP}")
    dup = import_report(client, REPORT_AMD64, f"p8-amd-{STAMP}")
    amd_detail = client.get(f"{API}/projects/{PROJECT_ID}/environment-snapshots/{snap_amd['id']}").json()
    arm_detail = client.get(f"{API}/projects/{PROJECT_ID}/environment-snapshots/{snap_arm['id']}").json()
    amd_facts = len(amd_detail.get("facts") or [])
    arm_facts = len(arm_detail.get("facts") or [])
    save(
        "snapshots.json",
        {
            "amd64": {"id": snap_amd["id"], "report_id": snap_amd.get("report_id"), "facts": amd_facts, "summary": snap_amd.get("summary")},
            "arm64": {"id": snap_arm["id"], "report_id": snap_arm.get("report_id"), "facts": arm_facts, "summary": snap_arm.get("summary")},
            "duplicate": {"id": dup["id"], "duplicate": dup.get("duplicate")},
        },
    )
    check("two_real_reports_imported", snap_amd["id"] != snap_arm["id"] and amd_facts > 20 and arm_facts > 20, f"{amd_facts}/{arm_facts} facts")
    check("duplicate_import_idempotent", bool(dup.get("duplicate")) and dup["id"] == snap_amd["id"], f"id={dup['id']}")

    log("=== 2) 两个快照差异 ===")
    diff = client.post(
        f"{API}/projects/{PROJECT_ID}/environment-diffs",
        json={"base_snapshot_id": snap_amd["id"], "target_snapshot_id": snap_arm["id"]},
    )
    if diff.status_code != 200:
        raise RuntimeError(f"差异比较失败 {diff.status_code}: {diff.text[:400]}")
    diff_data = diff.json()
    save("diff.json", diff_data)
    changed = diff_data.get("changed") or []
    arch_change = [item for item in changed if item.get("fact_key") == "cpu.arch"]
    check("diff_has_changed_items", bool(changed), f"changed={len(changed)} summary={diff_data.get('summary')}")
    check(
        "diff_detects_arch_change",
        bool(arch_change)
        and any("aarch64" in json.dumps(item, ensure_ascii=False).lower() for item in arch_change)
        and any("x86_64" in json.dumps(item, ensure_ascii=False).lower() for item in arch_change),
        json.dumps(arch_change, ensure_ascii=False)[:300],
    )
    check("diff_separates_unknown", "unknown" in diff_data, str(list(diff_data.keys())))
    if REPORT_REPEAT:
        repeated = import_report(client, REPORT_REPEAT, f"p8-amd-{STAMP}")
        repetition = client.post(f"{API}/projects/{PROJECT_ID}/environment-diffs", json={
            "base_snapshot_id": snap_amd["id"], "target_snapshot_id": repeated["id"],
        }).raise_for_status().json()
        assert repeated["id"] != snap_amd["id"]
        save("repeat-diff.json", {"first": snap_amd["id"], "second": repeated["id"], "comparison": repetition})
        check("same_linux_two_offline_collections", bool(repetition["summary"]))

    log("=== 3) 真实二进制静态分析 ===")
    product = client.post(f"{API}/projects/{PROJECT_ID}/products", json={"name": f"p8-product-{STAMP}", "description": "P8 acceptance"}).json()
    version = client.post(
        f"{API}/projects/{PROJECT_ID}/products/{product['id']}/versions",
        json={"version": "1.0.0", "notes": "P8 acceptance build"},
    ).json()
    art_amd = upload_binary(client, BIN_AMD64, version["id"])
    art_arm = upload_binary(client, BIN_ARM64, version["id"])
    analysis_amd = art_amd.get("analysis") or {}
    analysis_arm = art_arm.get("analysis") or {}
    save("artifacts.json", {"amd64": art_amd, "arm64": art_arm})
    check(
        "artifact_analysis_amd64",
        str(analysis_amd.get("architecture") or "").lower() in {"amd64", "x86_64"},
        str(analysis_amd.get("architecture")),
    )
    check(
        "artifact_analysis_arm64",
        str(analysis_arm.get("architecture") or "").lower() in {"arm64", "aarch64"},
        str(analysis_arm.get("architecture")),
    )

    log("=== 4) 契约发布与三组兼容性判定 ===")

    def make_contract(expected_arch: str, label: str) -> dict:
        created = client.post(
            f"{API}/projects/{PROJECT_ID}/product-versions/{version['id']}/contracts",
            json={
                "rules": [
                    {
                        "id": f"AT-ARCH-{label}",
                        "title": "目标架构必须与契约一致",
                        "fact_key": "cpu.arch",
                        "operator": "eq",
                        "expected": expected_arch,
                        "severity": "blocker",
                        "fidelity": "EXACT",
                        "remediation": "使用对应架构的制品与目标环境",
                    },
                    {
                        "id": "AT-OS",
                        "title": "目标发行版",
                        "fact_key": "os.id",
                        "operator": "eq",
                        "expected": "ubuntu",
                        "severity": "warn",
                        "fidelity": "EXACT",
                    },
                ]
            },
        )
        if created.status_code != 201:
            raise RuntimeError(f"创建契约失败 {created.status_code}: {created.text[:400]}")
        published = client.post(f"{API}/projects/{PROJECT_ID}/contracts/{created.json()['id']}/publish")
        if published.status_code != 200:
            raise RuntimeError(f"发布契约失败 {published.status_code}: {published.text[:400]}")
        return published.json()

    contract_x86 = make_contract("x86_64", "X86")
    contract_arm = make_contract("aarch64", "ARM")

    def run_compat(snapshot_id: int, artifact_id: int, contract_id: int) -> dict:
        resp = client.post(
            f"{API}/projects/{PROJECT_ID}/compatibility-runs",
            json={
                "snapshot_id": snapshot_id,
                "contract_version_id": contract_id,
                "product_version_id": version["id"],
                "artifact_id": artifact_id,
            },
        )
        if resp.status_code != 201:
            raise RuntimeError(f"兼容性分析失败 {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    run_ok = run_compat(snap_amd["id"], art_amd["id"], contract_x86["id"])
    run_block = run_compat(snap_arm["id"], art_amd["id"], contract_x86["id"])
    run_arm_ok = run_compat(snap_arm["id"], art_arm["id"], contract_arm["id"])
    save(
        "compatibility.json",
        {"amd_vs_amd": run_ok, "amd_vs_arm": run_block, "arm_vs_arm": run_arm_ok},
    )
    check("compat_x86_pass", (run_ok.get("summary") or {}).get("conclusion") == "PASS", str((run_ok.get("summary") or {}).get("conclusion")))
    check(
        "compat_amd_on_arm_blocked",
        (run_block.get("summary") or {}).get("conclusion") == "BLOCKED"
        and any(item["rule_id"] == "BUILTIN-ARCH" and item["result"] == "FAIL" for item in run_block.get("items") or []),
        str((run_block.get("summary") or {}).get("conclusion")),
    )
    check("compat_arm_on_arm_pass", (run_arm_ok.get("summary") or {}).get("conclusion") == "PASS", str((run_arm_ok.get("summary") or {}).get("conclusion")))
    if REPORT_REPEAT:
        unknown_key = next(item["fact_key"] for item in amd_detail["facts"] if item["fact_key"] == "os.cgroup_mode")
        # Run a real rule against a fact scoped to a nonexistent application instead of modifying the collected report.
        unknown_contract = client.post(f"{API}/projects/{PROJECT_ID}/product-versions/{version['id']}/contracts", json={"rules": [
            {"id": "AT-UNMEASURED-CONTAINER", "fact_key": unknown_key, "scope": "container", "operator": "eq",
             "expected": "v2", "fidelity": "EXACT", "severity": "blocker"},
        ]}).raise_for_status().json()
        client.post(f"{API}/projects/{PROJECT_ID}/contracts/{unknown_contract['id']}/publish").raise_for_status()
        unknown_run = run_compat(snap_amd["id"], art_amd["id"], unknown_contract["id"])
        save("compatibility-unmeasured.json", unknown_run)
        check("required_unmeasured_fact_rejects_pass", unknown_run["summary"]["conclusion"] == "UNVERIFIED")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P8",
        "scope": "AT-01 / AT-02 / AT-03（真实报告与真实 ELF）",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "inputs": {
            "reports": [str(REPORT_AMD64.relative_to(ROOT)), str(REPORT_ARM64.relative_to(ROOT))],
            "binaries": [str(BIN_AMD64.relative_to(ROOT)), str(BIN_ARM64.relative_to(ROOT))],
        },
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P8 核心验收完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
