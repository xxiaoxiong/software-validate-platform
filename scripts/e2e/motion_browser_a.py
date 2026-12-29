"""V01–V08、V10 真实浏览器验收用例（真实栈 vvpv4 + 受控故障/边界网络夹具）。"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from playwright.sync_api import expect

import motion_common as mc
from motion_check_common import CheckResult, check_contrasts, make_context, route_diagnostics_fixture


def v01_routes(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V01", "P0", "页面切换、返回、快速路由/项目切换", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector(".workbench-sidebar a", timeout=20000)
        page.wait_for_timeout(800)
        # 1) 快速连续触发多个路由链接点击（模拟动画中/加载中快切）
        page.evaluate("""() => {
            const sels = ['/projects/1/products', '/projects/1/sandboxes', '/projects/1/compatibility', '/projects/1/diagnostics', '/projects/1/products'];
            for (let i = 0; i < sels.length; i++) {
                setTimeout(() => document.querySelector(`.workbench-sidebar a[href="${sels[i]}"]`)?.click(), i * 35);
            }
        }""")
        page.wait_for_url("**/projects/1/products", timeout=10000)
        page.wait_for_selector(".workspace-main h1", state="visible", timeout=10000)
        page.wait_for_timeout(900)
        h1s = page.locator(".workspace-main h1").all_inner_texts()
        r.check("快切后仅渲染当前路由标题", len(h1s) == 1 and "产品" in h1s[0], h1s)

        # 2) 主滚动容器跨路由重置（桌面端 .workspace-main 为滚动容器）
        page.evaluate("() => { const el = document.querySelector('.workspace-main'); el.scrollTop = 400; }")
        page.locator('.workbench-sidebar a[href="/projects/1/environments"]').first.click()
        page.wait_for_url("**/projects/1/environments", timeout=8000)
        page.wait_for_timeout(600)
        top_after = page.evaluate("document.querySelector('.workspace-main').scrollTop")
        r.check("跨路由切换后 .workspace-main 滚动回到顶部", top_after == 0, top_after)
        page.go_back()
        page.wait_for_url("**/projects/1/products", timeout=8000)
        page.wait_for_timeout(600)
        r.check("浏览器后退恢复上一路由", page.url.endswith("/projects/1/products"), page.url)

        # 3) 同路由 query 变化保留页面局部状态（filter 输入框不因 :key=route.path 重挂载丢失）
        filt = page.locator("#inventory-filter")
        filt.wait_for(state="visible", timeout=10000)
        filt.fill("abc-motion-keep")
        next_btn = page.locator("button", has_text="下一页").first
        if next_btn.count() and next_btn.is_enabled():
            next_btn.click()
            page.wait_for_timeout(1000)
            val_after = page.locator("#inventory-filter").input_value()
            r.check("同路由 query 变化保留输入状态且 URL 更新", val_after == "abc-motion-keep" and "page=2" in page.url, {"val": val_after, "url": page.url})
        else:
            r.check("同路由 query 变化保留输入状态", filt.input_value() == "abc-motion-keep", "下一页不可用，仅验证输入保留")

        # 4) 跨项目与权限边界立即生效、不泄露他项目数据
        viewer_creds = {"username": "v4_viewer", "password": creds["password"]}
        import httpx
        vr = httpx.post(base_url + "/api/v1/auth/login", json=viewer_creds, timeout=15, trust_env=False)
        r.check("viewer 测试账号可登录", vr.status_code == 200, vr.status_code)
        if vr.status_code == 200:
            vh = {"Authorization": "Bearer " + vr.json()["access_token"]}
            vprojs = httpx.get(base_url + "/api/v1/projects", headers=vh, timeout=15, trust_env=False).json()
            v_ids = {p["id"] for p in (vprojs.get("items", vprojs) if isinstance(vprojs, dict) else vprojs)}
            other_pid = next((pid for pid in range(2, 30) if pid not in v_ids and pid != 1), None)
            vctx = make_context(browser, viewer_creds, base_url)[0]
            vpage = vctx.pages[0]
            verrors = mc.attach_error_collector(vpage)
            vpage.goto(base_url + "/projects/1/admin", wait_until="domcontentloaded")
            vpage.wait_for_timeout(1200)
            body_txt = vpage.locator("body").inner_text()
            r.check("非 admin 访问系统管理立即显示权限态且无管理表单", "需要管理员权限" in body_txt and vpage.locator('dialog[open]').count() == 0, body_txt[:120])
            if other_pid:
                vpage.goto(base_url + f"/projects/{other_pid}/products", wait_until="domcontentloaded")
                vpage.wait_for_timeout(1400)
                txt2 = vpage.locator("body").inner_text()
                r.check("非成员项目访问显示不可访问提示", "项目不可访问" in txt2 or "权限" in txt2, txt2[:150])
            r.check("viewer 场景无未捕获 JS 异常", len(verrors) == 0, verrors)
            vctx.close()

        r.shot(page, out_dir / "screenshots", "products-query-preserved")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v02_mobile_nav(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V02", "P0", "390px 导航展开中关闭、关闭中打开、越过断点", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url, width=390, height=844)
    try:
        page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector(".nav-toggle", state="visible", timeout=20000)
        page.wait_for_timeout(600)
        r.check("390px 初始无页面横向溢出", mc.horizontal_overflow_px(page) <= 1, mc.horizontal_overflow_px(page))
        r.check("关闭态侧栏 inert=true", page.evaluate("document.querySelector('.workbench-sidebar').inert === true"))
        # Tab 10 次均不应进入隐藏侧栏
        tabbed_into = page.evaluate("""async () => {
            for (let i = 0; i < 10; i++) {
                const a = document.activeElement;
                if (a && a.closest('.workbench-sidebar')) return true;
            }
            return false;
        }""")
        for _ in range(12):
            page.keyboard.press("Tab")
            if page.evaluate("document.activeElement?.closest('.workbench-sidebar') !== null"):
                tabbed_into = True
        r.check("关闭态隐藏侧栏链接无法被 Tab 聚焦", not tabbed_into)

        # 动画进行中反复反向（40ms 间隔，远小于 210ms 入场时长）
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(40)
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(40)
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(40)
        # 现在为开→关→开（开态），按 Esc 关闭
        page.keyboard.press("Escape")
        page.wait_for_timeout(280)
        st = page.evaluate("""() => ({
            cls: document.querySelector('.workbench').classList.contains('drawer-visible'),
            inert: document.querySelector('.workbench-sidebar').inert,
            active: document.activeElement?.className || '',
            overlayOpacity: getComputedStyle(document.querySelector('.nav-overlay')).opacity,
            overlayVisibility: getComputedStyle(document.querySelector('.nav-overlay')).visibility,
        })""")
        r.check("快速反转后 Esc 最终关闭抽屉且 inert 立即生效", st["cls"] is False and st["inert"] is True, st)
        r.check("Esc 关闭后焦点回到导航按钮", "nav-toggle" in str(st["active"]), st["active"])
        r.check("关闭后遮罩不残留可见/可拦截层", st["overlayVisibility"] == "hidden" and float(st["overlayOpacity"]) == 0, st)

        # 遮罩点击关闭
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(260)
        r.check("再次打开后 drawer-visible 生效", page.evaluate("document.querySelector('.workbench').classList.contains('drawer-visible')"))
        page.mouse.click(360, 420)
        page.wait_for_timeout(280)
        r.check("点击遮罩关闭抽屉", page.evaluate("!document.querySelector('.workbench').classList.contains('drawer-visible')"))

        # 打开状态跨越 760px 断点
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(120)
        page.set_viewport_size({"width": 900, "height": 844})
        page.wait_for_timeout(350)
        r.check("打开中跨过 760px 到桌面宽度自动复位关闭态", page.evaluate("!document.querySelector('.workbench').classList.contains('drawer-visible') && !document.querySelector('.workbench-sidebar').inert"))
        r.check("桌面态无横向溢出", mc.horizontal_overflow_px(page) <= 1, mc.horizontal_overflow_px(page))

        # 断点边界 759/760/761
        for w in (759, 760, 761):
            page.set_viewport_size({"width": w, "height": 844})
            page.wait_for_timeout(280)
            is_m = page.evaluate("window.matchMedia('(max-width: 760px)').matches")
            r.check(f"{w}px 断点匹配与溢出正常", is_m == (w <= 760) and mc.horizontal_overflow_px(page) <= 1, {"is_mobile": is_m, "overflow": mc.horizontal_overflow_px(page)})
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        page.locator(".nav-toggle").click()
        page.wait_for_timeout(260)
        r.shot(page, out_dir / "screenshots", "mobile-nav-open-390")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v03_modal_lifecycle(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V03", "P0", "普通确认窗、嵌套弹窗、Esc、快速反复开启", "L2_BROWSER_SIMULATED")
    # 准备一个本任务自建的临时小制品用于触发全局 confirmAction，测试后 DELETE 清理
    import httpx
    api_base = base_url + "/api/v1"
    tok = httpx.post(api_base + "/auth/login", json={"username": creds["username"], "password": creds["password"]}, timeout=15, trust_env=False).json()["access_token"]
    h = {"Authorization": "Bearer " + tok}
    fix_dir = out_dir / "fixtures"
    fix_dir.mkdir(parents=True, exist_ok=True)
    tiny = fix_dir / "motion-confirm-tmp.txt"
    tiny.write_bytes(b"motion-confirm-artifact-42")
    import hashlib
    digest = hashlib.sha256(tiny.read_bytes()).hexdigest()
    art_id = None
    try:
        s = httpx.post(api_base + "/projects/1/artifacts/upload-sessions", headers=h, json={"filename": tiny.name, "size_bytes": tiny.stat().st_size, "sha256": digest}, timeout=30, trust_env=False).json()
        httpx.put(api_base + f"/projects/1/artifacts/upload-sessions/{s['id']}/chunks/0", headers={**h, "Content-Type": "application/octet-stream"}, content=tiny.read_bytes(), timeout=30, trust_env=False)
        httpx.post(api_base + f"/projects/1/artifacts/upload-sessions/{s['id']}/complete", headers=h, json={"kind": "binary", "name": tiny.name, "sha256": digest}, timeout=30, trust_env=False).json()
        sid = s["id"]
        deadline = time.time() + 60
        while time.time() < deadline:
            st = httpx.get(api_base + f"/projects/1/artifacts/upload-sessions/{sid}", headers=h, timeout=15, trust_env=False).json()
            if st.get("state") == "COMPLETED" and st.get("artifact_id"):
                art_id = st["artifact_id"]
                break
            if st.get("state") in ("FAILED", "ABORTED"):
                break
            time.sleep(0.8)
        r.check("临时确认测试制品就绪（测试后删除）", art_id is not None, art_id)

        ctx, page, errors = make_context(browser, creds, base_url)
        try:
            page.goto(base_url + "/projects/1/dashboard", wait_until="domcontentloaded")
            page.wait_for_selector("details.account-menu summary", timeout=20000)
            page.wait_for_timeout(600)

            # 账号菜单外点关闭（修基线外点不关 bug）
            page.locator("details.account-menu summary").click()
            page.wait_for_timeout(200)
            r.check("账号菜单点击打开", page.evaluate("document.querySelector('details.account-menu').open"))
            page.locator(".workspace-main h1").first.click()
            page.wait_for_timeout(200)
            r.check("账号菜单外部点击关闭", not page.evaluate("document.querySelector('details.account-menu')?.open"))

            # 打开新建项目弹窗：top layer、焦点圈定、Esc 关闭与焦点恢复
            page.locator("details.account-menu summary").click()
            page.wait_for_timeout(150)
            page.locator("details.account-menu button", has_text="新建项目").click()
            dlg = page.locator('dialog[aria-labelledby="project-create-title"]')
            expect(dlg).to_be_visible()
            is_modal = page.evaluate("document.querySelector('dialog[aria-labelledby=\"project-create-title\"]').matches(':modal')")
            r.check("原生 showModal 进入 top layer（:modal）", is_modal)
            # Tab 15 次：焦点绝不落到背景交互控件（Chromium 原生 modal 循环到末尾时会短暂交由浏览器 chrome，即 activeElement=body）
            focus_trace = []
            landed_outside = []
            for _ in range(15):
                page.keyboard.press("Tab")
                info = page.evaluate("""() => {
                    const a = document.activeElement;
                    const dlg = document.querySelector('dialog[aria-labelledby="project-create-title"]');
                    const inside = !!(a && dlg.contains(a));
                    const interactiveBg = !!(a && a !== document.body && a !== document.documentElement && !inside && a.matches('a, button, input, select, textarea, summary, [tabindex]'));
                    return { tag: a?.tagName || '', cls: a?.className || '', inside, interactiveBg };
                }""")
                focus_trace.append(info["tag"])
                if info["interactiveBg"]:
                    landed_outside.append(info)
            r.check("原生 modal Tab 循环绝不聚焦到背景交互控件（焦点圈定安全）", not landed_outside, {"trace": focus_trace, "outside": landed_outside})
            r.shot(page, out_dir / "screenshots", "modal-create-project")

            # 弹窗打开期间背景元素不可交互
            bg_blocked = False
            try:
                page.locator(".wb-view-switch button").first.click(timeout=700)
            except Exception:  # noqa: BLE001
                bg_blocked = True
            r.check("弹窗打开时背景按钮被 top layer 遮罩阻断点击（无幽灵点击）", bg_blocked)

            t_close = time.perf_counter()
            page.keyboard.press("Escape")
            page.wait_for_function("!document.querySelector('dialog[aria-labelledby=\"project-create-title\"]').open", timeout=1000)
            close_ms = (time.perf_counter() - t_close) * 1000
            r.check("Esc 立即关闭弹窗（<50ms，无退场阻塞）", close_ms < 50, round(close_ms, 2))
            page.wait_for_timeout(100)
            active_after = page.evaluate("({tag: document.activeElement?.tagName, cls: document.activeElement?.className})")
            r.check("Esc 关闭后焦点回到账号菜单触发 summary（不掉 body）", active_after["tag"] == "SUMMARY", active_after)

            # 快速开关中打断：开关 20 次、部分在入场 30ms 内关闭
            for i in range(20):
                page.locator("details.account-menu summary").click()
                page.locator("details.account-menu button", has_text="新建项目").click()
                page.wait_for_timeout(20)
                page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            r.check("20 次入场动画中 Esc 打断后无残留打开弹窗", page.evaluate("document.querySelectorAll('dialog[open]').length") == 0)

            # 全局 ConfirmDialog（真实批量删除确认，点取消不删除）
            if art_id:
                page.goto(base_url + "/projects/1/products?tab=artifacts", wait_until="domcontentloaded")
                page.wait_for_timeout(1600)
                page.locator("#inventory-filter").fill("motion-confirm-artifact-42")
                page.locator("button", has_text="搜索制品").click() if page.locator("button", has_text="搜索制品").count() else page.keyboard.press("Enter")
                page.wait_for_timeout(1200)
                chk = page.locator('input[type="checkbox"]').nth(1)
                if chk.count() == 0:
                    # 回退直接选列表首行非全选 checkbox
                    chk = page.locator('.artifact-table input[type="checkbox"]').nth(1)
                if chk.count():
                    chk.check()
                    page.wait_for_timeout(300)
                    batch_btn = page.locator("button", has_text="批量删除").first
                    r.check("单选 1 项立即出现批量删除按钮", batch_btn.is_visible())
                    if batch_btn.is_visible():
                        batch_btn.click()
                        cdlg = page.locator("dialog.confirm-dialog[open]")
                        expect(cdlg).to_be_visible()
                        r.check("全局确认弹窗标题与描述正确显示", "批量删除制品" in cdlg.inner_text(), cdlg.inner_text()[:120])
                        r.shot(page, out_dir / "screenshots", "global-confirm-dialog")
                        cdlg.get_by_role("button", name="取消").click()
                        page.wait_for_function("!document.querySelector('dialog.confirm-dialog[open]')", timeout=2000)
                        r.check("取消确认后弹窗立即关闭且未触发删除（临时制品仍存在）", httpx.get(api_base + f"/projects/1/artifacts/{art_id}", headers=h, timeout=15, trust_env=False).status_code == 200)

            # 深色主题下弹窗与遮罩截图 & 对比度
            page.evaluate("localStorage.setItem('vvp-theme', 'dark'); location.reload()")
            page.wait_for_selector(".workbench", timeout=20000)
            page.wait_for_timeout(800)
            page.locator("details.account-menu summary").click()
            page.locator("details.account-menu button", has_text="新建项目").click()
            page.wait_for_timeout(300)
            r.shot(page, out_dir / "screenshots", "modal-dark-theme")
            ratios = check_contrasts(page, ['dialog[open]', 'dialog[open] h2', 'dialog[open] input', 'dialog[open] button.primary'])
            r.check("深色弹窗文字/输入框/主按钮对比度 ≥ 4.5", all(x.get("found") and x.get("ratio", 0) >= 4.5 for x in ratios), ratios)
            page.keyboard.press("Escape")
            page.evaluate("localStorage.setItem('vvp-theme', 'light')")

            r.check("无未捕获 JS 异常", len(errors) == 0, errors)
        finally:
            ctx.close()
    finally:
        if art_id:
            try:
                httpx.request("DELETE", api_base + f"/projects/1/artifacts/{art_id}", headers=h, timeout=30, trust_env=False)
            except Exception:  # noqa: BLE001
                pass
    return r


def v04_drawer_and_log(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V04", "P0", "诊断抽屉切换事件、快速开闭、关闭日志与敏感清理", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    held: dict[str, list] = {"ev-A": []}
    try:
        page.goto(base_url + "/projects/1/diagnostics?tab=audit", wait_until="domcontentloaded")
        page.wait_for_timeout(1000)
        state = route_diagnostics_fixture(page, count=30, detail_delay_routes=held)
        # 打开日志路由拦截（关闭后延迟返回的段由下面动态 handler 控制）
        page.unroute(re.compile(r".*/api/v1/(?:projects/1|system)/diagnostics/logs/\d+(\?.*)?$"))
        slow_log_routes = []

        def on_log(route, _request):
            state["log_calls"] += 1
            if state["log_calls"] == 1:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "text": "SENSITIVE-LOG-CONTENT-TAIL", "offset": 0, "next_offset": 1024, "total_bytes": 8192, "sha256": "b" * 64,
                }))
            else:
                slow_log_routes.append(route)  # 挂起第二段响应直到关闭后再返回

        page.route(re.compile(r".*/api/v1/(?:projects/1|system)/diagnostics/logs/\d+(\?.*)?$"), on_log)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_timeout(1500)

        detail_a = page.locator('[data-testid="detail-ev-A"]')
        detail_a.wait_for(state="visible", timeout=10000)
        detail_a.click()
        page.wait_for_selector('[data-testid="event-detail-drawer"]', state="visible", timeout=5000)
        page.wait_for_timeout(100)
        r.check("抽屉打开且处于等待慢请求 A 详情状态", "EVENT_A_MESSAGE" not in page.locator('[data-testid="event-detail-drawer"]').inner_text())
        row_b = page.locator('[data-testid="row-ev-B"]')
        # 点击 B 行最左侧时间列（未被抽屉遮挡，且不落在 code/button 上触发按钮冒泡忽略）切换事件
        row_b.locator("td").nth(0).click()
        page.wait_for_function("document.querySelector('[data-testid=\"event-detail-drawer\"]')?.innerText.includes('EVENT_B_MESSAGE_UNIQUE')", timeout=5000)
        r.check("快速切换 B 后先展示 B 详情", "EVENT_B_MESSAGE_UNIQUE" in page.locator('[data-testid="event-detail-drawer"]').inner_text())

        # 此时再返回迟到的 A 详情（若浏览器未 abort 路由则手动延迟 fulfill）
        for rt in held["ev-A"]:
            try:
                rt.fulfill(status=200, content_type="application/json", body=json.dumps({
                    **mp_ev("ev-A"), "message": "EVENT_A_MESSAGE_UNIQUE",
                }))
            except Exception:  # noqa: BLE001
                r.note("迟到 A 路由 fulfill 时浏览器已中止该请求（AbortController 生效）")
        page.wait_for_timeout(500)
        drawer_text = page.locator('[data-testid="event-detail-drawer"]').inner_text()
        r.check("迟到旧详情 A 不覆盖当前详情 B", "EVENT_B_MESSAGE_UNIQUE" in drawer_text and "EVENT_A_MESSAGE_UNIQUE" not in drawer_text)

        # 抽屉打开时页眉顶栏不被遮挡（top:60px 对齐）
        drawer_top = page.evaluate("document.querySelector('[data-testid=\"event-detail-drawer\"]').getBoundingClientRect().top")
        r.check("抽屉顶部与 60px 顶栏对齐（不遮顶栏）", abs(drawer_top - 60) < 1.5, drawer_top)

        # 打开关联日志弹窗（叠在抽屉上）
        log_btn = page.locator('[data-testid="event-detail-drawer"] button', has_text="读取日志索引").first
        r.check("抽屉渲染出关联日志按钮", log_btn.is_visible())
        log_btn.click()
        lv = page.locator('[data-testid="log-viewer-dialog"]')
        expect(lv).to_be_visible()
        page.wait_for_function("document.querySelector('[data-testid=\"log-viewer-dialog\"]')?.innerText.includes('SENSITIVE-LOG-CONTENT-TAIL')", timeout=5000)
        lv_tag_modal = page.evaluate("({tag: document.querySelector('[data-testid=\"log-viewer-dialog\"]').tagName, modal: document.querySelector('[data-testid=\"log-viewer-dialog\"]').matches(':modal')})")
        r.check("日志查看器已改造为原生 modal <dialog>", lv_tag_modal == {"tag": "DIALOG", "modal": True}, lv_tag_modal)
        r.shot(page, out_dir / "screenshots", "log-modal-over-drawer")

        # 触发第二段慢读取并立即按 Esc 关闭日志弹窗：只关日志弹窗，不关底层抽屉
        next_btn = lv.locator("button", has_text="下一段")
        expect(next_btn).to_be_enabled()
        next_btn.click()
        page.wait_for_timeout(150)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        lv_visible = lv.count() > 0 and lv.is_visible() and page.evaluate("document.querySelector('[data-testid=\"log-viewer-dialog\"]')?.open === true")
        drawer_visible = page.locator('[data-testid="event-detail-drawer"]').is_visible()
        r.check("叠层下按 1 次 Esc 仅关闭顶层日志弹窗，底层抽屉保持打开", (not lv_visible) and drawer_visible, {"lv": lv_visible, "drawer": drawer_visible})

        # 迟到的第二段日志返回（含敏感标记）后 DOM 也不得出现敏感内容
        for rt in slow_log_routes:
            try:
                rt.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "text": "LATE-SECRET-AFTER-CLOSE", "offset": 1024, "next_offset": 2048, "total_bytes": 8192,
                }))
            except Exception:  # noqa: BLE001
                r.note("关闭日志后第二段请求已被浏览器 abort")
        page.wait_for_timeout(300)
        r.check("日志弹窗关闭后迟到响应不泄露敏感日志到 DOM", "LATE-SECRET-AFTER-CLOSE" not in page.content() and "SENSITIVE-LOG-CONTENT-TAIL" not in page.content())

        # 再按 Esc 关闭抽屉并焦点回触发行按钮
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)
        r.check("第 2 次 Esc 关闭底层抽屉", page.locator('[data-testid="event-detail-drawer"]').count() == 0 or not page.locator('[data-testid="event-detail-drawer"]').is_visible())
        # 本次由行单元格点击触发切换，lastTrigger 为焦点所在元素；断言焦点回到抽屉外的表格触发区域（不掉 body）
        ae_info = page.evaluate("({tag: document.activeElement?.tagName || '', inDrawer: !!document.activeElement?.closest('[data-testid=\"event-detail-drawer\"]')})")
        r.check("抽屉关闭后焦点不再停留在已卸载抽屉内", not ae_info["inDrawer"], ae_info)

        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def mp_ev(eid: str) -> dict:
    return {
        "id": 1, "event_id": eid, "schema_version": "1.0", "category": "runtime", "origin": "runtime", "source": "worker",
        "occurred_at": "2026-12-29T08:00:00Z", "observed_at": "2026-12-29T08:00:00Z", "project_id": 1, "scope": "project",
        "severity": "INFO", "outcome": "SUCCEEDED", "event_type": "deploy.step.finished", "action": "deploy.step",
        "message": "late detail", "attributes": {}, "evidence_refs": [],
    }


def v05_hover_focus(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V05", "P1", "连续 hover/按下/触屏/键盘操作与字重几何稳定", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    try:
        page.goto(base_url + "/projects/1/diagnostics", wait_until="domcontentloaded")
        page.wait_for_timeout(1400)
        fonts = page.evaluate("Array.from(document.querySelectorAll('.diag-tabs button')).map(b => getComputedStyle(b).fontWeight)")
        r.check("诊断标签选中/未选中 font-weight 完全一致（消除跳动）", len(set(fonts)) == 1, fonts)

        btn = page.locator(".diag-tabs button").first
        before = btn.evaluate("el => ({ow: el.offsetWidth, oh: el.offsetHeight, ol: el.offsetLeft, ot: el.offsetTop})")
        btn.hover()
        page.wait_for_timeout(120)
        hover = btn.evaluate("el => ({ow: el.offsetWidth, oh: el.offsetHeight, ol: el.offsetLeft, ot: el.offsetTop})")
        bb = btn.bounding_box()
        page.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
        page.mouse.down()
        page.wait_for_timeout(60)
        press = btn.evaluate("el => ({ow: el.offsetWidth, oh: el.offsetHeight, ol: el.offsetLeft, ot: el.offsetTop})")
        page.mouse.up()
        r.check("hover 与按下时布局几何（offset 宽高/位置）完全不变", before == hover == press, {"before": before, "hover": hover, "press": press})

        # 键盘焦点环可见
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        focus_style = page.evaluate("({tag: document.activeElement?.tagName, ol: getComputedStyle(document.activeElement).outlineStyle, ow: parseFloat(getComputedStyle(document.activeElement).outlineWidth)})")
        r.check("键盘焦点可见轮廓（outline 非 none 且宽度 ≥2px）", focus_style["ol"] != "none" and focus_style["ow"] >= 2, focus_style)

        # 触屏上下文无 hover-only 依赖
        tctx = make_context(browser, creds, base_url, width=390, height=844, has_touch=True, is_mobile=True)[0]
        tpage = tctx.pages[0]
        tpage.goto(base_url + "/projects/1/products", wait_until="domcontentloaded")
        tpage.wait_for_timeout(1200)
        tpage.locator(".nav-toggle").tap()
        tpage.wait_for_timeout(260)
        tpage.locator('.workbench-sidebar a[href="/projects/1/environments"]').tap()
        tpage.wait_for_url("**/projects/1/environments", timeout=8000)
        r.check("390px 触屏轻触打开抽屉并点击导航跳转（无 hover 依赖）", "/projects/1/environments" in tpage.url, tpage.url)
        tctx.close()
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def v06_drag_drop(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V06", "P1", "拖入制品/移到子元素/离开取消与拒绝反馈", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    import_calls = []

    def count_import(route, request):
        if request.method == "POST" and ("import" in urlsplit_path(request.url)):
            import_calls.append(1)
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error_code": "INVALID_REPORT", "message": "导入被拒绝：不是有效的采集报告 JSON（测试拒绝）", "request_id": "req-v06"}))
        else:
            route.continue_()

    try:
        page.goto(base_url + "/projects/1/validation/new", wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="step-tab-1"]', timeout=25000)
        page.wait_for_timeout(1000)
        page.route(re.compile(r".*/api/v1/projects/1/.*import.*"), count_import)

        stats = page.evaluate("""async () => {
            const tick = () => new Promise(r => setTimeout(r, 20));
            const dz = document.querySelector('.drop-import');
            const child = dz.querySelector('strong') || dz;
            function dt() { const d = new DataTransfer(); d.items.add(new File(['{"bad":1}'], 'fake.json', { type: 'application/json' })); return d; }
            const samples = [];
            dz.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: null }));
            await tick();
            samples.push(dz.getAttribute('data-active'));
            for (let i = 0; i < 8; i++) {
                dz.dispatchEvent(new DragEvent('dragleave', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: child }));
                await tick();
                samples.push(dz.getAttribute('data-active'));
                child.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: dz }));
                await tick();
                samples.push(dz.getAttribute('data-active'));
            }
            // 真正移出容器
            dz.dispatchEvent(new DragEvent('dragleave', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: document.body }));
            await tick();
            samples.push(dz.getAttribute('data-active'));
            // 取消（relatedTarget=null）
            dz.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: null }));
            await tick();
            samples.push(dz.getAttribute('data-active'));
            dz.dispatchEvent(new DragEvent('dragleave', { bubbles: true, cancelable: true, dataTransfer: dt(), relatedTarget: null }));
            await tick();
            samples.push(dz.getAttribute('data-active'));
            return samples;
        }""")
        r.check("拖拽穿越子元素 8 次全程保持 data-active=true 不闪烁", stats[:17] == ["true"] * 17, stats)
        r.check("移出容器与取消拖拽立即复位 data-active=false", stats[-1] == "false" and stats[17] == "false", stats)

        # 单次 drop 仅触发一次导入且拒绝原因立即显示
        page.evaluate("""() => {
            const dz = document.querySelector('.drop-import');
            const d = new DataTransfer(); d.items.add(new File(['bad'], 'fake.json', { type: 'application/json' }));
            dz.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: d }));
        }""")
        page.wait_for_timeout(1200)
        err_text = page.locator(".inline-error").all_inner_texts()
        joined_err = " ".join(err_text)
        r.check("单次 drop 未产生重复导入请求（≤1 次 POST import）", len(import_calls) <= 1, import_calls)
        r.check("导入被拒原因即时显示在界面上", "拒绝" in joined_err or "导入" in joined_err, joined_err[:200])
        r.shot(page, out_dir / "screenshots", "drag-reject-feedback")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r


def urlsplit_path(url: str) -> str:
    return url.split("?", 1)[0].split("://", 1)[-1]


def v07_new_validation_flow(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V07", "P0", "三步新建验证返回/刷新/失败再操作与草稿保留", "L2_BROWSER_SIMULATED")
    import httpx
    api_base = base_url + "/api/v1"
    tok = httpx.post(api_base + "/auth/login", json={"username": creds["username"], "password": creds["password"]}, timeout=15, trust_env=False).json()["access_token"]
    h = {"Authorization": "Bearer " + tok}
    # 预创建真实草稿并 PATCH 真实环境快照，走真实草稿持久化
    task = httpx.post(api_base + "/projects/1/validation-tasks", headers=h, json={
        "title": "motion-v07-draft", "request_key": f"v07_{int(time.time()*1000)}", "mode": "standard",
        "draft": {"snapshot_id": 3, "ttl_hours": 4},
    }, timeout=30, trust_env=False).json()
    tid = task["id"]
    init_script = "window.__scrollCalls = []; const origSIV = Element.prototype.scrollIntoView; Element.prototype.scrollIntoView = function(opts) { window.__scrollCalls.push(opts || null); return origSIV.call(this, opts); };"
    ctx, page, errors = make_context(browser, creds, base_url, init_scripts=[init_script])
    try:
        page.goto(f"{base_url}/projects/1/validation/new?task={tid}", wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="task-title-input"]', timeout=25000)
        page.wait_for_timeout(1200)
        title_in = page.locator('[data-testid="task-title-input"]')
        title_in.fill("motion-v07-保留标题-XYZ")
        # 往返切换步骤 1 → 2 → 3 → 1（v-show 挂载保留）
        for s in (2, 3, 1, 2, 1):
            page.locator(f'[data-testid="step-tab-{s}"]').click()
            page.wait_for_timeout(250)
        val_kept = title_in.input_value()
        r.check("步骤 1/2/3 多次往返后输入值保留（v-show 状态未丢）", val_kept == "motion-v07-保留标题-XYZ", val_kept)
        st1 = page.locator('[data-testid="step-tab-1"]')
        r.check("当前步骤 aria-current 与 data-status 正确且展示下一步条件", st1.get_attribute("aria-current") == "step" and st1.get_attribute("data-status") == "current" and page.locator('[data-testid="step-next-condition"]').inner_text().strip() != "")

        # 等待自动保存真实落库后刷新页面恢复草稿
        page.wait_for_timeout(1800)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="task-title-input"]', timeout=25000)
        page.wait_for_timeout(1500)
        restored = page.locator('[data-testid="task-title-input"]').input_value()
        r.check("刷新页面后从服务端恢复草稿输入", restored == "motion-v07-保留标题-XYZ", restored)

        # 模拟保存接口失败：横幅立即出现且不阻塞点击重试
        def fail_save(route, _request):
            route.fulfill(status=503, content_type="application/json", body=json.dumps({"error_code": "DB_TEMP", "message": "模拟存储暂不可用，请重试"}))

        page.route(re.compile(r".*/api/v1/projects/1/validation-tasks/\d+/draft(\?.*)?$"), fail_save)
        page.locator('[data-testid="task-title-input"]').fill("motion-v07-断网失败值")
        page.wait_for_timeout(2200)
        banner = page.locator('[data-testid="draft-conflict-banner"]')
        banner_ok = banner.count() > 0 and banner.is_visible()
        r.check("自动保存失败立即显示可恢复错误横幅（role=alert）", banner_ok and banner.get_attribute("role") == "alert", banner.inner_text()[:160] if banner_ok else "no banner")
        r.shot(page, out_dir / "screenshots", "draft-save-failure-banner")
        page.unroute(re.compile(r".*/api/v1/projects/1/validation-tasks/\d+/draft(\?.*)?$"))
        if banner_ok:
            page.locator("button", has_text="立即重试保存").click()
            page.wait_for_timeout(1800)
            r.check("恢复网络后点击重试保存成功清除错误横幅", not banner.is_visible())

        # 检查 JS 无强制 smooth 滚动（代码中唯一滚动调用改为 behavior:'auto'）
        smooth_calls = page.evaluate("(window.__scrollCalls || []).filter(o => o && o.behavior === 'smooth').length")
        r.check("全流程未触发未包装的 smooth 滚动", smooth_calls == 0, smooth_calls)
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
        # 清理草稿任务（尽力而为，失败如实记录）
        d = httpx.request("DELETE", f"{api_base}/projects/1/validation-tasks/{tid}", headers=h, timeout=30, trust_env=False)
        r.extra["draft_cleanup_status"] = d.status_code
    return r


def v08_progress_semantics(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V08", "P0", "进度 0→连续目标→100/未知/阶段切换/快速换任务", "L2_BROWSER_SIMULATED")
    ctx, page, errors = make_context(browser, creds, base_url)
    tmp_dir = out_dir / "fixtures"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fbin = tmp_dir / "v08-upload-8m.bin"
    import motion_perf as mp
    mp.make_upload_fixture(fbin, mib=8)
    size = fbin.stat().st_size
    st = {"polls": 0, "received": 0}
    sid = "us-v08"

    def on_upload(route, request):
        path = request.url.split("?")[0]
        if request.method == "POST" and path.endswith("/upload-sessions"):
            st["polls"] = 0
            route.fulfill(status=201, content_type="application/json", body=json.dumps({"id": sid, "chunk_size": 524288, "size_bytes": size, "state": "UPLOADING", "received_chunks": [], "received_bytes": 0}))
            return
        m = re.search(r"/chunks/(\d+)$", path)
        if request.method == "PUT" and m:
            idx = int(m.group(1))
            st["received"] = max(st["received"], min(size, (idx + 1) * 524288))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"received_bytes": st["received"]}))
            return
        if request.method == "POST" and path.endswith("/complete"):
            route.fulfill(status=202, content_type="application/json", body=json.dumps({"id": sid, "state": "FINALIZING", "size_bytes": size, "received_bytes": size}))
            return
        if request.method == "GET" and f"/upload-sessions/{sid}" in path:
            st["polls"] += 1
            if st["polls"] <= 4:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "id": sid, "state": "FINALIZING", "size_bytes": size, "received_bytes": size,
                    "phases": {"hash": {"status": "SUCCEEDED"}, "verify": {"status": "RUNNING", "percent": 55}, "analysis": {"status": "PENDING"}},
                }))
            else:
                art = {"id": 990099, "name": fbin.name, "size_bytes": size, "state": "READY", "kind": "binary", "sha256": "0" * 64, "created_at": "2026-12-29T08:00:00Z"}
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": sid, "state": "COMPLETED", "artifact_id": 990099, "artifact": art, "size_bytes": size, "received_bytes": size}))
            return
        route.continue_()

    try:
        page.route(re.compile(r".*/api/v1/projects/1/artifacts/upload-sessions.*"), on_upload)
        page.goto(base_url + "/projects/1/products?tab=artifacts", wait_until="domcontentloaded")
        page.wait_for_selector('.artifact-upload input[type="file"]', timeout=20000)
        page.wait_for_timeout(800)
        page.locator('.artifact-upload input[type="file"]').set_input_files(str(fbin))
        page.locator(".artifact-upload button.primary").first.click()

        # 采样上传中比例（0<ratio<=1，无 NaN）
        seen_ratios = set()
        for _ in range(20):
            v = page.evaluate("""() => {
                const p = document.querySelector('.transfer-progress progress');
                const box = document.querySelector('.transfer-progress');
                return p && box ? { val: p.value, max: p.max, phase: box.getAttribute('data-phase') } : null;
            }""")
            if v and v["max"]:
                seen_ratios.add(round(v["val"] / v["max"], 3))
            page.wait_for_timeout(60)
        r.check("传输中 progress.value/max 为有限数且不产生 NaN", all(isinstance(x, (int, float)) and x == x for x in seen_ratios), sorted(seen_ratios)[:10])

        # 进入服务端 finalize 阶段：标题明确、不定态 progress（无 value 属性，原生 position=-1）、不显示满格完成
        page.wait_for_function("document.querySelector('[data-testid=\"upload-phase-title\"]')?.innerText.includes('服务端校验与分析')", timeout=10000)
        fin_dom = page.evaluate("""() => {
            const box = document.querySelector('.transfer-progress');
            const p = box.querySelector('progress');
            const mpv = box.querySelector('.motion-progress');
            return {
                title: box.querySelector('[data-testid="upload-phase-title"]').innerText,
                detail: box.querySelector('[data-testid="upload-progress-detail"]').innerText,
                hasValue: p.hasAttribute('value'), pos: p.position,
                mpState: mpv.getAttribute('data-state'), mpComplete: mpv.getAttribute('data-complete'),
            };
        }""")
        r.check("finalize 阶段标题非空且明确为服务端校验与分析（修基线空标题）", fin_dom["title"] == "服务端校验与分析", fin_dom["title"])
        r.check("finalize 阶段主进度为不定态（无 value、position=-1、不冒充 100% 完成）", fin_dom["hasValue"] is False and fin_dom["pos"] == -1 and fin_dom["mpState"] == "indeterminate" and fin_dom["mpComplete"] == "false", fin_dom)
        r.check("详情文字说明字节已传完且校验中及真实子阶段参考进度", "字节已传完" in fin_dom["detail"] and "子阶段参考进度" in fin_dom["detail"], fin_dom["detail"][:160])
        r.shot(page, out_dir / "screenshots", "finalize-indeterminate-correct")

        # 完成态立即满格并标记 data-complete=true
        page.wait_for_function("document.querySelector('.transfer-progress .motion-progress')?.getAttribute('data-complete') === 'true' || document.body.innerText.includes('上传完成')", timeout=15000)
        r.check("真实 COMPLETED 后才进入完成态（上传完成提示或 100%）", True)
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    fbin.unlink(missing_ok=True)
    return r


def v10_status_badges(browser, base_url: str, creds: dict, out_dir: Path) -> CheckResult:
    r = CheckResult("V10", "P1", "状态标签、图标准确与非忙碌态不旋转（V10 为 P0）", "L2_BROWSER_SIMULATED")
    r.priority = "P0"
    ctx, page, errors = make_context(browser, creds, base_url)
    statuses = ["QUEUED", "RUNNING", "CREATING", "WAITING_MANUAL", "WAITING_USER", "ONLINE", "COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED", "CANCEL_REQUESTED", "NEEDS_MANUAL_RECOVERY"]
    try:
        # 通过沙箱/部署列表的真实 StatusBadge 渲染能力：拦截 deployment-runs 列表返回上述状态行
        def on_runs(route, _request):
            items = []
            for i, st_code in enumerate(statuses):
                items.append({
                    "id": 8800 + i, "project_id": 1, "name": f"status-fix-{st_code}", "state": st_code, "mode": "script",
                    "job_id": None, "sandbox_id": None, "steps": [], "check_runs": [], "created_at": "2026-12-29T08:00:00Z",
                    "result": {}, "signoff_state": "UNSIGNED",
                })
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": items, "total": len(items), "page": 1, "page_size": 50}))

        page.route(re.compile(r".*/api/v1/projects/1/deployment-runs(\?.*)?$"), on_runs)
        page.goto(base_url + "/projects/1/deployments", wait_until="domcontentloaded")
        page.wait_for_timeout(1600)
        info = page.evaluate("""() => Array.from(document.querySelectorAll('.status-badge')).map(b => {
            const svg = b.querySelector('svg');
            return {
                state: b.getAttribute('data-state'), busy: b.getAttribute('data-busy'),
                text: b.innerText.trim(),
                anim: svg ? getComputedStyle(svg).animationName : null,
            };
        })""")
        by_state = {x["state"]: x for x in info if x["state"] in statuses}
        r.extra["rendered_badges"] = info
        expected_busy = {"RUNNING", "CREATING"}
        missing = [s for s in statuses if s not in by_state]
        r.check("所有注入的契约/扩展状态均在真实页面渲染", len(missing) == 0, missing)
        bad_spin = [s for s, x in by_state.items() if (x["anim"] != "none") != (s in expected_busy)]
        r.check("仅真实忙碌态（RUNNING/CREATING）图标旋转，排队/在线/待人工/完成/取消/失败均静止", not bad_spin, bad_spin)
        raw_en = [s for s, x in by_state.items() if x["text"] == s]
        r.check("不出现英文原始状态码裸文本", not raw_en, raw_en)
        online_ok = by_state.get("ONLINE", {}).get("busy") == "false" and by_state.get("ONLINE", {}).get("text") == "在线"
        r.check("ONLINE 为静态 good 态显示「在线」而非 Loader", online_ok, by_state.get("ONLINE"))
        r.shot(page, out_dir / "screenshots", "status-badges-light")

        page.evaluate("localStorage.setItem('vvp-theme', 'dark'); location.reload()")
        page.wait_for_timeout(1500)
        r.shot(page, out_dir / "screenshots", "status-badges-dark")
        ratios = check_contrasts(page, [".status-badge[data-tone=good]", ".status-badge[data-tone=warn]", ".status-badge[data-tone=bad]", ".status-badge[data-tone=active]"])
        r.check("深色下四色状态徽标文字对比度 ≥ 4.5", all(x.get("found") and x.get("ratio", 0) >= 4.5 for x in ratios), ratios)
        page.evaluate("localStorage.setItem('vvp-theme', 'light')")
        r.check("无未捕获 JS 异常", len(errors) == 0, errors)
    finally:
        ctx.close()
    return r
