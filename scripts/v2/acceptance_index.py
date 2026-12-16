"""Generate the V2 acceptance index and retain traceability to historical V1 results."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRESS = ROOT / "docs/v2/PROGRESS.md"
OUT = ROOT / "artifacts/v2/acceptance-index.json"
V1 = ROOT / "artifacts/test-evidence/p8-acceptance/acceptance-index.json"
ROW = re.compile(r"^\|(V2-\d{2})\|([A-Z_]+)\|([^|]+)\|([^|]+)\|$", re.MULTILINE)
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


def read_v2():
    items = []
    for item, status, detail, links in ROW.findall(PROGRESS.read_text(encoding="utf8")):
        if status not in STATUSES:
            raise ValueError(f"Unknown acceptance status for {item}")
        evidence = [file_reference((PROGRESS.parent / path).resolve()) for path in LINK.findall(links)]
        if status == "PASS" and (not evidence or not all(ref["present"] for ref in evidence)):
            status = "FAIL"
            detail += "；索引未找到通过所需的证据文件"
        items.append({"id": item, "status": status, "detail": detail, "evidence": evidence})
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
        items.append({"id": item, "title": history.get("title"), "v2_full_regression_status": "IN_PROGRESS",
                      "v1_status": history.get("status"), "v1_evidence": historical_evidence})
    return items


def main():
    v2 = read_v2()
    v1 = read_v1()
    report = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
              "ledger": file_reference(PROGRESS), "v2": v2, "v1_regression": v1,
              "summary": {status: sum(row["status"] == status for row in v2) for status in sorted(STATUSES)}}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(report["summary"], ensure_ascii=False))
    if any(row["status"] == "FAIL" for row in v2):
        return 1
    return 0 if all(row["status"] == "PASS" for row in v2) and all(
        row["v2_full_regression_status"] == "PASS" for row in v1) else 2


if __name__ == "__main__":
    raise SystemExit(main())
