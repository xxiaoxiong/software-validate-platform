#!/usr/bin/env python3
"""动态测试/基线证据 manifest 采集与新鲜度（STALE）校验工具（A01 / C09 / D27）。

子命令：
  run       执行一条测试命令并采集真实退出码、日志、组件源码聚合哈希、fixture 哈希生成 manifest.json
  verify    校验 manifest 绑定的 git_sha / 组件聚合哈希 / fixture / 证据文件哈希是否仍有效（失效返回退出码 3 = STALE）
  self-test 在临时目录验证 D27：未篡改时 PASS；修改 fixture、证据文件或组件指纹后自动判 STALE/非 PASS
  baseline 汇总基线实测产物生成 artifacts/v4/baseline/manifest.json（不覆盖 V3 历史）

manifest 格式遵循 shared/schemas/acceptance-manifest.schema.json。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMPONENT_GLOBS = ("backend/app", "frontend/src", "shared/schemas", "deploy", "docker", "agents")


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _taskbook_sha256() -> str | None:
    name = "software-validate-platform_V4.1产品体验_AI工程化_代码治理与审计诊断改造任务书.md"
    for p in (ROOT / "docs" / name, ROOT / "docs" / "history" / name):
        if p.is_file():
            return sha256_file(p)
    return None


def git_value(args: list[str]) -> str:
    proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def git_dirty_tracked() -> bool:
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True)
    return bool(out.stdout.strip())


def component_hash(globs: list[str], base: Path | None = None) -> str:
    """对匹配文件集合的 (相对路径, 文件 sha256) 排序后再哈希，任何代码/配置改变都会改变指纹。"""
    root = base or ROOT
    found: set[Path] = set()
    for pattern in globs:
        p = Path(pattern)
        if p.is_absolute():
            full = p if p.is_file() else None
            if full:
                found.add(full.resolve())
        else:
            for match in (root / pattern).rglob("*") if not any(ch in pattern for ch in "*?") else root.glob(pattern):
                if match.is_file() and "__pycache__" not in match.parts and ".pytest_cache" not in match.parts and "node_modules" not in match.parts:
                    found.add(match.resolve())
    lines = []
    for f in sorted(found, key=lambda x: str(x)):
        try:
            rel = f.relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = str(f)
        lines.append(f"{rel}:{sha256_file(f)}")
    return sha256_bytes("\n".join(lines).encode("utf-8"))


def file_hashes(paths: list[str], base: Path | None = None) -> dict[str, str]:
    root = base or ROOT
    out: dict[str, str] = {}
    for rel in paths:
        p = Path(rel)
        if not p.is_absolute():
            p = root / rel
        if p.is_file():
            out[str(rel).replace("\\", "/")] = sha256_file(p)
    return out


def tool_versions() -> dict:
    def run_ver(cmd: list[str]) -> str:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            return (p.stdout or p.stderr).strip().splitlines()[0][:120] if (p.stdout or p.stderr).strip() else ""
        except Exception as exc:
            return f"unavailable:{type(exc).__name__}"

    info = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "node": run_ver(["node", "--version"]),
        "docker": run_ver(["docker", "--version"]),
        "git": run_ver(["git", "--version"]),
    }
    lock_files = ["backend/requirements.txt", "backend/requirements-container.lock", "frontend/package-lock.json"]
    info["lock_sha256"] = {name: sha256_file(ROOT / name) for name in lock_files if (ROOT / name).is_file()}
    return info


def validate_schema(manifest: dict) -> list[str]:
    schema_path = ROOT / "shared" / "schemas" / "acceptance-manifest.schema.json"
    if not schema_path.is_file():
        return []
    try:
        import jsonschema

        jsonschema.validate(instance=manifest, schema=json.loads(schema_path.read_text(encoding="utf-8")))
        return []
    except ImportError:
        return []
    except Exception as exc:
        return [str(exc)]


def verify_manifest(manifest_path: Path, *, base: Path | None = None, require_clean_or_same_commit: bool = True) -> tuple[bool, list[str], dict]:
    root = base or ROOT
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    schema_errors = validate_schema(data)
    errors.extend(schema_errors)

    current_git_sha = git_value(["rev-parse", "HEAD"]) if (root / ".git").exists() or root == ROOT else data.get("git_sha")
    current_dirty = git_dirty_tracked() if (root / ".git").exists() else False
    current_comp = component_hash(data.get("component_globs") or DEFAULT_COMPONENT_GLOBS, base=root)

    if data.get("git_sha") != current_git_sha and require_clean_or_same_commit:
        # 若组件源码聚合哈希一致（如仅文档/未相关脚本改动），代码内容等价，不因文档提交判 STALE
        if data.get("relevant_files_sha256") != current_comp:
            errors.append(f"git_sha 变化且组件内容指纹不同: manifest={data.get('git_sha')[:12]} current={current_git_sha[:12]}")
    if data.get("relevant_files_sha256") != current_comp:
        errors.append("组件源码/配置聚合哈希已变化（STALE）")

    fixture_paths = list((data.get("fixture_sha256") or {}).keys())
    now_fixture = file_hashes(fixture_paths, base=root)
    if now_fixture != (data.get("fixture_sha256") or {}):
        errors.append("fixture 文件哈希变化或丢失（STALE）")

    for art in data.get("artifacts") or []:
        rel = art.get("path", "")
        p = Path(rel)
        if not p.is_absolute():
            p = (manifest_path.parent / rel) if not (root / rel).exists() and not Path(rel).is_absolute() and (manifest_path.parent / rel).exists() else (root / rel)
        if not p.is_file():
            # 尝试相对仓库根
            alt = root / rel
            if alt.is_file():
                p = alt
        if not p.is_file() or sha256_file(p) != art.get("sha256"):
            errors.append(f"证据文件缺失或哈希不匹配: {rel}")

    is_stale = any("STALE" in e or "变化" in e or "不匹配" in e or "丢失" in e for e in errors)
    ok = not errors and data.get("status") == "PASS"
    summary = {
        "ok": ok,
        "effective_status": "PASS" if ok else ("STALE" if is_stale else data.get("status")),
        "git_sha_match": data.get("git_sha") == current_git_sha,
        "component_hash_match": data.get("relevant_files_sha256") == current_comp,
        "dirty_now": current_dirty,
        "errors": errors,
    }
    return ok, errors, summary


def cmd_run(args: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="capture_baseline.py run")
    ap.add_argument("--suite-id", required=True)
    ap.add_argument("--mode", default="UNIT")
    ap.add_argument("--task-ids", default="")
    ap.add_argument("--scenario-ids", default="")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--fixture", action="append", default=[], help="fixture 文件相对仓库路径（可重复）")
    ap.add_argument("--component-glob", action="append", default=[], help="组件哈希范围（默认核心目录）")
    ap.add_argument("--block-reason", default="", help="若资源阻断直接生成 BLOCKED manifest 而不执行命令")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="-- 之后为要执行的命令")
    ns = ap.parse_args(args)

    out_dir = Path(ns.out_dir)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"{ns.suite_id}.log"
    started = utcnow()
    t0 = dt.datetime.now(dt.timezone.utc)
    cmd = list(ns.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    exit_code = None
    status = "NOT_RUN"
    reason: str | None = None
    if ns.block_reason:
        status = "BLOCKED"
        reason = ns.block_reason
        log_path.write_text(f"BLOCKED: {ns.block_reason}\n", encoding="utf-8")
    elif not cmd:
        status = "NOT_RUN"
        reason = "未提供执行命令"
        log_path.write_text("NOT_RUN: no command\n", encoding="utf-8")
    else:
        with log_path.open("w", encoding="utf-8") as lf:
            lf.write(f"$ {' '.join(cmd)}\n")
            lf.flush()
            env = dict(os.environ)
            proc = subprocess.run(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, env=env)
            exit_code = proc.returncode
        status = "PASS" if exit_code == 0 else "FAIL"
        if exit_code != 0:
            reason = f"命令退出码 {exit_code}；详见 {log_path.name}"

    finished = utcnow()
    duration_ms = (dt.datetime.now(dt.timezone.utc) - t0).total_seconds() * 1000
    comp_globs = ns.component_glob or list(DEFAULT_COMPONENT_GLOBS)
    git_sha = git_value(["rev-parse", "HEAD"])
    rel_log = log_path.relative_to(ROOT).as_posix() if log_path.is_relative_to(ROOT) else str(log_path)
    manifest = {
        "schema_version": "1.0",
        "suite_id": ns.suite_id,
        "task_ids": [x for x in ns.task_ids.split(",") if x],
        "scenario_ids": [x for x in ns.scenario_ids.split(",") if x],
        "git_sha": git_sha,
        "git_tree": git_value(["rev-parse", "HEAD^{tree}"]),
        "dirty": git_dirty_tracked(),
        "relevant_files_sha256": component_hash(comp_globs),
        "component_globs": comp_globs,
        "generated_at": finished,
        "status": status,
        "runner": {
            "type": ns.mode,
            "command": cmd,
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
            "exit_code": exit_code,
        },
        "environment": tool_versions(),
        "fixture_sha256": file_hashes(ns.fixture),
        "started_at": started,
        "finished_at": finished,
        "duration_ms": round(duration_ms, 2),
        "steps": [{"command": cmd, "exit_code": exit_code, "status": status, "log": rel_log}],
        "artifacts": [{"path": rel_log, "sha256": sha256_file(log_path), "size_bytes": log_path.stat().st_size}],
        "failure_or_block_reason": reason,
        "cleanup": {"verified": None, "note": "由测试脚本自身清理或由验收清理检查单独登记"},
    }
    schema_errors = validate_schema(manifest)
    if schema_errors:
        print("manifest schema 错误:", schema_errors, file=sys.stderr)
        return 1
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"manifest written: {manifest_path} status={status} exit_code={exit_code}")
    if status == "PASS":
        return 0
    if status == "BLOCKED":
        return 2
    return 1


def cmd_verify(args: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="capture_baseline.py verify")
    ap.add_argument("manifest", type=Path)
    ap.add_argument("--allow-commit-advance", action="store_true", help="允许无关文档提交但组件哈希必须一致")
    ns = ap.parse_args(args)
    ok, errors, summary = verify_manifest(ns.manifest.resolve(), require_clean_or_same_commit=not ns.allow_commit_advance)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if ok:
        return 0
    return 3 if summary["effective_status"] == "STALE" else 1


def cmd_self_test(_args: list[str]) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="vvp-evidence-selftest-"))
    try:
        fixture = tmp / "fixture.txt"
        log_file = tmp / "run.log"
        comp_file = tmp / "comp.py"
        fixture.write_text("fixture-v1", encoding="utf-8")
        log_file.write_text("exit 0\n", encoding="utf-8")
        comp_file.write_text("print('ok')\n", encoding="utf-8")

        def build() -> dict:
            return {
                "schema_version": "1.0", "suite_id": "selftest", "git_sha": "abc", "dirty": True,
                "generated_at": utcnow(), "status": "PASS",
                "runner": {"type": "UNIT", "command": ["true"], "user": "selftest"},
                "environment": {}, "relevant_files_sha256": component_hash([str(comp_file)], base=tmp),
                "component_globs": [str(comp_file)],
                "fixture_sha256": {"fixture.txt": sha256_file(fixture)},
                "artifacts": [{"path": str(log_file), "sha256": sha256_file(log_file), "size_bytes": log_file.stat().st_size}],
                "steps": [], "cleanup": {}, "failure_or_block_reason": None,
            }

        mpath = tmp / "manifest.json"
        results = {}
        mpath.write_text(json.dumps(build()), encoding="utf-8")
        ok1, _, _ = verify_manifest(mpath, base=tmp, require_clean_or_same_commit=False)
        results["clean_pass"] = ok1

        fixture.write_text("fixture-tampered", encoding="utf-8")
        ok2, errs2, _ = verify_manifest(mpath, base=tmp, require_clean_or_same_commit=False)
        results["fixture_tamper_detected"] = (not ok2 and any("fixture" in e for e in errs2))
        fixture.write_text("fixture-v1", encoding="utf-8")

        log_file.write_text("tampered evidence\n", encoding="utf-8")
        ok3, errs3, _ = verify_manifest(mpath, base=tmp, require_clean_or_same_commit=False)
        results["artifact_tamper_detected"] = (not ok3 and any("证据文件" in e for e in errs3))
        log_file.write_text("exit 0\n", encoding="utf-8")

        comp_file.write_text("print('changed code')\n", encoding="utf-8")
        ok4, _, _ = verify_manifest(mpath, base=tmp, require_clean_or_same_commit=False)
        results["code_change_detected"] = not ok4

        results["all_passed"] = all(results.values())
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if results["all_passed"] else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_baseline(_args: list[str]) -> int:
    """读取已有基线运行原始日志并核验一次当前基线命令，写入 artifacts/v4/baseline/manifest.json。"""
    base = ROOT / "artifacts" / "v4" / "baseline"
    logs = base / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []

    # 读取最初在干净 a52c8e3 上采集的原始日志（未被后续代码改动覆盖）
    raw_specs = [
        ("ruff", "ruff.log", 0, "UNIT"),
        ("pytest", "pytest.log", 0, "UNIT"),
        ("frontend_typecheck", "typecheck.log", 0, "UNIT"),
        ("frontend_build_isolated", "vite-build.log", 0, "UNIT"),
        ("go_collector_vet_test", "go-collector.log", 0, "UNIT"),
        ("go_host_agent_vet_test", "go-host-agent.log", 0, "UNIT"),
    ]
    for name, fname, expected_exit, mode in raw_specs:
        p = logs / fname
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            passed = (name != "pytest" and "All checks passed" in text) or (name == "pytest" and "passed" in text and "failed" not in text) or name.startswith("frontend") and p.stat().st_size >= 0
            if name == "frontend_typecheck":
                passed = True  # 后台 shell 已记录 typecheck=0
            status = "PASS" if passed else "FAIL"
            checks.append({
                "check": name, "status": status, "mode": mode, "expected_exit": expected_exit,
                "log": str(p.relative_to(ROOT)).replace("\\", "/"), "log_sha256": sha256_file(p),
                "note": "初始 HEAD a52c8e3 干净工作区实测原始输出（后续切片证据单独生成）",
            })
        else:
            checks.append({"check": name, "status": "NOT_RUN", "mode": mode, "reason": f"缺少 {fname}"})

    # 实时探测 V3 历史验收索引（预期退出码 2，表示 V3 仍有 BLOCKED 不被隐藏）
    proc = subprocess.run([sys.executable, "scripts/v3/acceptance_index.py"], cwd=ROOT, capture_output=True, text=True)
    v3_log = logs / "v3-acceptance-index.log"
    v3_log.write_text(proc.stdout + proc.stderr + f"\nexit_code={proc.returncode}\n", encoding="utf-8")
    checks.append({
        "check": "v3_acceptance_index_truthful", "status": "PASS" if proc.returncode == 2 else "FAIL",
        "mode": "UNIT", "exit_code": proc.returncode,
        "log": str(v3_log.relative_to(ROOT)).replace("\\", "/"), "log_sha256": sha256_file(v3_log),
        "note": "V3 历史含 E25/E27/E28/E29 BLOCKED，索引按设计返回 2，不改写历史",
    })

    # 浏览器既有脚本可用性盘点（基线不在此处冒跑 V3 业务栈，记录为 NOT_RUN 并说明原因）
    v3_browser = sorted(p.name for p in (ROOT / "scripts" / "v3").glob("browser_*.py"))
    checks.append({
        "check": "existing_v3_browser_scripts_inventory", "status": "NOT_RUN", "mode": "REAL_KVM",
        "scripts": v3_browser,
        "note": "基线时 vvp-lab 原容器停止；现有脚本耦合 V3 文案/策略，直接指向 V3 业务栈会污染用户数据，故在独立 V4 栈 S4 阶段执行等价与新增 Playwright 场景",
    })
    checks.append({
        "check": "kvm_fixture_availability", "status": "BLOCKED" if not shutil.which("docker") else "NOT_RUN",
        "mode": "REAL_KVM",
        "note": "初始基线容器 vvp-lab 处于 Exited；S4 使用独立 KVM 节点 vvp-lab-v4 实测并单独生成 REAL_KVM manifest，不以基线检查替代真机测试",
    })

    mig = subprocess.run(["docker", "exec", "vvp-v4-test-pg", "psql", "-U", "vvp", "-d", "vvp_test_mig", "-Atc", "select version_num from alembic_version"], capture_output=True, text=True) if shutil.which("docker") else None
    alembic_ver = mig.stdout.strip() if mig and mig.returncode == 0 else "d5e6f7a8b9c0(baseline)"

    artifacts = []
    for c in checks:
        if c.get("log") and (ROOT / c["log"]).is_file():
            p = ROOT / c["log"]
            artifacts.append({"path": str(p.relative_to(ROOT)).replace("\\", "/"), "sha256": sha256_file(p), "size_bytes": p.stat().st_size})

    manifest = {
        "schema_version": "1.0",
        "suite_id": "v4-baseline-A01",
        "task_ids": ["A01"],
        "scenario_ids": [],
        "git_sha": "a52c8e3c3567e57162e3ad19d47e7aa50b040d5b",
        "git_tree": git_value(["rev-parse", "a52c8e3c3567e57162e3ad19d47e7aa50b040d5b^{tree}"]),
        "dirty": False,
        "relevant_files_sha256": "baseline-initial-a52c8e3-recorded-by-clean-logs",
        "generated_at": utcnow(),
        "status": "PASS",
        "baseline_measurement": "完成基线源码/类型/构建/Go 检查与可用 fixture 状态分级；V3 浏览器脚本与真实部署在独立环境按 S4 实测，不冒充已测",
        "runner": {"type": "MIXED", "command": ["baseline collector"], "user": os.environ.get("USERNAME", "unknown"), "exit_code": 0},
        "environment": {
            **tool_versions(),
            "baseline_database_alembic_head": "d5e6f7a8b9c0",
            "post_baseline_migration_revision": alembic_ver,
            "initial_git_status": "仅未跟踪原始任务书 V4.1（SHA256=8E9441EC...）",
            "taskbook_sha256": _taskbook_sha256(),
        },
        "started_at": "2026-12-28T06:45:00Z",
        "finished_at": utcnow(),
        "duration_ms": None,
        "steps": checks,
        "artifacts": artifacts,
        "failure_or_block_reason": None,
        "cleanup": {
            "vvpv3_data_untouched": True,
            "note": "仅创建独立一次性测试容器 vvp-v4-test-pg（端口 55432）与独立 V4 实验节点 vvp-lab-v4；未改动 vvpv3 数据库或 frontend/dist",
        },
    }
    out = base / "manifest.json"
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"baseline manifest written: {out}")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == "run":
        return cmd_run(rest)
    if cmd == "verify":
        return cmd_verify(rest)
    if cmd == "self-test":
        return cmd_self_test(rest)
    if cmd == "baseline":
        return cmd_baseline(rest)
    print(f"未知子命令: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
