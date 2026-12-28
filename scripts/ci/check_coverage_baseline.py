#!/usr/bin/env python3
"""C08 覆盖率基线防退化门禁：读取 coverage.py JSON 报告，按关键模块与总体下限比较。

纪律：
- 不以单一全局百分比替代关键路径门禁：`modules` 中每个关键模块单独设行覆盖率下限，缺失即失败。
- 只在显式传入 `--write-baseline` 时才更新基线文件；CI 默认纯只读校验。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import sys


def line_percent(entry: dict) -> float:
    summary = entry.get("summary", {})
    covered = summary.get("covered_lines")
    missing = summary.get("missing_lines")
    if isinstance(covered, int) and isinstance(missing, int) and (covered + missing) > 0:
        return round(covered * 100.0 / (covered + missing), 4)
    return float(summary.get("percent_covered", 0.0))


def normalize_key(path: str) -> str:
    p = path.replace("\\", "/")
    if "app/" in p:
        return "app/" + p.split("app/", 1)[1]
    return p.lstrip("./")


def check_coverage(coverage: dict, baseline: dict, extra_required: list[str] | None = None) -> dict:
    files_map: dict[str, dict] = {}
    for raw_k, entry in (coverage.get("files") or {}).items():
        files_map[normalize_key(raw_k)] = entry
    failures: list[dict] = []
    module_results: list[dict] = []

    modules = baseline.get("modules", {})
    for mod_key, spec in sorted(modules.items()):
        min_pct = float(spec.get("line_coverage_min_percent", spec) if isinstance(spec, dict) else spec)
        entry = files_map.get(mod_key)
        if entry is None:
            failures.append({"code": "MODULE_MISSING_FROM_COVERAGE", "module": mod_key, "detail": "关键模块未出现在 coverage 报告中（可能被删除、改名或漏测）"})
            continue
        pct = line_percent(entry)
        module_results.append({"module": mod_key, "actual_percent": round(pct, 2), "min_percent": min_pct})
        if pct + 1e-9 < min_pct:
            failures.append({"code": "MODULE_COVERAGE_REGRESSION", "module": mod_key, "actual": round(pct, 2), "min": min_pct})

    for req in extra_required or []:
        if "=" in req:
            mod_key, pct_s = req.split("=", 1)
            min_pct = float(pct_s)
        else:
            mod_key, min_pct = req, 0.0
        mod_key = normalize_key(mod_key)
        entry = files_map.get(mod_key)
        if entry is None:
            failures.append({"code": "REQUIRED_MODULE_MISSING", "module": mod_key})
        elif line_percent(entry) + 1e-9 < min_pct:
            failures.append({"code": "REQUIRED_MODULE_COVERAGE_LOW", "module": mod_key, "actual": round(line_percent(entry), 2), "min": min_pct})

    totals = coverage.get("totals") or {}
    cov_lines = totals.get("covered_lines", 0)
    miss_lines = totals.get("missing_lines", 0)
    total_pct = (cov_lines * 100.0 / (cov_lines + miss_lines)) if (cov_lines + miss_lines) else 0.0
    total_min = baseline.get("total_line_coverage_min_percent")
    if total_min is not None and total_pct + 1e-9 < float(total_min):
        failures.append({"code": "TOTAL_COVERAGE_REGRESSION", "actual": round(total_pct, 2), "min": float(total_min)})

    return {
        "ok": not failures,
        "exit_code": 0 if not failures else 1,
        "total_percent": round(total_pct, 2),
        "total_min_percent": total_min,
        "modules": module_results,
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="关键模块与总体覆盖率基线防退化门禁（C08）")
    ap.add_argument("coverage_json", type=Path, help="pytest --cov-report=json:<path> 生成的 coverage JSON")
    ap.add_argument("--baseline", type=Path, default=Path(__file__).resolve().parents[2] / "specs/governance/coverage-baseline.json")
    ap.add_argument("--require-module", action="append", default=[], help="额外要求存在的模块及可选下限，如 app/workbench/state_contract.py=70")
    ap.add_argument("--write-baseline", action="store_true", help="按当前实测（留安全余量 floor_percent 可选）重写基线文件")
    args = ap.parse_args(argv)

    if not args.coverage_json.is_file():
        print(f"[coverage] FAIL: coverage JSON 不存在: {args.coverage_json}", file=sys.stderr)
        return 1
    coverage = json.loads(args.coverage_json.read_text(encoding="utf-8"))
    base = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline.is_file() else {"modules": {}}

    if args.write_baseline:
        files_map = {normalize_key(k): v for k, v in (coverage.get("files") or {}).items()}
        mods = {}
        for k in sorted(set(base.get("modules", {})) | set(files_map)):
            if k in base.get("modules", {}) or k in {m.split("=")[0] for m in args.require_module}:
                entry = files_map.get(k)
                if entry is not None:
                    measured = line_percent(entry)
                    mods[k] = {
                        "line_coverage_min_percent": float(max(0, int(measured) - 3)),
                        "measured_percent_at_baseline": round(measured, 2),
                    }
        base = {
            "schema_version": 1,
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "total_line_coverage_min_percent": base.get("total_line_coverage_min_percent", 50.0),
            "modules": mods,
        }
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(json.dumps(base, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[coverage] baseline written: {args.baseline}")

    res = check_coverage(coverage, base, args.require_module)
    for m in res["modules"]:
        print(f"[coverage] {m['module']}: {m['actual_percent']}% (min {m['min_percent']}%)")
    print(f"[coverage] total: {res['total_percent']}% (min {res['total_min_percent']}%)")
    if not res["ok"]:
        for f in res["failures"]:
            print(f"[coverage] FAIL {f}")
        return res["exit_code"]
    print("[coverage] PASS (no baseline regression)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
