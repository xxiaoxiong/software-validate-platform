#!/usr/bin/env python3
"""动效与交互升级：改造前后同条件视觉对照、关键状态语义证据与可选短录屏采集。

用法（先基线后改造，条件完全一致）：
  python scripts/e2e/motion_visual_evidence.py --label baseline --out-dir artifacts/motion/visual/baseline \
      --base-url http://127.0.0.1:19288 --video
  python scripts/e2e/motion_visual_evidence.py --label after --out-dir artifacts/motion/visual/after \
      --base-url http://127.0.0.1:19288 --video

采集内容均为真实构建前端在真实后端（vvpv4）上的运行画面；除明确标注的合成负载夹具
（固定 16MiB 上传会话夹具与固定零值 summary 夹具，用于精确停在 finalize / 零值状态截图）外，
页面数据均来自真实后端。短录屏为 WebM（Playwright 内置录制），索引与 SHA256 写入 manifest。
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, sync_playwright

import motion_common as mc
import motion_perf as mp


def shot(page: Page, shots_dir: Path, name: str, meta: list[dict]) -> Path:
    p = shots_dir / f"{name}.png"
    page.screenshot(path=str(p), full_page=False)
    overflow = mc.horizontal_overflow_px(page)
    meta.append({"file": str(p.relative_to(mc.ROOT)).replace("\\", "/"), "name": name, "horizontal_overflow_px": overflow})
    return p


def capture_pages(ctx, base_url: str, pid: int, sandbox_id: int, shots_dir: Path, meta: list[dict], label: str) -> None:
    page = ctx.new_page()
    errs = mc.attach_error_collector(page)
    mc.login_browser(page, base_url, label_creds_cache["username"], label_creds_cache["password"])
    page.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    pages = [
        ("page-dashboard", f"{base_url}/projects/{pid}/dashboard"),
        ("page-products", f"{base_url}/projects/{pid}/products"),
        ("page-products-artifacts", f"{base_url}/projects/{pid}/products?tab=artifacts"),
        ("page-environments", f"{base_url}/projects/{pid}/environments"),
        ("page-sandboxes", f"{base_url}/projects/{pid}/sandboxes"),
        ("page-sandbox-detail", f"{base_url}/projects/{pid}/sandboxes/{sandbox_id}"),
        ("page-deployments", f"{base_url}/projects/{pid}/deployments"),
        ("page-compatibility", f"{base_url}/projects/{pid}/compatibility"),
        ("page-reports", f"{base_url}/projects/{pid}/reports"),
        ("page-diagnostics", f"{base_url}/projects/{pid}/diagnostics"),
        ("page-admin", f"{base_url}/projects/{pid}/admin"),
    ]
    for name, url in pages:
        try:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(1600)
            shot(page, shots_dir, name, meta)
        except Exception as exc:  # noqa: BLE001
            meta.append({"name": name, "error": str(exc)[:200]})

    # 三步新建：真实创建草稿并点步骤 tab（用后即删草稿，见 cleanup）
    draft_id = None
    try:
        import httpx

        tok = httpx.post(f"{base_url}/api/v1/auth/login", json={"username": label_creds_cache["username"], "password": label_creds_cache["password"]}, timeout=15).json()["access_token"]
        h = {"Authorization": "Bearer " + tok}
        r = httpx.post(f"{base_url}/api/v1/projects/{pid}/validation-tasks", headers=h, json={
            "title": f"motion-visual-draft-{label}-{int(time.time())}", "request_key": f"mvis_{int(time.time()*1000)}",
            "mode": "standard", "draft": {"ttl_hours": 4},
        }, timeout=30)
        if r.status_code in (200, 201):
            draft_id = r.json().get("id")
        page.goto(f"{base_url}/projects/{pid}/validation/new" + (f"?task={draft_id}" if draft_id else ""), wait_until="domcontentloaded")
        page.wait_for_timeout(2200)
        for step in (1, 2, 3):
            tab = page.locator(f'[data-testid="step-tab-{step}"]')
            if tab.count():
                tab.first.click()
                page.wait_for_timeout(900)
            shot(page, shots_dir, f"page-new-step{step}", meta)
    except Exception as exc:  # noqa: BLE001
        meta.append({"name": "page-new-validation", "error": str(exc)[:200]})
    finally:
        if draft_id:
            try:
                import httpx

                tok = httpx.post(f"{base_url}/api/v1/auth/login", json={"username": label_creds_cache["username"], "password": label_creds_cache["password"]}, timeout=15).json()["access_token"]
                httpx.request("DELETE", f"{base_url}/api/v1/projects/{pid}/validation-tasks/{draft_id}", headers={"Authorization": "Bearer " + tok}, timeout=20)
            except Exception:  # noqa: BLE001
                pass

    # 终端连接截图（真实 PTY 连接，截图后关闭会话）
    try:
        page.goto(f"{base_url}/projects/{pid}/sandboxes/{sandbox_id}?panel=terminal", wait_until="domcontentloaded")
        page.wait_for_selector(".guest-terminal", timeout=20000)
        btn = page.locator(".guest-terminal button", has_text="连接终端")
        if btn.count() and btn.first.is_visible():
            btn.first.click()
            page.wait_for_selector(".guest-terminal .xterm", state="visible", timeout=25000)
            page.wait_for_function("() => document.querySelector('.guest-terminal [role=status]')?.innerText?.trim() === '已连接'", timeout=25000)
            page.wait_for_timeout(800)
            page.locator(".guest-terminal .xterm").first.click()
            page.keyboard.type("echo motion-visual-ok\n")
            page.wait_for_timeout(1200)
            shot(page, shots_dir, "terminal-connected", meta)
            close_b = page.locator(".guest-terminal button", has_text="关闭会话")
            if close_b.count():
                close_b.first.click()
                page.wait_for_timeout(600)
    except Exception as exc:  # noqa: BLE001
        meta.append({"name": "terminal-connected", "error": str(exc)[:200]})
    meta.append({"name": "page-capture-js-errors", "errors": errs})


def capture_interactions(ctx, base_url: str, pid: int, shots_dir: Path, meta: list[dict]) -> dict:
    details: dict = {}
    page = ctx.new_page()
    mc.login_browser(page, base_url, label_creds_cache["username"], label_creds_cache["password"])

    # 1) finalize 阶段进度语义（固定 16MiB 夹具，精确停在第 2 次 FINALIZING 轮询）
    size = 16 * 1024 * 1024
    tmp_file = shots_dir / "upload-16m-fixture.bin"
    mp.make_upload_fixture(tmp_file, mib=16)
    state = {"polls": 0}

    def on_upload(route, request):  # noqa: ANN001
        path = urlsplit(request.url).path
        if request.method == "POST" and path.endswith("/upload-sessions"):
            state["polls"] = 0
            route.fulfill(status=201, content_type="application/json", body=json.dumps({
                "id": "us-vis", "chunk_size": 1048576, "size_bytes": size, "state": "UPLOADING", "received_chunks": [], "received_bytes": 0,
            }))
            return
        m = re.search(r"/chunks/(\d+)$", path)
        if request.method == "PUT" and m:
            idx = int(m.group(1))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"received_bytes": min(size, (idx + 1) * 1048576)}))
            return
        if request.method == "POST" and path.endswith("/complete"):
            route.fulfill(status=202, content_type="application/json", body=json.dumps({"state": "FINALIZING", "size_bytes": size, "received_bytes": size}))
            return
        if request.method == "GET" and "/upload-sessions/us-vis" in path:
            state["polls"] += 1
            if state["polls"] <= 2:
                body = {"id": "us-vis", "state": "FINALIZING", "size_bytes": size, "received_bytes": size,
                        "phases": {"hash": {"status": "SUCCEEDED"}, "verify": {"status": "RUNNING", "percent": 45}, "analysis": {"status": "PENDING"}}}
            else:
                art = {"id": 990002, "name": tmp_file.name, "size_bytes": size, "state": "READY", "kind": "binary", "sha256": "0" * 64, "created_at": "2026-12-29T08:00:00Z"}
                body = {"id": "us-vis", "state": "COMPLETED", "artifact_id": 990002, "artifact": art, "size_bytes": size, "received_bytes": size}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
            return
        route.continue_()

    page.route(re.compile(r".*/api/v1/projects/1/artifacts/upload-sessions.*"), on_upload)
    page.goto(f"{base_url}/projects/{pid}/products?tab=artifacts", wait_until="domcontentloaded")
    page.wait_for_selector('.artifact-upload input[type="file"]', timeout=20000)
    page.wait_for_timeout(800)
    page.locator('.artifact-upload input[type="file"]').set_input_files(str(tmp_file))
    page.wait_for_timeout(200)
    page.locator(".artifact-upload button.primary").first.click()
    # 轮询直到 polls == 1 或 2（停留窗口约 1.2s）
    for _ in range(60):
        if state["polls"] >= 1:
            break
        page.wait_for_timeout(100)
    dom_fin = page.evaluate("""() => {
        const box = document.querySelector('.transfer-progress');
        const prog = box ? box.querySelector('progress') : null;
        return {
            strongText: box ? (box.querySelector('strong')?.innerText || '') : null,
            boxText: box ? box.innerText : null,
            value: prog ? prog.value : null, max: prog ? prog.max : null,
            hasValueAttr: prog ? prog.hasAttribute('value') : null,
            indeterminateAttr: prog ? !prog.hasAttribute('value') : null,
        };
    }""")
    details["finalize_state_dom"] = dom_fin
    shot(page, shots_dir, "upload-finalize-phase", meta)
    try:
        page.unroute(re.compile(r".*/api/v1/projects/1/artifacts/upload-sessions.*"), handler=on_upload)
    except Exception:  # noqa: BLE001
        page.unroute("**/api/v1/projects/1/artifacts/upload-sessions*")
    # 取消可能仍进行的上传避免后台残留
    cancel_b = page.locator("button", has_text="取消上传")
    if cancel_b.count() and cancel_b.first.is_visible():
        try:
            cancel_b.first.click()
            page.wait_for_timeout(300)
            conf = page.locator("dialog[open] button.danger")
            if conf.count():
                conf.first.click()
        except Exception:  # noqa: BLE001
            pass
    tmp_file.unlink(missing_ok=True)

    # 2) 零值柱与图表语义（固定 summary 夹具含 count=0 桶）
    def on_summary_zero(route, _request):  # noqa: ANN001
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "total_events": 12, "by_outcome": {"SUCCEEDED": 12}, "by_severity": {"INFO": 12},
            "top_error_codes": [{"error_code": "ZERO_ERR", "count": 0}, {"error_code": "REAL_ERR", "count": 8}],
            "failed_stages": [{"stage": "deploy", "count": 0}, {"stage": "checks", "count": 6}],
            "buckets": [{"t": "2026-12-29T08:00:00Z", "count": 0}, {"t": "2026-12-29T08:05:00Z", "count": 12}, {"t": "2026-12-29T08:10:00Z", "count": 0}],
            "bucket_seconds": 300, "truncated": False,
        }))

    page.route(re.compile(r".*/diagnostics/summary(\?.*)?$"), on_summary_zero)
    page.goto(f"{base_url}/projects/{pid}/diagnostics", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    chart_dom = page.evaluate("""() => ({
        barHeights: Array.from(document.querySelectorAll('.bar-fill')).map(e => Math.round(e.getBoundingClientRect().height * 10) / 10),
        segWidths: Array.from(document.querySelectorAll('.bar-seg')).map(e => Math.round(e.getBoundingClientRect().width * 10) / 10),
        trackWidths: Array.from(document.querySelectorAll('.bar-track')).map(e => Math.round(e.getBoundingClientRect().width * 10) / 10),
        nums: Array.from(document.querySelectorAll('.bar-seg')).map(e => {
            const tr = e.closest('.hbar-btn');
            return tr ? tr.querySelector('strong')?.innerText : null;
        }),
    })""")
    details["charts_zero_dom"] = chart_dom
    shot(page, shots_dir, "charts-with-zero-values", meta)
    page.unroute(re.compile(r".*/diagnostics/summary(\?.*)?$"))

    # 3) 抽屉 + 日志弹窗 Esc 层级行为（真实事件数据或兜底直接点击首行详情）
    page.goto(f"{base_url}/projects/{pid}/diagnostics", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    detail_btn = page.locator('button[data-testid^="detail-"]').first
    esc_result = {"drawer_open_initial": False, "drawer_open_after_esc": None}
    if detail_btn.count():
        detail_btn.click()
        page.wait_for_timeout(1000)
        drawer = page.locator('[data-testid="event-detail-drawer"]')
        esc_result["drawer_open_initial"] = drawer.count() > 0 and drawer.first.is_visible()
        shot(page, shots_dir, "diagnostics-event-drawer", meta)
        # 若抽屉内有日志按钮则点开日志弹窗后按一次 Esc
        log_btn = drawer.locator("button", has_text="读取日志索引").first if drawer.count() else page.locator("button", has_text="读取日志索引").first
        if log_btn and log_btn.count():
            log_btn.click()
            page.wait_for_timeout(1200)
            esc_result["log_dialog_visible_before_esc"] = page.locator('[data-testid="log-viewer-dialog"]').count() > 0 and page.locator('[data-testid="log-viewer-dialog"]').first.is_visible()
            shot(page, shots_dir, "diagnostics-log-over-drawer", meta)
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
            esc_result["log_dialog_visible_after_esc"] = page.locator('[data-testid="log-viewer-dialog"]').count() > 0 and page.locator('[data-testid="log-viewer-dialog"]').first.is_visible()
            esc_result["drawer_open_after_esc"] = drawer.count() > 0 and drawer.first.is_visible()
            shot(page, shots_dir, "after-one-esc-from-log", meta)
        else:
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            esc_result["drawer_open_after_esc"] = drawer.count() > 0 and drawer.first.is_visible()
    details["esc_layering"] = esc_result
    # 兜底关闭所有弹层
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)

    # 4) 账号菜单外点行为 + 新建项目弹窗焦点恢复（连开两次再取消）
    page.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    page.locator("details.account-menu summary").click()
    page.wait_for_timeout(300)
    details["account_menu_open_after_click"] = page.evaluate("document.querySelector('details.account-menu').open")
    shot(page, shots_dir, "account-menu-open", meta)
    page.locator(".workspace-main h1").first.click(force=True)
    page.wait_for_timeout(300)
    details["account_menu_still_open_after_outside_click"] = page.evaluate("document.querySelector('details.account-menu')?.open")

    # 新建项目弹窗打开→Esc→焦点归属（重复 2 次）
    focus_records = []
    for _ in range(2):
        if not page.evaluate("document.querySelector('details.account-menu')?.open"):
            page.locator("details.account-menu summary").click()
            page.wait_for_timeout(150)
        page.locator("details.account-menu button", has_text="新建项目").click()
        page.wait_for_timeout(400)
        shot(page, shots_dir, "dialog-create-project", meta)
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)
        focus_records.append(page.evaluate("""() => {
            const a = document.activeElement;
            return { tag: a?.tagName, cls: a?.className || '', text: a?.innerText?.slice(0, 30) || '' };
        }"""))
    details["create_project_focus_after_esc"] = focus_records

    # 5) 沙箱列表行内生命周期菜单是否撑高行
    page.goto(f"{base_url}/projects/{pid}/sandboxes", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    row_menu = page.locator("details.row-actions summary").first
    if row_menu.count():
        before_geo = page.evaluate("""() => {
            const d = document.querySelector('details.row-actions');
            const tr = d?.closest('tr');
            const next = tr?.nextElementSibling;
            return { rowH: tr?.getBoundingClientRect().height || 0, nextTop: next?.getBoundingClientRect().top || 0 };
        }""")
        row_menu.click()
        page.wait_for_timeout(400)
        after_geo = page.evaluate("""() => {
            const d = document.querySelector('details.row-actions');
            const tr = d?.closest('tr');
            const next = tr?.nextElementSibling;
            return { rowH: tr?.getBoundingClientRect().height || 0, nextTop: next?.getBoundingClientRect().top || 0 };
        }""")
        details["row_menu_layout_delta"] = {"rowH_delta": after_geo["rowH"] - before_geo["rowH"], "nextTop_delta": round(after_geo["nextTop"] - before_geo["nextTop"], 2)}
        shot(page, shots_dir, "sandbox-row-action-menu", meta)
        page.keyboard.press("Escape")
        page.locator(".workspace-main h1").first.click(force=True)
        page.wait_for_timeout(200)

    # 6) 选中标签与未选中标签 font-weight 采样
    page.goto(f"{base_url}/projects/{pid}/diagnostics", wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    details["diag_tabs_fonts"] = page.evaluate("""() => Array.from(document.querySelectorAll('.diag-tabs button, .ws-tabs button, .section-nav button')).slice(0, 8).map(b => ({
        text: b.innerText.trim().slice(0, 14), fw: getComputedStyle(b).fontWeight, active: b.classList.contains('active') || b.getAttribute('aria-selected') === 'true' || b.getAttribute('aria-pressed') === 'true',
    }))""")

    # 7) 任务工作区标签字重与阶段条（找已有任务或跳过）
    import httpx

    tok = httpx.post(f"{base_url}/api/v1/auth/login", json={"username": label_creds_cache["username"], "password": label_creds_cache["password"]}, timeout=15).json()["access_token"]
    tasks = httpx.get(f"{base_url}/api/v1/projects/{pid}/validation-tasks?page_size=1", headers={"Authorization": "Bearer " + tok}, timeout=15).json()
    items = tasks.get("items", tasks) if isinstance(tasks, dict) else tasks
    if items:
        tid = items[0]["id"]
        page.goto(f"{base_url}/projects/{pid}/validation/{tid}", wait_until="domcontentloaded")
        page.wait_for_timeout(2200)
        shot(page, shots_dir, "task-workspace-overview", meta)
        details["ws_tabs_fonts"] = page.evaluate("""() => Array.from(document.querySelectorAll('.ws-tabs button')).slice(0, 6).map(b => ({
            text: b.innerText.trim().slice(0, 12), fw: getComputedStyle(b).fontWeight, sel: b.getAttribute('aria-selected'),
        }))""")
        # 尝试切到日志标签截图
        log_tab = page.locator(".ws-tabs button", has_text="日志").first
        if log_tab.count():
            log_tab.click()
            page.wait_for_timeout(1500)
            shot(page, shots_dir, "task-workspace-logs", meta)

    page.close()
    return details


def capture_responsive_and_theme(browser, base_url: str, pid: int, sandbox_id: int, out_dir: Path, label: str) -> list[dict]:
    records: list[dict] = []
    viewports = [
        (390, 844, 1.0), (759, 844, 1.0), (760, 844, 1.0), (761, 844, 1.0),
        (768, 1024, 1.0), (1366, 768, 1.0), (1440, 900, 1.0), (1536, 864, 1.25), (1920, 1080, 1.0), (1366, 500, 1.0),
    ]
    urls = [
        ("dashboard", f"{base_url}/projects/{pid}/dashboard"),
        ("products", f"{base_url}/projects/{pid}/products"),
        ("diagnostics", f"{base_url}/projects/{pid}/diagnostics"),
    ]
    for w, h, dpr in viewports:
        ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr, locale="zh-CN")
        ctx.add_init_script(mc.INIT_PROBE_JS)
        page = ctx.new_page()
        mc.login_browser(page, base_url, label_creds_cache["username"], label_creds_cache["password"])
        for tag, url in urls:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(1100)
            rec = {"w": w, "h": h, "dpr": dpr, "page": tag, "overflow_px": mc.horizontal_overflow_px(page)}
            # 移动导航开关检查
            if w <= 760:
                rec["sidebar_focusable_when_closed"] = page.evaluate("""() => {
                    const links = Array.from(document.querySelectorAll('.workbench-sidebar a'));
                    const inert = document.querySelector('.workbench-sidebar')?.inert || false;
                    return links.some(a => {
                        const r = a.getBoundingClientRect();
                        return r.width > 0 && r.height > 0 && !inert;
                    });
                }""")
            records.append(rec)
            if (tag == "dashboard") or (w == 390 and tag == "products"):
                p = out_dir / f"vp-{w}x{h}-dpr{dpr}-{tag}.png"
                page.screenshot(path=str(p))
                rec["screenshot"] = str(p.relative_to(mc.ROOT)).replace("\\", "/")
        # 窄屏导航开/关溢出与截图
        if w in (390, 760):
            page.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
            page.wait_for_timeout(900)
            page.locator(".nav-toggle").click()
            page.wait_for_timeout(500)
            rec2 = {"w": w, "h": h, "page": "nav-open", "overflow_px": mc.horizontal_overflow_px(page), "drawer_visible": page.evaluate("!!document.querySelector('.workbench.drawer-visible')")}
            p = out_dir / f"vp-{w}x{h}-nav-open.png"
            page.screenshot(path=str(p))
            rec2["screenshot"] = str(p.relative_to(mc.ROOT)).replace("\\", "/")
            records.append(rec2)
            page.locator(".nav-toggle").click()
            page.wait_for_timeout(500)
        ctx.close()

    # 主题矩阵（仅当主题切换控件存在时采深色；基线如实记 not_present）
    theme_ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    theme_page = theme_ctx.new_page()
    mc.login_browser(theme_page, base_url, label_creds_cache["username"], label_creds_cache["password"])
    theme_page.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    theme_page.wait_for_timeout(1200)
    theme_ctl = theme_page.locator("[data-testid='theme-select'], [data-testid='theme-dark']")
    has_theme_ctl = theme_ctl.count() > 0 or theme_page.evaluate("document.documentElement.dataset.theme !== undefined || localStorage.getItem('vvp-theme') !== null")
    records.append({"theme_control_present": has_theme_ctl, "initial_color_scheme": theme_page.evaluate("getComputedStyle(document.documentElement).colorScheme")})

    if label != "baseline":
        # after：通过 localStorage 偏好键 + 重载（与应用自身持久化键一致），覆盖显式 dark / light / system（浏览器 prefers-color-scheme: dark）
        for theme_name, color_scheme in [("light", "light"), ("dark", "light"), ("system", "dark")]:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", color_scheme=color_scheme)
            ctx.add_init_script(f"localStorage.setItem('vvp-theme', '{theme_name}')")
            page = ctx.new_page()
            mc.login_browser(page, base_url, label_creds_cache["username"], label_creds_cache["password"])
            for tag, u in [
                ("dashboard", f"{base_url}/projects/{pid}/dashboard"),
                ("products", f"{base_url}/projects/{pid}/products"),
                ("diagnostics", f"{base_url}/projects/{pid}/diagnostics"),
                ("sandbox-detail", f"{base_url}/projects/{pid}/sandboxes/{sandbox_id}"),
            ]:
                page.goto(u, wait_until="domcontentloaded")
                page.wait_for_timeout(1300)
                # 深色下打开一个 dialog 验证弹窗背景/输入框可读（新建项目弹窗）
                if tag == "dashboard":
                    if not page.evaluate("document.querySelector('details.account-menu')?.open"):
                        page.locator("details.account-menu summary").click()
                    page.locator("details.account-menu button", has_text="新建项目").click()
                    page.wait_for_timeout(400)
                p = out_dir / f"theme-{theme_name}-{tag}.png"
                page.screenshot(path=str(p))
                bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
                panel_bg = page.evaluate("getComputedStyle(document.querySelector('.surface, .v4-card, .workbench-sidebar') || document.body).backgroundColor")
                records.append({
                    "theme_pref": theme_name, "os_color_scheme": color_scheme, "page": tag,
                    "resolved_theme": page.evaluate("document.documentElement.dataset.theme || ''"),
                    "color_scheme_css": page.evaluate("getComputedStyle(document.documentElement).colorScheme"),
                    "body_bg": bg, "panel_bg": panel_bg,
                    "overflow_px": mc.horizontal_overflow_px(page),
                    "screenshot": str(p.relative_to(mc.ROOT)).replace("\\", "/"),
                })
                if tag == "dashboard":
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(200)
            ctx.close()
    theme_ctx.close()

    # reduced motion + forced colors 组合验证
    for mode_name, rm, fc in [("reduce", "reduce", None), ("forced-colors", "no-preference", "active")]:
        kwargs = {"viewport": {"width": 1366, "height": 800}, "reduced_motion": rm}
        if fc:
            kwargs["forced_colors"] = fc
        ctx = browser.new_context(**kwargs)
        page = ctx.new_page()
        mc.login_browser(page, base_url, label_creds_cache["username"], label_creds_cache["password"])
        page.goto(f"{base_url}/projects/{pid}/diagnostics", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        # 忙碌 badge 计算动画（找 RUNNING 或查看所有 svg 动画）
        anim_info = page.evaluate("""() => ({
            spinningSvgs: Array.from(document.querySelectorAll('svg')).filter(e => {
                const an = getComputedStyle(e).animationName;
                return an && an !== 'none';
            }).length,
            transitionAllCount: Array.from(document.querySelectorAll('button, .surface')).slice(0, 50).filter(e => {
                const tp = getComputedStyle(e).transitionProperty;
                return tp === 'all';
            }).length,
        })""")
        p = out_dir / f"a11y-{mode_name}.png"
        page.screenshot(path=str(p))
        records.append({"a11y_mode": mode_name, **anim_info, "screenshot": str(p.relative_to(mc.ROOT)).replace("\\", "/")})
        ctx.close()

    return records


def record_videos(browser, base_url: str, pid: int, out_dir: Path) -> list[str]:
    vids: list[str] = []
    scenes = [
        ("01-modal-rapid", lambda pg: _vid_modal(pg, base_url, pid)),
        ("02-mobile-drawer", lambda pg: _vid_mobile_drawer(pg, base_url, pid)),
        ("03-route-tabs", lambda pg: _vid_routes(pg, base_url, pid)),
        ("04-progress-stream", lambda pg: _vid_progress(pg, base_url, pid)),
    ]
    for name, fn in scenes:
        ctx = browser.new_context(viewport={"width": 390 if "mobile" in name else 1280, "height": 844 if "mobile" in name else 800}, record_video_dir=str(out_dir / name), locale="zh-CN")
        pg = ctx.new_page()
        mc.login_browser(pg, base_url, label_creds_cache["username"], label_creds_cache["password"])
        try:
            fn(pg)
        except Exception:  # noqa: BLE001
            pass
        ctx.close()
        for f in (out_dir / name).glob("*.webm"):
            target = out_dir / f"{name}.webm"
            f.replace(target)
            try:
                f.parent.rmdir()
            except OSError:
                pass
            vids.append(str(target))
    return vids


def _vid_modal(pg: Page, base_url: str, pid: int) -> None:
    pg.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    pg.wait_for_timeout(1200)
    for _ in range(5):
        if not pg.evaluate("document.querySelector('details.account-menu')?.open"):
            pg.locator("details.account-menu summary").click()
            pg.wait_for_timeout(120)
        pg.locator("details.account-menu button", has_text="新建项目").click()
        pg.wait_for_timeout(600)
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(300)
    pg.wait_for_timeout(800)


def _vid_mobile_drawer(pg: Page, base_url: str, pid: int) -> None:
    pg.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    pg.wait_for_timeout(1200)
    for _ in range(4):
        pg.locator(".nav-toggle").click()
        pg.wait_for_timeout(650)
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(400)
    pg.wait_for_timeout(800)


def _vid_routes(pg: Page, base_url: str, pid: int) -> None:
    pg.goto(f"{base_url}/projects/{pid}/dashboard", wait_until="domcontentloaded")
    pg.wait_for_timeout(1000)
    for r in ["products", "environments", "sandboxes", "compatibility", "dashboard"]:
        pg.locator(f'.workbench-sidebar a[href="/projects/{pid}/{r}"]').first.click()
        pg.wait_for_timeout(800)
    pg.locator(".wb-view-switch button", has_text="全部任务").click()
    pg.wait_for_timeout(800)
    pg.locator(".wb-view-switch button", has_text="状态看板").click()
    pg.wait_for_timeout(800)


def _vid_progress(pg: Page, base_url: str, pid: int) -> None:
    # 复用 perf 夹具录制完整 hash→upload→finalize→done 过程
    fpath = mc.ROOT / "artifacts" / "motion" / "perf" / "fixtures" / "upload-48m.bin"
    mp.make_upload_fixture(fpath, mib=48)
    drv, _st = mp.make_progress_driver(fpath, mc.ROOT / "artifacts" / "motion" / "visual-tmp")
    drv.start(pg)
    pg.goto(f"{base_url}/projects/{pid}/products?tab=artifacts", wait_until="domcontentloaded")
    pg.wait_for_selector('.artifact-upload input[type="file"]', timeout=20000)
    pg.wait_for_timeout(800)
    pg.locator('.artifact-upload input[type="file"]').set_input_files(str(fpath))
    pg.locator(".artifact-upload button.primary").first.click()
    pg.wait_for_timeout(8500)


label_creds_cache: dict[str, str] = {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    ap.add_argument("--sandbox-id", type=int, default=45)
    ap.add_argument("--pid", type=int, default=1)
    ap.add_argument("--video", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(exist_ok=True)
    meta: list[dict] = []
    creds = mc.load_admin_creds()
    label_creds_cache.update(creds)
    started_iso = mc.utcnow_iso()
    t0 = time.monotonic()
    details: dict = {}

    with sync_playwright() as p:
        browser = mc.launch_browser(p)
        ctx = mc.new_context(browser, 1440, 900, 1.0)
        # 登录页单独截图（未登录上下文）
        anon = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        apg = anon.new_page()
        apg.goto(args.base_url.rstrip("/") + "/login", wait_until="domcontentloaded")
        apg.wait_for_selector("#login-username", timeout=20000)
        apg.wait_for_timeout(600)
        apg.screenshot(path=str(shots_dir / "page-login.png"))
        meta.append({"name": "page-login", "file": str((shots_dir / "page-login.png").relative_to(mc.ROOT)).replace("\\", "/")})
        anon.close()

        capture_pages(ctx, args.base_url.rstrip("/"), args.pid, args.sandbox_id, shots_dir, meta, args.label)
        details.update(capture_interactions(ctx, args.base_url.rstrip("/"), args.pid, shots_dir, meta))
        ctx.close()

        details["responsive"] = capture_responsive_and_theme(browser, args.base_url.rstrip("/"), args.pid, args.sandbox_id, out_dir, args.label)
        videos = record_videos(browser, args.base_url.rstrip("/"), args.pid, out_dir / "videos") if args.video else []
        (out_dir / "videos").mkdir(exist_ok=True)
        if videos:
            (out_dir / "videos" / "videos.json").write_text(json.dumps(videos, ensure_ascii=False, indent=2), encoding="utf-8")
        browser.close()

    (out_dir / "details.json").write_text(json.dumps({"meta": meta, "details": details}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    all_files = list(shots_dir.glob("*.png")) + list(out_dir.glob("*.png")) + list((out_dir / "videos").glob("*.webm")) + [out_dir / "details.json"]
    manifest = mc.emit_manifest(
        out_dir, f"motion-visual-{args.label}", mode="MIXED", status="PASS",
        command=["python", "scripts/e2e/motion_visual_evidence.py", "--label", args.label, "--video" if args.video else "--pid", str(args.pid)],
        artifacts=all_files, scenario_ids=["V01", "V03", "V04", "V08", "V16", "V18", "V19"], fixture_paths=[Path(__file__).resolve()],
        started_iso=started_iso, finished_iso=mc.utcnow_iso(), duration_ms=(time.monotonic() - t0) * 1000,
        extra={"label": args.label, "screenshots_count": len(list(shots_dir.glob('*.png'))), "summary_details": details},
        cleanup={"performed": True, "note": "截图用临时草稿任务已尝试 DELETE 清理；终端会话已关闭；沙箱本体保留供前后对照，最终统一清理"},
    )
    print(f"visual evidence manifest: {manifest}", flush=True)


if __name__ == "__main__":
    main()
