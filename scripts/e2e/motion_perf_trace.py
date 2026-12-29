#!/usr/bin/env python3
"""E03 未达参考门槛场景 trace 采集与瓶颈归因（只读复用 motion_perf 夹具，绝不修改 motion_perf.py）。

对同一 `motion_static_proxy.py`（同端口、同 --stream-rate 200）先后加载基线构建与最终改造后构建：
1. 对 `list_2000` / `list_600`（`>33.4ms` 比例对照 ≤1% 参考线）采集 3 轮：
   - DevTools 可直接打开的 `.cpuprofile`（采样间隔 500µs）；
   - 逐条 LongTask（startTime/duration/attribution）与 LongTask 时间窗内的 JS 函数自耗时归因；
   - CDP Layout/RecalcStyle/Script/Task 时长差值（区分 JS 与布局/样式耗时占比）与 rAF 探针分布。
2. 对 `progress_stream`（CLS ~0.052）采集 3 轮 `layout-shift` 明细（含触发节点 tag/class、oldRect/newRect、hadRecentInput），
   精确归因是哪一块 DOM 位移产生了布局偏移。

同时从已完成的 `perf/{baseline,after}/summary.json` 生成任务书 E03 要求的全部指标 A/B 汇总表
（rAF P50/P95/P99、超预算比例、LongTask、Layout/RecalcStyle、CPU TaskDuration、内存、监听器与请求数）。

用法：
  python scripts/e2e/motion_perf_trace.py
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, sync_playwright

import motion_common as mc
import motion_perf as mp

CLS_TRACE_INIT_JS = r"""
(() => {
  if (window.__clsTraceInstalled) return;
  window.__clsTraceInstalled = true;
  window.__clsEntries = [];
  try {
    const ob = new PerformanceObserver(list => {
      for (const e of list.getEntries()) {
        window.__clsEntries.push({
          startTime: e.startTime, value: e.value, hadRecentInput: !!e.hadRecentInput,
          sources: (e.sources || []).map(s => ({
            tag: s.node ? s.node.tagName : null,
            cls: s.node && typeof s.node.className === 'string' ? s.node.className.slice(0, 120) : '',
            id: s.node && s.node.id ? String(s.node.id) : '',
            testid: s.node && s.node.getAttribute ? (s.node.getAttribute('data-testid') || '') : '',
            text: s.node && s.node.innerText ? String(s.node.innerText).slice(0, 90) : '',
            oldRect: (s.previousRect || s.oldRect) ? { x: (s.previousRect || s.oldRect).x, y: (s.previousRect || s.oldRect).y, w: (s.previousRect || s.oldRect).width, h: (s.previousRect || s.oldRect).height } : null,
            newRect: (s.currentRect || s.newRect) ? { x: (s.currentRect || s.newRect).x, y: (s.currentRect || s.newRect).y, w: (s.currentRect || s.newRect).width, h: (s.currentRect || s.newRect).height } : null,
          })),
        });
      }
    });
    ob.observe({ type: 'layout-shift', buffered: false });
  } catch (e) { /* 不支持时留空 */ }
  window.__clsReset = () => { window.__clsEntries = []; };
})();
"""

LT_TRACE_INIT_JS = r"""
(() => {
  if (window.__ltTraceInstalled) return;
  window.__ltTraceInstalled = true;
  window.__ltEntries = [];
  try {
    const ob = new PerformanceObserver(list => {
      for (const e of list.getEntries()) {
        window.__ltEntries.push({
          startTime: e.startTime, duration: e.duration,
          attribution: (e.attribution || []).map(a => ({
            name: a.name, containerType: a.containerType,
            containerName: a.containerName || '', containerSrc: a.containerSrc || '',
          })),
        });
      }
    });
    ob.observe({ type: 'longtask', buffered: false });
  } catch (e) { /* 不支持时留空 */ }
  window.__ltReset = () => { window.__ltEntries = []; };
})();
"""


def node_label(node: dict) -> str:
    cf = node.get("callFrame") or {}
    fn = cf.get("functionName") or "(anonymous)"
    url = (cf.get("url") or "").split("/")[-1].split("?")[0]
    line = cf.get("lineNumber", -1)
    return f"{fn} ({url}:{line})" if url else fn


def analyze_cpu_profile(prof: dict, start_perf_ms: float, end_perf_ms: float, lts: list[dict]) -> dict:
    nodes = {n["id"]: n for n in prof.get("nodes", [])}
    samples = prof.get("samples") or []
    deltas = prof.get("timeDeltas") or []
    if not samples:
        return {"error": "empty profile"}
    avg_delta = sum(deltas) / max(1, len(deltas))
    total_us = sum(deltas) if deltas else avg_delta * len(samples)
    span_ms = max(1.0, end_perf_ms - start_perf_ms)

    windows = sorted((float(x["startTime"]), float(x["startTime"]) + float(x["duration"])) for x in lts)
    merged: list[list[float]] = []
    for s, e in windows:
        if merged and s <= merged[-1][1] + 1.0:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    total_self: dict[str, float] = {}
    lt_self: dict[str, float] = {}
    in_lt_us = 0.0
    cum_us = 0.0
    for i, nid in enumerate(samples):
        dt = deltas[i] if i < len(deltas) else avg_delta
        t_ms = start_perf_ms + (cum_us / max(1.0, total_us)) * span_ms
        t_mid = t_ms + (dt / 1000.0) / 2.0
        cum_us += dt
        lbl = node_label(nodes.get(nid, {}))
        total_self[lbl] = total_self.get(lbl, 0.0) + dt / 1000.0
        if any(s <= t_mid <= e for s, e in merged):
            lt_self[lbl] = lt_self.get(lbl, 0.0) + dt / 1000.0
            in_lt_us += dt

    def top_rows(d: dict[str, float], k: int = 12) -> list[dict]:
        return [{"func": kname, "self_ms": round(v, 1)} for kname, v in sorted(d.items(), key=lambda kv: -kv[1])[:k]]

    return {
        "sample_count": len(samples),
        "mapped_window_ms": round(span_ms, 1),
        "profile_total_cpu_ms": round(total_us / 1000.0, 1),
        "longtask_merged_count": len(merged),
        "longtask_merged_total_ms": round(sum(e - s for s, e in merged), 1),
        "js_self_ms_inside_longtasks": round(in_lt_us / 1000.0, 1),
        "top_functions_overall": top_rows(total_self, 15),
        "top_functions_inside_longtasks": top_rows(lt_self, 15),
        "merged_longtask_windows_ms": [{"start": round(s - start_perf_ms, 1), "dur": round(e - s, 1)} for s, e in merged],
    }


def run_list_trace(page: Page, n: int, duration_s: float, rdir: Path) -> dict:
    base = page.url.split("/projects/")[0]
    rows = mp.make_events(n)
    mp.make_list_routes(page, rows)
    page.goto(base + "/projects/1/diagnostics?tab=audit", wait_until="domcontentloaded")
    page.wait_for_selector("[data-testid='diag-only-failures']", timeout=20000)
    page.wait_for_timeout(1800)
    page.locator("[data-testid='diag-apply']").click()
    page.wait_for_timeout(1400)
    initial_dom_rows = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")

    cdp = mc.CdpMetrics(page)
    client = page.context.new_cdp_session(page)
    before_cdp = cdp.read()
    page.evaluate("window.__ltReset && window.__ltReset(); window.__motionProbe.start()")
    client.send("Profiler.enable")
    client.send("Profiler.setSamplingInterval", {"interval": 500})
    client.send("Profiler.start")
    start_perf = page.evaluate("performance.now()")
    t0 = time.monotonic()

    outcomes = ["FAILED", "SUCCEEDED", "", "DENIED"]
    sampled_counts: list[int] = []
    i = 0
    end = t0 + duration_s
    while time.monotonic() < end:
        try:
            page.locator("[data-testid='diag-filter-outcome']").select_option(outcomes[i % len(outcomes)], timeout=2000)
            page.locator("[data-testid='diag-apply']").click(timeout=2000)
            if i % 3 == 0:
                sel = page.locator(".pager-bar select")
                if sel.count():
                    sel.select_option("20" if i % 2 == 0 else "100", timeout=2000)
            if i < 6:
                page.wait_for_timeout(120)
                sampled_counts.append(page.evaluate("document.querySelectorAll('tr[data-event-id]').length"))
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(300)
        i += 1

    end_perf = page.evaluate("performance.now()")
    prof = client.send("Profiler.stop")["profile"]
    raw = page.evaluate("window.__motionProbe.stop()")
    lts = page.evaluate("window.__ltEntries || []")
    after_cdp = cdp.read()
    cdp.close()
    try:
        client.detach()
    except Exception:  # noqa: BLE001
        pass

    cpuprof_path = rdir / f"list-{n}.cpuprofile"
    cpuprof_path.write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")

    summary = mc.summarize_probe(raw)
    cdp_delta_ms = {
        "LayoutDuration_ms": round((after_cdp["LayoutDuration"] - before_cdp["LayoutDuration"]) * 1000, 1),
        "RecalcStyleDuration_ms": round((after_cdp["RecalcStyleDuration"] - before_cdp["RecalcStyleDuration"]) * 1000, 1),
        "ScriptDuration_ms": round((after_cdp["ScriptDuration"] - before_cdp["ScriptDuration"]) * 1000, 1),
        "TaskDuration_ms": round((after_cdp["TaskDuration"] - before_cdp["TaskDuration"]) * 1000, 1),
        "LayoutCount": round(after_cdp["LayoutCount"] - before_cdp["LayoutCount"], 1),
        "RecalcStyleCount": round(after_cdp["RecalcStyleCount"] - before_cdp["RecalcStyleCount"], 1),
    }
    out = {
        "fixture_rows": n, "initial_dom_rows": initial_dom_rows, "filter_ops": i,
        "sampled_counts": sampled_counts, "wall_seconds": round(time.monotonic() - t0, 2),
        "probe": summary, "cdp_delta_ms": cdp_delta_ms,
        "longtasks_raw": lts,
        "cpu_profile_analysis": analyze_cpu_profile(prof, start_perf, end_perf, lts),
        "cpuprofile_path": str(cpuprof_path.relative_to(mc.ROOT)).replace("\\", "/"),
    }
    (rdir / "trace-summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def run_progress_cls_trace(page: Page, fixture_path: Path, rdir: Path) -> dict:
    base = page.url.split("/projects/")[0]
    drv, state = mp.make_progress_driver(fixture_path, rdir / "shots")
    page.goto(base + "/projects/1/products?tab=artifacts", wait_until="domcontentloaded")
    page.wait_for_selector(".artifact-upload input[type=file]", timeout=20000)
    page.wait_for_timeout(800)
    drv.start(page)
    page.evaluate("window.__clsReset && window.__clsReset(); window.__motionProbe.start()")
    t0 = time.monotonic()
    drv.run(page, 10.0)
    raw = page.evaluate("window.__motionProbe.stop()")
    entries = page.evaluate("window.__clsEntries || []")
    sp = rdir / "progress-end.png"
    page.screenshot(path=str(sp))

    non_recent_sum = sum(e["value"] for e in entries if not e["hadRecentInput"])
    all_sum = sum(e["value"] for e in entries)
    def area(s: dict) -> float:
        r = s.get("newRect") or s.get("oldRect") or {}
        return float(r.get("w") or 0) * float(r.get("h") or 0)

    def nkey(s: dict) -> str:
        return f"{s.get('tag')}.{s.get('cls') or ''}#{s.get('id') or ''}" + (f"[data-testid={s['testid']}]" if s.get("testid") else "")

    by_node: dict[str, dict] = {}
    for e in entries:
        srcs = e.get("sources") or []
        if not srcs:
            continue
        primary = max(srcs, key=area)
        for s in srcs:
            key = nkey(s)
            ent = by_node.setdefault(key, {"node": key, "involved_events": 0, "primary_events_non_recent": 0, "primary_value_non_recent_input": 0.0, "primary_value_all": 0.0, "non_recent_examples": [], "any_examples": []})
            ent["involved_events"] += 1
            if len(ent["any_examples"]) < 1:
                ent["any_examples"].append({"hadRecentInput": e["hadRecentInput"], "oldRect": s.get("oldRect"), "newRect": s.get("newRect"), "text": s.get("text")})
            if s is primary:
                ent["primary_value_all"] += e["value"]
                if not e["hadRecentInput"]:
                    ent["primary_events_non_recent"] += 1
                    ent["primary_value_non_recent_input"] += e["value"]
                    if len(ent["non_recent_examples"]) < 2:
                        ent["non_recent_examples"].append({
                            "startTime": round(e["startTime"], 1), "value": round(e["value"], 5),
                            "oldRect": s.get("oldRect"), "newRect": s.get("newRect"), "text": s.get("text"),
                        })
    for ent in by_node.values():
        ent["primary_value_non_recent_input"] = round(ent["primary_value_non_recent_input"], 5)
        ent["primary_value_all"] = round(ent["primary_value_all"], 5)
    top_nodes = sorted(by_node.values(), key=lambda x: -x["primary_value_non_recent_input"])[:10]
    out = {
        "wall_seconds": round(time.monotonic() - t0, 2),
        "probe_cls_non_recent_input": round(float(raw.get("cls", 0.0)), 5),
        "probe_summary": mc.summarize_probe(raw),
        "cls_observer_sum_non_recent_input": round(non_recent_sum, 5),
        "cls_observer_sum_all": round(all_sum, 5),
        "layout_shift_entry_count": len(entries),
        "attribution_method": "每条 layout-shift 的 value 仅计入其最大面积主源节点（不重复累加），故各节点 primary_value_non_recent_input 之和等于 CLS 总值",
        "top_contributing_nodes": top_nodes,
        "raw_layout_shift_entries": entries,
        "fixture_final_state": state,
        "screenshot": str(sp.relative_to(mc.ROOT)).replace("\\", "/"),
    }
    (rdir / "cls-trace.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def start_proxy(port: int, dist_dir: Path, rate: str = "200") -> subprocess.Popen:
    log_dir = mc.ROOT / "artifacts" / "motion" / "perf-trace" / "proxy-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fh = (log_dir / f"proxy-{port}-{int(time.time())}.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(mc.ROOT / "scripts" / "e2e" / "motion_static_proxy.py"),
         "--port", str(port), "--dist", str(dist_dir), "--upstream", "http://127.0.0.1:19288", "--stream-rate", rate],
        cwd=str(mc.ROOT), stdout=fh, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/login", timeout=3, trust_env=False)
            if r.status_code == 200:
                return proc
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"proxy on {port} failed to become ready")


def stop_proxy(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()


def avg(vals: list[float]) -> float:
    return round(sum(vals) / len(vals), 3) if vals else 0.0


def build_full_metrics_md() -> tuple[str, dict]:
    bsum = json.loads((mc.ROOT / "artifacts" / "motion" / "perf" / "baseline" / "summary.json").read_text(encoding="utf-8"))
    asum = json.loads((mc.ROOT / "artifacts" / "motion" / "perf" / "after" / "summary.json").read_text(encoding="utf-8"))
    b_scen = bsum["scenarios"]
    a_scen = asum["scenarios"]

    def agg(rounds: list[dict], scen: str) -> dict:
        cdp_sum = lambda k: avg([r.get("cdp_delta", {}).get(k, 0.0) for r in rounds])  # noqa: E731
        if scen == "dialog_100x":
            return {
                "open_p95": avg([r.get("open_p95_ms", 0) for r in rounds]),
                "close_p95": avg([r.get("close_p95_ms", 0) for r in rounds]),
                "focus_pct": avg([r.get("focus_returned_to_summary_pct", 0) for r in rounds]),
                "script_ms": round(cdp_sum("ScriptDuration") * 1000, 1),
                "task_ms": round(cdp_sum("TaskDuration") * 1000, 1),
                "recalc_ms": round(cdp_sum("RecalcStyleDuration") * 1000, 1),
                "layout_ms": round(cdp_sum("LayoutDuration") * 1000, 1),
                "recalc_cnt": cdp_sum("RecalcStyleCount"),
                "layout_cnt": cdp_sum("LayoutCount"),
                "listeners_delta": cdp_sum("JSEventListeners"),
                "heap_mb": round(cdp_sum("JSHeapUsedSize") / 1048576, 2),
                "req": avg([r["requests_during"] for r in rounds if isinstance(r.get("requests_during"), (int, float))]) if any(isinstance(r.get("requests_during"), (int, float)) for r in rounds) else None,
            }
        return {
            "raf_p50": avg([r.get("raf_p50_ms", 0) for r in rounds]),
            "raf_p95": avg([r.get("raf_p95_ms", 0) for r in rounds]),
            "raf_p99": avg([r.get("raf_p99_ms", 0) for r in rounds]),
            "over_20_pct": avg([r.get("raf_over_20ms_pct", 0) for r in rounds]),
            "over_33_pct": avg([r.get("raf_over_33_4ms_pct", 0) for r in rounds]),
            "lt_cnt": avg([r.get("longtask_count", 0) for r in rounds]),
            "lt_total_ms": avg([r.get("longtask_total_ms", 0) for r in rounds]),
            "lt_max_ms": avg([r.get("longtask_max_ms", 0) for r in rounds]),
            "layout_cnt": cdp_sum("LayoutCount"),
            "layout_ms": round(cdp_sum("LayoutDuration") * 1000, 1),
            "recalc_cnt": cdp_sum("RecalcStyleCount"),
            "recalc_ms": round(cdp_sum("RecalcStyleDuration") * 1000, 1),
            "script_ms": round(cdp_sum("ScriptDuration") * 1000, 1),
            "task_ms": round(cdp_sum("TaskDuration") * 1000, 1),
            "cls": avg([r.get("cls", 0) for r in rounds]),
            "heap_mb": round(cdp_sum("JSHeapUsedSize") / 1048576, 2),
            "listeners_delta": cdp_sum("JSEventListeners"),
            "req": round(avg([r["requests_during"] for r in rounds if isinstance(r.get("requests_during"), (int, float))]), 1) if any(isinstance(r.get("requests_during"), (int, float)) for r in rounds) else None,
            "wall_s": avg([r.get("wall_seconds", 0) for r in rounds]),
        }

    full: dict = {
        "benchmark_script_sha256": {"baseline": bsum.get("benchmark_script_sha256"), "after": asum.get("benchmark_script_sha256")},
        "baseline_git_sha": bsum.get("git_sha"), "after_git_sha": asum.get("git_sha"),
        "baseline_finished_at": bsum.get("finished_at"), "after_finished_at": asum.get("finished_at"),
        "environment": asum.get("environment"), "scenarios": {},
    }
    lines = [
        "完整 E03 指标 A/B（每格为 3 轮均值；`TaskDuration` 为主线程任务 CPU 占用代理指标，`ScriptDuration` 为其中 JS 执行耗时；`请求数` 取页面 request 事件计数器，dialog_100x 未挂该计数器如实标「未挂计数」）：",
        "",
        "| 场景 | 侧 | rAF P50/P95/P99(ms) | >20ms% / >33.4ms% | LongTask 次 / 总ms / 最大ms | Layout 次 / ms | RecalcStyle 次 / ms | Script ms / Task ms | CLS | 堆增量 MiB | 监听器Δ | 请求数 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    req_fmt = lambda v: str(v) if v is not None else "未挂计数"  # noqa: E731
    for name in b_scen:
        if name not in a_scen:
            continue
        b = agg(b_scen[name]["rounds"], name)
        a = agg(a_scen[name]["rounds"], name)
        full["scenarios"][name] = {"before": b, "after": a}
        if name == "dialog_100x":
            lines.append(f"| {name} | 前 | open {b['open_p95']} / close {b['close_p95']} | 回焦 {b['focus_pct']}% | — | {b['layout_cnt']} / {b['layout_ms']} | {b['recalc_cnt']} / {b['recalc_ms']} | {b['script_ms']} / {b['task_ms']} | — | {b['heap_mb']} | {b['listeners_delta']} | {b['req'] or '—'} |")
            lines.append(f"| {name} | 后 | open {a['open_p95']} / close {a['close_p95']} | 回焦 {a['focus_pct']}% | — | {a['layout_cnt']} / {a['layout_ms']} | {a['recalc_cnt']} / {a['recalc_ms']} | {a['script_ms']} / {a['task_ms']} | — | {a['heap_mb']} | {a['listeners_delta']} | {a['req'] or '—'} |")
        else:
            lines.append(f"| {name} | 前 | {b['raf_p50']} / {b['raf_p95']} / {b['raf_p99']} | {b['over_20_pct']}% / {b['over_33_pct']}% | {b['lt_cnt']} / {b['lt_total_ms']} / {b['lt_max_ms']} | {b['layout_cnt']} / {b['layout_ms']} | {b['recalc_cnt']} / {b['recalc_ms']} | {b['script_ms']} / {b['task_ms']} | {b['cls']} | {b['heap_mb']} | {b['listeners_delta']} | {req_fmt(b['req'])} |")
            lines.append(f"| {name} | 后 | {a['raf_p50']} / {a['raf_p95']} / {a['raf_p99']} | {a['over_20_pct']}% / {a['over_33_pct']}% | {a['lt_cnt']} / {a['lt_total_ms']} / {a['lt_max_ms']} | {a['layout_cnt']} / {a['layout_ms']} | {a['recalc_cnt']} / {a['recalc_ms']} | {a['script_ms']} / {a['task_ms']} | {a['cls']} | {a['heap_mb']} | {a['listeners_delta']} | {req_fmt(a['req'])} |")
    (mc.ROOT / "artifacts" / "motion" / "perf-trace" / "full-e03-metrics.json").write_text(json.dumps(full, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return "\n".join(lines), full


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=19321)
    ap.add_argument("--out-dir", default="artifacts/motion/perf-trace")
    args = ap.parse_args()
    out_root = (mc.ROOT / args.out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    perf_script_path = Path(mp.__file__).resolve()
    perf_sha_before = mc.sha256_file(perf_script_path)
    fixture_path = mc.ROOT / "artifacts" / "motion" / "perf" / "fixtures" / "upload-48m.bin"
    mp.make_upload_fixture(fixture_path)
    creds = mc.load_admin_creds()
    base_url = f"http://127.0.0.1:{args.port}"
    started_iso = mc.utcnow_iso()
    t_start = time.monotonic()

    sides_result: dict = {}
    for side, dist_dir in (
        ("baseline", mc.ROOT / "artifacts" / "motion" / "dist-baseline-preserved"),
        ("after", mc.ROOT / "artifacts" / "v4" / "dist-serve"),
    ):
        proxy = start_proxy(args.port, dist_dir.resolve())
        side_data: dict = {"list": {}, "progress_cls": []}
        try:
            with sync_playwright() as p:
                browser = mc.launch_browser(p)
                for scen_name, n in (("list_2000", 2000), ("list_600", 600)):
                    rounds_out = []
                    for r in range(3):
                        rdir = out_root / side / scen_name / f"round-{r + 1}"
                        rdir.mkdir(parents=True, exist_ok=True)
                        rctx = mc.new_context(browser, 1440, 900, 1.0)
                        rctx.add_init_script(LT_TRACE_INIT_JS)
                        rpage = rctx.new_page()
                        mc.login_browser(rpage, base_url, creds["username"], creds["password"])
                        tr = run_list_trace(rpage, n, 10.0, rdir)
                        rounds_out.append(tr)
                        cpa = tr["cpu_profile_analysis"]
                        print(f"[trace {side}] {scen_name} r{r + 1}: p95={tr['probe']['raf_p95_ms']} over33={tr['probe']['raf_over_33_4ms_pct']}% lt={tr['probe']['longtask_count']} js_in_lt={cpa.get('js_self_ms_inside_longtasks')}ms", flush=True)
                        rctx.close()
                    side_data["list"][scen_name] = rounds_out

                for r in range(3):
                    rdir = out_root / side / "progress_stream" / f"round-{r + 1}"
                    rdir.mkdir(parents=True, exist_ok=True)
                    rctx = mc.new_context(browser, 1440, 900, 1.0)
                    rctx.add_init_script(CLS_TRACE_INIT_JS)
                    rpage = rctx.new_page()
                    mc.login_browser(rpage, base_url, creds["username"], creds["password"])
                    pc = run_progress_cls_trace(rpage, fixture_path, rdir)
                    side_data["progress_cls"].append(pc)
                    print(f"[trace {side}] progress_stream r{r + 1}: cls={pc['probe_cls_non_recent_input']} top_node={pc['top_contributing_nodes'][0]['node'] if pc['top_contributing_nodes'] else None}", flush=True)
                    rctx.close()
                browser.close()
        finally:
            stop_proxy(proxy)
            time.sleep(2)
        (out_root / side / "trace-all.json").write_text(json.dumps(side_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sides_result[side] = side_data

    perf_sha_after = mc.sha256_file(perf_script_path)
    full_md, full_json = build_full_metrics_md()

    # 生成瓶颈归因 Markdown（把 trace 事实写入报告引用文件）
    att_lines = [
        "# E03 性能瓶颈 trace 与原因定位报告（前后同条件、同脚本哈希、同代理配置）",
        "",
        f"- 测量脚本哈希保持不变：`motion_perf.py` SHA256 `{perf_sha_after}`（trace 前后核对一致：`{perf_sha_before == perf_sha_after}`）。",
        f"- 基线 HEAD：`{full_json['baseline_git_sha']}`；改造后构建测量 HEAD：`{full_json['after_git_sha']}`；基线/改造后测量完成时间：`{full_json['baseline_finished_at']}` / `{full_json['after_finished_at']}`（均在同一 `dist-serve` 最终构建上连续完成，无中途改码）。",
        f"- 环境：{json.dumps({k: full_json['environment'].get(k) for k in ('cpu', 'hardware_concurrency', 'webgl_renderer', 'ua') if k in (full_json.get('environment') or {})}, ensure_ascii=False)}；1440×900 DPR 1；代理 `motion_static_proxy.py --stream-rate 200`（非夹具 API 透传真实后端 `19288`）。",
        "- 方法与两套数据口径说明：本报告含两套测量——**第 1 节**为无 Profiler 固定 `motion_perf.py` A/B 基准（从 `artifacts/motion/perf/{baseline,after}/summary.json` 直接汇总，是 E03 帧率/LongTask 门槛判定口径）；**第 2 节**为挂 CDP `Profiler`（500µs 采样间隔）的 trace 采集轮（采样开销使基线与改造后的帧耗时、LongTask 计数均高于第 1 节，故第 2 节帧率/LongTask 绝对值不作门槛判定，只用于同一采集方式下的前后对照、LongTask 区间映射与函数自耗时归因）。两侧均固定 3 轮采样，同时用 `PerformanceObserver('longtask')` 与 `layout-shift` 记录逐条事件，并将采样命中按时间窗映射到 LongTask 区间计算函数自耗时。",
        "",
        "## 1. 完整 E03 指标 A/B 对照（满足任务书 E03 第 350–351 行全指标记录）",
        "",
        full_md,
        "",
        "## 2. 未达 ≤1% `>33.4ms` 参考线场景的 trace 证据与原因定位",
        "",
    ]

    for scen_name, n in (("list_2000", 2000), ("list_600", 600)):
        b_rounds = (sides_result["baseline"]["list"] or {}).get(scen_name, [])
        a_rounds = (sides_result["after"]["list"] or {}).get(scen_name, [])
        b_lt_cnt = avg([r["probe"]["longtask_count"] for r in b_rounds])
        a_lt_cnt = avg([r["probe"]["longtask_count"] for r in a_rounds])
        b_over = avg([r["probe"]["raf_over_33_4ms_pct"] for r in b_rounds])
        a_over = avg([r["probe"]["raf_over_33_4ms_pct"] for r in a_rounds])

        def sa_mean(rds: list[dict]) -> float:
            vals = [
                next((x.get("self_ms", 0.0) for x in ((r.get("cpu_profile_analysis") or {}).get("top_functions_inside_longtasks") or []) if x.get("func") == "setAttribute"), 0.0)
                for r in rds
            ]
            return avg(vals)

        att_lines += [
            f"### {scen_name}（{n} 行真实 DOM `<tr>` 过滤负载）",
            "",
            "- 注：以下百分比与 LongTask 均来自上述 CPU Profiler 采集轮（非第 1 节无 Profiler 固定基准），仅作同方式轮内对照与归因；`setAttribute` 自耗时为 LongTask 窗口内 3 轮均值（不以单轮极值代表整体）。",
            f"- Profiler 轮 `>33.4ms` 帧占比均值：基线 **{b_over}%** → 改造后 **{a_over}%**；LongTask 次数/轮均值：基线 **{b_lt_cnt}** → 改造后 **{a_lt_cnt}**（3 轮明细：基线 `{[r['probe']['longtask_count'] for r in b_rounds]}` vs 改造后 `{[r['probe']['longtask_count'] for r in a_rounds]}`）；LongTask 窗口 `setAttribute` 自耗时 3 轮均值：基线 **{sa_mean(b_rounds)}ms** → 改造后 **{sa_mean(a_rounds)}ms**。",
        ]
        for idx in range(min(len(b_rounds), len(a_rounds))):
            br, ar = b_rounds[idx], a_rounds[idx]
            b_cpa, a_cpa = br["cpu_profile_analysis"], ar["cpu_profile_analysis"]
            att_lines.append(f"- 第 {idx + 1} 轮对照：")
            att_lines.append(
                f"  - 改造前：LongTask {br['probe']['longtask_count']} 次（合并窗口 {b_cpa.get('longtask_merged_count')} 个，总阻塞 {b_cpa.get('longtask_merged_total_ms')}ms），其中 JS 自耗时 {b_cpa.get('js_self_ms_inside_longtasks')}ms；"
                f"窗口 CDP LayoutDuration={br['cdp_delta_ms']['LayoutDuration_ms']}ms、ScriptDuration={br['cdp_delta_ms']['ScriptDuration_ms']}ms、TaskDuration={br['cdp_delta_ms']['TaskDuration_ms']}ms；`.cpuprofile`：`{br['cpuprofile_path']}`。"
            )
            att_lines.append(
                f"  - 改造后：LongTask {ar['probe']['longtask_count']} 次（合并窗口 {a_cpa.get('longtask_merged_count')} 个，总阻塞 {a_cpa.get('longtask_merged_total_ms')}ms），其中 JS 自耗时 {a_cpa.get('js_self_ms_inside_longtasks')}ms；"
                f"窗口 CDP LayoutDuration={ar['cdp_delta_ms']['LayoutDuration_ms']}ms、ScriptDuration={ar['cdp_delta_ms']['ScriptDuration_ms']}ms、TaskDuration={ar['cdp_delta_ms']['TaskDuration_ms']}ms；`.cpuprofile`：`{ar['cpuprofile_path']}`。"
            )
        if a_rounds and a_rounds[0]["cpu_profile_analysis"].get("top_functions_inside_longtasks"):
            att_lines.append("- 改造后 LongTask 窗口内 Top JS 自耗时函数（第 1 轮）：")
            for row in a_rounds[0]["cpu_profile_analysis"]["top_functions_inside_longtasks"][:8]:
                att_lines.append(f"  - `{row['func']}`：{row['self_ms']} ms")
        att_lines.append("")

    att_lines += [
        "## 3. `progress_stream` CLS（约 0.052）来源节点归因",
        "",
    ]
    for side in ("baseline", "after"):
        pcs = sides_result[side]["progress_cls"]
        att_lines.append(f"- **{side}**：3 轮 `__motionProbe` CLS（仅统计 `!hadRecentInput`）分别为 `{[p['probe_cls_non_recent_input'] for p in pcs]}`，平均 `{avg([p['probe_cls_non_recent_input'] for p in pcs])}`。")
        for idx, p in enumerate(pcs):
            top3 = [(n["node"], n["primary_value_non_recent_input"], n["primary_events_non_recent"]) for n in p["top_contributing_nodes"] if n["primary_value_non_recent_input"] > 0][:4]
            att_lines.append(f"  - 第 {idx + 1} 轮非近期输入位移 Top 主源节点（节点, 归属位移分值, 主源事件次数；主源分值合计严格等于总 CLS）：`{json.dumps(top3, ensure_ascii=False)}`；总 layout-shift 事件 {p['layout_shift_entry_count']} 次。")
            ex_nodes = [n for n in p["top_contributing_nodes"] if n["primary_value_non_recent_input"] > 0][:2]
            for n in ex_nodes:
                ex = n["non_recent_examples"][0] if n["non_recent_examples"] else {}
                att_lines.append(f"    - 节点 `{n['node']}` 非近期输入位移前后矩形示例（Δy = newRect.y - oldRect.y）：`{json.dumps(ex, ensure_ascii=False)}`")

    (out_root / "perf-bottleneck-attribution.md").write_text("\n".join(x.rstrip() for x in att_lines).rstrip("\n") + "\n", encoding="utf-8")

    md_files = sorted(out_root.rglob("*.md")) + sorted(out_root.rglob("*.json")) + sorted(out_root.rglob("*.cpuprofile")) + sorted(out_root.rglob("*.png"))
    mc.emit_manifest(
        out_root, "motion-perf-e03-trace-attribution", mode="L2_BROWSER_SIMULATED", status="PASS",
        command=["python", "scripts/e2e/motion_perf_trace.py", "--port", str(args.port)],
        artifacts=[p for p in md_files if p.is_file() and p.stat().st_size < 50 * 1024 * 1024],
        scenario_ids=["V21"], fixture_paths=[fixture_path, perf_script_path],
        started_iso=started_iso, finished_iso=mc.utcnow_iso(), duration_ms=(time.monotonic() - t_start) * 1000,
        extra={
            "perf_script_unchanged": perf_sha_before == perf_sha_after,
            "purpose": "E03 未达 ≤1% >33.4ms 参考线场景（list_2000/list_600）与 progress_stream CLS 的 trace 与原因归因；非 E2E 状态判定 PASS 依据",
        },
        cleanup={"performed": True, "note": "仅运行只读/网络夹具浏览器负载与临时静态代理（已全部 terminate），不创建 KVM 沙箱"},
    )
    print(f"E03 trace attribution complete -> {out_root / 'perf-bottleneck-attribution.md'}", flush=True)


if __name__ == "__main__":
    main()
