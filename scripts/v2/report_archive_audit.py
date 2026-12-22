"""Read the real report archives and verify their recorded content and file hashes."""

import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("VVP_V2_BASE", "http://127.0.0.1:8088")
EVIDENCE = Path(os.environ.get("VVP_V2_EVIDENCE", ROOT / "artifacts/v2/test-evidence"))
PROJECT = int(os.environ.get("VVP_V2_READ_PROJECT", "1"))


def list_archives(client, scope):
    rows = []
    page_number = 1
    while True:
        page = client.get(f"{scope}/reports", params={"page": page_number, "page_size": 100}).raise_for_status().json()
        rows.extend(page["items"])
        if len(rows) >= page["total"]:
            assert len({row["id"] for row in rows}) == page["total"], "The report list changed during the audit"
            return rows
        assert page["items"], "The report list changed during the audit"
        page_number += 1


def audit_report(client, scope, summary):
    endpoint = f"{scope}/reports/{summary['id']}"
    report = client.get(endpoint).raise_for_status().json()
    body = report["content"]
    source = {key: value for key, value in body.items() if key != "content_hash"}
    content_digest = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    grant = client.post(f"{scope}/read-tickets", json={"purpose": "report.download", "object_id": report["id"]})
    ticket = grant.raise_for_status().json()["ticket"]
    with client.stream("GET", endpoint + "/download", headers={"X-VVP-Read-Ticket": ticket}) as received:
        received.raise_for_status()
        archive_digest = hashlib.sha256()
        for data in received.iter_bytes():
            archive_digest.update(data)
    downloaded_digest = archive_digest.hexdigest()
    stages = [row["result"] for row in body.get("conclusions", [])]
    coverage = body.get("acceptance_coverage") or {}
    proof = {
        "five_stages_pass_in_scope": stages == ["PASS", "VERIFIED", "SUCCEEDED", "PASS", "PASS"],
        "signed_and_covered": bool(body.get("acceptance_signed_at") and body.get("checklist")
                                   and not coverage.get("missing") and not coverage.get("blocked") and not coverage.get("failed")),
        "customer_snapshot": bool(body.get("environment", {}).get("客户报告哈希")),
        "guest_snapshot": bool(body.get("environment", {}).get("部署前 Guest 快照哈希")),
        "artifact_digest": bool(body.get("product", {}).get("制品 SHA-256")),
    }
    return {
        "id": report["id"], "run": report["deployment_run_id"], "version": report["version"],
        "verdict": report["verdict"], "downloaded_sha256": downloaded_digest,
        "file_hash_matches": downloaded_digest == report["sha256"],
        "content_hash_matches": body.get("content_hash") == content_digest,
        "list_detail_verdict_matches": summary["verdict"] == report["verdict"] == body.get("verdict"),
        "evidence_fields": proof, "stages": stages,
    }


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    scope = f"projects/{PROJECT}"
    with httpx.Client(base_url=f"{BASE}/api/v1/", trust_env=False, timeout=30) as client:
        login = client.post("auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
        client.headers["Authorization"] = "Bearer " + login.raise_for_status().json()["access_token"]
        reports = [audit_report(client, scope, row) for row in list_archives(client, scope)]
    assert reports, "Choose a project that contains real archived reports"
    unresolved = [row["id"] for row in reports if row["verdict"] == "PASS_IN_SCOPE" and not all(row["evidence_fields"].values())]
    bad_digests = [row["id"] for row in reports
                   if not (row["file_hash_matches"] and row["content_hash_matches"] and row["list_detail_verdict_matches"])]
    result = {"status": "PASS" if not (unresolved or bad_digests) else "INCOMPLETE", "project": PROJECT, "count": len(reports),
              "verdicts": dict(Counter(row["verdict"] for row in reports)), "pass_missing_evidence": unresolved,
              "digest_or_verdict_mismatches": bad_digests, "reports": reports}
    (EVIDENCE / "report-live-archive-audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"{result['status']} {len(reports)} archived reports and their published verdicts")
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
