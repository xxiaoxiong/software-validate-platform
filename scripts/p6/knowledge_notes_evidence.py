"""P6-12 常见问题与修复方案实机证据：创建、标签/关键字检索、报告关联、审计。

用真实报告（verdict=INCOMPLETE）创建一条记录，验证：
  1) 记录与报告/部署运行真实关联；
  2) 结构化标签精确检索；
  3) 关键字全文检索；
  4) 按报告 id 反查；
  5) 更新修复方案后检索结果同步变化；
  6) 审计日志记录 knowledge.create。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p6\\knowledge_notes_evidence.py [证据目录]
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p6-12-knowledge")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
CHECKS: dict[str, bool] = {}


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


def main() -> int:
    log(f"P6-12 开始，证据目录={EVID}")
    client = httpx.Client(timeout=60)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    reports = client.get(f"{API}/projects/{PROJECT_ID}/reports", params={"page_size": 100}).json()["items"]
    target = next((item for item in reports if item["verdict"] == "INCOMPLETE"), None)
    if target is None:
        raise RuntimeError("未找到 INCOMPLETE 的真实报告，无法建立报告关联")
    detail = client.get(f"{API}/projects/{PROJECT_ID}/reports/{target['id']}").json()
    run_id = detail.get("deployment_run_id") or target.get("deployment_run_id")
    log(f"关联真实报告 id={target['id']} verdict={detail['verdict']} run={run_id}")

    created = client.post(
        f"{API}/projects/{PROJECT_ID}/knowledge-notes",
        json={
            "title": "未提交人工验收导致报告 INCOMPLETE",
            "symptom": "报告 verdict=INCOMPLETE，部署与自动检查均已完成",
            "cause": "真实业务方尚未提交人工验收记录",
            "remediation": "由业务方在验收页提交检查项与结论后重新生成报告",
            "tags": ["acceptance", "incomplete", "report"],
            "report_id": target["id"],
            "deployment_run_id": run_id,
        },
    )
    if created.status_code != 201:
        raise RuntimeError(f"创建记录失败 {created.status_code}: {created.text[:300]}")
    note = created.json()
    save("note-created.json", note)
    check(
        "note_created_and_linked",
        int(note.get("report_id") or 0) == int(target["id"]) and note.get("report_verdict") == "INCOMPLETE",
        f"id={note['id']} report={note.get('report_id')}/{note.get('report_verdict')} run={note.get('deployment_run_id')}",
    )

    by_tag = client.get(f"{API}/projects/{PROJECT_ID}/knowledge-notes", params={"tag": "acceptance"}).json()
    save("search-by-tag.json", by_tag)
    check("tag_search", any(item["id"] == note["id"] for item in by_tag["items"]), f"total={by_tag['total']}")

    by_text = client.get(
        f"{API}/projects/{PROJECT_ID}/knowledge-notes", params={"q": "业务方尚未提交"}
    ).json()
    save("search-by-text.json", by_text)
    check("text_search", [item["id"] for item in by_text["items"]] == [note["id"]], f"total={by_text['total']}")

    by_report = client.get(
        f"{API}/projects/{PROJECT_ID}/knowledge-notes", params={"report_id": target["id"]}
    ).json()
    save("search-by-report.json", by_report)
    check("report_link_search", any(item["id"] == note["id"] for item in by_report["items"]), f"total={by_report['total']}")

    updated = client.patch(
        f"{API}/projects/{PROJECT_ID}/knowledge-notes/{note['id']}",
        json={"remediation": "业务方完成人工验收并给出结论后，重新生成报告并复核 verdict"},
    )
    check(
        "update_remediation",
        updated.status_code == 200 and "复核 verdict" in updated.json()["remediation"],
        updated.text[:120],
    )
    refreshed = client.get(
        f"{API}/projects/{PROJECT_ID}/knowledge-notes", params={"q": "复核 verdict"}
    ).json()
    check("update_visible_in_search", len(refreshed["items"]) == 1, f"total={refreshed['total']}")

    audit = client.get(f"{API}/projects/{PROJECT_ID}/audit-logs", params={"page_size": 50}).json()
    items = audit.get("items") if isinstance(audit, dict) else audit
    save("audit-logs.json", audit)
    actions = {item.get("action") for item in items or []}
    check("audit_recorded", "knowledge.create" in actions, f"actions={sorted(a for a in actions if a)}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P6-12",
        "scope": "常见问题与修复方案：标签/检索/报告关联/审计",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note_id": note["id"],
        "report_id": target["id"],
        "deployment_run_id": run_id,
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P6-12 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
