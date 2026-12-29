#!/usr/bin/env python3
"""V4 任务与验收状态/证据追踪工具（如实记录，不用历史 PASS 冒充本次实测）。

用法：
  python scripts/ci/update_v4_status.py --init            # 从只读原始任务书初始化 tasks.md / acceptance.md / acceptance.json
  python scripts/ci/update_v4_status.py --set A01,A02 --status PASS --evidence artifacts/v4/.../manifest.json --note "pytest ..."
  python scripts/ci/update_v4_status.py --scenario D12 --status PASS --mode UNIT --evidence artifacts/v4/.../manifest.json
  python scripts/ci/update_v4_status.py --summary         # 打印统计与证据新鲜度，未完成时退出码 2，FAIL 为 1
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_TASKBOOK_NAME = "software-validate-platform_V4.1产品体验_AI工程化_代码治理与审计诊断改造任务书.md"
TASKBOOK = next(
    (p for p in (ROOT / "docs" / _TASKBOOK_NAME, ROOT / "docs" / "history" / _TASKBOOK_NAME) if p.is_file()),
    ROOT / "docs" / _TASKBOOK_NAME,
)
FEATURE_DIR = ROOT / "specs" / "features" / "V4"
TASKS_MD = FEATURE_DIR / "tasks.md"
ACCEPT_MD = FEATURE_DIR / "acceptance.md"
ACCEPT_JSON = FEATURE_DIR / "acceptance.json"
TASK_STATUSES = {"TODO", "IN_PROGRESS", "PASS", "FAIL", "BLOCKED"}
SCENARIO_STATUSES = {"NOT_RUN", "PASS", "FAIL", "BLOCKED", "STALE", "IN_PROGRESS"}
MODES = {"REAL_KVM", "REAL_ARTIFACT", "SIMULATED", "UNIT", "L1_POSTGRES", "L2_BROWSER_SIMULATED", "MANUAL_USER", "MIXED"}
EXPECTED_TASK_PREFIXES = [("A", 12), ("B", 16), ("C", 14), ("CG", 12), ("G", 22)]


def git_info() -> tuple[str, bool]:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    porcelain = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return sha, bool(porcelain.strip())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def expected_task_ids() -> list[str]:
    return [f"{prefix}{i:02d}" for prefix, count in EXPECTED_TASK_PREFIXES for i in range(1, count + 1)]


def parse_taskbook() -> tuple[dict[str, tuple[str, str]], list[dict]]:
    text = TASKBOOK.read_text(encoding="utf-8")
    tasks: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        m = re.match(r"^- \[ \] ((?:CG|[ABCDEGF])\d{2})\s*(?:P[012]\s*)?[：:]?\s*(.+)$", line.strip())
        if m:
            tid = m.group(1)
            raw_title = m.group(2).strip()
            prio_match = re.search(r"^(P[012])：", raw_title)
            prio = prio_match.group(1) if prio_match else ("P0" if "P0" in line.split("：")[0] else "P1")
            if prio_match:
                raw_title = raw_title[prio_match.end():].strip()
            tasks[tid] = (prio, raw_title)
    scenarios: list[dict] = []
    in_matrix = False
    for line in text.splitlines():
        if line.startswith("### D. 真实流程"):
            in_matrix = True
            continue
        if in_matrix and line.startswith("### E."):
            break
        m = re.match(r"^\| (D\d{2}) \| (.+?) \| (.+?) \|$", line.strip())
        if m and in_matrix:
            scenarios.append({"id": m.group(1), "scenario": m.group(2).strip(), "expected": m.group(3).strip()})
    return tasks, scenarios


def evidence_records(rel_paths: list[str]) -> list[dict]:
    out = []
    for rel in rel_paths:
        p = (ROOT / rel).resolve()
        if not p.is_relative_to(ROOT) or not p.is_file():
            raise SystemExit(f"证据文件不存在或越界: {rel}")
        out.append({"path": rel.replace("\\", "/"), "sha256": sha256_file(p), "size_bytes": p.stat().st_size})
    return out


def init_files() -> None:
    tasks, scenarios = parse_taskbook()
    missing = [tid for tid in expected_task_ids() if tid not in tasks]
    if missing:
        raise SystemExit(f"任务书解析缺少编号: {missing}")
    FEATURE_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        "# V4 实施任务状态追踪",
        "",
        "> 本文件由 `scripts/ci/update_v4_status.py` 维护状态与证据索引。`PASS` 必须附存在且 SHA256 匹配的真实证据；不得手填 PASS 冒充测试。",
        "> 状态语义：`TODO` 未开始；`IN_PROGRESS` 进行中；`PASS` 有本次实测证据；`FAIL` 实测失败；`BLOCKED` 缺真实外部资源/权限（列阻断原因）。P2（C14/G22）默认不阻塞 R1/R2。",
        "",
        "| 编号 | 优先级 | 状态 | 任务摘要 | 证据（路径 · SHA256 前12位） | 测试 commit | 备注 / 阻断原因 |",
        "|---|---|---|---|---|---|---|",
    ]
    for tid in expected_task_ids():
        prio, title = tasks[tid]
        short = title.replace("|", "\\|")
        lines.append(f"| {tid} | {prio} | TODO | {short} | — | — | — |")
    TASKS_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    md_lines = [
        "# V4 D01–D45 验收场景追踪",
        "",
        "> 状态由 `scripts/ci/update_v4_status.py` 根据实际测试证据更新。`STALE` 表示证据所绑定代码/fixture 哈希或文件哈希已变化。历史 V3 PASS 不计入本表。",
        "",
        "| ID | 状态 | 模式 | 场景 | 可接受结果 | 证据 | 失败/阻断/说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    data = {
        "schema_version": "1.0",
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "baseline_taskbook_sha256": sha256_file(TASKBOOK),
        "gates": {"R1": "IN_PROGRESS", "R2": "NOT_RUN", "R3": "BLOCKED"},
        "items": [],
    }
    for item in scenarios:
        md_lines.append(f"| {item['id']} | NOT_RUN |  | {item['scenario'].replace('|', chr(92) + '|')} | {item['expected'].replace('|', chr(92) + '|')} | — | — |")
        data["items"].append({
            "id": item["id"], "status": "NOT_RUN", "mode": "", "scenario": item["scenario"],
            "expected": item["expected"], "evidence": [], "commit": "", "dirty": None,
            "reason": "尚未在本轮执行实测", "updated_at": data["updated_at"], "p0_events_covered": None,
        })
    ACCEPT_MD.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    ACCEPT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"initialized {len(expected_task_ids())} tasks and {len(scenarios)} scenarios")


def update_tasks(ids: list[str], status: str, evidence: list[str], note: str) -> None:
    if status not in TASK_STATUSES:
        raise SystemExit(f"非法任务状态 {status}")
    if status == "PASS" and not evidence:
        raise SystemExit("标记 PASS 必须提供 --evidence 证据文件")
    records = evidence_records(evidence)
    sha, dirty = git_info()
    lines = TASKS_MD.read_text(encoding="utf-8").splitlines()
    found = set()
    ev_text = "<br>".join(f"{r['path']} · `{r['sha256'][:12]}`" for r in records) or "—"
    commit_text = f"`{sha[:12]}`{' (dirty)' if dirty else ''}" if status in {"PASS", "FAIL"} else "—"
    for idx, line in enumerate(lines):
        m = re.match(r"^\| ((?:CG|[ABCDEGF])\d{2}) \| ([^|]+) \| ([^|]+) \| (.+) \|", line)
        if m and m.group(1) in ids:
            tid = m.group(1)
            found.add(tid)
            cells = [c.strip() for c in line.split("|")[1:-1]]
            cells[2] = status
            cells[4] = ev_text
            cells[5] = commit_text
            cells[6] = (note or cells[6]).replace("|", "\\|")
            lines[idx] = "| " + " | ".join(cells) + " |"
    missing = set(ids) - found
    if missing:
        raise SystemExit(f"未找到任务编号: {sorted(missing)}")
    TASKS_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"updated tasks {sorted(ids)} -> {status}")


def update_scenario(sid: str, status: str, mode: str, evidence: list[str], note: str) -> None:
    if status not in SCENARIO_STATUSES:
        raise SystemExit(f"非法场景状态 {status}")
    if status == "PASS" and not evidence:
        raise SystemExit("场景标记 PASS 必须提供 --evidence")
    if status == "PASS" and not mode:
        raise SystemExit("场景标记 PASS 必须指定 --mode")
    if status == "BLOCKED" and not note:
        raise SystemExit("BLOCKED 必须在 --note 写明资源阻断原因与补测前提")
    records = evidence_records(evidence)
    sha, dirty = git_info()
    data = json.loads(ACCEPT_JSON.read_text(encoding="utf-8"))
    item = next((row for row in data["items"] if row["id"] == sid), None)
    if item is None:
        raise SystemExit(f"未知场景 {sid}")
    item.update({
        "status": status, "mode": mode or item.get("mode", ""), "evidence": records,
        "commit": sha if status in {"PASS", "FAIL", "STALE"} else item.get("commit", ""),
        "dirty": dirty if status in {"PASS", "FAIL", "STALE"} else item.get("dirty"),
        "reason": note, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    })
    if status == "PASS" and mode in {"MANUAL_USER", "MIXED"}:
        pass  # 真人模式由对应实测记录证明
    # 证据文件被修改立即在读取时判 STALE（由 verify_staleness 处理）
    data["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    ACCEPT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rebuild_acceptance_md(data)
    print(f"updated scenario {sid} -> {status}")


def rebuild_acceptance_md(data: dict) -> None:
    lines = [
        "# V4 D01–D45 验收场景追踪",
        "",
        f"> 最近更新（UTC）：{data['updated_at']}。由 `scripts/ci/update_v4_status.py` 生成。`STALE` 表示证据文件哈希变化。",
        "",
        "| ID | 状态 | 模式 | 场景 | 证据 | 实测 commit | 失败/阻断/说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    for it in data["items"]:
        ev = "<br>".join(f"{e['path']} · `{e['sha256'][:12]}`" for e in it.get("evidence", [])) or "—"
        cm = f"`{it['commit'][:12]}`" if it.get("commit") else "—"
        reason = (it.get("reason") or "—").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {it['id']} | {it['status']} | {it.get('mode') or '—'} | {it['scenario'].replace('|', chr(92) + '|')} | {ev} | {cm} | {reason} |")
    ACCEPT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify_and_summarize() -> int:
    data = json.loads(ACCEPT_JSON.read_text(encoding="utf-8"))
    stale_changed = False
    for it in data["items"]:
        if it["status"] == "PASS":
            for rec in it.get("evidence", []):
                p = ROOT / rec["path"]
                if not p.is_file() or sha256_file(p) != rec["sha256"]:
                    it["status"] = "STALE"
                    it["reason"] = f"证据文件缺失或哈希变化: {rec['path']}"
                    stale_changed = True
                    break
    if stale_changed:
        ACCEPT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rebuild_acceptance_md(data)
    counts: dict[str, int] = {}
    for it in data["items"]:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    print("V4 scenarios:", json.dumps(counts, ensure_ascii=False, sort_keys=True))
    for it in data["items"]:
        if it["status"] != "PASS":
            print(f"  {it['id']} {it['status']:10s} {it.get('reason', '')[:120]}")
    # tasks.md 状态统计
    tcounts: dict[str, int] = {}
    for line in TASKS_MD.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\| ((?:CG|[ABCDEGF])\d{2}) \| [^|]+ \| ([^|]+) \|", line)
        if m:
            st = m.group(2).strip()
            tcounts[st] = tcounts.get(st, 0) + 1
    print("V4 tasks:", json.dumps(tcounts, ensure_ascii=False, sort_keys=True))
    if counts.get("FAIL") or tcounts.get("FAIL"):
        return 1
    if counts.get("BLOCKED") or counts.get("NOT_RUN") or counts.get("STALE") or counts.get("IN_PROGRESS") or tcounts.get("TODO") or tcounts.get("IN_PROGRESS"):
        return 2
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--set", dest="task_ids", default="")
    ap.add_argument("--scenario", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--mode", default="")
    ap.add_argument("--evidence", action="append", default=[])
    ap.add_argument("--note", default="")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    if args.init:
        init_files()
        return 0
    if args.task_ids:
        ids = [x.strip() for x in args.task_ids.split(",") if x.strip()]
        update_tasks(ids, args.status, args.evidence, args.note)
        return 0
    if args.scenario:
        update_scenario(args.scenario, args.status, args.mode, args.evidence, args.note)
        return 0
    if args.summary:
        return verify_and_summarize()
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
