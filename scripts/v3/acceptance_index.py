"""读取 docs/v3/ACCEPTANCE.json 并给出 E01–E30 与 G1/G2/G3 汇总。

退出码：0=当前声明范围内全部 PASS；1=存在 FAIL；2=存在未完成/BLOCKED/TODO。不得过滤失败项。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "docs" / "v3" / "ACCEPTANCE.json"
REQUIRED = {"id", "status", "scope", "steps", "evidence", "blockers", "cleanup"}
STATUSES = {"PASS", "FAIL", "IN_PROGRESS", "BLOCKED", "TODO"}


def main() -> int:
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    items = data.get("items") or []
    expected = [f"E{i:02d}" for i in range(1, 31)]
    ids = [item.get("id") for item in items]
    missing = [code for code in expected if code not in ids]
    schema_errors = []
    for item in items:
        absent = REQUIRED - set(item)
        if absent:
            schema_errors.append(f"{item.get('id')} 缺少字段 {sorted(absent)}")
        if item.get("status") not in STATUSES:
            schema_errors.append(f"{item.get('id')} 状态非法 {item.get('status')}")
    counts: dict[str, int] = {}
    for item in items:
        counts[item.get("status", "UNKNOWN")] = counts.get(item.get("status", "UNKNOWN"), 0) + 1
    print("E 项状态统计:", json.dumps(counts, ensure_ascii=False, sort_keys=True))
    for item in items:
        blocker = (" · " + "；".join(item.get("blockers") or [])[:120]) if item.get("blockers") else ""
        print(f"  {item['id']} {item['status']:12s} {item.get('scope', ''):18s} {item.get('title', '')}{blocker}")
    for gate, value in (data.get("gates") or {}).items():
        print(f"{gate}: {value.get('status')} · {value.get('summary', '')}")
    if missing:
        print("缺少条目:", missing)
    for error in schema_errors:
        print("Schema 错误:", error)
    if counts.get("FAIL"):
        return 1
    if missing or schema_errors or any(counts.get(key) for key in ("IN_PROGRESS", "BLOCKED", "TODO")):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
