#!/usr/bin/env python3
"""动效与交互专项最终串行收尾流水线（确保最终构建、测试、清理、报告完整闭环）。

执行顺序严格串行，避免性能/浏览器测量互相争用 CPU：
1. 等待任何在跑的 motion_perf.py 进程完全退出；
2. 应用幂等小补丁（statusMap 补 UNSIGNED 映射），跑 Vitest/typecheck/lint，重建并发布到隔离 V4 dist-serve；
3. 完整重跑浏览器验收（V01–V22 全部浏览器项 + Edge/Chrome 跨浏览器）以对应同一最终构建；
4. 扩展阶段：v21,v13 → v09（4.3GiB 真上传） → v11（真实失败/取消） → v12（真实 KVM 应用验收全链） → v23（官方 CI） → v24（真人工具包与 BLOCKED 记录）；
5. finally 强制清理（删除全部自建沙箱含参考沙箱 45、任务、制品、草稿包；DROP 专用测试库 vvp_test_motion / vvp_test_motion_ci；核验域数/活动任务为 0）；
6. finally 强制调用 motion_merge_results.py 生成 motion-acceptance.md、motion-tasks.md、motion-final-report.md 与 evidence-sha256.json。

用法：
  python scripts/e2e/motion_final_pipeline.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def log(msg: str) -> None:
    print(f"[pipeline {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run_cmd(cmd: list[str], log_file: Path, timeout_s: float = 2400) -> int:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    if cmd and cmd[0] == "npm":
        cmd = ["npm.cmd", *cmd[1:]]
    if cmd and cmd[0] == "powershell":
        cmd = ["powershell.exe", *cmd[1:]]
    log(f"START {cmd} -> {log_file.name}")
    t0 = time.monotonic()
    with log_file.open("w", encoding="utf-8") as fh:
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT, timeout=timeout_s)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            fh.write(f"\n[pipeline] TIMEOUT after {timeout_s}s: {cmd}\n")
            rc = -999
        except Exception as exc:  # noqa: BLE001
            import traceback
            fh.write(f"\n[pipeline] RUN_CMD EXCEPTION: {exc}\n{traceback.format_exc()}\n")
            rc = -998
    dt = round(time.monotonic() - t0, 1)
    log(f"END rc={rc} duration={dt}s cmd={cmd[:5]}")
    return rc


def wait_no_motion_perf() -> None:
    # 后台基准链在 after motion_perf.py 退出后写入 'after_perf_exit=' 行，作为确定性完成信号
    marker_log = ROOT / "artifacts" / "motion" / "perf-after-v2.log"
    while True:
        txt = marker_log.read_text(encoding="utf-8", errors="replace") if marker_log.is_file() else ""
        if "after_perf_exit=" in txt:
            log("确认 after 性能基准已退出（检测到 after_perf_exit 标记）")
            time.sleep(5)
            return
        log("等待 after 性能基准完成标记 after_perf_exit 后继续…")
        time.sleep(10)


def apply_small_polish() -> None:
    p = ROOT / "frontend" / "src" / "app" / "statusMap.ts"
    txt = p.read_text(encoding="utf-8")
    if "UNSIGNED:" not in txt:
        txt = txt.replace("  SIGNED: ['已签验', 'good', 'check'],", "  SIGNED: ['已签验', 'good', 'check'],\n  UNSIGNED: ['未签验', 'neutral', 'dot'],")
        p.write_text(txt, encoding="utf-8")
        log("applied statusMap UNSIGNED mapping polish")


def drop_test_dbs() -> dict:
    import psycopg

    pw = subprocess.run(["docker", "inspect", "vvpv4-postgres-1", "--format", "{{range .Config.Env}}{{println .}}{{end}}"], capture_output=True, text=True, check=True).stdout
    pg_pw = [row.split("=", 1)[1] for row in pw.splitlines() if row.startswith("POSTGRES_PASSWORD=")][0]
    dropped = []
    conn = psycopg.connect(f"postgresql://vvp:{pg_pw}@127.0.0.1:55443/vvp", autocommit=True)
    try:
        cur = conn.cursor()
        for name in ("vvp_test_motion", "vvp_test_motion_ci", "vvp_test_motionci"):
            if not name.startswith("vvp_test_"):
                continue
            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
            dropped.append(name)
    finally:
        conn.close()
    return {"dropped_test_databases": dropped}


def main() -> None:
    out_dir = ROOT / "artifacts" / "motion"
    logs_dir = out_dir / "pipeline-logs"
    ext_dir = "artifacts/motion/acceptance/extended"
    steps: list[dict] = []

    wait_no_motion_perf()
    apply_small_polish()

    run_main_body(steps, logs_dir, out_dir, ext_dir)


def run_main_body(steps: list[dict], logs_dir: Path, out_dir: Path, ext_dir: str) -> None:
    steps.append({"name": "unit_and_typecheck", "rc": run_cmd(["npm", "--prefix", "frontend", "run", "test:unit"], logs_dir / "01-vitest.log", 600)})
    steps.append({"name": "typecheck", "rc": run_cmd(["npm", "--prefix", "frontend", "run", "typecheck"], logs_dir / "02-typecheck.log", 600)})
    steps.append({"name": "lint", "rc": run_cmd(["npm", "--prefix", "frontend", "run", "lint"], logs_dir / "03-lint.log", 600)})

    dist_abs = str((ROOT / "artifacts" / "v4" / "dist-serve").resolve())
    build_rc = run_cmd(["npm", "--prefix", "frontend", "run", "build", "--", "--outDir", dist_abs, "--emptyOutDir"], logs_dir / "04-build.log", 600)
    steps.append({"name": "build_dist_serve", "rc": build_rc})
    if build_rc == 0:
        run_cmd(["python", "deploy/check_frontend_stamp.py", "write-stamp", "--root", str(ROOT), "--dist-dir", dist_abs], logs_dir / "04b-stamp.log", 120)

    # 主浏览器验收（全部 17 个 V 项 + Edge/Chrome）
    b_rc = run_cmd(["python", "scripts/e2e/motion_acceptance_browser.py", "--out-dir", "artifacts/motion/acceptance/browser", "--base-url", "http://127.0.0.1:19288"], logs_dir / "05-browser-all.log", 2400)
    steps.append({"name": "browser_acceptance_all", "rc": b_rc})

    # 扩展阶段串行（单阶段失败继续后续独立阶段，不遗漏验证，最后汇总）
    ext_plan = [
        ("v21-v13", ["v21,v13"], 600),
        ("v09-large-upload", ["v09"], 2400),
        ("v11-kvm-fail-cancel", ["v11"], 2400),
        ("v12-kvm-chain", ["v12"], 2700),
        ("v23-ci-gates", ["v23"], 2400),
        ("v24-human-kit", ["v24"], 300),
    ]
    for name, stg, to in ext_plan:
        rc = run_cmd([sys.executable, "scripts/e2e/motion_kvm_and_gates.py", "--stages", stg[0], "--out-dir", ext_dir, "--base-url", "http://127.0.0.1:19288"], logs_dir / f"ext-{name}.log", to)
        steps.append({"name": f"extended_{name}", "rc": rc})

    cleanup_info = {}
    merge_rc = None
    try:
        cl_rc = run_cmd([sys.executable, "scripts/e2e/motion_kvm_and_gates.py", "--stages", "cleanup", "--out-dir", ext_dir, "--base-url", "http://127.0.0.1:19288", "--include-ref-sandbox"], logs_dir / "ext-cleanup.log", 900)
        steps.append({"name": "sandbox_cleanup", "rc": cl_rc})
        cl_json = out_dir / "acceptance" / "extended" / "cleanup-report.json"
        if cl_json.is_file():
            cleanup_info = json.loads(cl_json.read_text(encoding="utf-8"))
    finally:
        try:
            cleanup_info["databases"] = drop_test_dbs()
        except Exception as exc:  # noqa: BLE001
            cleanup_info["db_drop_error"] = str(exc)[:300]
        (logs_dir / "db-cleanup.json").write_text(json.dumps(cleanup_info.get("databases", cleanup_info.get("db_drop_error")), ensure_ascii=False, indent=2), encoding="utf-8")
        merge_rc = run_cmd([sys.executable, "scripts/e2e/motion_merge_results.py"], logs_dir / "99-merge.log", 300)
        steps.append({"name": "merge_results_and_reports", "rc": merge_rc})

    # 检查 V21/V23/V09 等在 V 结果里的状态
    results_dir = ROOT / ext_dir / "results"
    v_status = {}
    if results_dir.is_dir():
        for p in sorted(results_dir.glob("V*.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                v_status[p.stem] = d.get("status")
            except Exception:  # noqa: BLE001
                pass

    non_cleanup_steps = [s for s in steps if s["name"] not in ("merge_results_and_reports",)]
    non_v24_ok = all(v_status.get(k) == "PASS" for k in ("V09", "V11", "V12", "V13", "V21", "V23"))
    cleanup_ok = bool(cleanup_info.get("ok"))
    summary = {
        "steps": steps, "v_extended_status": v_status, "cleanup_ok": cleanup_ok,
        "v24_status": v_status.get("V24"),
        "pipeline_overall_success": all(s["rc"] == 0 for s in non_cleanup_steps) and non_v24_ok and cleanup_ok and merge_rc == 0,
    }
    (out_dir / "pipeline-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"PIPELINE DONE overall={summary['pipeline_overall_success']} v_extended={v_status} cleanup_ok={cleanup_ok}")


if __name__ == "__main__":
    main()
