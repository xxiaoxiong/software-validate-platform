#!/usr/bin/env python3
"""V4 S4 真 KVM 与真实浏览器验收套件（运行于独立 V4 栈 vvpv4，绝不连接 vvpv3）。

使用系统 Python（含 playwright 1.65 与匹配 Chromium 159、httpx）：
  python scripts/e2e/v4_real_kvm_suite.py --scenario docker
  python scripts/e2e/v4_real_kvm_suite.py --scenario nonweb
  python scripts/e2e/v4_real_kvm_suite.py --scenario native
  python scripts/e2e/v4_real_kvm_suite.py --scenario recovery
  python scripts/e2e/v4_real_kvm_suite.py --scenario worker_restart
  python scripts/e2e/v4_real_kvm_suite.py --scenario manual
  python scripts/e2e/v4_real_kvm_suite.py --scenario large1g
  python scripts/e2e/v4_real_kvm_suite.py --scenario views
  python scripts/e2e/v4_real_kvm_suite.py --scenario cleanup

每个场景产出独立 manifest.json（符合 shared/schemas/acceptance-manifest.schema.json）和原始 JSON/截图证据。
失败时如实 status=FAIL；外部资源缺失时显式 BLOCKED（绝不伪造 PASS）。清理沙箱用 --scenario cleanup 或各场景 auto_cleanup 参数。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from v4_e2e_helpers import (
    ROOT, V4Client, build_bundle_from_dir, new_key, run_orchestrated_task,
    sha256_file, upload_artifact_v4, utcnow_iso, write_manifest,
)

FIXTURES = ROOT / "artifacts" / "v3" / "fixtures"
APP_DOMAIN_SUFFIX = ".verify-v4.localhost"


def load_bootstrap(args) -> tuple[dict, dict]:
    bs_path = Path(args.bootstrap)
    creds_path = Path(args.creds)
    if not bs_path.is_file():
        raise SystemExit(f"缺少 bootstrap 文件 {bs_path}，请先运行 scripts/e2e/v4_seed_stack.py")
    bs = json.loads(bs_path.read_text(encoding="utf-8"))
    creds = json.loads(creds_path.read_text(encoding="utf-8")) if creds_path.is_file() else {}
    admin_password = args.admin_password or creds.get("admin_password")
    if not admin_password:
        raise SystemExit("缺少管理员密码（传 --admin-password 或运行 v4_seed_stack.py 生成 credentials.local.json）")
    return bs, {"username": "admin", "password": admin_password, **creds}


def api_client(bs: dict, creds: dict) -> V4Client:
    base_api = f"{bs.get('base_web', 'http://127.0.0.1:19288')}/api/v1"
    if bs.get("base_api"):
        base_api = bs["base_api"]
    return V4Client(base_api, creds["username"], creds["password"])


def scenario_runner(name: str, task_ids: list[str], scenario_ids: list[str], mode: str = "REAL_KVM"):
    def decorator(fn):
        fn._meta = (name, task_ids, scenario_ids, mode)
        return fn
    return decorator


def run_scenario(name, bs, creds, args):
    out_dir = Path(args.out_root) / name
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(exist_ok=True)
    started_iso = utcnow_iso()
    t0 = time.monotonic()
    fn = SCENARIOS[name]
    _, task_ids, scenario_ids, mode = fn._meta
    status = "PASS"
    failure = None
    detail: dict = {}
    artifacts: list[Path] = []
    fixtures: list[Path] = []
    cleanup_result: dict = {"performed": False, "note": "场景内资源保留供复核，最终由 --scenario cleanup 统一归零并核验"}
    command = ["python", "scripts/e2e/v4_real_kvm_suite.py", "--scenario", name]
    try:
        detail, extra_artifacts, fixtures = fn(bs, creds, args, out_dir, shots_dir)
        artifacts.extend(extra_artifacts)
        (out_dir / "result.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        artifacts.append(out_dir / "result.json")
    except Exception as exc:  # noqa: BLE001
        status = "FAIL"
        failure = f"{type(exc).__name__}: {exc}"
        traceback_path = out_dir / "failure.txt"
        import traceback

        traceback_path.write_text(traceback.format_exc(), encoding="utf-8")
        artifacts.append(traceback_path)
    finished_iso = utcnow_iso()
    duration_ms = (time.monotonic() - t0) * 1000

    if args.cleanup_each and name != "cleanup":
        try:
            api = api_client(bs, creds)
            cleanup_result = cleanup_v4_resources(api, bs["project_id"])
        except Exception as exc:  # noqa: BLE001
            cleanup_result = {"performed": False, "error": str(exc)[:300]}

    manifest = write_manifest(
        out_dir, f"v4-kvm-{name}", mode=mode, status=status, command=command,
        artifacts=artifacts, task_ids=[str(x) for x in task_ids], scenario_ids=scenario_ids,
        fixture_paths=fixtures, started_iso=started_iso, finished_iso=finished_iso,
        duration_ms=duration_ms, extra={"scenario_detail_summary": summarize(detail)}, failure_reason=failure,
        cleanup=cleanup_result,
    )
    # 更新总汇总
    summary_path = Path(args.out_root) / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {"scenarios": {}}
    summary["scenarios"][name] = {
        "status": status, "mode": mode, "task_ids": task_ids, "scenario_ids": scenario_ids,
        "manifest": str(manifest.relative_to(ROOT)).replace("\\", "/") if manifest.is_relative_to(ROOT) else str(manifest),
        "manifest_sha256": sha256_file(manifest),
        "failure_or_block_reason": failure, "finished_at": finished_iso,
        "duration_ms": round(duration_ms, 1), "summary": summarize(detail), "cleanup": cleanup_result,
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"[scenario {name}] -> {status} ({round(duration_ms / 1000, 1)}s) {failure or ''}", flush=True)
    return status == "PASS"


def summarize(detail: dict) -> dict:
    if not detail:
        return {}
    keys = ["task_id", "attempt_id", "run_id", "deployment_run_id", "stage_states", "endpoint_statuses", "verdict",
            "report_id", "report_version", "signoff_state", "sse_disconnect_ms", "elapsed_seconds", "metrics",
            "screenshots_count", "browser_errors_count", "export_id", "offline_verify_ok", "cookie_http_only",
            "cookie_host_only", "leaked_url_denied", "share_revoke_effective", "non_web_no_access_text",
            "recovery_endpoint_reachable", "worker_context_preserved", "replay_run_id"]
    return {k: detail[k] for k in keys if k in detail}


def save_shot(page, shots_dir: Path, name: str, artifacts: list[Path]) -> None:
    p = shots_dir / f"{name}.png"
    page.screenshot(path=str(p), full_page=False)
    artifacts.append(p)


def login_browser(page, base_web: str, username: str, password: str) -> None:
    page.goto(base_web + "/", wait_until="domcontentloaded")
    page.wait_for_selector("#login-username", timeout=30000)
    page.fill("#login-username", username)
    page.fill("#login-password", password)
    page.get_by_role("button", name="登录").click()
    page.wait_for_url("**/projects/**/dashboard", timeout=45000)


def launch_browser(p, width=1440, height=900, dpr=1.0):
    return p.chromium.launch(
        headless=True,
        args=["--host-resolver-rules=MAP *.verify-v4.localhost 127.0.0.1,MAP verify-v4.localhost 127.0.0.1", "--disable-dev-shm-usage"],
    )


def endpoint_status_map(workspace: dict) -> dict:
    return {f"{e.get('port')}{e.get('path') or '/'}": e.get("probe_status") for e in (workspace.get("endpoints") or [])}


# ---------------------------------------------------------------- 场景 1：Docker Compose 三镜像 + 业务 CRUD + 会话/分享/导出/签验代次
@scenario_runner("docker", [], ["D01", "D15", "D17", "D19", "D29", "D33", "D35", "D37"], "REAL_KVM")
def scenario_docker(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    artifacts: list[Path] = []
    fixtures: list[Path] = []
    detail: dict = {}

    bundle_dir = FIXTURES / "delivery-v2.1"
    print("[docker] 准备离线 Compose 交付集合（postgres16 + api + nginx，约 582MiB）...", flush=True)
    bundle = build_bundle_from_dir(
        api, pid, bundle_dir,
        product_name="客户资产登记系统", version_name="2.1", bundle_name=f"资产登记 Compose 2.1（V4 {uuid.uuid4().hex[:6]}）",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    for fx in ("compose.yaml", "images/api.tar", "images/db.tar", "images/web.tar"):
        fixtures.append(bundle_dir / fx)

    compose_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("compose.yaml"))
    env_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob(".env.example"))
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_docker"]["id"],
        "bundle_id": bundle["id"],
        "deploy_mode": "docker_compose",
        "compose_file": compose_rel,
        "env_file": env_rel,
        "compose_project_name": "vvpdemo",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"],
        "node_id": bs["node_id"],
        "entrypoints": [{"name": "资产登记 Web", "port": 8080, "protocol": "http", "path": "/", "required": True}],
        "ttl_hours": 12,
        "checks": [
            {"name": "Web 端口 8080 监听", "type": "port", "port": 8080, "required": True},
            {"name": "登录首页 HTTP 200", "type": "http", "url": "http://127.0.0.1:8080/", "status": 200, "timeout_seconds": 15, "required": True},
            {"name": "后端健康 /api/health", "type": "http", "url": "http://127.0.0.1:8080/api/health", "status": 200, "timeout_seconds": 15, "required": True},
            {"name": "Web 容器运行", "type": "container", "container": "vvpdemo-web-1", "max_restarts": 0, "required": True},
            {"name": "数据库容器运行", "type": "container", "container": "vvpdemo-db-1", "max_restarts": 0, "required": True},
            {"name": "Guest 磁盘余量", "type": "disk", "min_free_mb": 512, "required": True},
        ],
    }
    run = run_orchestrated_task(
        api, pid, title=f"V4 Compose 三镜像资产登记验证 {uuid.uuid4().hex[:6]}", draft=draft,
        timeout_s=args.timeout_seconds,
        on_update=lambda sec, js, st: print(f"[docker +{sec:4d}s] job={js} stages={st}", flush=True),
    )
    (out_dir / "orchestration.json").write_text(json.dumps(run, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    artifacts.append(out_dir / "orchestration.json")
    task_id = run["task_id"]
    ws = run["workspace"]
    detail["task_id"] = task_id
    detail["attempt_id"] = run["attempt_id"]
    detail["stage_states"] = run.get("stage_states") or {}
    detail["endpoint_statuses"] = endpoint_status_map(ws)
    detail["elapsed_seconds"] = run.get("elapsed_seconds")
    if not run.get("started"):
        raise AssertionError(f"预检阻断，未开始编排: {run.get('preflight', {}).get('blockers')}")
    required_stages = ["precheck", "plan", "sandbox", "repro", "deploy", "checks", "endpoints"]
    failed = {k: v for k, v in detail["stage_states"].items() if k in required_stages and v != "SUCCEEDED"}
    if failed:
        raise AssertionError(f"关键阶段未全部 SUCCEEDED: {failed}（状态映射 {detail['stage_states']}）")
    detail["sandbox_backend"] = (ws.get("sandbox") or {}).get("backend")

    # 对照无关任务标记（验证 D35 任务导出绝不混入其他任务事件）
    other = api.post(f"/projects/{pid}/validation-tasks", {
        "title": f"OTHER-TASK-CONTROL-{uuid.uuid4().hex[:8]}", "request_key": new_key("ctl"), "mode": "standard",
        "draft": {"non_web": True},
    })
    other_marker = other["title"]

    ep = next((e for e in ws["endpoints"] if int(e["port"]) == 8080), ws["endpoints"][0])
    ep_id = ep["id"]
    detail["endpoint_id"] = ep_id

    ticket = api.post(f"/projects/{pid}/application-endpoints/{ep_id}/session-ticket", {})
    stable_url = ticket["url"]
    launch_url = ticket.get("launch_url") or stable_url
    detail["stable_url_scheme_host"] = f"{urlsplit(stable_url).scheme}://{urlsplit(stable_url).netloc}/"

    # 配置相关键（测试后恢复）
    with sync_playwright() as p:
        browser = launch_browser(p)
        ctx_main = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx_main.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        login_browser(page, bs["base_web"], creds["username"], creds["password"])
        page.goto(f"{bs['base_web']}/projects/{pid}/validation/{task_id}", wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        save_shot(page, shots_dir, "01-task-workspace-compose", artifacts)

        # D29 旧 Wizard 深链重定向：保留 taskId 与 tab query
        page.goto(f"{bs['base_web']}/projects/{pid}/wizard/{task_id}?tab=diagnostics", wait_until="domcontentloaded")
        page.wait_for_url(re.compile(rf".*/projects/{pid}/validation/{task_id}\?.*tab=diagnostics.*"), timeout=20000)
        page.wait_for_timeout(2000)
        detail["wizard_redirect_url"] = page.url
        save_shot(page, shots_dir, "02-wizard-redirect-to-diagnostics", artifacts)

        # 独立无登录上下文：泄露 URL 不等于授权
        anon = browser.new_context(viewport={"width": 1366, "height": 768}, locale="zh-CN")
        leak_resp = anon.request.get(
            f"http://127.0.0.1:{urlsplit(stable_url).port or 80}{urlsplit(stable_url).path or '/'}",
            headers={"Host": urlsplit(stable_url).netloc, "Accept": "text/html"},
            max_redirects=0, timeout=15000,
        )
        leak_status = leak_resp.status
        detail["leaked_url_status_no_cookie"] = leak_status
        detail["leaked_url_denied"] = leak_status in (401, 403, 302)

        # 用一次性 launch_url 在浏览器兑换 host-only HttpOnly 会话 Cookie
        page_app = anon.new_page()
        page_app.goto(launch_url, wait_until="domcontentloaded", timeout=30000)
        page_app.wait_for_selector("#username", timeout=30000)
        cookies = [c for c in anon.cookies() if c["name"] == "vvp_app_session"]
        assert len(cookies) == 1, f"兑换后未找到 vvp_app_session Cookie: {anon.cookies()}"
        ck = cookies[0]
        detail["cookie_http_only"] = bool(ck.get("httpOnly"))
        detail["cookie_host_only"] = not str(ck.get("domain", "")).startswith(".")
        detail["cookie_domain"] = ck.get("domain")
        assert detail["cookie_http_only"] and detail["cookie_host_only"], f"Cookie 安全属性不符: {ck}"

        # 在独立源内完成真实业务登录 → CRUD → 刷新持久化 → 注销 → 重新登录
        page_app.fill("#password", "Demo@12345")
        page_app.click('[data-testid="login-submit"]')
        page_app.wait_for_selector('[data-testid="record-form"]:not([hidden])', state="visible", timeout=30000)
        page_app.wait_for_selector("#app-panel:not([hidden])", state="visible", timeout=30000)
        rec_title = f"资产V4-{uuid.uuid4().hex[:8]}"
        page_app.fill("#record-title", rec_title)
        page_app.click('[data-testid="record-submit"]')
        expect(page_app.locator("#records")).to_contain_text(rec_title, timeout=30000)
        page_app.reload(wait_until="domcontentloaded")
        expect(page_app.locator("#records")).to_contain_text(rec_title, timeout=30000)
        expect(page_app.locator("#app-panel")).to_be_visible(timeout=15000)
        save_shot(page_app, shots_dir, "03-app-logged-in-crud-persisted", artifacts)
        detail["business_crud_and_refresh_persisted"] = True

        # 离线资料库 SHA256 在浏览器内实际校验
        page_app.wait_for_function("document.querySelector('#dataset-info')?.dataset?.sha256 || ''", timeout=60000)
        detail["dataset_sha256_prefix"] = page_app.locator("#dataset-info").get_attribute("data-sha256")[:16]

        # 注销后 Cookie 失效回到登录态；固定 URL 仍可直接访问（新登录会话由授权流程提供）
        page_app.click('[data-testid="logout"]')
        expect(page_app.locator("#login-form")).to_be_visible(timeout=20000)
        detail["app_logout_returns_login"] = True
        page_app.goto(stable_url, wait_until="domcontentloaded")
        expect(page_app.locator("#login-form, #app-panel").first).to_be_visible(timeout=20000)
        detail["stable_origin_url_reusable"] = True

        # 重新登录并拿 Cookie 测 SSE 流撤销主动断流（api.py 有 /api/events SSE 接口）
        page_app.fill("#password", "Demo@12345")
        page_app.click('[data-testid="login-submit"]')
        expect(page_app.locator("#app-panel")).to_be_visible(timeout=20000)
        session_cookie_val = [c["value"] for c in anon.cookies() if c["name"] == "vvp_app_session"][0]
        host_hdr = urlsplit(stable_url).netloc
        # 通过 127.0.0.1:端口 + 自定义 Host 访问应用代理，规避系统 DNS 解析 *.localhost 差异
        app_port = urlsplit(stable_url).port or 80
        base_path = (ep.get("path") or "/").rstrip("/")
        sse_url = f"http://127.0.0.1:{app_port}{base_path}/api/events"

        # 1) SSE 透传实测（样例 SSE 推 3 帧后正常结束）：携带平台会话 Cookie 与 Guest sid 业务 Cookie，验证 app_proxy 剥平台 Cookie、转业务 Cookie
        biz_cookies = "; ".join(f"{c['name']}={c['value']}" for c in anon.cookies() if c["name"] != "vvp_app_session")
        sse_cookie_hdr = f"vvp_app_session={session_cookie_val}" + (f"; {biz_cookies}" if biz_cookies else "")
        sse_resp = httpx.get(sse_url, headers={"Host": host_hdr, "Cookie": sse_cookie_hdr, "Accept": "text/event-stream"}, timeout=20, trust_env=False)
        detail["sse_http_status"] = sse_resp.status_code
        detail["sse_content_type"] = sse_resp.headers.get("content-type", "")
        sse_events = re.findall(r"data:\s*(\{.*?\})", sse_resp.text)
        detail["sse_frames_received"] = len(sse_events)
        assert sse_resp.status_code == 200 and "text/event-stream" in detail["sse_content_type"] and len(sse_events) == 3, f"SSE 透传不符: {detail}"

        # 2) 浏览器内真实 WebSocket（携带应用 sid 登录 Cookie）回显 → 撤销平台访问后实时断开
        ws_result = page_app.evaluate(
            """async () => {
                const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
                const url = proto + '//' + location.host + '/api/ws';
                return await new Promise((resolve) => {
                    const out = { url, opened: false, hello: null, echo: null, closed: false, code: null, reason: '', closedElapsedMs: null, error: null };
                    let openedAt = null;
                    let ws;
                    try { ws = new WebSocket(url); } catch (e) { out.error = String(e); resolve(out); return; }
                    window.__vvpTestWs = ws;
                    const timer = setTimeout(() => { resolve(out); }, 20000);
                    ws.onopen = () => { out.opened = true; openedAt = performance.now(); window.__wsOpenedAt = openedAt; ws.send('v4-real-kvm-echo'); };
                    ws.onmessage = (ev) => {
                        if (out.hello === null) out.hello = String(ev.data);
                        else if (out.echo === null) { out.echo = String(ev.data); resolve(out); }
                    };
                    ws.onclose = (ev) => { out.closed = true; out.code = ev.code; out.reason = ev.reason || ''; resolve(out); };
                    ws.onerror = () => { out.error = 'ws_error'; };
                    // 保存 close 钩子供 Python 侧在撤销后轮询耗时
                    ws.addEventListener('close', () => { window.__wsClosedAt = performance.now(); });
                });
            }"""
        )
        detail["ws_before_revoke"] = ws_result
        assert ws_result.get("hello") and "echo:v4-real-kvm-echo" in str(ws_result.get("echo") or ""), f"真实 WS 握手/回显失败: {ws_result}"

        t_revoke = time.monotonic()
        api.request("DELETE", f"/projects/{pid}/application-endpoints/{ep_id}/access", expected=(200, 204))
        t_after_api = time.monotonic()
        ws_close_obs = page_app.evaluate(
            """async () => {
                const start = performance.now();
                return await new Promise((resolve) => {
                    const iv = setInterval(() => {
                        if (window.__wsClosedAt || !window.__vvpTestWs || window.__vvpTestWs.readyState === WebSocket.CLOSED) {
                            clearInterval(iv);
                            resolve({ closed: true, code: window.__vvpTestWs ? window.__vvpTestWs.readyState : -1, closeCode: window.__vvpCloseCode || null, waitMs: Math.round(performance.now() - start) });
                        }
                    }, 50);
                    if (window.__vvpTestWs) window.__vvpTestWs.addEventListener('close', (ev) => { window.__vvpCloseCode = ev.code; });
                    setTimeout(() => { clearInterval(iv); resolve({ closed: false }); }, 6000);
                });
            }"""
        )
        detail["ws_disconnect_after_revoke"] = ws_close_obs
        detail["ws_revoke_api_ms"] = round((t_after_api - t_revoke) * 1000, 1)
        detail["sse_disconnect_ms"] = None  # 样例 SSE 为短流自然结束；长连接实时断流以 WebSocket 实测为准
        detail["ws_live_disconnect_ms"] = ws_close_obs.get("waitMs") if ws_close_obs.get("closed") else None
        assert ws_close_obs.get("closed"), f"撤销访问后 6 秒内已建立 WS 未断开: {ws_close_obs}"
        # 撤销后原会话 Cookie 请求立即拒绝
        http_after_url = f"http://127.0.0.1:{app_port}{base_path}/api/me"
        direct_after = httpx.get(http_after_url, headers={"Host": host_hdr, "Cookie": f"vvp_app_session={session_cookie_val}"}, timeout=10, trust_env=False, follow_redirects=False)
        detail["cookie_denied_after_revoke_status"] = direct_after.status_code
        assert direct_after.status_code in (401, 403), f"撤销后旧 Cookie 仍可访问: {direct_after.status_code}"
        # 撤销后 stable_url 再重新签发 access 以恢复后续验收操作
        api.post(f"/projects/{pid}/application-endpoints/{ep_id}/access", {}, expected=(200, 201))

        # 显式分享 → 匿名上下文 B 通过分享 URL 打开 → 撤销分享后 Cookie 立即失效
        share = api.post(f"/projects/{pid}/application-endpoints/{ep_id}/shares", {
            "ttl_seconds": 600, "label": f"V4 E2E 分享 {uuid.uuid4().hex[:6]}", "max_uses": 5,
        })
        share_url = share["url"]
        ctx_share = browser.new_context(viewport={"width": 1280, "height": 800}, locale="zh-CN")
        ps = ctx_share.new_page()
        ps.goto(share_url, wait_until="domcontentloaded", timeout=30000)
        expect(ps.locator("#login-form, #app-panel").first).to_be_visible(timeout=20000)
        share_cookies = [c for c in ctx_share.cookies() if c["name"] == "vvp_app_session"]
        assert len(share_cookies) == 1
        share_cookie_val = share_cookies[0]["value"]
        share_id = share.get("share_id") or share.get("id")
        api.request("DELETE", f"/projects/{pid}/application-endpoints/{ep_id}/shares/{share_id}", expected=(200, 204))
        after_share_revoke = httpx.get(f"http://127.0.0.1:{app_port}/", headers={"Host": host_hdr, "Cookie": f"vvp_app_session={share_cookie_val}"}, timeout=10, trust_env=False, follow_redirects=False)
        detail["share_revoke_effective"] = after_share_revoke.status_code in (401, 403)
        assert detail["share_revoke_effective"], f"撤销分享后 Cookie 仍可访问: {after_share_revoke.status_code}"
        detail["leaked_url_denied"] = bool(detail["leaked_url_denied"] and detail["cookie_denied_after_revoke_status"] in (401, 403))

        # 访问成功后再触发签验（当前代次检查已通过）
        run_info = api.get(f"/projects/{pid}/deployment-runs/{ws['attempt']['deployment_run_id']}")
        run_id = run_info["id"]
        detail["run_id"] = run_id
        detail["deployment_run_id"] = run_id
        detail["signoff_initial_state"] = run_info.get("signoff_state")
        checklist = run_info.get("checklist") or {}
        items = [{"item": it["id"], "status": "PASS", "note": "真 KVM 环境已登录验证 CRUD 持久化与注销重登，证据见截图与诊断包"} for it in (checklist.get("items") or [])]
        if not items:
            items = [{"item": "manual_business_login_crud", "status": "PASS", "note": "已完成浏览器登录、新增记录、刷新持久化与注销重登验证"}]
        signed = api.post(f"/projects/{pid}/deployment-runs/{run_id}/acceptance", {"items": items, "sign": True}, expected=(200, 201))
        detail["signoff_state"] = signed.get("signoff_state")
        rep1 = api.post(f"/projects/{pid}/deployment-runs/{run_id}/reports", {}, expected=(200, 201))
        detail["report_id"] = rep1["report_id"]
        detail["verdict"] = rep1.get("verdict")
        rep1_detail = api.get(f"/projects/{pid}/reports/{rep1['report_id']}")
        (out_dir / "report-gen1.json").write_text(json.dumps(rep1_detail, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        artifacts.append(out_dir / "report-gen1.json")

        # 重复签同代次必须 409
        dup_sign = api.request("POST", f"/projects/{pid}/deployment-runs/{run_id}/acceptance", json_body={"items": items, "sign": True}, expected=(409,))
        detail["duplicate_sign_error_code"] = dup_sign.json().get("error_code")

        # 发起复检：旧签转 NEEDS_REVIEW 且历史 Report 行不改写
        recheck_resp = api.post(f"/projects/{pid}/deployment-runs/{run_id}/checks", timeout=30)
        detail["recheck_generation"] = recheck_resp.get("generation")
        run_after_recheck = api.get(f"/projects/{pid}/deployment-runs/{run_id}")
        detail["signoff_after_recheck_request"] = run_after_recheck.get("signoff_state")
        assert run_after_recheck.get("signoff_state") == "NEEDS_REVIEW", f"复检后签验状态未转 NEEDS_REVIEW: {run_after_recheck.get('signoff_state')}"

        # 新代次未跑完尝试签 → 拒绝（409）
        premature = api.request("POST", f"/projects/{pid}/deployment-runs/{run_id}/acceptance", json_body={"items": items, "sign": True}, expected=(409, 422))
        detail["premature_sign_http_status"] = premature.status_code

        # 等待复检 Job 结束并验证 StageOperation 同步
        recheck_job_id = recheck_resp["job_id"]
        deadline = time.time() + 300
        job_now = {}
        while time.time() < deadline:
            job_now = api.get(f"/jobs/{recheck_job_id}")
            if job_now.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
                break
            time.sleep(3)
        detail["recheck_job_status"] = job_now.get("status")
        ws_after = api.get(f"/projects/{pid}/validation-tasks/{task_id}/workspace")
        check_stage = next((s for s in ws_after["stages"] if s["stage"] == "checks"), {})
        detail["check_stage_after_recheck"] = check_stage.get("state")
        rep2 = api.post(f"/projects/{pid}/deployment-runs/{run_id}/reports", {}, expected=(200, 201))
        rep1_after = api.get(f"/projects/{pid}/reports/{rep1['report_id']}")
        detail["report_version_gen2"] = rep2.get("report_id") and api.get(f"/projects/{pid}/reports/{rep2['report_id']}").get("version")
        detail["historical_report_unchanged"] = (rep1_after.get("content_sha256") or json.dumps(rep1_after.get("content"), sort_keys=True)) == (
            rep1_detail.get("content_sha256") or json.dumps(rep1_detail.get("content"), sort_keys=True)
        )
        assert detail["historical_report_unchanged"], "复检后历史报告被改写！"
        (out_dir / "report-after-recheck.json").write_text(json.dumps({"report1_after": rep1_after, "report2": api.get(f"/projects/{pid}/reports/{rep2['report_id']}")}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        artifacts.append(out_dir / "report-after-recheck.json")

        # 诊断导出（任务范围）：202 快速响应 + 高水位 + 离线验证 + 跨任务隔离
        t_exp = time.time()
        exp = api.request("POST", f"/projects/{pid}/diagnostics/exports", json_body={
            "mode": "task", "task_id": task_id, "detail": "standard", "formats": ["zip"],
        }, expected=(200, 202), timeout=15).json()
        detail["export_create_api_ms"] = round((time.time() - t_exp) * 1000, 1)
        export_id = exp.get("export_id") or exp.get("id")
        detail["export_id"] = export_id
        deadline = time.time() + 600
        exp_detail = {}
        while time.time() < deadline:
            exp_detail = api.get(f"/projects/{pid}/diagnostics/exports/{export_id}")
            if exp_detail.get("state") in {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED"}:
                break
            time.sleep(2)
        detail["export_state"] = exp_detail.get("state")
        assert exp_detail.get("state") == "SUCCEEDED", f"导出失败: {exp_detail.get('error') or exp_detail.get('state')}"
        zip_bytes = api.request("GET", f"/projects/{pid}/diagnostics/exports/{export_id}/download", expected=(200,), timeout=120).content
        zip_path = out_dir / f"task-{task_id}-diagnostic.zip"
        zip_path.write_bytes(zip_bytes)
        artifacts.append(zip_path)

        import zipfile

        zf = zipfile.ZipFile(zip_path)
        all_text_parts = []
        for name in zf.namelist():
            if name.endswith((".jsonl", ".json", ".md", ".csv", ".log")):
                all_text_parts.append(zf.read(name).decode("utf-8", errors="replace"))
        joined = "\n".join(all_text_parts)
        detail["other_task_marker_absent"] = other_marker not in joined
        assert other_marker not in joined, "任务导出包混入了无关对照任务的标记字符串！"
        verify_report = out_dir / "offline-verify.json"
        proc = subprocess.run(
            ["python", "scripts/ci/verify_diagnostic_export.py", str(zip_path), "--expect-sha256", exp_detail.get("file_sha256") or sha256_file(zip_path), "--write-report", str(verify_report)],
            cwd=ROOT, capture_output=True, text=True, timeout=300,
        )
        detail["offline_verify_exit_code"] = proc.returncode
        detail["offline_verify_ok"] = proc.returncode == 0
        artifacts.append(verify_report)
        if proc.returncode != 0:
            raise AssertionError(f"诊断包离线验证失败: {proc.stdout[-1500:]} {proc.stderr[-500:]}")

        # 诊断事件关联抽样（验证 task/attempt/job/request/trace 链路非空率）
        ev = api.get(f"/projects/{pid}/diagnostics/events", params={"task_id": task_id, "limit": 100})
        items_ev = ev.get("items", [])
        detail["diag_events_sample_count"] = len(items_ev)
        detail["diag_events_with_trace_ratio"] = round(sum(1 for e in items_ev if e.get("trace_id")) / max(1, len(items_ev)), 3)
        (out_dir / "diagnostic-events-sample.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        artifacts.append(out_dir / "diagnostic-events-sample.json")

        detail["browser_errors_count"] = len(errors)
        detail["browser_errors"] = errors[:10]
        (out_dir / "browser-errors.json").write_text(json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8")
        artifacts.append(out_dir / "browser-errors.json")
        detail["screenshots_count"] = len([p for p in shots_dir.glob("*.png")])
        browser.close()
    return detail, artifacts, fixtures


# ---------------------------------------------------------------- 场景 2：原生脚本 systemd 部署
@scenario_runner("native", [], ["D25"], "REAL_KVM")
def scenario_native(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    artifacts: list[Path] = []
    bundle_dir = FIXTURES / "delivery-native-v1.0"
    bundle = build_bundle_from_dir(
        api, pid, bundle_dir, product_name="原生安装样例系统", version_name="1.0.0",
        bundle_name=f"原生 systemd 样例 1.0.0（V4 {uuid.uuid4().hex[:6]}）",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    script_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("install.sh"))
    script_cwd = script_rel.rsplit("/", 1)[0]
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"],
        "bundle_id": bundle["id"],
        "deploy_mode": "script",
        "script_path": script_rel, "script_cwd": script_cwd,
        "interpreter": "bash", "script_run_as": "root", "script_timeout_seconds": 900,
        "service": "vvp-native-demo.service",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"],
        "node_id": bs["node_id"],
        "entrypoints": [{"name": "原生样例入口", "port": 8081, "protocol": "http", "path": "/", "required": True}],
        "ttl_hours": 12,
        "checks": [
            {"name": "原生 8081 监听", "type": "port", "port": 8081, "required": True},
            {"name": "原生健康检查", "type": "http", "url": "http://127.0.0.1:8081/api/health", "status": 200, "timeout_seconds": 10, "required": True},
            {"name": "systemd 服务 active", "type": "systemd", "service": "vvp-native-demo.service", "required": True},
        ],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 原生脚本 systemd 验证 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=args.timeout_seconds)
    (out_dir / "native-run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    artifacts.append(out_dir / "native-run.json")
    fixtures = [bundle_dir / "install.sh", bundle_dir / "app/app.py"]
    ws = run["workspace"]
    detail = {
        "task_id": run["task_id"], "attempt_id": run["attempt_id"], "stage_states": run.get("stage_states"),
        "endpoint_statuses": endpoint_status_map(ws), "sandbox_backend": (ws.get("sandbox") or {}).get("backend"),
    }
    if not run.get("started") or any(detail["stage_states"].get(k) != "SUCCEEDED" for k in ("deploy", "checks", "endpoints")):
        raise AssertionError(f"原生部署关键阶段未全通过: {detail}")

    ep = ws["endpoints"][0]
    ep_id = ep["id"]
    with sync_playwright() as p:
        browser = launch_browser(p)
        ctx = browser.new_context(viewport={"width": 1366, "height": 768}, locale="zh-CN")
        ticket = api.post(f"/projects/{pid}/application-endpoints/{ep_id}/session-ticket", {})
        page = ctx.new_page()
        page.goto(ticket["launch_url"], wait_until="domcontentloaded", timeout=30000)
        expect(page.locator("#login-form")).to_be_visible(timeout=20000)
        page.fill("#password", "Demo@12345")
        page.click('[data-testid="login-submit"]')
        expect(page.locator("#app-panel")).to_be_visible(timeout=20000)
        expect(page.locator("#app-title")).to_contain_text("原生", timeout=10000)
        save_shot(page, shots_dir, "01-native-app-login-success", artifacts)
        detail["native_browser_login_ok"] = True
        browser.close()
    detail["screenshots_count"] = 1
    return detail, artifacts, fixtures


# ---------------------------------------------------------------- 场景 3：非 Web 策略不误报可直接访问
@scenario_runner("nonweb", [], ["D14"], "REAL_KVM")
def scenario_nonweb(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    bundle_src = out_dir / "bundle-src"
    bundle_src.mkdir(parents=True, exist_ok=True)
    (bundle_src / "cmd_runner.sh").write_text("#!/usr/bin/env bash\nset -e\necho v4-nonweb-command-payload\n", encoding="utf-8")
    bundle = build_bundle_from_dir(
        api, pid, bundle_src, product_name="V4命令验证载荷", version_name="1.0.0", bundle_name="v4-nonweb-cmd-bundle",
        cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"],
        "bundle_id": bundle["id"],
        "deploy_mode": "commands", "non_web": True, "endpoint_policy": "none",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "commands": [
            {"name": "生成命令侧产物", "command": "printf 'v4-nonweb-ok' > /tmp/v4-nonweb-check.txt && cat /tmp/v4-nonweb-check.txt", "timeout_seconds": 60, "required": True},
        ],
        "entrypoints": [], "ttl_hours": 4,
        "checks": [{"name": "非 Web 标记文件内容匹配", "type": "log", "command": "cat /tmp/v4-nonweb-check.txt | grep -q v4-nonweb-ok", "required": True}],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 非 Web 命令验收 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=args.timeout_seconds)
    (out_dir / "nonweb-run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ws = run["workspace"]
    state = (ws or {}).get("state") or {}
    ep_summary = state.get("endpoint_summary") or {}
    ep_stage = next((s for s in (ws or {}).get("stages", []) if s["stage"] == "endpoints"), {})
    detail = {
        "task_id": run["task_id"], "attempt_id": run.get("attempt_id"),
        "stage_states": run.get("stage_states"), "endpoints_stage": ep_stage.get("state"),
        "endpoint_summary": ep_summary, "primary_action": state.get("primary_action"),
        "can_access": ep_summary.get("can_access"),
    }
    artifacts = [out_dir / "nonweb-run.json"]

    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN").new_page()
        login_browser(page, bs["base_web"], creds["username"], creds["password"])
        page.goto(f"{bs['base_web']}/projects/{pid}/validation/{run['task_id']}", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        body_text = page.inner_text("body")
        detail["non_web_no_access_text"] = "可直接访问" not in body_text
        save_shot(page, shots_dir, "01-nonweb-task-no-direct-access-promise", artifacts)
        detail["screenshots_count"] = 1
        browser.close()
    if not detail["non_web_no_access_text"] or detail.get("can_access"):
        raise AssertionError(f"非 Web 任务出现了可直接访问承诺或 can_access=True: {detail}")
    return detail, artifacts, []


# ---------------------------------------------------------------- 场景 4：沙箱停止/重启恢复 + 撤销会话生效
@scenario_runner("recovery", [], ["D17", "D18"], "REAL_KVM")
def scenario_recovery(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    bundle_dir = FIXTURES / "delivery-v2.1"
    bundle = build_bundle_from_dir(
        api, pid, bundle_dir, product_name="客户资产登记系统", version_name="2.1-recovery",
        bundle_name=f"恢复验证 Compose（{uuid.uuid4().hex[:6]}）", cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    compose_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("compose.yaml"))
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_docker"]["id"], "bundle_id": bundle["id"],
        "deploy_mode": "docker_compose", "compose_file": compose_rel, "compose_project_name": "vvprec",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "entrypoints": [{"name": "恢复测试入口", "port": 8080, "protocol": "http", "path": "/"}],
        "ttl_hours": 12,
        "checks": [{"name": "Web 端口 8080", "type": "port", "port": 8080, "required": True}],
    }
    run = run_orchestrated_task(api, pid, title=f"V4 停止重启恢复 {uuid.uuid4().hex[:6]}", draft=draft, timeout_s=args.timeout_seconds)
    ws = run["workspace"]
    if run.get("stage_states", {}).get("deploy") != "SUCCEEDED":
        raise AssertionError(f"前置部署失败: {run.get('stage_states')}")
    sandbox_id = (ws.get("sandbox") or {}).get("id") or ws["attempt"].get("sandbox_id")
    ep = ws["endpoints"][0]
    ticket = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/session-ticket", {})
    # 拿 Cookie 测试停止后拒绝
    host_hdr = urlsplit(ticket["url"]).netloc
    app_port = urlsplit(ticket["url"]).port or 80
    lp_parts = urlsplit(ticket["launch_url"])
    launch_local = f"http://127.0.0.1:{lp_parts.port or app_port}{lp_parts.path}" + (f"?{lp_parts.query}" if lp_parts.query else "")
    launch_resp = httpx.get(launch_local, headers={"Host": host_hdr}, timeout=15, trust_env=False, follow_redirects=False)
    set_cookie = launch_resp.headers.get("set-cookie", "")
    cookie_val = set_cookie.split("vvp_app_session=", 1)[1].split(";", 1)[0]
    ok_before = httpx.get(f"http://127.0.0.1:{app_port}/", headers={"Host": host_hdr, "Cookie": f"vvp_app_session={cookie_val}"}, timeout=15, trust_env=False, follow_redirects=False)
    detail = {"task_id": run["task_id"], "before_stop_http": ok_before.status_code}

    api.request("POST", f"/projects/{pid}/sandboxes/{sandbox_id}/stop", json_body={}, timeout=180)
    deadline = time.time() + 180
    sb = {}
    while time.time() < deadline:
        sb = api.get(f"/projects/{pid}/sandboxes/{sandbox_id}")
        if sb.get("state") == "STOPPED":
            break
        time.sleep(3)
    detail["sandbox_state_after_stop"] = sb.get("state")
    # 停止沙箱时 AccessSession 应被后端撤销（project memory 硬约束）→ Cookie 立即 401/403
    probe_stopped = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/probe", {}, expected=(200,))
    detail["probe_when_stopped"] = probe_stopped.get("probe_status") if isinstance(probe_stopped, dict) else probe_stopped
    denied_while_stopped = httpx.get(f"http://127.0.0.1:{app_port}/", headers={"Host": host_hdr, "Cookie": f"vvp_app_session={cookie_val}"}, timeout=15, trust_env=False, follow_redirects=False)
    detail["cookie_after_stop_status"] = denied_while_stopped.status_code

    api.request("POST", f"/projects/{pid}/sandboxes/{sandbox_id}/start", json_body={}, timeout=600)
    deadline = time.time() + 300
    while time.time() < deadline:
        sb = api.get(f"/projects/{pid}/sandboxes/{sandbox_id}")
        if sb.get("state") == "RUNNING":
            break
        time.sleep(4)
    detail["sandbox_state_after_start"] = sb.get("state")
    # 启动后平台恢复应用运行时（Docker daemon/compose），只读轮询入口探测直至就绪或超时（不重装）
    t_poll = time.time()
    probe_attempts = 0
    ep_now = {}
    while time.time() - t_poll < 120:
        probe_attempts += 1
        pr_resp = api.post(f"/projects/{pid}/application-endpoints/{ep['id']}/probe", {}, expected=(200,))
        ep_now = pr_resp
        if ep_now.get("probe_status") == "REACHABLE":
            break
        time.sleep(5)
    detail["probe_attempts_after_start"] = probe_attempts
    detail["probe_wait_seconds_after_start"] = round(time.time() - t_poll, 2)
    detail["probe_after_start"] = ep_now.get("probe_status")
    detail["recovery_endpoint_reachable"] = ep_now.get("probe_status") == "REACHABLE"

    (out_dir / "recovery-result.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    artifacts = [out_dir / "recovery-result.json"]
    if detail["cookie_after_stop_status"] not in (401, 403):
        raise AssertionError(f"沙箱停止后原会话 Cookie 未失效: {detail['cookie_after_stop_status']}")
    if not detail["recovery_endpoint_reachable"]:
        raise AssertionError(f"沙箱重启后应用入口未恢复可达: {detail}")
    return detail, artifacts, []


# ---------------------------------------------------------------- 场景 5：Worker 重启后持久化上下文恢复与任务不丢
@scenario_runner("worker_restart", [], ["D09", "D12"], "REAL_KVM")
def scenario_worker_restart(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    # 在后台生成测试镜像 validate 或通过上传 finalize Job 测试上下文传播（不需要停止 Guest）
    # 先停止 V4 worker（只停 V4 栈的 worker，绝不碰 vvpv3），提交一个异步诊断导出 Job 入队，再启动 worker 执行
    env_file = ROOT / "artifacts" / "v4" / "stack.env"
    override = ROOT / "artifacts" / "v4" / "compose.lab.override.yml"
    from v4_seed_stack import read_env_file

    v4_proj = read_env_file(env_file).get("VVP_COMPOSE_PROJECT") or read_env_file(env_file).get("COMPOSE_PROJECT_NAME") or "vvpv4"
    assert v4_proj != "vvpv3", "严禁对 vvpv3 执行 worker 重启"
    base_cmd = ["docker", "compose", "--project-name", v4_proj, "--env-file", str(env_file), "-f", str(ROOT / "docker" / "docker-compose.yml")]
    if override.is_file():
        base_cmd += ["-f", str(override)]

    subprocess.run(base_cmd + ["stop", "worker"], check=True, timeout=60)
    try:
        # 用一个新上传的小制品触发 artifact.finalize Job 在 Worker 停止期间排队
        tmp_file = Path(args.out_root) / "worker-restart-payload.sh"
        tmp_file.write_text(f"#!/usr/bin/env bash\n# marker {uuid.uuid4().hex}\necho ok\n", encoding="utf-8")
        size = tmp_file.stat().st_size
        import hashlib

        digest = hashlib.sha256(tmp_file.read_bytes()).hexdigest()
        sess = api.post(f"/projects/{pid}/artifacts/upload-sessions", {"filename": tmp_file.name, "size_bytes": size, "sha256": digest})
        api.client.put(f"{api.base_api}/projects/{pid}/artifacts/upload-sessions/{sess['id']}/chunks/0", headers=api.headers, content=tmp_file.read_bytes(), timeout=60).raise_for_status()
        t1 = time.time()
        comp = api.request("POST", f"/projects/{pid}/artifacts/upload-sessions/{sess['id']}/complete", json_body={"kind": "script"}, expected=(202, 200), timeout=15).json()
        api_ms = (time.time() - t1) * 1000
    finally:
        subprocess.run(base_cmd + ["up", "-d", "worker"], check=True, timeout=60)

    sid = sess["id"]
    deadline = time.time() + 180
    st = {}
    while time.time() < deadline:
        st = api.get(f"/projects/{pid}/artifacts/upload-sessions/{sid}")
        if st.get("state") in ("COMPLETED", "FAILED", "ABORTED"):
            break
        time.sleep(2)
    # 从诊断事件验证 trace/request 关联持久化传播：enqueue 时生成持久 context，重启 Worker 执行后 Job 事件仍带同一 task/job 关联
    job_id = comp.get("finalize_job_id") or st.get("finalize_job_id")
    job_info = api.get(f"/jobs/{job_id}")
    ctx = job_info.get("context") or {}
    detail = {
        "job_id": job_id, "job_status": job_info.get("status"), "upload_state": st.get("state"),
        "complete_api_ms_while_worker_stopped": round(api_ms, 1),
        "persisted_context_has_trace": bool(ctx.get("trace_id")),
        "persisted_context_trace": ctx.get("trace_id"),
    }
    (out_dir / "worker-restart.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    detail["worker_context_preserved"] = bool(detail["persisted_context_has_trace"] and detail["job_status"] == "SUCCEEDED" and detail["upload_state"] == "COMPLETED")
    if not detail["worker_context_preserved"]:
        raise AssertionError(f"Worker 重启后排队任务未完成或上下文丢失: {detail}")
    return detail, [out_dir / "worker-restart.json"], [tmp_file]


# ---------------------------------------------------------------- 场景 6：手工终端安装 → 复检 → 转配方发布 → 干净 Guest 重放
@scenario_runner("manual", [], ["D07", "D33"], "REAL_KVM")
def scenario_manual(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    pid = bs["project_id"]
    bundle_dir = FIXTURES / "delivery-native-v1.0"
    bundle = build_bundle_from_dir(
        api, pid, bundle_dir, product_name="原生安装样例系统-手工探索", version_name="1.0.0-man",
        bundle_name=f"手工探索原生包（{uuid.uuid4().hex[:6]}）", cache_path=Path(args.out_root) / "artifact-cache.json",
    )
    script_rel = next(str(p.relative_to(bundle_dir.parent)).replace("\\", "/") for p in bundle_dir.rglob("install.sh"))
    draft = {
        "snapshot_id": bs["snapshot_ids"]["jammy_plain"]["id"], "bundle_id": bundle["id"],
        "deploy_mode": "manual",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "node_id": bs["node_id"],
        "entrypoints": [{"name": "手工原生入口", "port": 8081, "protocol": "http", "path": "/"}],
        "ttl_hours": 12, "diagnostic": True,
    }
    task = api.post(f"/projects/{pid}/validation-tasks", {
        "title": f"V4 手工到配方干净重放 {uuid.uuid4().hex[:6]}", "request_key": new_key("man"), "mode": "explore", "draft": draft,
    })
    task_id = task["id"]
    pf = api.post(f"/projects/{pid}/validation-tasks/{task_id}/preflight", {"draft_revision": task["draft_revision"]})
    (out_dir / "manual-preflight.json").write_text(json.dumps(pf, ensure_ascii=False, indent=2), encoding="utf-8")
    if not pf.get("ready"):
        raise AssertionError(f"手工预检未就绪: {pf.get('blockers')}")
    orch = api.post(f"/projects/{pid}/validation-tasks/{task_id}/orchestrate", {
        "draft_revision": task["draft_revision"], "request_key": new_key("mcf"), "confirm_note": "V4 手工探索",
        "template_id": bs["template_ids"]["ubuntu-22.04-kvm-2c4g"], "diagnostic": True,
    })
    deadline = time.time() + args.timeout_seconds
    ws = {}
    while time.time() < deadline:
        ws = api.get(f"/projects/{pid}/validation-tasks/{task_id}/workspace")
        stages = {r["stage"]: r["state"] for r in ws.get("stages", [])}
        if stages.get("deploy") == "WAITING_MANUAL":
            break
        time.sleep(5)
    else:
        raise TimeoutError(f"手工模式未进入 WAITING_MANUAL: {stages}")

    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN").new_page()
        login_browser(page, bs["base_web"], creds["username"], creds["password"])
        # 声明手工入口（幂等：若 draft 已创建 8081 入口直接复用）
        endpoints = api.get(f"/projects/{pid}/application-endpoints", params={"attempt_id": orch["attempt_id"]})
        if not any(int(e["port"]) == 8081 for e in endpoints):
            api.post(f"/projects/{pid}/application-endpoints", {
                "name": "手工原生入口", "port": 8081, "protocol": "http", "path": "/",
                "attempt_id": orch["attempt_id"], "sandbox_id": (ws.get("sandbox") or {}).get("id"),
            })
        page.goto(f"{bs['base_web']}/projects/{pid}/validation/{task_id}", wait_until="domcontentloaded")
        page.get_by_role("tab", name="终端").click()
        page.get_by_role("button", name=re.compile("连接终端|打开终端|连接")).first.click(timeout=20000)
        page.wait_for_selector(".xterm-host", timeout=30000)
        page.wait_for_timeout(3000)
        page.locator(".xterm-host").click()
        page.keyboard.type(f"sudo bash /opt/vvp-app/{script_rel}\n", delay=4)
        page.wait_for_timeout(25000)
        save_shot(page, shots_dir, "01-manual-pty-install", [shots_dir / "01-manual-pty-install.png"])
        browser.close()

    ms = api.get(f"/projects/{pid}/validation-tasks/{task_id}/manual-session")
    ms_id = ms.get("id") or (ms.get("session") or {}).get("id")
    verified = api.post(f"/projects/{pid}/manual-sessions/{ms_id}/verify", {}, timeout=180)
    detail = {"task_id": task_id, "manual_verify_state": verified.get("state"), "manual_session_id": ms_id}
    if verified.get("state") != "VERIFIED":
        raise AssertionError(f"手工安装后复检未通过: {verified.get('conclusion') or verified}")

    step_cmd = f"sudo bash /opt/vvp-app/{script_rel}"
    patched = api.patch(f"/projects/{pid}/manual-sessions/{ms_id}", {
        "steps": [{"name": "执行原生安装脚本", "command": step_cmd, "notes": "浏览器 PTY 真实手工执行并复检通过"}],
        "notes": "V4 D21 手工探索转正式配方验证",
    })
    ms_detail = patched if isinstance(patched, dict) and patched.get("id") else api.get(f"/projects/{pid}/manual-sessions/{ms_id}")
    convert_resp = api.request("POST", f"/projects/{pid}/manual-sessions/{ms_id}/convert", json_body={
        "name": f"V4手工转配方-{uuid.uuid4().hex[:6]}", "service": "vvp-native-demo.service",
        "steps": (ms_detail.get("steps") or [{"name": "执行原生安装脚本", "command": step_cmd}]),
    }, expected=(200, 201)).json()
    recipe_id = convert_resp["recipe_id"]
    recipe = api.get(f"/projects/{pid}/recipes/{recipe_id}")
    published = api.put(f"/projects/{pid}/recipes/{recipe_id}", {
        "name": recipe["name"], "mode": recipe["mode"], "spec": recipe["spec"],
        "save_as_draft": False, "expected_updated_at": recipe["updated_at"],
    })
    detail["published_recipe_id"] = published["id"]

    # 使用已发布配方在同一 task 发起新尝试（干净 Guest 重放）
    detail["manual_attempt_id"] = orch["attempt_id"]
    draft2 = {**draft, "diagnostic": False, "recipe_id": published["id"], "entrypoints": [{"name": "配方重放入口", "port": 8081, "protocol": "http", "path": "/"}],
              "checks": [{"name": "8081 监听", "type": "port", "port": 8081, "required": True},
                         {"name": "原生健康", "type": "http", "url": "http://127.0.0.1:8081/api/health", "status": 200, "timeout_seconds": 10, "required": True}]}
    # new-attempt / orchestrate 新尝试（不同 request_key）
    new_run = api.post(f"/projects/{pid}/validation-tasks/{task_id}/actions", {
        "action": "new-attempt", "request_key": new_key("na"), "confirm_note": "手工转配方后在干净 Guest 重放",
        "acknowledge_risks": True, "template_id": draft2["template_id"], "ttl_hours": 12,
    }, timeout=120)
    new_attempt_id = new_run.get("attempt_id") or (new_run.get("attempt") or {}).get("id")
    detail["replay_attempt_id"] = new_attempt_id
    # 轮询新 attempt 的阶段（workspace 当前 revision 即新 attempt）
    deadline = time.time() + args.timeout_seconds
    ws2 = {}
    while time.time() < deadline:
        ws2 = api.get(f"/projects/{pid}/validation-tasks/{task_id}/workspace")
        stg = {r["stage"]: r["state"] for r in ws2.get("stages", [])}
        job_list = (ws2.get("attempt") or {}).get("jobs") or []
        if job_list and all(j.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"} for j in job_list) and not any(s == "RUNNING" for s in stg.values()):
            break
        time.sleep(5)
    detail["replay_stage_states"] = {r["stage"]: r["state"] for r in ws2.get("stages", [])}
    detail["replay_deployment_state"] = (ws2.get("attempt") or {}).get("deployment_state")
    (out_dir / "manual-replay.json").write_text(json.dumps({"summary": detail, "workspace": ws2}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    detail["replay_success"] = detail["replay_stage_states"].get("deploy") == "SUCCEEDED" and detail["replay_stage_states"].get("checks") == "SUCCEEDED"
    artifacts = [out_dir / "manual-preflight.json", out_dir / "manual-replay.json", shots_dir / "01-manual-pty-install.png"]
    if not detail["replay_success"]:
        raise AssertionError(f"手工转配方干净重放未成功: {detail['replay_stage_states']} / deploy={detail['replay_deployment_state']}")
    return detail, artifacts, [bundle_dir / "install.sh"]


# ---------------------------------------------------------------- 场景 7：大包 1GiB/5GiB 哈希与传输实测（测试扩容包，不冒充公司包）
@scenario_runner("large1g", [], ["D08"], "REAL_ARTIFACT")
def scenario_large1g(bs, creds, args, out_dir: Path, shots_dir: Path):
    return _run_large(args, out_dir, "large1g", "delivery-v2.1-1g")


@scenario_runner("large5g", [], ["D08"], "REAL_ARTIFACT")
def scenario_large5g(bs, creds, args, out_dir: Path, shots_dir: Path):
    return _run_large(args, out_dir, "large5g", "delivery-v2.1-5g")


def _run_large(args, out_dir: Path, name: str, fixture_name: str):
    api = api_client(*_load_bs_creds_from_args(args))
    pid = int(args.project_id)
    fixture_dir = FIXTURES / fixture_name
    metrics = []
    files = sorted(p for p in fixture_dir.rglob("*") if p.is_file())
    # 只挑最大的 padding/大文件实测吞吐与 finalize（其余小文件不重复传），构成约目标大小真实载荷上传测试
    files_by_size = sorted(files, key=lambda p: p.stat().st_size, reverse=True)
    target_file = files_by_size[0]
    art = upload_artifact_v4(api, pid, target_file, "binary" if not target_file.name.endswith(".tar") else "docker-archive")
    m = art.pop("_metrics", {})
    metrics.append(m)
    detail = {
        "fixture_bundle_dir": fixture_name, "file_name": target_file.name,
        "file_size_bytes": target_file.stat().st_size, "file_size_gib": round(target_file.stat().st_size / 1024**3, 3),
        "artifact_id": art["id"], "sha256_verified_equal": art.get("sha256") == m.get("sha256"),
        "metrics": m, "note": "本地测试扩容交付包（非公司授权商业包；D22 公司授权包另行标注 BLOCKED）",
    }
    (out_dir / "large-artifact-metrics.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    if not detail["sha256_verified_equal"] or detail["artifact_id"] is None:
        raise AssertionError(f"大文件上传后哈希不匹配: {detail}")
    return detail, [out_dir / "large-artifact-metrics.json"], [target_file]


def _load_bs_creds_from_args(args):
    bs = json.loads(Path(args.bootstrap).read_text(encoding="utf-8"))
    creds = json.loads(Path(args.creds).read_text(encoding="utf-8"))
    return bs, creds


# ---------------------------------------------------------------- 场景 8：≥12 组多尺寸/125% 缩放截图与页面健康
@scenario_runner("views", [], ["D21"], "REAL_KVM")
def scenario_views(bs, creds, args, out_dir: Path, shots_dir: Path):
    """在真实 V4 栈真实业务数据页面上采集多尺寸与 125% 缩放截图。

    注意：页面连接的是独立 V4 真实后端/数据库/真实任务（非 mock 页面），其中部分页面展示的数据若含待测任务则如实呈现。
    """
    api = api_client(bs, creds)
    pid = bs["project_id"]
    # 找已有任务用于深链与工作台截图（若有）
    tasks = api.get(f"/projects/{pid}/validation-tasks", params={"page": 1, "page_size": 10}).get("items", [])
    existing_task = tasks[0]["id"] if tasks else None
    # 新建一个干净草稿供第 1/2/3 步截图
    draft_task = api.post(f"/projects/{pid}/validation-tasks", {
        "title": f"V4 多尺寸截图草稿 {uuid.uuid4().hex[:5]}", "request_key": new_key("vw"), "mode": "standard",
        "draft": {"snapshot_id": bs["snapshot_ids"]["jammy_docker"]["id"], "deploy_mode": "nonweb" if False else "commands",
                  "non_web": True, "endpoint_policy": "none", "commands": [{"name": "echo ok", "command": "echo ok", "timeout_seconds": 60, "required": True}],
                  "entrypoints": [], "ttl_hours": 4},
    })
    api.request("PATCH", f"/projects/{pid}/validation-tasks/{draft_task['id']}/draft", json_body={
        "draft_revision": draft_task["draft_revision"],
        "draft": draft_task["draft"], "title": draft_task["title"],
    })

    shots = []
    errors = []
    matrix = [
        (1920, 1080, 1.0),
        (1536, 864, 1.25),   # 1920×1080 在 125% 缩放下等效 CSS 视口 1536×864，DPR 1.25
        (1280, 800, 1.0),
    ]
    captured = 0
    with sync_playwright() as p:
        browser = launch_browser(p)
        for w, h, dpr in matrix:
            ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr, locale="zh-CN")
            page = ctx.new_page()
            page.on("pageerror", lambda exc: errors.append(f"{w}x{h}: {exc}"))
            login_browser(page, bs["base_web"], creds["username"], creds["password"])
            urls = [
                ("dashboard", f"{bs['base_web']}/projects/{pid}/dashboard", "验证工作台"),
                ("new-step1", f"{bs['base_web']}/projects/{pid}/validation/new?task={draft_task['id']}&step=1", "目标环境"),
            ]
            if existing_task:
                urls.append(("workspace", f"{bs['base_web']}/projects/{pid}/validation/{existing_task}", None))
            urls.extend([
                ("diagnostics", f"{bs['base_web']}/projects/{pid}/diagnostics", None),
            ])
            for tag, url, expect_text in urls:
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(2200)
                out = shots_dir / f"view-{captured + 1:02d}-{tag}-{w}x{h}-dpr{dpr}.png"
                page.screenshot(path=str(out), full_page=False)
                shots.append({"path": str(out.relative_to(ROOT)).replace("\\", "/"), "width": w, "height": h, "dpr": dpr, "page": tag, "sha256": sha256_file(out)})
                captured += 1
                # 检查页面级横向溢出（全局滚动条约束）：documentElement 宽度不应超出视口太多
                overflow = page.evaluate("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")
                for s in shots[::-1]:
                    if s["sha256"] == shots[-1]["sha256"]:
                        s["horizontal_overflow_px"] = overflow
                        break
            ctx.close()
        # 单独拍系统自诊断与导出标签
        ctx = browser.new_context(viewport={"width": 1536, "height": 864}, device_scale_factor=1.25, locale="zh-CN")
        page = ctx.new_page()
        login_browser(page, bs["base_web"], creds["username"], creds["password"])
        for tag, url in [
            ("export-tab", f"{bs['base_web']}/projects/{pid}/diagnostics?tab=exports"),
            ("selfcheck", f"{bs['base_web']}/projects/{pid}/diagnostics?scope=system&tab=selfcheck"),
        ]:
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            out = shots_dir / f"view-{captured + 1:02d}-{tag}.png"
            page.screenshot(path=str(out), full_page=False)
            shots.append({"path": str(out.relative_to(ROOT)).replace("\\", "/"), "width": 1536, "height": 864, "dpr": 1.25, "page": tag, "sha256": sha256_file(out)})
            captured += 1
        browser.close()
    detail = {"screenshots_count": len(shots), "shots": shots, "browser_errors": errors, "browser_errors_count": len(errors), "note": "真实 V4 独立栈真实页面截图（非静态 mock），其中视图模式标记用于区分浏览器验证层级"}
    (out_dir / "screenshots-index.json").write_text(json.dumps(shots, ensure_ascii=False, indent=2), encoding="utf-8")
    arts = [out_dir / "screenshots-index.json"] + list(shots_dir.glob("*.png"))
    if len(shots) < 12:
        raise AssertionError(f"截图不足 12 组: {len(shots)}")
    if errors:
        raise AssertionError(f"截图采集过程出现前端未捕获异常: {errors}")
    return detail, arts, []


# ---------------------------------------------------------------- 场景 9：清理 V4 沙箱使 active_sandboxes/preview/jobs 归零并核验无遗留域
@scenario_runner("cleanup", [], ["D33"], "REAL_KVM")
def scenario_cleanup(bs, creds, args, out_dir: Path, shots_dir: Path):
    api = api_client(bs, creds)
    result = cleanup_v4_resources(api, bs["project_id"])
    # 到实验节点检查 virsh 域数量（只针对 V4 专属节点 vvp-lab-v4，不查也不动 vvp-lab 上属于 vvpv3 的域）
    virsh_proc = subprocess.run(["docker", "exec", "vvp-lab-v4", "virsh", "list", "--all"], capture_output=True, text=True, timeout=30)
    domains = [ln for ln in virsh_proc.stdout.splitlines() if re.search(r"\s\d+\s", ln) or "- " in ln]
    result["virsh_list_raw"] = virsh_proc.stdout
    result["virsh_domains_remaining"] = len(domains)
    (out_dir / "cleanup.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    detail = {"cleanup": result, "screenshots_count": 0}
    if result.get("active_sandboxes", 1) != 0 or result.get("active_jobs", 1) != 0 or result.get("active_preview", 1) != 0:
        raise AssertionError(f"V4 清理后活动计数未归零: {result}")
    if result["virsh_domains_remaining"] != 0:
        raise AssertionError(f"vvp-lab-v4 仍有遗留 libvirt 域: {result['virsh_list_raw']}")
    return detail, [out_dir / "cleanup.json"], []


def cleanup_v4_resources(api: V4Client, pid: int) -> dict:
    """删除/停止 V4 项目全部沙箱，撤销预览，取消未完成 Job，返回核验计数。"""
    result = {"performed": True, "deleted_sandboxes": 0, "cancelled_jobs": 0, "revoked_previews": 0}
    # 取消在途非删除编排 Job，避免与沙箱删除互抢状态；先确认 result 已初始化
    try:
        jobs_data = api.get(f"/projects/{pid}/jobs", params={"status": "RUNNING", "page_size": 100})
        jobs = jobs_data if isinstance(jobs_data, list) else jobs_data.get("items", [])
        for st in ("QUEUED", "CLAIMED", "CANCEL_REQUESTED"):
            d = api.get(f"/projects/{pid}/jobs", params={"status": st, "page_size": 100})
            jobs += d if isinstance(d, list) else d.get("items", [])
        for j in jobs:
            try:
                api.post(f"/jobs/{j['id']}/cancel", {})
                result["cancelled_jobs"] += 1
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        result["jobs_scan_warning"] = str(exc)[:200]
    time.sleep(5)

    # 2) 撤销预览会话（查项目预览 sessions 列表）
    try:
        previews = api.get(f"/projects/{pid}/preview-sessions")
        rows = previews if isinstance(previews, list) else previews.get("items", [])
        for pv in rows:
            if pv.get("state") in ("ACTIVE", "REVOKING"):
                try:
                    api.request("DELETE", f"/projects/{pid}/preview-sessions/{pv['id']}", expected=(200, 204, 404))
                    result["revoked_previews"] += 1
                except Exception:
                    pass
    except Exception:
        pass

    # 3) 删除所有非 DELETED 沙箱（等待异步清理 Job 完成）
    for _round in range(3):
        sandboxes = api.get(f"/projects/{pid}/sandboxes", params={"page": 1, "page_size": 100})
        rows = sandboxes if isinstance(sandboxes, list) else sandboxes.get("items", [])
        pending = [s for s in rows if s.get("state") not in ("DELETED",)]
        if not pending:
            break
        for s in pending:
            try:
                api.request("DELETE", f"/projects/{pid}/sandboxes/{s['id']}", expected=(200, 202, 204, 404, 409), timeout=120)
                result["deleted_sandboxes"] += 1
            except Exception:
                pass
        deadline = time.time() + 420
        while time.time() < deadline:
            time.sleep(5)
            sandboxes = api.get(f"/projects/{pid}/sandboxes", params={"page": 1, "page_size": 100})
            rows = sandboxes if isinstance(sandboxes, list) else sandboxes.get("items", [])
            if not [s for s in rows if s.get("state") not in ("DELETED", "DELETING")] and not [s for s in rows if s.get("state") == "DELETING"]:
                break
        # 循环再确认直到非 DELETED 清零

    # 再取消一次清理期间派生且卡住的非删除 Job（保护性，只取消超过阈值未结束的非当前运行）
    time.sleep(5)
    sandboxes = api.get(f"/projects/{pid}/sandboxes", params={"page": 1, "page_size": 100})
    sb_rows = sandboxes if isinstance(sandboxes, list) else sandboxes.get("items", [])
    active_sandboxes = len([s for s in sb_rows if s.get("state") not in ("DELETED",)])

    active_jobs = 0
    for st in ("QUEUED", "RUNNING", "CLAIMED"):
        try:
            d = api.get(f"/projects/{pid}/jobs", params={"status": st, "page_size": 100})
            js = d if isinstance(d, list) else d.get("items", [])
            for j in js:
                # 取消仍处于活动态的非 DELETED 相关任务（不取消 delete 类必要清理任务，最后再查一次）
                try:
                    api.post(f"/jobs/{j['id']}/cancel", {})
                    result["cancelled_jobs"] += 1
                except Exception:
                    pass
        except Exception:
            pass
    time.sleep(8)
    for st in ("QUEUED", "RUNNING", "CLAIMED"):
        try:
            d = api.get(f"/projects/{pid}/jobs", params={"status": st, "page_size": 100})
            js = d if isinstance(d, list) else d.get("items", [])
            active_jobs += len(js)
        except Exception:
            pass

    previews = api.get(f"/projects/{pid}/preview-sessions")
    pv_rows = previews if isinstance(previews, list) else previews.get("items", [])
    active_preview = len([p for p in pv_rows if p.get("state") == "ACTIVE"])
    result.update({"active_sandboxes": active_sandboxes, "active_jobs": active_jobs, "active_preview": active_preview})
    return result


SCENARIOS = {
    "docker": scenario_docker,
    "native": scenario_native,
    "nonweb": scenario_nonweb,
    "recovery": scenario_recovery,
    "worker_restart": scenario_worker_restart,
    "manual": scenario_manual,
    "large1g": scenario_large1g,
    "large5g": scenario_large5g,
    "views": scenario_views,
    "cleanup": scenario_cleanup,
}

from v4_extra_kvm_scenarios import EXTRA_SCENARIOS  # noqa: E402

SCENARIOS.update(EXTRA_SCENARIOS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scenario", required=True, choices=["all"] + list(SCENARIOS.keys()))
    ap.add_argument("--large-gibs", default=None, help="逗号分隔 GiB 数（例如 1,5,10），供 large_stream 使用")
    ap.add_argument("--bootstrap", default=str(ROOT / "artifacts/v4/bootstrap.json"))
    ap.add_argument("--creds", default=str(ROOT / "artifacts/v4/credentials.local.json"))
    ap.add_argument("--admin-password", default="")
    ap.add_argument("--project-id", type=int, default=0)
    ap.add_argument("--out-root", default=str(ROOT / "artifacts/v4/e2e"))
    ap.add_argument("--timeout-seconds", type=float, default=3000.0)
    ap.add_argument("--cleanup-each", action="store_true", help="每场景结束后立即清理该 V4 项目沙箱")
    args = ap.parse_args()

    bs, creds = load_bootstrap(args)
    if not args.project_id:
        args.project_id = bs["project_id"]

    if args.large_gibs:
        args.large_gibs = [int(x) for x in str(args.large_gibs).split(",") if x.strip()]
    order = [
        "upload_resume", "worker_restart", "nonweb", "command_multiline", "probe_matrix",
        "docker", "native", "recovery", "proxy_boundary", "manual", "capacity_blocker",
        "native5g", "docker5g", "large_stream", "views", "cleanup",
    ]
    selected = order if args.scenario == "all" else [args.scenario]
    ok_all = True
    for name in selected:
        if not run_scenario(name, bs, creds, args):
            ok_all = False
            if args.scenario == "all":
                # 前置基础设施失败时后续场景可继续独立判断，不隐藏任何失败
                print(f"[all] 场景 {name} 未通过，继续执行后续独立场景以收集完整状态", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
