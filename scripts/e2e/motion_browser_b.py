"""V14–V20、V22 浏览器验收用例与 Edge/Chrome 跨浏览器冒烟。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import motion_common as mc
import motion_perf as mp
from motion_check_common import CheckResult, check_contrasts, make_context, route_diagnostics_fixture


def v14_logs_and_exports(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V14", "P0", "实时日志/高密度审计筛选/导出状态与切任务隔离", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    seq_state = {"seq": 0}

    run_body = json.dumps({
        "id": 900001, "project_id": 1, "name": "v14-sim-run", "state": "RUNNING", "mode": "script",
        "job_id": 990001, "sandbox_id": None, "deployment_id": 77,
        "steps": [{"id": 90001, "seq": 1, "name": "compose-up", "status": "RUNNING", "kind": "shell",
                   "run_as": "vvp", "exit_code": None, "has_log": False, "duration_seconds": None}],
        "check_runs": [], "result": {}, "drift": None, "created_at": "2026-12-29T08:00:00Z",
    })

    def on_run(route, request):
        if request.method == "GET" and request.url.split("?")[0].endswith("/deployment-runs/900001"):
            route.fulfill(status=200, content_type="application/json", body=run_body)
        else:
            route.continue_()

    def on_job_events_json(route, _request):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [], "last_seq": seq_state["seq"], "job_status": "RUNNING"}))

    def on_stream(route, _request):
        parts = []
        if seq_state["seq"] == 0:
            seq_state["seq"] += 1
            parts.append(f"event: job-event\ndata: {json.dumps({'seq': seq_state['seq'], 'type': 'step_started', 'message': 'compose-up', 'payload': {'step_seq': 1}})}\n\n")
            # 首批发送足够多行撑出滚动高度
            for k in range(80):
                seq_state["seq"] += 1
                parts.append(f"event: job-event\ndata: {json.dumps({'seq': seq_state['seq'], 'type': 'step_output', 'payload': {'step_seq': 1, 'stdout': f'init-line-{k} xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'}})}\n\n")
        else:
            for _ in range(60):
                seq_state["seq"] += 1
                ev_obj = {"seq": seq_state["seq"], "type": "step_output", "payload": {"step_seq": 1, "stdout": f"new-stream-line-{seq_state['seq']}"}}
                parts.append(f"event: job-event\ndata: {json.dumps(ev_obj)}\n\n")
        parts.append("event: reconnect\ndata: {}\n\n")
        route.fulfill(status=200, headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}, body="".join(parts))

    def on_tickets(route, request):
        body = request.post_data or ""
        if request.method == "POST" and "990001" in body:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ticket": "v14-fixture-ticket"}))
        else:
            route.continue_()

    try:
        page.route(re.compile(r".*/api/v1/projects/1/read-tickets$"), on_tickets)
        page.route(re.compile(r".*/api/v1/projects/1/deployment-runs/900001(\?.*)?$"), on_run)
        page.route(re.compile(r".*/api/v1/jobs/990001/events(\?.*)?$"), on_job_events_json)
        page.route(re.compile(r".*/api/v1/jobs/990001/stream(\?.*)?$"), on_stream)
        page.goto(base_url + "/projects/1/deployments/900001?tab=steps", wait_until="domcontentloaded")
        page.wait_for_selector(".live-step pre", state="visible", timeout=15000)
        page.wait_for_timeout(1800)

        log_css = page.evaluate("""() => {
            const pre = document.querySelector('.live-step pre');
            const cs = getComputedStyle(pre);
            return { transition: cs.transitionProperty, dur: cs.transitionDuration, anim: cs.animationName, cards: document.querySelectorAll('.live-step').length };
        }""")
        r.check("实时日志 <pre> 无入场/行过渡动画，且无逐行 DOM 卡片", log_css["anim"] == "none" and log_css["cards"] == 1, log_css)

        # 用户上翻到顶部查看历史，随后持续到达新日志时 scrollTop 不被抢走
        page.evaluate("""() => {
            const pre = document.querySelector('.live-step pre');
            pre.scrollTop = 0;
            pre.dispatchEvent(new Event('scroll'));
        }""")
        page.wait_for_timeout(1000)
        scroll_top_after = page.evaluate("document.querySelector('.live-step pre').scrollTop")
        r.check("用户上翻查看历史时新日志到达不抢滚动位置（scrollTop 保持 0）", scroll_top_after <= 2, scroll_top_after)
        page.unroute(re.compile(r".*/api/v1/projects/1/deployment-runs/900001(\?.*)?$"))
        page.unroute(re.compile(r".*/api/v1/jobs/990001/events(\?.*)?$"))
        page.unroute(re.compile(r".*/api/v1/jobs/990001/stream(\?.*)?$"))

        # 高密度审计筛选 + 快速打开不同详情不串数据
        page.unroute(re.compile(r".*/api/v1/projects/1/read-tickets$"))
        route_diagnostics_fixture(page, count=2000)
        page.goto(base_url + "/projects/1/diagnostics?tab=audit", wait_until="domcontentloaded")
        page.wait_for_selector("[data-testid='diag-only-failures']", timeout=20000)
        page.wait_for_timeout(1800)
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_timeout(1200)
        before_fail_rows = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
        page.locator("[data-testid='diag-only-failures']").click()
        page.wait_for_timeout(1200)
        pressed = page.locator("[data-testid='diag-only-failures']").get_attribute("aria-pressed")
        r.check("「只看失败」筛选 chip 切换后 aria-pressed 更新", pressed == "true", pressed)
        dom_rows = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
        r.check("2000 行高密度列表全量渲染且只看失败筛选后真实减少、无页面横向溢出", before_fail_rows == 2000 and dom_rows < before_fail_rows and mc.horizontal_overflow_px(page) <= 1, {"all": before_fail_rows, "fail": dom_rows, "overflow": mc.horizontal_overflow_px(page)})

        # 导出面板：拦截 exports 列表状态机（QUEUED → RUNNING → SUCCEEDED）验证轮询与进度/状态
        exp_state = {"poll": 0, "cancelled": False}

        def on_exports(route, request):
            if request.method != "GET":
                route.continue_()
                return
            exp_state["poll"] += 1
            p = exp_state["poll"]
            if exp_state["cancelled"]:
                rows_e = [{"id": "exp-1", "state": "CANCELLED", "progress": 45, "mode": "task", "detail": "standard", "categories": ["audit"], "file_size": 0, "created_at": "2026-12-29T08:00:00Z"}]
            elif p == 1:
                rows_e = [{"id": "exp-1", "state": "QUEUED", "progress": 0, "mode": "task", "detail": "standard", "categories": ["audit"], "file_size": None, "created_at": "2026-12-29T08:00:00Z"}]
            elif p <= 3:
                rows_e = [{"id": "exp-1", "state": "RUNNING", "progress": 45, "mode": "task", "detail": "standard", "categories": ["audit"], "file_size": None, "created_at": "2026-12-29T08:00:00Z"}]
            else:
                rows_e = [{"id": "exp-1", "state": "SUCCEEDED", "progress": 100, "mode": "task", "detail": "standard", "categories": ["audit"], "file_size": 2048, "expires_at": "2099-01-01T00:00:00Z", "created_at": "2026-12-29T08:00:00Z"}]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": rows_e, "total": len(rows_e), "page": 1, "page_size": 20}))

        page.route(re.compile(r".*/api/v1/projects/1/diagnostics/exports(\?.*)?$"), on_exports)
        page.goto(base_url + "/projects/1/diagnostics?tab=exports", wait_until="domcontentloaded")
        page.wait_for_selector("[data-testid='export-panel']", timeout=15000)
        page.wait_for_timeout(800)
        q_dom = page.evaluate("""() => {
            const ep = document.querySelector('[data-testid="export-panel"]');
            const mpv = ep.querySelector('.motion-progress');
            const badge = ep.querySelector('.status-badge');
            return { mpState: mpv?.getAttribute('data-state'), badge: badge?.innerText, anim: badge?.querySelector('svg') ? getComputedStyle(badge.querySelector('svg')).animationName : 'none' };
        }""")
        r.check("QUEUED 导出为不定进度条且排队图标不旋转", q_dom["mpState"] == "indeterminate" and q_dom["anim"] == "none", q_dom)
        # 等 RUNNING 轮询出现
        page.wait_for_function("document.querySelector('[data-testid=\"export-panel\"] .motion-progress')?.getAttribute('data-state') === 'determinate'", timeout=12000)
        # 等 SUCCEEDED 后轮询在下一轮后停止
        page.wait_for_function("document.querySelector('[data-testid=\"export-panel\"] .status-badge')?.innerText.includes('已完成')", timeout=15000)
        polls_before = exp_state["poll"]
        page.wait_for_timeout(4800)
        polls_after = exp_state["poll"]
        r.check("导出全部进入终态后自动轮询定时器停止（无空转请求）", polls_after == polls_before, {"before": polls_before, "after": polls_after})
        r.shot(page, out_dir / "screenshots", "export-succeeded-terminal")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v15_slow_empty_error(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V15", "P0", "慢网络、缓存刷新、空、失败、重连", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    mode = {"kind": "normal", "held": []}

    def on_events(route, request):
        if request.url.split("?")[0].endswith("/diagnostics/events") and request.method == "GET":
            k = mode["kind"]
            if k == "hold":
                mode["held"].append(route)
                return
            if k == "fail":
                route.fulfill(status=503, content_type="application/json", body=json.dumps({"error_code": "UPSTREAM_503", "message": "模拟诊断存储暂不可用"}))
                return
            if k == "empty":
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [], "next_cursor": None, "count": 0, "coverage": {}}))
                return
        route.continue_()

    try:
        page.route(re.compile(r".*/api/v1/.*diagnostics/events(\?.*)?$"), on_events)
        page.goto(base_url + "/projects/1/diagnostics", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        # 慢响应（挂起）：不能误报空态或错误
        mode["kind"] = "hold"
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_timeout(1200)
        err_visible_during_slow = page.locator("[data-testid='diag-query-error']").count() > 0 and page.locator("[data-testid='diag-query-error']").is_visible()
        page_h1_visible = page.locator("h1").first.is_visible()
        r.check("慢请求期间不误报错误、不白屏", (not err_visible_during_slow) and page_h1_visible)
        mode["kind"] = "normal"
        for rt in mode["held"]:
            try:
                rt.continue_()
            except Exception:  # noqa: BLE001
                pass
        page.wait_for_timeout(1200)

        # 失败态：503 后 error 横幅与重试按钮立即可操作
        mode["kind"] = "fail"
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_selector("[data-testid='diag-query-error']", state="visible", timeout=8000)
        err_box = page.locator("[data-testid='diag-query-error']")
        r.check("503 失败立即显示 role=alert 错误与重试入口", err_box.get_attribute("role") == "alert" and err_box.locator("button", has_text="重试查询").is_visible(), err_box.inner_text()[:120])
        r.shot(page, out_dir / "screenshots", "query-error-with-retry")
        mode["kind"] = "normal"
        page.locator("[data-testid='diag-query-error'] button", has_text="重试查询").click()
        page.wait_for_timeout(1200)
        r.check("恢复后点击重试清除错误状态", page.locator("[data-testid='diag-query-error']").count() == 0 or not page.locator("[data-testid='diag-query-error']").is_visible())

        # 空态与错误区分（空结果不出现 error alert）
        mode["kind"] = "empty"
        page.locator("[data-testid='diag-filter-outcome']").select_option("FAILED")
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_timeout(1200)
        r.check("无结果查询不显示为加载错误（空与错误分离）", page.locator("[data-testid='diag-query-error']").count() == 0 and page.locator("body").inner_text() is not None)
        mode["kind"] = "normal"
        page.locator("[data-testid='diag-filter-outcome']").select_option("")

        # TaskWorkspace FreshnessBar 断线/重连
        import httpx
        tok = httpx.post(base_url + "/api/v1/auth/login", json={"username": creds["username"], "password": creds["password"]}, timeout=15, trust_env=False).json()["access_token"]
        tdata = httpx.get(base_url + "/api/v1/projects/1/validation-tasks?page_size=5", headers={"Authorization": "Bearer " + tok}, timeout=15, trust_env=False).json()
        titems = tdata.get("items", tdata) if isinstance(tdata, dict) else tdata
        if titems:
            tid = titems[0]["id"]
            page.goto(f"{base_url}/projects/1/validation/{tid}", wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            # 用 Playwright 离线模式模拟真实断网（触发 offline 事件与请求失败）
            ctx.set_offline(True)
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            page.wait_for_timeout(1200)
            stale_banner = page.locator('[data-testid="freshness-stale"]')
            r.check("断网时工作台显示「网络连接已断开/状态已过期」且不静默假进度", stale_banner.count() > 0 and stale_banner.is_visible(), stale_banner.inner_text()[:120] if stale_banner.count() else "未显示")
            r.shot(page, out_dir / "screenshots", "workspace-offline-stale")
            ctx.set_offline(False)
            page.evaluate("window.dispatchEvent(new Event('online'))")
            page.wait_for_timeout(2500)
            r.check("网络恢复后 FreshnessBar 过期提示消失", stale_banner.count() == 0 or not stale_banner.is_visible())

        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        try:
            ctx.set_offline(False)
        except Exception:  # noqa: BLE001
            pass
        ctx.close()
    return r


def v16_charts_and_lists(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V16", "P1", "数字/图表零值口径与 600/2000 行筛选几何稳定", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        def on_summary(route, _request):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "total_events": 12, "by_outcome": {"SUCCEEDED": 12}, "by_severity": {"INFO": 12},
                "top_error_codes": [{"error_code": "ZERO_ERR", "count": 0}, {"error_code": "REAL_ERR", "count": 8}],
                "failed_stages": [{"stage": "deploy", "count": 0}, {"stage": "checks", "count": 6}],
                "buckets": [{"t": "2026-12-29T08:00:00Z", "count": 0}, {"t": "2026-12-29T08:05:00Z", "count": 12}, {"t": "2026-12-29T08:10:00Z", "count": 0}],
                "bucket_seconds": 300, "truncated": False,
            }))

        page.route(re.compile(r".*/api/v1/projects/1/diagnostics/summary(\?.*)?$"), on_summary)
        page.goto(base_url + "/projects/1/diagnostics", wait_until="domcontentloaded")
        page.wait_for_timeout(1800)
        chart = page.evaluate("""() => ({
            heights: Array.from(document.querySelectorAll('.bar-fill')).map(e => Math.round(e.getBoundingClientRect().height * 10) / 10),
            segW: Array.from(document.querySelectorAll('.bar-seg')).map(e => Math.round(e.getBoundingClientRect().width * 10) / 10),
            nums: Array.from(document.querySelectorAll('.bar-seg')).map(e => e.closest('.hbar-btn')?.querySelector('strong')?.innerText),
            numVariant: getComputedStyle(document.querySelector('.stat-inline strong')).fontVariantNumeric,
        })""")
        r.check("count=0 的时间桶柱高严格为 0（消除基线 4px 假柱），非零柱正常显示", chart["heights"][0] == 0 and chart["heights"][1] > 10 and chart["heights"][2] == 0, chart["heights"])
        r.check("count=0 横向条视觉宽度为 0 且数字标签仍为真实 0", chart["segW"][0] == 0 and chart["segW"][1] > 0 and chart["nums"][0] == "0", chart)
        r.check("统计数字使用等宽数字 tabular-nums", "tabular-nums" in chart["numVariant"], chart["numVariant"])
        r.shot(page, out_dir / "screenshots", "charts-real-zero-bars")

        # 390px 诊断页横向溢出修复验证（基线为 313px）
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(500)
        ov = mc.horizontal_overflow_px(page)
        r.check("390px 诊断页无横向溢出（修基线 313px 溢出）", ov <= 1, ov)
        r.shot(page, out_dir / "screenshots", "diagnostics-390-no-overflow")
        page.set_viewport_size({"width": 1440, "height": 900})

        # 2000 行列表快速筛选无横向页面溢出且行数响应筛选（?tab=audit 表格视图，非默认 timeline 视图）
        rows = mp.make_events(2000, seed=55)
        mp.make_list_routes(page, rows)
        page.goto(base_url + "/projects/1/diagnostics?tab=audit", wait_until="domcontentloaded")
        page.wait_for_selector("[data-testid='diag-apply']", timeout=20000)
        page.wait_for_timeout(1800)
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_timeout(1200)
        cnt_all = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
        page.locator("[data-testid='diag-filter-outcome']").select_option("FAILED")
        page.locator("[data-testid='diag-apply']").click()
        page.wait_for_timeout(1200)
        cnt_fail = page.evaluate("document.querySelectorAll('tr[data-event-id]').length")
        # make_events 6 个 outcome 循环中 FAILED 占 1/6（2000 行中约 333 行）
        r.check("2000 行负载全量与 FAILED 筛选行数真实变化且几何稳定不溢出", cnt_all == 2000 and 300 < cnt_fail < 360 and mc.horizontal_overflow_px(page) <= 1, {"all": cnt_all, "fail": cnt_fail, "overflow": mc.horizontal_overflow_px(page)})
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v17_reduced_motion(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V17", "P0", "OS reduced motion 动态开关取消非必要动画与旋转并保留功能", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        def on_runs(route, _request):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "items": [{"id": 1, "project_id": 1, "name": "busy", "state": "RUNNING", "mode": "script", "created_at": "2026-12-29T08:00:00Z"}],
                "total": 1, "page": 1, "page_size": 50,
            }))
        page.route(re.compile(r".*/api/v1/projects/1/deployment-runs(\?.*)?$"), on_runs)
        page.goto(base_url + "/projects/1/deployments", wait_until="domcontentloaded")
        page.wait_for_selector(".status-badge[data-busy='true'] svg", state="visible", timeout=15000)
        page.wait_for_timeout(300)
        anim_before = page.evaluate("getComputedStyle(document.querySelector('.status-badge[data-busy=true] svg')).animationName")
        r.check("默认（no-preference）忙碌图标正常旋转", anim_before != "none", anim_before)

        # 动态切到系统 reduced-motion（不刷新页面）
        page.emulate_media(reduced_motion="reduce")
        page.wait_for_timeout(150)
        after_reduce = page.evaluate("""() => {
            const svg = document.querySelector('.status-badge[data-busy=true] svg');
            const btn = document.querySelector('button');
            const durs = getComputedStyle(btn).transitionDuration.split(',').map(s => parseFloat(s) * (s.trim().endsWith('ms') ? 1 : 1000));
            return { anim: getComputedStyle(svg).animationName, busyText: svg.closest('.status-badge').innerText, maxTransMs: Math.max(...durs) };
        }""")
        r.check("动态开启 reduced-motion 后旋转动画立即停止（animationName=none）", after_reduce["anim"] == "none", after_reduce)
        r.check("忙碌语义仍由文字与静态图标完整表达", after_reduce["busyText"].strip() != "", after_reduce["busyText"])
        r.check("交互过渡时长降至近 0ms", after_reduce["maxTransMs"] <= 0.05, after_reduce["maxTransMs"])

        # reduced motion 下完成完整功能流程：打开弹窗立即可见（opacity=1）并导航
        page.locator("details.account-menu summary").click()
        page.locator("details.account-menu button", has_text="新建项目").click()
        page.wait_for_selector('dialog[aria-labelledby="project-create-title"][open]', state="visible")
        dlg_opacity = page.evaluate("getComputedStyle(document.querySelector('dialog[aria-labelledby=\"project-create-title\"]')).opacity")
        r.check("reduced-motion 下弹窗打开立即完全不透明（无透明残留/可点击隐患）", float(dlg_opacity) >= 0.99, dlg_opacity)
        page.keyboard.press("Escape")
        page.wait_for_timeout(50)
        page.locator('.workbench-sidebar a[href="/projects/1/products"]').first.click()
        page.wait_for_url("**/projects/1/products", timeout=8000)
        r.check("reduced-motion 下导航与弹窗功能完整可用", page.url.endswith("/projects/1/products"))

        # 动态关闭 reduced-motion 恢复旋转
        page.emulate_media(reduced_motion="no-preference")
        page.goto(base_url + "/projects/1/deployments", wait_until="domcontentloaded")
        page.wait_for_selector(".status-badge[data-busy='true'] svg", state="visible", timeout=15000)
        page.wait_for_timeout(200)
        anim_restored = page.evaluate("getComputedStyle(document.querySelector('.status-badge[data-busy=true] svg')).animationName")
        r.check("动态关闭 reduced-motion 后忙碌旋转恢复", anim_restored != "none", anim_restored)
        r.shot(page, out_dir / "screenshots", "reduced-motion-restored")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v18_themes(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V18", "P1", "深色/浅色/跟随系统与高对比完整适配与对比度", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        init_info = page.evaluate("({theme: document.documentElement.dataset.theme, cs: getComputedStyle(document.documentElement).colorScheme})")
        r.check("默认保持浅色主题（不突变老用户默认）", init_info == {"theme": "light", "cs": "light"}, init_info)

        page.locator("details.account-menu summary").click()
        sel = page.locator("[data-testid='theme-select']")
        r.check("账号菜单内提供主题切换控件（浅/深/跟随系统）", sel.is_visible())
        sel.select_option("dark")
        page.wait_for_timeout(150)
        dark_state = page.evaluate("({theme: document.documentElement.dataset.theme, cs: getComputedStyle(document.documentElement).colorScheme, ls: localStorage.getItem('vvp-theme'), bg: getComputedStyle(document.body).backgroundColor})")
        r.check("切换深色立即生效并本地持久化且 color-scheme=dark", dark_state["theme"] == "dark" and dark_state["cs"] == "dark" and dark_state["ls"] == "dark" and dark_state["bg"] == "rgb(15, 22, 34)", dark_state)

        # 深色下多核心页面真实渲染与对比度检查
        for tag, path in [("dashboard", "/dashboard"), ("products", "/products"), ("diagnostics", "/diagnostics")]:
            page.goto(base_url + "/projects/1" + path, wait_until="domcontentloaded")
            page.wait_for_timeout(1200)
            selectors = ["body", ".workbench-sidebar"]
            if page.locator(".surface").count():
                selectors.append(".surface")
            for sel_t in [".status-badge[data-tone=good]", ".status-badge[data-tone=bad]", ".status-badge[data-tone=warn]", ".status-badge[data-tone=active]", "button.primary:not(:disabled)", "input:not([type=checkbox])"]:
                if page.locator(sel_t).count():
                    selectors.append(sel_t)
            ratios = check_contrasts(page, selectors)
            r.check(f"深色 {tag} 核心表面/状态徽标/按钮/输入框对比度 ≥ 4.5", all(x.get("found") and x.get("ratio", 0) >= 4.5 for x in ratios), ratios)
            r.shot(page, out_dir / "screenshots", f"theme-dark-{tag}")
            r.check(f"深色 {tag} 无页面横向溢出", mc.horizontal_overflow_px(page) <= 1, mc.horizontal_overflow_px(page))

        # 深色持久化刷新：DOMContentLoaded 时刻已是 dark（首屏防 FOUC 脚本生效）
        page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        first_theme = page.evaluate("document.documentElement.dataset.theme")
        r.check("刷新后首屏绘制前即解析为 dark（无浅色闪白 FOUC）", first_theme == "dark", first_theme)

        # system 跟随系统动态切换
        page.locator("details.account-menu summary").click()
        page.locator("[data-testid='theme-select']").select_option("system")
        page.emulate_media(color_scheme="dark")
        page.wait_for_timeout(150)
        t_dark = page.evaluate("document.documentElement.dataset.theme")
        page.emulate_media(color_scheme="light")
        page.wait_for_timeout(150)
        t_light = page.evaluate("document.documentElement.dataset.theme")
        r.check("system 模式随系统 prefers-color-scheme 动态切换 dark↔light 无需刷新", t_dark == "dark" and t_light == "light", {"dark": t_dark, "light": t_light})

        # reduced-motion 与主题相互独立
        page.emulate_media(reduced_motion="reduce")
        page.evaluate("localStorage.setItem('vvp-theme', 'dark')")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(400)
        both = page.evaluate("({theme: document.documentElement.dataset.theme, rm: matchMedia('(prefers-reduced-motion: reduce)').matches})")
        r.check("深色主题与系统 reduced-motion 独立生效", both == {"theme": "dark", "rm": True}, both)
        page.evaluate("localStorage.setItem('vvp-theme', 'light')")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()

    # forced-colors 高对比单独上下文
    fc_ctx, fc_page, fc_errors = make_context(browser, creds, base_url, forced_colors="active", width=1366, height=800)
    try:
        fc_page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        fc_page.wait_for_timeout(1200)
        fc_page.keyboard.press("Tab")
        fc_page.keyboard.press("Tab")
        fo = fc_page.evaluate("({outline: getComputedStyle(document.activeElement).outlineStyle, ow: getComputedStyle(document.activeElement).outlineWidth})")
        r.check("forced-colors 高对比模式下键盘焦点轮廓保留可见", fo["outline"] != "none" and fo["ow"] != "0px", fo)
        fc_page.screenshot(path=str(out_dir / "screenshots" / "V18-forced-colors.png"))
        r.artifacts.append(out_dir / "screenshots" / "V18-forced-colors.png")
        r.check("forced-colors 页面无横向溢出", mc.horizontal_overflow_px(fc_page) <= 1, mc.horizontal_overflow_px(fc_page))
    finally:
        fc_ctx.close()
    return r


def v19_responsive(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V19", "P1", "多视口/125%/150%/断点边界与短窗弹窗不越界", "L2_BROWSER_SIMULATED")
    matrix = [
        (390, 844, 1.0), (759, 844, 1.0), (760, 844, 1.0), (761, 844, 1.0),
        (768, 1024, 1.0), (1366, 768, 1.0), (1440, 900, 1.0), (1920, 1080, 1.0),
        (1536, 864, 1.25), (1280, 800, 1.5), (1366, 500, 1.0),
    ]
    pages = [("dashboard", "/dashboard"), ("products", "/products"), ("diagnostics", "/diagnostics")]
    results = []
    for w, h, dpr in matrix:
        ctx = mc.new_context(browser, w, h, dpr)
        ctx.add_init_script("localStorage.setItem('vvp-theme', 'light')")
        page = ctx.new_page()
        errs = mc.attach_error_collector(page)
        mc.login_browser(page, base_url, creds["username"], creds["password"])
        for tag, suffix in pages:
            page.goto(base_url + f"/projects/1{suffix}", wait_until="domcontentloaded")
            page.wait_for_timeout(950)
            ov = mc.horizontal_overflow_px(page)
            results.append({"w": w, "h": h, "dpr": dpr, "page": tag, "overflow_px": ov, "errors": len(errs)})
            if (w == 390 and tag == "diagnostics") or (w == 1366 and h == 500 and tag == "dashboard") or (w == 1920 and tag == "dashboard"):
                r.shot(page, out_dir / "screenshots", f"vp-{w}x{h}-dpr{dpr}-{tag}")
            # 弹窗不越界（桌面与窄屏都抽查新建项目弹窗）
            if tag == "dashboard" and w in (390, 1366):
                page.locator("details.account-menu summary").click()
                page.locator("details.account-menu button", has_text="新建项目").click()
                page.wait_for_timeout(250)
                rect = page.evaluate("""() => { const r = document.querySelector('dialog[aria-labelledby="project-create-title"]').getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, ih: innerHeight, iw: innerWidth }; }""")
                r.check(f"{w}x{h} (dpr={dpr}) 弹窗不越出视口", rect["top"] >= 0 and rect["bottom"] <= rect["ih"] + 1 and rect["left"] >= 0 and rect["right"] <= rect["iw"] + 1, rect)
                r.shot(page, out_dir / "screenshots", f"modal-vp-{w}x{h}-dpr{dpr}")
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
        ctx.close()

    overflow_items = [x for x in results if x["overflow_px"] > 1]
    r.check("全部 11 组视口/缩放/断点 × 3 页（33 次页面加载）均无页面级横向溢出（>1px 为溢出）", not overflow_items, overflow_items)
    r.extra["viewport_matrix"] = results
    return r


def v20_legacy_capabilities(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V20", "P0", "禁用较新 JS API 能力（AbortSignal.any/timeout/throwIfAborted）下安全退化", "L2_BROWSER_SIMULATED")
    script = r"""
    (function() {
      try { Object.defineProperty(AbortSignal, 'any', { value: undefined, configurable: true }); } catch(e) { AbortSignal.any = undefined; }
      try { Object.defineProperty(AbortSignal, 'timeout', { value: undefined, configurable: true }); } catch(e) { AbortSignal.timeout = undefined; }
      try { Object.defineProperty(AbortSignal.prototype, 'throwIfAborted', { value: undefined, configurable: true }); } catch(e) { AbortSignal.prototype.throwIfAborted = undefined; }
    })();
    """
    ctx, page, errors = make_context(browser, creds, base_url, init_scripts=[script])
    try:
        # 登录本身已经在上述 init_script 禁用新 API 后通过 fallback 完成
        r.check("禁用 AbortSignal.any/timeout/throwIfAborted 后真实登录与首屏 API 加载成功", page.locator(".workbench").count() == 1, page.url)
        page.goto(base_url + "/projects/1/products", wait_until="domcontentloaded")
        page.wait_for_timeout(1600)
        rows = page.evaluate("document.querySelectorAll('table tbody tr').length")
        r.check("products 真实后端列表数据正常渲染（fallback 超时与组合 signal 正常工作）", rows > 0, rows)

        # 快切路由产生取消请求（fallback combineSignals abort）无未捕获异常
        page.evaluate("""() => {
            const a = ['/projects/1/sandboxes', '/projects/1/environments', '/projects/1/products'];
            a.forEach((s, i) => setTimeout(() => document.querySelector(`.workbench-sidebar a[href="${s}"]`)?.click(), i * 40));
        }""")
        page.wait_for_timeout(1200)
        r.check("快切路由取消请求后最终到达 products 且无 TypeError", page.url.endswith("/projects/1/products"), page.url)

        # 弹窗不依赖 @starting-style（入场用纯 @keyframes），立即完全可见且关闭后无透明拦截层
        page.locator("details.account-menu summary").click()
        page.locator("details.account-menu button", has_text="新建项目").click()
        page.wait_for_selector('dialog[aria-labelledby="project-create-title"][open]', state="visible")
        op = page.evaluate("getComputedStyle(document.querySelector('dialog[aria-labelledby=\"project-create-title\"]')).opacity")
        r.check("弹窗入场不依赖 starting-style，立即可见可交互", float(op) > 0.5, op)
        page.keyboard.press("Escape")
        page.wait_for_timeout(50)
        after_close_top = page.evaluate("""() => {
            const dlg = document.querySelector('dialog[aria-labelledby="project-create-title"]');
            const r = dlg.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 60));
            return { open: dlg.open, hitIsDialog: hit === dlg || dlg.contains(hit) };
        }""")
        r.check("关闭后无透明残留壳体拦截下层点击（无幽灵点击层）", after_close_top["open"] is False and not after_close_top["hitIsDialog"], after_close_top)
        r.check("全程无未捕获 JS 异常（回退路径完备）", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v22_stress_and_revoke(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V22", "P0", "100 次反复操作、监听器/内存无泄漏与登出/撤权即时清除", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector("details.account-menu summary", timeout=20000)
        page.wait_for_timeout(800)
        cdp = page.context.new_cdp_session(page)
        cdp.send("Performance.enable")
        cdp.send("HeapProfiler.collectGarbage")
        page.wait_for_timeout(300)

        def metrics():
            data = cdp.send("Performance.getMetrics")["metrics"]
            return {m["name"]: m["value"] for m in data if m["name"] in ("JSHeapUsedSize", "JSEventListeners", "Nodes")}

        m_before = metrics()
        for i in range(100):
            page.evaluate("document.querySelector('details.account-menu summary').click()")
            page.evaluate("Array.from(document.querySelectorAll('details.account-menu button')).find(b => b.innerText.includes('新建项目'))?.click()")
            if i % 2 == 0:
                page.keyboard.press("Escape")
            else:
                page.evaluate("document.querySelector('dialog[aria-labelledby=\"project-create-title\"] button')?.click()")
        page.wait_for_timeout(500)
        page.evaluate("document.querySelectorAll('details[open]').forEach(d => d.open = false)")
        cdp.send("HeapProfiler.collectGarbage")
        page.wait_for_timeout(300)
        m_after = metrics()
        cdp.detach()

        r.check("100 次开关弹窗后 0 个 dialog 残留打开", page.evaluate("document.querySelectorAll('dialog[open]').length") == 0)
        listener_growth = m_after["JSEventListeners"] - m_before["JSEventListeners"]
        heap_growth_mb = round((m_after["JSHeapUsedSize"] - m_before["JSHeapUsedSize"]) / 1024 / 1024, 3)
        r.check("100 次开关后事件监听器无异常增长（增量 ≤ 8）", listener_growth <= 8, {"before": m_before, "after": m_after, "delta": listener_growth})
        r.check("100 次开关 GC 后堆内存增长 < 4MB", heap_growth_mb < 4.0, heap_growth_mb)

        # 移动抽屉 100 次快速开合后无遮罩残留/无指针拦截
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(400)
        page.evaluate("""() => {
            const btn = document.querySelector('.nav-toggle');
            for (let i = 0; i < 100; i++) btn.click();
        }""")
        page.wait_for_timeout(350)
        drawer_end = page.evaluate("""() => ({
            open: document.querySelector('.workbench').classList.contains('drawer-visible'),
            inert: document.querySelector('.workbench-sidebar').inert,
            ovPe: getComputedStyle(document.querySelector('.nav-overlay')).pointerEvents,
            ovVis: getComputedStyle(document.querySelector('.nav-overlay')).visibility,
        })""")
        r.check("100 次快速开合移动抽屉后关闭态稳定、inert=true、遮罩不拦截指针", drawer_end == {"open": False, "inert": True, "ovPe": "none", "ovVis": "hidden"}, drawer_end)

        # 敏感日志弹窗打开时模拟 401/撤权事件 → 立即整壳卸载、敏感内容零残留
        page.set_viewport_size({"width": 1440, "height": 900})
        from motion_check_common import route_diagnostics_fixture
        route_diagnostics_fixture(page, count=10)
        page.goto(base_url + "/projects/1/diagnostics", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        page.locator('[data-testid="detail-ev-B"]').click()
        page.wait_for_function("document.querySelector('[data-testid=\"event-detail-drawer\"]')?.innerText.includes('EVENT_B_MESSAGE_UNIQUE')", timeout=8000)
        page.locator('[data-testid="event-detail-drawer"] button', has_text="读取日志索引").first.click()
        page.wait_for_function("document.querySelector('[data-testid=\"log-viewer-dialog\"]')?.innerText.includes('SENSITIVE-LOG-CONTENT-TAIL')", timeout=8000)
        r.check("撤权前敏感日志确实在页面显示（前置条件确认）", "SENSITIVE-LOG-CONTENT-TAIL" in page.content())

        page.evaluate("window.dispatchEvent(new Event('vvp:unauthorized'))")
        page.wait_for_selector("#login-username", state="visible", timeout=2000)
        html_after = page.content()
        r.check("撤权/401 立即卸载整个工作台（无退场动画延迟）且回到登录页", page.locator(".workbench").count() == 0)
        r.check("撤权后 DOM 中敏感日志与事件详情文本零残留", "SENSITIVE-LOG-CONTENT-TAIL" not in html_after and "EVENT_B_MESSAGE_UNIQUE" not in html_after)
        r.check("本地 token 立即清除", page.evaluate("localStorage.getItem('vvp_token')") is None)
        r.shot(page, out_dir / "screenshots", "after-revocation-login-clean")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def cross_browser_smoke(p, exe_path: str, name: str, base_url: str, creds: dict, out_dir: Path) -> dict:
    out = {"browser": name, "exe": exe_path, "status": "PASS", "checks": [], "version": ""}
    try:
        browser = mc.launch_browser(p, executable_path=exe_path)
        out["version"] = browser.version
        ctx, page, errors = make_context(browser, creds, base_url)
        try:
            page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
            page.wait_for_selector(".workbench", timeout=20000)
            out["checks"].append({"name": "login", "ok": True})
            for r in ["products", "environments", "dashboard"]:
                page.locator(f'.workbench-sidebar a[href="/projects/1/{r}"]').first.click()
                page.wait_for_url(f"**/projects/1/{r}", timeout=10000)
            out["checks"].append({"name": "spa_nav", "ok": True})
            page.locator("details.account-menu summary").click()
            page.locator("[data-testid='theme-select']").select_option("dark")
            page.wait_for_timeout(150)
            t = page.evaluate("document.documentElement.dataset.theme")
            out["checks"].append({"name": "dark_theme", "ok": t == "dark"})
            page.locator("[data-testid='theme-select']").select_option("light")
            page.keyboard.press("Escape")
            page.locator("details.account-menu summary").click()
            page.locator("details.account-menu button", has_text="新建项目").click()
            page.wait_for_selector('dialog[aria-labelledby="project-create-title"][open]')
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)
            out["checks"].append({"name": "modal_open_esc_focus", "ok": page.evaluate("!document.querySelector('dialog[aria-labelledby=\"project-create-title\"]').open && document.activeElement.tagName === 'SUMMARY'")})
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            page.locator(".nav-toggle").click()
            page.wait_for_timeout(260)
            page.keyboard.press("Escape")
            page.wait_for_timeout(260)
            out["checks"].append({"name": "mobile_drawer_inert", "ok": page.evaluate("document.querySelector('.workbench-sidebar').inert === true")})
            out["js_errors"] = errors
            if errors or not all(c["ok"] for c in out["checks"]):
                out["status"] = "FAIL"
            shot = out_dir / "screenshots" / f"cross-browser-{name}-dashboard.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.screenshot(path=str(shot))
            out["screenshot"] = str(shot.relative_to(mc.ROOT)).replace("\\", "/")
        finally:
            ctx.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        out["status"] = "FAIL"
        out["error"] = str(exc)[:500]
    return out
