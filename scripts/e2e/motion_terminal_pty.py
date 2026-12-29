#!/usr/bin/env python3
"""真实 KVM 沙箱 PTY 终端输入/输出/resize/面板快切基准与验收（REAL_KVM）。

修复了通用性能脚本中未切到 `?panel=terminal` 且等待隐藏 textarea 的问题：
先导航到 `?panel=terminal` 并点击「连接终端」，等待 `.guest-terminal` 状态为「已连接」且 `.xterm` 可见。

用法：
  python scripts/e2e/motion_terminal_pty.py --label baseline --out-dir artifacts/motion/terminal/baseline --base-url http://127.0.0.1:19288
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

import motion_common as mc


def run_round(page: Page, base_url: str, pid: int, sandbox_id: int, rounds_tag: str, shots_dir: Path) -> dict:
    page.goto(f"{base_url}/projects/{pid}/sandboxes/{sandbox_id}?panel=terminal", wait_until="domcontentloaded")
    page.wait_for_selector(".guest-terminal", timeout=25000)
    connect = page.locator(".guest-terminal button", has_text="连接终端")
    connect.first.wait_for(state="visible", timeout=15000)
    connect.first.click()
    page.wait_for_selector(".guest-terminal .xterm", state="visible", timeout=30000)
    page.wait_for_function(
        "() => document.querySelector('.guest-terminal [role=status]')?.innerText?.trim() === '已连接'",
        timeout=30000,
    )
    page.wait_for_timeout(800)
    page.locator(".guest-terminal .xterm").first.click()
    marker = f"PTY_MARK_{rounds_tag}_OK"
    page.keyboard.type(f"echo {marker}\n", delay=8)
    page.wait_for_timeout(1200)
    visible_text = page.locator(".guest-terminal .xterm").first.inner_text()
    echo_ok = marker in visible_text

    cdp = mc.CdpMetrics(page)
    counter = mc.attach_request_counter(page)
    errs = mc.attach_error_collector(page)
    before = cdp.read()
    page.evaluate("window.__motionProbe.resetWs()")
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    end = t0 + 10.0
    bursts = 0
    widths = [1480, 1440, 1520, 1440]
    while time.monotonic() < end:
        # 真实 PTY 批量输出 + 逐键输入
        page.keyboard.type(f"for i in $(seq 1 40); do echo burst-{bursts}-$i; done\n", delay=1)
        page.keyboard.type(f"echo interactive-{bursts}\n", delay=14)
        # 折叠/展开侧栏引起容器宽度变化（验证 resize 合并与去重）
        nav_toggle = page.locator(".nav-toggle")
        if nav_toggle.count():
            try:
                nav_toggle.first.click(timeout=1500)
                page.wait_for_timeout(300)
                nav_toggle.first.click(timeout=1500)
            except Exception:  # noqa: BLE001
                pass
        page.set_viewport_size({"width": widths[bursts % len(widths)], "height": 900})
        page.wait_for_timeout(500)
        bursts += 1
    page.set_viewport_size({"width": 1440, "height": 900})
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    summary = mc.summarize_probe(raw)
    ws_stats = raw.get("ws", {})
    cdp.close()

    # 面板快切：离开终端再回来，验证卸载会话清理与重新连接
    switch_results: list[dict] = []
    for label_btn in ("文件", "终端"):
        btn = page.locator(".section-nav button", has_text=label_btn).first
        if btn.count():
            btn.click()
            page.wait_for_timeout(700)
        term_panel = page.locator(".guest-terminal")
        if label_btn == "文件":
            switch_results.append({"after_leave_terminal_dom_count": term_panel.count()})
        else:
            reconnect = page.locator(".guest-terminal button", has_text="连接终端")
            if reconnect.count() and reconnect.first.is_visible():
                reconnect.first.click()
            try:
                page.wait_for_function(
                    "() => document.querySelector('.guest-terminal [role=status]')?.innerText?.trim() === '已连接'",
                    timeout=30000,
                )
                reconnected = True
            except Exception:  # noqa: BLE001
                reconnected = False
            switch_results.append({"reconnected_after_panel_switch": reconnected})

    spath = shots_dir / f"terminal-{rounds_tag}.png"
    page.screenshot(path=str(spath))
    # 关闭会话清理 Guest PTY
    close_b = page.locator(".guest-terminal button", has_text="关闭会话")
    if close_b.count() and close_b.first.is_visible():
        close_b.first.click()
        page.wait_for_timeout(800)

    return {
        "pty_echo_verified": echo_ok, "bursts": bursts, "wall_seconds": round(time.monotonic() - t0, 3),
        **{k: v for k, v in summary.items() if k not in ("ws_end",)},
        "ws_resize_frames_in_window": ws_stats.get("resizeFrames", 0),
        "ws_total_sent_in_window": ws_stats.get("totalSent", 0),
        "cdp_delta": {k: round(after[k] - before[k], 5) for k in cdp.NAMES},
        "requests_during": counter["count"], "panel_switch": switch_results, "page_errors": errs,
        "screenshot": str(spath.relative_to(mc.ROOT)).replace("\\", "/"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    ap.add_argument("--sandbox-id", type=int, default=0)
    ap.add_argument("--pid", type=int, default=1)
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    sb_id = args.sandbox_id
    if not sb_id:
        ref = mc.ROOT / "artifacts" / "motion" / "ref-sandbox.json"
        sb_id = json.loads(ref.read_text(encoding="utf-8"))["sandbox_id"] if ref.is_file() else 45
    creds = mc.load_admin_creds()
    base_url = args.base_url.rstrip("/")
    started_iso = mc.utcnow_iso()
    t0 = time.monotonic()
    rounds: list[dict] = []
    status = "PASS"
    failure = None

    with sync_playwright() as p:
        browser = mc.launch_browser(p)
        for r in range(3):
            ctx = mc.new_context(browser, 1440, 900, 1.0)
            page = ctx.new_page()
            mc.login_browser(page, base_url, creds["username"], creds["password"])
            try:
                res = run_round(page, base_url, args.pid, sb_id, f"{args.label}-r{r + 1}", shots_dir)
                res["round"] = r + 1
            except Exception as exc:  # noqa: BLE001
                res = {"round": r + 1, "error": str(exc)[:500]}
                status = "FAIL"
            rounds.append(res)
            print(f"[terminal {args.label}] round {r+1}: p95={res.get('raf_p95_ms')} resize={res.get('ws_resize_frames_in_window')} echo={res.get('pty_echo_verified')} err={res.get('error')}", flush=True)
            ctx.close()
        browser.close()

    for r in rounds:
        if r.get("error") or not r.get("pty_echo_verified") or r.get("page_errors"):
            status = "FAIL"
            failure = json.dumps([{"round": r.get("round"), "error": r.get("error"), "echo": r.get("pty_echo_verified"), "js_errors": r.get("page_errors")} for r in rounds if r.get("error") or not r.get("pty_echo_verified") or r.get("page_errors")], ensure_ascii=False)[:800]
            break

    detail = {"label": args.label, "sandbox_id": sb_id, "rounds": rounds}
    (out_dir / "result.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest = mc.emit_manifest(
        out_dir, f"motion-terminal-{args.label}", mode="REAL_KVM", status=status,
        command=["python", "scripts/e2e/motion_terminal_pty.py", "--label", args.label, "--base-url", base_url],
        artifacts=[out_dir / "result.json"] + list(shots_dir.glob("*.png")) + [Path(__file__).resolve(), Path(mc.__file__).resolve()],
        scenario_ids=["V13", "V21"], fixture_paths=[Path(__file__).resolve(), Path(mc.__file__).resolve()],
        started_iso=started_iso, finished_iso=mc.utcnow_iso(), duration_ms=(time.monotonic() - t0) * 1000,
        extra={"terminal_summary": detail}, failure_reason=failure,
        cleanup={"performed": True, "note": "每轮结束关闭 PTY 会话并关闭浏览器上下文；沙箱本体留待专项结束时统一清理"},
    )
    print(f"terminal manifest ({status}): {manifest}", flush=True)


if __name__ == "__main__":
    main()
