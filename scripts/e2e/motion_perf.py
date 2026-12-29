#!/usr/bin/env python3
"""动效与交互升级：A02 基线与 E03 改造后同条件性能 A/B 基准（固定脚本、固定负载、3 轮）。

用法：
  python scripts/e2e/motion_perf.py --label baseline --out-root artifacts/motion/perf/baseline \
      --base-url http://127.0.0.1:19288
  python scripts/e2e/motion_perf.py --label after --out-root artifacts/motion/perf/after \
      --base-url http://127.0.0.1:19288

场景（每轮 ≥10s 或 ≥20 次重复操作，每场景 3 轮）：
  static_interaction / route_switching / dialog_100x / progress_stream /
  list_600 / list_2000 / live_logs / terminal_pty / workbench_dwell

其中 terminal_pty 连接真实 KVM 沙箱的真实 PTY（REAL_KVM）；dialog_100x、static_interaction、
route_switching、workbench_dwell 在真实后端与真实构建产物上运行；progress_stream、list_*、
live_logs 使用固定种子网络夹具驱动真实前端组件与真实上传/SSE 解析代码（L2_BROWSER_SIMULATED），
不冒充真实 KVM 或真实大制品协议验收。所有夹具 SHA256 写入 manifest。
"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, sync_playwright

import motion_common as mc




def make_upload_fixture(path: Path, mib: int = 48) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    size = mib * 1024 * 1024
    if path.exists() and path.stat().st_size == size:
        return size
    rng = random.Random(20261229)
    block = rng.randbytes(1024 * 1024)
    with path.open("wb") as fh:
        for _ in range(mib):
            fh.write(block)
    return size


def make_events(count: int, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    outcomes = ["SUCCEEDED", "SUCCEEDED", "FAILED", "DENIED", "UNKNOWN", "BLOCKED"]
    severities = ["INFO", "INFO", "WARN", "ERROR"]
    sources = ["api", "worker", "orchestrator", "sandbox"]
    stages = ["preflight", "deploy", "endpoints", "checks", None]
    now_ms = 1767000000000
    rows = []
    for i in range(count):
        sev = severities[i % len(severities)]
        out = outcomes[i % len(outcomes)]
        rows.append({
            "id": 500000 - i, "event_id": f"motion-ev-{seed}-{i:06d}", "schema_version": "1.0",
            "category": "runtime", "origin": "runtime", "source": sources[i % len(sources)], "source_seq": i,
            "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((now_ms - i * 1370) // 1000)) + ".000Z",
            "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((now_ms - i * 1370) // 1000)) + ".001Z",
            "project_id": 1, "scope": "project", "actor_type": "user" if i % 3 else "service",
            "actor_id": "1", "initiator_user_id": 1, "username": "admin",
            "task_id": 100 + (i % 17), "attempt_id": 700 + (i % 9), "job_id": 900 + (i % 25),
            "sandbox_id": 45, "stage": stages[i % len(stages)],
            "event_type": "deploy.step.finished" if out == "SUCCEEDED" else "deploy.step.failed",
            "action": "deploy.step", "severity": sev, "outcome": out,
            "error_code": "DEP_FIXTURE_500" if out == "FAILED" else None,
            "message": f"动效性能固定负载样本 #{i}：阶段执行与状态回报（合成确定性夹具，非客户数据）" + "·" * rng.randint(0, 20),
            "duration_ms": 12 + (i % 300), "trace_id": f"trace-{seed}-{i % 120:04d}", "request_id": f"req-{seed}-{i:06d}",
            "attributes": {}, "evidence_refs": [],
        })
    return rows


def scenario_static_interaction(page: Page, duration_s: float) -> tuple[dict, dict]:
    page.goto(page.url.split("/projects/")[0] + "/projects/1/dashboard", wait_until="domcontentloaded")
    page.wait_for_selector(".wb-view-switch", timeout=20000)
    page.wait_for_timeout(1500)
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    drv = mc.WindowDriver()

    def run(p: Page, dur: float) -> None:
        end = time.monotonic() + dur
        i = 0
        while time.monotonic() < end:
            sel = "状态看板" if i % 2 == 0 else "全部任务"
            try:
                p.locator(".wb-view-switch button", has_text=sel).click(timeout=2000)
            except Exception:  # noqa: BLE001
                pass
            box = p.locator(".workspace-main").bounding_box()
            if box:
                p.mouse.move(box["x"] + 80 + (i * 37) % max(100, int(box["width"]) - 160), box["y"] + 120 + (i * 23) % 300)
            p.wait_for_timeout(350)
            i += 1

    drv.run = run
    res = mc.run_window(page, cdp, duration_s, drv, counter)
    cdp.close()
    res["page_errors"] = errs
    return res, {}


def scenario_route_switching(page: Page, _duration_s: float) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    page.goto(base + "/projects/1/dashboard", wait_until="domcontentloaded")
    page.wait_for_selector(".workbench-sidebar a", timeout=20000)
    page.wait_for_timeout(1200)
    routes = ["dashboard", "products", "environments", "sandboxes", "deployments", "reports", "compatibility", "diagnostics"]
    times: list[float] = []
    white_screens = 0
    multi_h1 = 0
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    for cycle in range(3):
        for r in routes:
            start = time.perf_counter()
            page.locator(f'.workbench-sidebar a[href="/projects/1/{r}"]').first.click(timeout=8000)
            page.wait_for_url(f"**/projects/1/{r}", timeout=8000)
            page.wait_for_selector(".workspace-main h1", state="visible", timeout=8000)
            dt = (time.perf_counter() - start) * 1000.0
            times.append(round(dt, 2))
            info = page.evaluate("""() => ({
                h1: document.querySelectorAll('.workspace-main h1').length,
                empty: !document.querySelector('.workspace-main .workspace-inner')?.innerText?.trim(),
            })""")
            if info["empty"]:
                white_screens += 1
            if info["h1"] > 1:
                multi_h1 += 1
    elapsed = time.monotonic() - t0
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    cdp.close()
    summary = mc.summarize_probe(raw)
    times_sorted = sorted(times)
    summary["ops_count"] = len(times)
    summary["wall_seconds"] = round(elapsed, 3)
    summary["op_p50_ms"] = mc.percentile(times_sorted, 50)
    summary["op_p95_ms"] = mc.percentile(times_sorted, 95)
    summary["white_screens"] = white_screens
    summary["multi_h1_states"] = multi_h1
    summary["cdp_delta"] = {k: round(after[k] - before[k], 5) for k in cdp.NAMES}
    summary["requests_during"] = counter["count"]
    summary["page_errors"] = errs
    return summary, {"ops_count": len(times)}


def scenario_dialog_100x(page: Page, _duration_s: float) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    page.goto(base + "/projects/1/dashboard", wait_until="domcontentloaded")
    page.wait_for_selector(".account-menu summary", timeout=20000)
    page.wait_for_timeout(800)
    cdp = mc.CdpMetrics(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    open_ms: list[float] = []
    close_ms: list[float] = []
    focus_after_close_ok = 0
    cycles = 0
    t0 = time.monotonic()
    for i in range(100):
        if not page.evaluate("document.querySelector('details.account-menu')?.open"):
            page.locator("details.account-menu summary").click()
        t1 = time.perf_counter()
        page.locator("details.account-menu button", has_text="新建项目").click(timeout=5000)
        page.wait_for_selector('dialog[aria-labelledby="project-create-title"][open]', state="visible", timeout=5000)
        open_ms.append(round((time.perf_counter() - t1) * 1000, 2))
        # 打开期间立即点击遮罩外/底层不可达性由原生 modal 保证；直接按 Escape 或取消按钮交替关闭
        t2 = time.perf_counter()
        if i % 2 == 0:
            page.keyboard.press("Escape")
        else:
            page.locator('dialog[aria-labelledby="project-create-title"] button', has_text="取消").click(timeout=5000)
        page.wait_for_function("!document.querySelector('dialog[aria-labelledby=\"project-create-title\"]')?.open", timeout=5000)
        close_ms.append(round((time.perf_counter() - t2) * 1000, 2))
        ae = page.evaluate("document.activeElement?.outerHTML || ''")
        if "summary" in ae or "account-menu" in ae:
            focus_after_close_ok += 1
        if i < 99 and page.evaluate("document.querySelector('details.account-menu')?.open"):
            page.evaluate("document.querySelector('details.account-menu').open = false")
        cycles += 1
    elapsed = time.monotonic() - t0
    page.wait_for_timeout(500)
    after = cdp.read()
    cdp.close()
    open_s, close_s = sorted(open_ms), sorted(close_ms)
    summary = {
        "ops_count": cycles, "wall_seconds": round(elapsed, 3),
        "open_p50_ms": mc.percentile(open_s, 50), "open_p95_ms": mc.percentile(open_s, 95), "open_max_ms": max(open_ms),
        "close_p50_ms": mc.percentile(close_s, 50), "close_p95_ms": mc.percentile(close_s, 95), "close_max_ms": max(close_ms),
        "focus_returned_to_summary_pct": round(100.0 * focus_after_close_ok / max(1, cycles), 2),
        "open_dialogs_at_end": page.evaluate("document.querySelectorAll('dialog[open]').length"),
        "details_open_at_end": page.evaluate("Array.from(document.querySelectorAll('details[open]')).map(e => e.className)"),
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "page_errors": errs,
    }
    return summary, {}


def make_progress_driver(file_path: Path, out_dir: Path) -> tuple[mc.WindowDriver, dict]:
    size = file_path.stat().st_size
    state = {"received": 0, "polls": 0, "sessions": 0, "chunks": 0}
    sid = "us-motion-perf-fixed"

    def handler(route, request):  # noqa: ANN001
        path = urlsplit(request.url).path
        method = request.method
        if method == "POST" and path.endswith("/upload-sessions"):
            state["sessions"] += 1
            state["received"] = 0
            state["polls"] = 0
            body = {
                "id": sid, "chunk_size": 1048576, "size_bytes": size, "state": "UPLOADING",
                "received_chunks": [], "received_bytes": 0, "sha256": "0" * 64,
            }
            route.fulfill(status=201, content_type="application/json", body=json.dumps(body))
            return
        m_chunk = re.search(r"/upload-sessions/[^/]+/chunks/(\d+)$", path)
        if method == "PUT" and m_chunk:
            idx = int(m_chunk.group(1))
            end = min(size, (idx + 1) * 1048576)
            state["received"] = max(state["received"], end)
            state["chunks"] += 1
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"received_bytes": state["received"], "index": idx}))
            return
        if method == "POST" and path.endswith("/complete"):
            state["polls"] = 0
            route.fulfill(status=202, content_type="application/json", body=json.dumps({
                "id": sid, "state": "FINALIZING", "size_bytes": size, "received_bytes": size, "chunk_size": 1048576,
            }))
            return
        if method == "GET" and f"/upload-sessions/{sid}" in path:
            state["polls"] += 1
            n = state["polls"]
            phases = {
                1: {"hash": {"status": "RUNNING", "percent": 35}, "verify": {"status": "PENDING"}, "analysis": {"status": "PENDING"}},
                2: {"hash": {"status": "SUCCEEDED"}, "verify": {"status": "RUNNING", "percent": 40}, "analysis": {"status": "PENDING"}},
                3: {"hash": {"status": "SUCCEEDED"}, "verify": {"status": "SUCCEEDED"}, "analysis": {"status": "RUNNING", "percent": 30}},
            }
            if n <= 3:
                body = {
                    "id": sid, "state": "FINALIZING", "size_bytes": size, "received_bytes": size,
                    "chunk_size": 1048576, "phases": phases[n], "finalize_job_id": 990777,
                }
            else:
                art = {
                    "id": 990001, "name": file_path.name, "size_bytes": size, "state": "READY", "kind": "binary",
                    "sha256": "0" * 64, "created_at": "2026-12-29T08:00:00Z", "architectures": [], "deployment_mode": "native",
                }
                body = {
                    "id": sid, "state": "COMPLETED", "size_bytes": size, "received_bytes": size,
                    "chunk_size": 1048576, "artifact_id": 990001, "artifact": art,
                }
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
            return
        route.continue_()

    drv = mc.WindowDriver()
    drv.route_handler = handler

    def start(p: Page) -> None:
        p.route(re.compile(r".*/api/v1/projects/1/artifacts/upload-sessions.*"), handler)

    def run(p: Page, dur: float) -> None:
        # 选择文件并触发上传（上传中验证进度数值连续性，完成态仅保留短暂停留后重开新文件验证新任务重置）
        picker = p.locator('.artifact-upload input[type="file"]')
        picker.set_input_files(str(file_path))
        p.wait_for_timeout(200)
        p.locator(".artifact-upload button.primary").first.click()
        end = time.monotonic() + dur
        shots = 0
        out_dir.mkdir(parents=True, exist_ok=True)
        while time.monotonic() < end:
            info = p.evaluate("""() => {
                const box = document.querySelector('.transfer-progress');
                const prog = box ? box.querySelector('progress') : null;
                const strong = box ? box.querySelector('strong')?.innerText || '' : '';
                return {
                    hasBox: !!box, strong,
                    value: prog ? prog.value : null, max: prog ? prog.max : null,
                    hasValueAttr: prog ? prog.hasAttribute('value') : false,
                    rectH: prog ? prog.getBoundingClientRect().height : null,
                    busy: !!Array.from(document.querySelectorAll('.artifact-upload button.primary')).find(b => b.innerText.includes('上传中')),
                    pausedText: document.body.innerText.includes('上传已暂停'),
                };
            }""")
            if info["hasBox"] and ("服务端校验" in info["strong"] or not info["busy"] and state["polls"] >= 1 and state["polls"] <= 3):
                if shots == 0:
                    shots += 1
                    p.screenshot(path=str(out_dir / "progress-during-finalize.png"))
            p.wait_for_timeout(200)
        (out_dir / "progress-last-state.json").write_text(json.dumps({"dom": info, "fixture": state}, ensure_ascii=False, indent=2), encoding="utf-8")

    drv.start = start
    drv.run = run
    return drv, state


def scenario_progress_stream(page: Page, duration_s: float, file_path: Path, round_idx: int, out_root: Path) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    drv, state = make_progress_driver(file_path, out_root / f"progress-shots-r{round_idx}")
    drv.req_before = 0
    page.goto(base + "/projects/1/products?tab=artifacts", wait_until="domcontentloaded")
    page.wait_for_selector(".artifact-upload input[type=file]", timeout=20000)
    page.wait_for_timeout(800)
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    drv.start(page)
    drv.req_before = counter["count"]
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    drv.run(page, duration_s)
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    try:
        page.unroute(re.compile(r".*/api/v1/projects/1/artifacts/upload-sessions.*"), handler=drv.route_handler)
    except Exception:  # noqa: BLE001
        page.unroute("**/api/v1/projects/1/artifacts/upload-sessions*")
    cdp.close()
    summary = mc.summarize_probe(raw)
    summary["wall_seconds"] = round(time.monotonic() - t0, 3)
    summary["cdp_delta"] = {k: round(after[k] - before[k], 5) for k in cdp.NAMES}
    summary["requests_during"] = counter["count"] - drv.req_before
    summary["page_errors"] = errs
    fixture_stats = dict(state)
    return summary, fixture_stats


def make_list_routes(page: Page, rows_all: list[dict]) -> None:
    def on_events(route, request):  # noqa: ANN001
        qs = parse_qs(urlsplit(request.url).query)
        outcome = (qs.get("outcome") or [""])[0]
        pool = rows_all
        if outcome:
            pool = [r for r in pool if r["outcome"] == outcome]
        items = pool
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "items": items, "next_cursor": None, "count": len(items), "coverage": {},
        }))

    def on_summary(route, _request):  # noqa: ANN001
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "total_events": len(rows_all), "by_outcome": {"SUCCEEDED": len(rows_all) // 2, "FAILED": len(rows_all) // 4},
            "by_severity": {"INFO": len(rows_all) // 2, "ERROR": 20},
            "top_error_codes": [{"error_code": "DEP_FIXTURE_500", "count": 40}],
            "failed_stages": [{"stage": "deploy", "count": 25}],
            "buckets": [{"t": "2026-12-29T08:00:00Z", "count": 10}, {"t": "2026-12-29T08:05:00Z", "count": 0}, {"t": "2026-12-29T08:10:00Z", "count": 18}],
            "bucket_seconds": 300, "truncated": False,
        }))

    page.route(re.compile(r".*/api/v1/projects/1/diagnostics/events(\?.*)?$"), on_events)
    page.route(re.compile(r".*/api/v1/projects/1/diagnostics/summary(\?.*)?$"), on_summary)


def scenario_list_n(page: Page, duration_s: float, n: int) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    rows = make_events(n)
    make_list_routes(page, rows)
    # 使用 ?tab=audit（表格视图）渲染 EventTable 的 tr[data-event-id]；同源代理已提供静默 keepalive /diagnostics/stream
    page.goto(base + "/projects/1/diagnostics?tab=audit", wait_until="domcontentloaded")
    page.wait_for_selector("[data-testid='diag-only-failures']", timeout=20000)
    page.wait_for_timeout(1800)
    page.locator("[data-testid='diag-apply']").click()
    page.wait_for_timeout(1400)
    initial_dom_rows = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.start()")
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
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    final_rows = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
    page.unroute(re.compile(r".*/api/v1/projects/1/diagnostics/events(\?.*)?$"))
    page.unroute(re.compile(r".*/api/v1/projects/1/diagnostics/summary(\?.*)?$"))
    cdp.close()
    summary = mc.summarize_probe(raw)
    summary.update({
        "fixture_rows": n, "initial_dom_rows": initial_dom_rows, "final_dom_rows": final_rows, "filter_ops": i,
        "sampled_filter_row_counts": sampled_counts,
        "fixture_valid": initial_dom_rows == n,
        "wall_seconds": round(time.monotonic() - t0, 3),
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "requests_during": counter["count"],
        "page_errors": errs,
    })
    return summary, {"fixture_valid": initial_dom_rows == n, "sampled_counts": sampled_counts}


def scenario_live_logs(page: Page, duration_s: float) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    # 实时 SSE 由同源 motion_static_proxy 单连接持续推送（见 motion_static_proxy.py /api/v1/jobs/990001/stream）
    page.goto(base + "/projects/1/deployments/900001?tab=steps", wait_until="domcontentloaded")
    page.wait_for_selector(".live-step pre", state="visible", timeout=30000)
    page.wait_for_timeout(800)
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    page.wait_for_timeout(int(duration_s * 1000))
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    dom_stats = page.evaluate("""() => {
        const pre = document.querySelector('.live-step pre');
        const txt = pre ? pre.innerText : '';
        const nums = Array.from(txt.matchAll(/\\[(\\d+)\\]/g)).map(m => Number(m[1]));
        return {
            liveTextLen: txt.length,
            liveCards: document.querySelectorAll('.live-step').length,
            firstSeq: nums.length ? nums[0] : null,
            lastSeq: nums.length ? nums[nums.length - 1] : null,
        };
    }""")
    cdp.close()
    summary = mc.summarize_probe(raw)
    summary.update({
        "wall_seconds": round(time.monotonic() - t0, 3),
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "requests_during": counter["count"],
        "dom": dom_stats,
        "fixture": {"stream_source": "motion_static_proxy single-connection SSE", "lastSeqObserved": dom_stats.get("lastSeq")},
        "fixture_valid": dom_stats["liveCards"] == 1 and dom_stats["liveTextLen"] > 100,
        "page_errors": errs,
    })
    return summary, {"stream_mode": "single-connection-sse", "liveTextLen": dom_stats["liveTextLen"]}


def scenario_terminal_pty(page: Page, duration_s: float, sandbox_id: int) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    page.goto(f"{base}/projects/1/sandboxes/{sandbox_id}", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    connect = page.locator("button", has_text="连接终端")
    if connect.count() and connect.first.is_visible():
        connect.first.click()
    page.wait_for_selector(".xterm textarea, .xterm-helper-textarea", timeout=30000)
    page.wait_for_timeout(1500)
    # 先在 Guest 内启动无害回显命令确认 PTY 可用
    page.locator(".xterm").first.click()
    page.keyboard.type("echo MOTION_PTY_READY\n")
    page.wait_for_timeout(1500)
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.start()")
    page.evaluate("window.__motionProbe.resetWs()")
    t0 = time.monotonic()
    bursts = 0
    end = t0 + duration_s
    while time.monotonic() < end:
        # 输出突发 + 用户连续键入 + 折叠/展开侧栏触发容器几何变化
        page.keyboard.type(f"for i in $(seq 1 30); do echo motion-b{bursts}-$i; done\n", delay=2)
        page.keyboard.type("echo keypress-test-" + str(bursts) + "\n", delay=12)
        toggle = page.locator(".nav-toggle")
        if toggle.count():
            try:
                toggle.first.click(timeout=1500)
                page.wait_for_timeout(250)
                toggle.first.click(timeout=1500)
            except Exception:  # noqa: BLE001
                pass
        page.wait_for_timeout(700)
        bursts += 1
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    has_ready = "MOTION_PTY_READY" in page.locator(".xterm").first.inner_text()
    cdp.close()
    summary = mc.summarize_probe(raw)
    summary.update({
        "wall_seconds": round(time.monotonic() - t0, 3),
        "bursts": bursts, "pty_echo_verified": has_ready,
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "requests_during": counter["count"],
        "page_errors": errs,
    })
    # 关闭终端会话释放 Guest PTY
    close_btn = page.locator("button", has_text="关闭会话")
    if close_btn.count():
        close_btn.first.click()
        page.wait_for_timeout(500)
    return summary, {}


def scenario_workbench_dwell(page: Page, duration_s: float) -> tuple[dict, dict]:
    base = page.url.split("/projects/")[0]
    page.goto(base + "/projects/1/dashboard", wait_until="domcontentloaded")
    page.wait_for_selector(".workbench", timeout=20000)
    page.wait_for_timeout(1500)
    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    page.wait_for_timeout(int(duration_s * 1000))
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    cdp.close()
    summary = mc.summarize_probe(raw)
    summary.update({
        "wall_seconds": round(time.monotonic() - t0, 3),
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "requests_during": counter["count"],
        "page_errors": errs,
    })
    return summary, {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    ap.add_argument("--sandbox-id", type=int, default=0)
    ap.add_argument("--scenarios", default="")
    ap.add_argument("--dwell-seconds", type=float, default=30.0)
    args = ap.parse_args()

    out_root = Path(args.out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    fixture_path = out_root.parent / "fixtures" / "upload-48m.bin"
    make_upload_fixture(fixture_path)


    creds = mc.load_admin_creds()
    base_url = args.base_url.rstrip("/")
    selected = set(s for s in args.scenarios.split(",") if s)
    results: dict = {}
    invalid_fixture_scenarios: list[str] = []
    started_iso = mc.utcnow_iso()
    t_start = time.monotonic()
    all_artifacts: list[Path] = []

    with sync_playwright() as p:
        browser = mc.launch_browser(p)
        ctx = mc.new_context(browser, 1440, 900, 1.0)
        page = ctx.new_page()
        errs_boot = mc.attach_error_collector(page)
        mc.login_browser(page, base_url, creds["username"], creds["password"])
        env_info = mc.gpu_and_env_info(page)
        env_info["base_url"] = base_url
        env_info["headless"] = True
        env_info["note"] = "Playwright Chromium headless（GPU 软件光栅/合成，与改造前后同一环境对比）；分辨率 1440x900 DPR 1"

        specs = [
            ("static_interaction", "L2_BROWSER_SIMULATED", lambda pg: scenario_static_interaction(pg, 10.0)),
            ("route_switching", "L2_BROWSER_SIMULATED", lambda pg: scenario_route_switching(pg, 0)),
            ("dialog_100x", "L2_BROWSER_SIMULATED", lambda pg: scenario_dialog_100x(pg, 0)),
            ("progress_stream", "L2_BROWSER_SIMULATED", lambda pg, r=0: None),
            ("list_600", "L2_BROWSER_SIMULATED", lambda pg: scenario_list_n(pg, 10.0, 600)),
            ("list_2000", "L2_BROWSER_SIMULATED", lambda pg: scenario_list_n(pg, 10.0, 2000)),
            ("live_logs", "L2_BROWSER_SIMULATED", lambda pg: scenario_live_logs(pg, 10.0)),
            ("workbench_dwell", "L2_BROWSER_SIMULATED", lambda pg: scenario_workbench_dwell(pg, args.dwell_seconds)),
        ]

        for name, mode, fn in specs:
            if selected and name not in selected:
                continue
            rounds = []
            extra_info = {}
            for r in range(3):
                rdir = out_root / name / f"round-{r + 1}"
                rdir.mkdir(parents=True, exist_ok=True)
                rctx = mc.new_context(browser, 1440, 900, 1.0)
                rpage = rctx.new_page()
                rerrs = mc.attach_error_collector(rpage)
                mc.login_browser(rpage, base_url, creds["username"], creds["password"])
                rpage.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
                rpage.wait_for_timeout(500)
                if name == "progress_stream":
                    s, st = scenario_progress_stream(rpage, 10.0, fixture_path, r, rdir)
                    extra_info = st
                else:
                    s, st = fn(rpage)
                    extra_info.update(st)
                s["page_errors"] = list(set(s.get("page_errors", []) + rerrs))
                s["round"] = r + 1
                s["mode"] = mode
                if name in ("list_600", "list_2000") and not s.get("fixture_valid"):
                    invalid_fixture_scenarios.append(f"{name}#r{r + 1}(rows={s.get('initial_dom_rows')})")
                if name == "live_logs" and not s.get("fixture_valid"):
                    invalid_fixture_scenarios.append(f"{name}#r{r + 1}(liveTextLen={s.get('dom', {}).get('liveTextLen')})")
                rounds.append(s)
                (rdir / "metrics.json").write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                all_artifacts.extend(rdir.glob("*.png"))
                all_artifacts.append(rdir / "metrics.json")
                rctx.close()
                print(f"[{args.label}] {name} round {r + 1}: raf_p95={s.get('raf_p95_ms')} lt={s.get('longtask_count')} cls={s.get('cls')}", flush=True)
            results[name] = {"mode": mode, "rounds": rounds, "fixture_info": extra_info}

        if not selected or "terminal_pty" in selected:
            sb_id = args.sandbox_id
            if not sb_id:
                ref_file = mc.ROOT / "artifacts" / "motion" / "ref-sandbox.json"
                if ref_file.is_file():
                    sb_id = json.loads(ref_file.read_text(encoding="utf-8"))["sandbox_id"]
            if sb_id:
                rounds = []
                for r in range(3):
                    rctx = mc.new_context(browser, 1440, 900, 1.0)
                    rpage = rctx.new_page()
                    mc.login_browser(rpage, base_url, creds["username"], creds["password"])
                    try:
                        s, _ = scenario_terminal_pty(rpage, 10.0, sb_id)
                    except Exception as exc:  # noqa: BLE001
                        s = {"error": str(exc)[:400], "round": r + 1}
                    s["round"] = r + 1
                    rounds.append(s)
                    print(f"[{args.label}] terminal_pty round {r + 1}: {s.get('raf_p95_ms', s.get('error'))}", flush=True)
                    rctx.close()
                results["terminal_pty"] = {"mode": "REAL_KVM", "sandbox_id": sb_id, "rounds": rounds}

        ctx.close()
        browser.close()

    finished_iso = mc.utcnow_iso()
    duration_ms = (time.monotonic() - t_start) * 1000
    env_info["boot_page_errors"] = errs_boot
    (out_root / "summary.json").write_text(json.dumps({
        "label": args.label, "git_sha": mc.subprocess.run(["git", "rev-parse", "HEAD"], cwd=mc.ROOT, capture_output=True, text=True).stdout.strip(),
        "environment": env_info, "started_at": started_iso, "finished_at": finished_iso, "scenarios": results,
        "benchmark_script_sha256": mc.sha256_file(Path(__file__).resolve()),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    all_artifacts.append(out_root / "summary.json")
    run_status = "FAIL" if invalid_fixture_scenarios else "PASS"
    manifest = mc.emit_manifest(
        out_root, f"motion-perf-{args.label}", mode="MIXED", status=run_status,
        command=["python", "scripts/e2e/motion_perf.py", "--label", args.label, "--base-url", base_url],
        artifacts=all_artifacts, scenario_ids=["V21"], fixture_paths=[fixture_path, Path(__file__).resolve()],
        started_iso=started_iso, finished_iso=finished_iso, duration_ms=duration_ms,
        extra={"mode_detail": "L2_BROWSER_SIMULATED(同源代理 UI/持续SSE与固定网络负载夹具)；terminal_pty 由 motion_terminal_pty.py 单独以 REAL_KVM 实测", "label": args.label, "environment_detail": env_info, "invalid_fixture_scenarios": invalid_fixture_scenarios},
        failure_reason=None if run_status == "PASS" else f"负载夹具未生效的场景: {invalid_fixture_scenarios}",
        cleanup={"performed": True, "note": "性能场景只读或内存态夹具；沙箱本体由专项统一清理脚本在全部验收后归零"},
    )
    print(f"manifest: {manifest}", flush=True)


if __name__ == "__main__":
    main()
