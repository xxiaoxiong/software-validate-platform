#!/usr/bin/env python3
"""动效与交互升级 V01–V08、V10、V14–V20、V22 真实浏览器验收与跨浏览器冒烟。

用法：
  python scripts/e2e/motion_acceptance_browser.py --out-dir artifacts/motion/acceptance/browser \
      --base-url http://127.0.0.1:19288
  # 仅增量重跑指定项（自动合并 results/ 下既有结果）
  python scripts/e2e/motion_acceptance_browser.py --only V04,V20 --skip-cross-browser
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

import motion_browser_a as ba
import motion_browser_b as bb
import motion_common as mc

BROWSER_FNS = {
    "V01": ba.v01_routes,
    "V02": ba.v02_mobile_nav,
    "V03": ba.v03_modal_lifecycle,
    "V04": ba.v04_drawer_and_log,
    "V05": ba.v05_hover_focus,
    "V06": ba.v06_drag_drop,
    "V07": ba.v07_new_validation_flow,
    "V08": ba.v08_progress_semantics,
    "V10": ba.v10_status_badges,
    "V14": bb.v14_logs_and_exports,
    "V15": bb.v15_slow_empty_error,
    "V16": bb.v16_charts_and_lists,
    "V17": bb.v17_reduced_motion,
    "V18": bb.v18_themes,
    "V19": bb.v19_responsive,
    "V20": bb.v20_legacy_capabilities,
    "V22": bb.v22_stress_and_revoke,
}

PRIORITY_MAP = {
    "V01": "P0", "V02": "P0", "V03": "P0", "V04": "P0", "V05": "P1", "V06": "P1", "V07": "P0", "V08": "P0",
    "V10": "P0", "V14": "P0", "V15": "P0", "V16": "P1", "V17": "P0", "V18": "P1", "V19": "P1", "V20": "P0", "V22": "P0",
}

TITLE_MAP = {
    "V01": "页面切换、返回、快速路由/项目切换",
    "V02": "390px 导航展开中关闭、关闭中打开，越过实际断点",
    "V03": "普通确认窗、嵌套弹窗、Esc、快速反复开启",
    "V04": "诊断抽屉切换事件、快速开闭、关闭日志",
    "V05": "连续 hover/按下/触屏/键盘操作",
    "V06": "拖入制品/移到拖放区域子元素/离开取消",
    "V07": "三步新建验证返回/刷新/失败再操作",
    "V08": "进度 0→连续目标→100/未知，快速换任务",
    "V10": "Guest 创建、部署步骤、排队与等待人工",
    "V14": "实时日志/审计高密度查询、筛选、导出、快速切任务",
    "V15": "慢网络、缓存刷新、空、失败、重连",
    "V16": "数字/图表/筛选/分页 + 600/2000 行",
    "V17": "OS reduced motion 动态开关",
    "V18": "深色/浅色/跟随系统及高对比",
    "V19": "390、768、1366/1440、1920、125%/150% 缩放及短窗",
    "V20": "旧浏览器、禁用不支持新 CSS/JS 的能力",
    "V22": "反复操作至少 100 次，卸载/登出/撤权",
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="artifacts/motion/acceptance/browser")
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    ap.add_argument("--only", default="")
    ap.add_argument("--skip-cross-browser", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    results_dir = out_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    creds = mc.load_admin_creds()
    base_url = args.base_url.rstrip("/")
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    started_iso = mc.utcnow_iso()
    t0 = time.monotonic()

    with sync_playwright() as p:
        browser = mc.launch_browser(p)
        for vid, fn in BROWSER_FNS.items():
            if only and vid not in only:
                continue
            vt0 = time.monotonic()
            try:
                res = fn(browser, base_url, creds, out_dir)
            except Exception as exc:  # noqa: BLE001
                import traceback
                tb_path = out_dir / f"{vid}-traceback.log"
                tb_path.write_text(traceback.format_exc(), encoding="utf-8")
                from motion_check_common import CheckResult
                res = CheckResult(vid, PRIORITY_MAP[vid], TITLE_MAP[vid], "L2_BROWSER_SIMULATED")
                res.check("用例执行未抛出未处理异常", False, str(exc)[:500])
                res.artifacts.append(tb_path)
            d = res.to_dict()
            d["duration_ms"] = round((time.monotonic() - vt0) * 1000, 1)
            (results_dir / f"{vid}.json").write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[browser-acceptance] {vid}: {d['status']} ({d['passed_count']}/{d['total_assertions']}) {d.get('failure_reason') or ''}", flush=True)
        browser.close()

        cross_results = {}
        if not args.skip_cross_browser:
            browsers_to_try = [
                ("Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                ("Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            ]
            for name, exe in browsers_to_try:
                if Path(exe).is_file():
                    cb = bb.cross_browser_smoke(p, exe, name, base_url, creds, out_dir)
                else:
                    cb = {"browser": name, "status": "BLOCKED", "reason": "本机未安装该浏览器可执行文件"}
                cross_results[name] = cb
                print(f"[cross-browser] {name}: {cb['status']} version={cb.get('version')}", flush=True)

    # 合并既有 results/*.json（支持增量重跑不丢历史通过项）
    merged = {}
    for f in sorted(results_dir.glob("V*.json")):
        merged[f.stem] = json.loads(f.read_text(encoding="utf-8"))
    cross_file = out_dir / "cross-browser.json"
    if cross_results:
        cross_file.write_text(json.dumps(cross_results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif cross_file.is_file():
        cross_results = json.loads(cross_file.read_text(encoding="utf-8"))

    all_pass = all(v["status"] == "PASS" for v in merged.values()) and len(merged) == len(BROWSER_FNS)
    cross_pass = (not cross_results) or all(v.get("status") in ("PASS", "BLOCKED") for v in cross_results.values())
    status = "PASS" if (all_pass and cross_pass) else "FAIL"
    failed_list = [k for k, v in merged.items() if v["status"] != "PASS"]

    all_files = [out_dir / "cross-browser.json", results_dir / "summary.json"] + [results_dir / f"{k}.json" for k in merged]
    for v in merged.values():
        for rel in v.get("evidence_files", []):
            p = mc.ROOT / rel
            if p.is_file() and p not in all_files:
                all_files.append(p)

    summary = {
        "status": status, "failed_items": failed_list, "browsers": merged,
        "cross_browser": cross_results, "started_at": started_iso, "finished_at": mc.utcnow_iso(),
    }
    (results_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failure_reason = None if status == "PASS" else json.dumps({"failed_v_items": failed_list, "cross": {k: v.get("status") for k, v in cross_results.items()}}, ensure_ascii=False)

    manifest = mc.emit_manifest(
        out_dir, "motion-browser-acceptance", mode="L2_BROWSER_SIMULATED", status=status,
        command=["python", "scripts/e2e/motion_acceptance_browser.py", "--base-url", base_url],
        artifacts=all_files, scenario_ids=list(merged.keys()), fixture_paths=[Path(__file__).resolve()],
        started_iso=started_iso, finished_iso=summary["finished_at"], duration_ms=(time.monotonic() - t0) * 1000,
        extra={"failed_items": failed_list, "cross_browser_status": {k: v.get("status") for k, v in cross_results.items()}},
        failure_reason=failure_reason,
        cleanup={"performed": True, "note": "每个用例独立 browser context 关闭；临时草稿任务与确认测试临时制品已 DELETE；不触碰参考 KVM 沙箱 45（留待总清理）"},
    )
    print(f"browser acceptance overall={status} failed={failed_list} manifest={manifest}", flush=True)


if __name__ == "__main__":
    main()
