"""P8 验收补充取证（AT-03 关键事实缺失、AT-10 验收门禁、AT-11 报告/模板/重复验证）。

真实输入与真实 API，不使用模拟数据：
  1) 关键事实缺失：基于真实报告删除 cpu.arch 后导入，兼容性结论必须为 UNVERIFIED；
  2) 未人工验收：真实报告 verdict 必须为 INCOMPLETE，人工验收阶段为 INCOMPLETE；
  3) 报告下载：真实下载 HTML，SHA-256 与数据库记录一致，且包含差异/限制/人工验收章节；
  4) 环境模板：复制真实模板生成新版本，用它重建新 Guest 并核对 os/IP/模板版本，随后删除；
  5) 重复验证：同一快照与契约重跑兼容性，结论与规则结果完全一致。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p8\\acceptance_extras.py [证据目录]
"""
from __future__ import annotations

import copy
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
TEMPLATE_ID = int(os.environ.get("VVP_TEMPLATE_ID", "2"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("VVP_ADMIN_PASSWORD", "Admin@Vvp2026")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p8-acceptance")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
REPORT_AMD64 = ROOT / "artifacts/test-evidence/p0-collector/report-amd64.json"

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


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        resp = client.get(f"{API}/jobs/{job_id}")
        if resp.status_code == 200:
            job = resp.json()
            if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
                return job
        time.sleep(2)
    return job


def main() -> int:
    log(f"P8 补充验收开始，证据目录={EVID}")
    if not REPORT_AMD64.exists():
        raise RuntimeError(f"缺少真实报告: {REPORT_AMD64}")
    client = login()

    log("=== 1) 关键事实缺失 → UNVERIFIED ===")
    report = json.loads(REPORT_AMD64.read_text(encoding="utf-8"))
    stripped = copy.deepcopy(report)
    stripped["report_id"] = f"{report['report_id'][:60]}-missing-arch-{STAMP}"
    before = len(stripped["facts"])
    stripped["facts"] = [f for f in stripped["facts"] if f.get("fact_key") != "cpu.arch"]
    tmp_path = ROOT / "artifacts/tmp/p8-report-missing-arch.json"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path.write_text(json.dumps(stripped, ensure_ascii=False), encoding="utf-8")
    payload = tmp_path.read_bytes()
    imported = client.post(
        f"{API}/projects/{PROJECT_ID}/environment-reports/import",
        files={"file": (tmp_path.name, payload, "application/json")},
        data={"host_alias": f"p8-missing-arch-{STAMP}"},
    )
    if imported.status_code not in {200, 201}:
        raise RuntimeError(f"导入缺字段报告失败 {imported.status_code}: {imported.text[:500]}")
    missing_snapshot = imported.json()

    core = json.loads((EVID / "compatibility.json").read_text(encoding="utf-8"))
    artifact_amd = int(core["amd_vs_amd"]["artifact_id"])
    product_version = int(core["amd_vs_amd"]["product_version_id"])
    contract_x86 = int(core["amd_vs_amd"]["contract_version_id"])
    amd_snapshot = int(core["amd_vs_amd"]["snapshot_id"])

    missing_run = client.post(
        f"{API}/projects/{PROJECT_ID}/compatibility-runs",
        json={
            "snapshot_id": missing_snapshot["id"],
            "contract_version_id": contract_x86,
            "product_version_id": product_version,
            "artifact_id": artifact_amd,
        },
    )
    if missing_run.status_code != 201:
        raise RuntimeError(f"缺失事实兼容性分析失败 {missing_run.status_code}: {missing_run.text[:500]}")
    missing_data = missing_run.json()
    missing_arch_item = next((i for i in missing_data.get("items") or [] if i["rule_id"] == "BUILTIN-ARCH"), {})
    conclusion = (missing_data.get("summary") or {}).get("conclusion")
    save(
        "missing-fact.json",
        {
            "report": str(tmp_path.relative_to(ROOT)),
            "facts_before": before,
            "facts_after": len(stripped["facts"]),
            "snapshot": missing_snapshot,
            "run": {
                "id": missing_data.get("id"),
                "conclusion": conclusion,
                "summary": missing_data.get("summary"),
                "builtin_arch": missing_arch_item,
                "contract_item": next(
                    (i for i in missing_data.get("items") or [] if i["rule_id"] == "AT-ARCH-X86"), {}
                ),
            },
        },
    )
    check("missing_fact_snapshot_imported", missing_snapshot.get("id") != amd_snapshot, f"id={missing_snapshot.get('id')}")
    check(
        "missing_fact_conclusion_unverified",
        conclusion == "UNVERIFIED" and missing_arch_item.get("result") == "UNVERIFIED",
        f"conclusion={conclusion} builtin={missing_arch_item.get('result')}",
    )

    log("=== 2) 报告与人工验收门禁 ===")
    reports = client.get(f"{API}/projects/{PROJECT_ID}/reports", params={"page": 1, "page_size": 100}).json()
    candidates = [item for item in reports.get("items") or [] if item.get("verdict") == "INCOMPLETE"]
    if not candidates:
        raise RuntimeError("未找到 INCOMPLETE 报告，无法验证人工验收门禁")
    target_report = candidates[0]
    report_detail = client.get(f"{API}/projects/{PROJECT_ID}/reports/{target_report['id']}").json()
    content = report_detail.get("content") or {}
    stages = {item.get("stage"): item.get("result") for item in content.get("conclusions") or []}
    save(
        "report-detail.json",
        {
            "listing": reports.get("items"),
            "report_id": report_detail.get("id"),
            "verdict": report_detail.get("verdict"),
            "sha256": report_detail.get("sha256"),
            "stages": stages,
            "content_keys": sorted(content.keys()),
        },
    )
    check(
        "report_incomplete_without_acceptance",
        report_detail.get("verdict") == "INCOMPLETE" and stages.get("人工验收") == "INCOMPLETE",
        f"verdict={report_detail.get('verdict')} acceptance={stages.get('人工验收')}",
    )

    log("=== 3) 报告下载与内容引用 ===")
    download = client.get(f"{API}/projects/{PROJECT_ID}/reports/{target_report['id']}/download")
    body = download.content
    digest = hashlib.sha256(body).hexdigest()
    html = body.decode("utf-8", errors="replace")
    save("report-download.html", html)
    save(
        "report-download.json",
        {
            "report_id": target_report["id"],
            "status": download.status_code,
            "bytes": len(body),
            "sha256": digest,
            "catalog_sha256": report_detail.get("sha256"),
            "filename": download.headers.get("content-disposition"),
        },
    )
    check(
        "report_download_matches_catalog",
        download.status_code == 200 and digest == report_detail.get("sha256"),
        f"{digest} vs {report_detail.get('sha256')}",
    )
    sections = ["复现差异", "人工验收", "未验证范围与建议"]
    check("report_contains_references_limits", all(name in html for name in sections), str([n for n in sections if n in html]))

    log("=== 4) 环境模板复制并重建新 Guest ===")
    duplicated = client.post(
        f"{API}/projects/{PROJECT_ID}/sandbox-templates/{TEMPLATE_ID}/duplicate",
        params={"name": f"p8-tpl-{STAMP}"},
    )
    if duplicated.status_code != 201:
        raise RuntimeError(f"复制模板失败 {duplicated.status_code}: {duplicated.text[:400]}")
    template = duplicated.json()
    created = client.post(
        f"{API}/projects/{PROJECT_ID}/sandboxes",
        json={"name": f"p8-rebuild-{STAMP}", "template_id": int(template["id"]), "ttl_hours": 1},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"按新模板创建沙箱失败 {created.status_code}: {created.text[:500]}")
    created_payload = created.json()
    rebuilt_id = int(created_payload["sandbox"]["id"])
    rebuild_job = wait_job(client, int(created_payload["job_id"]))
    detail = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{rebuilt_id}").json()
    save(
        "template-rebuild.json",
        {
            "source_template_id": TEMPLATE_ID,
            "new_template": template,
            "sandbox_id": rebuilt_id,
            "job": {"status": rebuild_job.get("status"), "error": rebuild_job.get("error")},
            "sandbox": {
                k: detail.get(k)
                for k in ("id", "name", "state", "template_id", "os_description", "ip_address", "cpu_config", "created_at")
            },
        },
    )
    check(
        "template_version_incremented",
        int(template.get("version") or 0) >= 2 and int(template["id"]) != TEMPLATE_ID,
        f"id={template.get('id')} version={template.get('version')}",
    )
    check(
        "rebuilt_guest_from_new_template",
        rebuild_job.get("status") == "SUCCEEDED"
        and detail.get("state") == "RUNNING"
        and int(detail.get("template_id") or 0) == int(template["id"])
        and bool(detail.get("ip_address")),
        f"state={detail.get('state')} template={detail.get('template_id')} ip={detail.get('ip_address')}",
    )

    log("=== 5) 重复验证一致性 ===")
    repeat = client.post(
        f"{API}/projects/{PROJECT_ID}/compatibility-runs",
        json={
            "snapshot_id": amd_snapshot,
            "contract_version_id": contract_x86,
            "product_version_id": product_version,
            "artifact_id": artifact_amd,
        },
    )
    if repeat.status_code != 201:
        raise RuntimeError(f"重复兼容性分析失败 {repeat.status_code}: {repeat.text[:400]}")
    repeat_data = repeat.json()
    first = core["amd_vs_amd"]
    first_items = [(i["rule_id"], i["result"]) for i in first.get("items") or []]
    repeat_items = [(i["rule_id"], i["result"]) for i in repeat_data.get("items") or []]
    save(
        "repeat-validation.json",
        {
            "first": {"id": first.get("id"), "conclusion": (first.get("summary") or {}).get("conclusion"), "items": first_items},
            "repeat": {
                "id": repeat_data.get("id"),
                "conclusion": (repeat_data.get("summary") or {}).get("conclusion"),
                "items": repeat_items,
            },
        },
    )
    check(
        "repeat_validation_consistent",
        (repeat_data.get("summary") or {}).get("conclusion") == (first.get("summary") or {}).get("conclusion")
        and repeat_items == first_items,
        f"{(first.get('summary') or {}).get('conclusion')} vs {(repeat_data.get('summary') or {}).get('conclusion')}",
    )

    log("=== 清理重建沙箱 ===")
    deleted = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{rebuilt_id}")
    if deleted.status_code in {200, 202}:
        wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P8",
        "scope": "AT-03 关键事实缺失 / AT-10 人工验收门禁 / AT-11 报告与模板重建与重复验证",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    FINDINGS.append(
        "AT-10 的人工验收记录来自真实业务方，本轮未提供：报告 verdict 固定为 INCOMPLETE，平台不会把自动检查通过当成业务验收。"
    )
    save("extras-result.json", result)
    log(f"P8 补充验收完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
