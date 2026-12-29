#!/usr/bin/env python3
"""任务书严格完成度审计补测：V09（限速/断网恢复等真实字节协议 + 商业授权包缺失如实 BLOCKED）与 V11（超时/真实重试/健康与入口失败及手工恢复）。

运行前提：独立 `vvpv4` 真实栈运行中（网关默认 http://127.0.0.1:19288），KVM 节点 `vvp-lab-v4` ONLINE。
所有 KVM 命令仅在与 QEMU/KVM 隔离的 Guest 内执行（或后端既有 SSH/PTY 通道），绝不在 Windows 宿主执行交付命令。

用法：
  python scripts/e2e/motion_supplemental_real.py --stages v09
  python scripts/e2e/motion_supplemental_real.py --stages v11
  python scripts/e2e/motion_supplemental_real.py --stages v09,v11
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import traceback
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

import motion_common as mc
from motion_kvm_and_gates import (
    Res,
    cleanup_all,
    list_all_sandboxes,
    load_bs,
    make_client,
    record_created,
    v11_kvm_failure_and_cancel,
)
from v4_e2e_helpers import TERMINAL_JOB_STATUSES, build_bundle_from_dir, new_key, sha256_file

OUT_DEFAULT = "artifacts/motion/acceptance/extended"


def log(msg: str) -> None:
    print(f"[supp {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def virsh_domain_count() -> int:
    r = subprocess.run(["docker", "exec", "vvp-lab-v4", "virsh", "list", "--all"], capture_output=True, text=True, timeout=30)
    return len([row for row in r.stdout.splitlines()[2:] if row.strip()])


def cleanup_motion_sandboxes_now(api, pid: int, timeout_s: float = 420) -> dict:
    """仅删除本专项命名（motion-）或已登记在 created-resources.json 中的未删除沙箱，并等待 virsh 域清零。"""
    reg_file = mc.ROOT / OUT_DEFAULT / "created-resources.json"
    reg = json.loads(reg_file.read_text(encoding="utf-8")) if reg_file.is_file() else {}
    candidate_ids = set(int(x) for x in reg.get("sandbox_ids", []) if x)
    items = list_all_sandboxes(api, pid)
    targets = set()
    for row in items:
        sid = int(row["id"])
        if row.get("state") != "DELETED" and (str(row.get("name") or "").startswith("motion-") or sid in candidate_ids):
            targets.add(sid)
    deleted_status: dict = {}
    for sid in sorted(targets):
        resp = api.request("DELETE", f"/projects/{pid}/sandboxes/{sid}", expected=(200, 202, 204, 404, 409), timeout=120)
        deleted_status[str(sid)] = resp.status_code

    deadline = time.time() + timeout_s
    remaining: list[int] = list(targets)
    while time.time() < deadline:
        remaining = []
        for sid in targets:
            r = api.request("GET", f"/projects/{pid}/sandboxes/{sid}", expected=(200, 404), timeout=30)
            if r.status_code == 200 and r.json().get("state") != "DELETED":
                remaining.append(sid)
        if not remaining and virsh_domain_count() == 0:
            break
        time.sleep(4)
    return {
        "requested_delete_ids": sorted(targets),
        "delete_status": deleted_status,
        "remaining_non_deleted_ids": sorted(remaining),
        "virsh_domains_after": virsh_domain_count(),
        "ok": len(remaining) == 0 and virsh_domain_count() == 0,
    }


def page_button_texts(page: Page) -> list[str]:
    return page.evaluate("""() => Array.from(document.querySelectorAll('.ws-primary-bar button, .ws-quick-actions button, .ws-action-row > button'))
        .filter(b => b.offsetParent !== null).map(b => b.innerText.trim())""")


def menu_has_button(page: Page, pattern: str) -> bool:
    rx = re.compile(pattern)
    btns = page.locator("details button")
    for i in range(btns.count()):
        try:
            if rx.search((btns.nth(i).inner_text(timeout=400) or "").strip()):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def click_ws_button_fuzzy(page: Page, pattern: str) -> tuple[bool, list[str]]:
    """在工作区主操作/快捷操作/更多菜单中点击匹配按钮；返回是否点到与当前可见按钮文案列表。"""
    rx = re.compile(pattern)
    visible_texts = page.evaluate("""() => Array.from(document.querySelectorAll('.ws-primary-bar button, .ws-quick-actions button, .ws-action-row > button'))
        .filter(b => b.offsetParent !== null).map(b => b.innerText.trim())""")
    cands = page.locator(".ws-primary-bar button, .ws-quick-actions button, .ws-action-row > button, .ws-more-items button")
    for i in range(cands.count()):
        b = cands.nth(i)
        try:
            txt = (b.inner_text(timeout=800) or "").strip()
            if b.is_visible() and rx.search(txt):
                b.click(timeout=8000)
                return True, visible_texts
        except Exception:  # noqa: BLE001
            continue
    # 展开含目标按钮的 details 菜单（逐个检查，避免误点第一个无关 details）
    details = page.locator("details")
    for i in range(details.count()):
        d = details.nth(i)
        try:
            btns = d.locator("button")
            for j in range(btns.count()):
                b = btns.nth(j)
                txt = (b.inner_text(timeout=500) or "").strip()
                if rx.search(txt):
                    if not b.is_visible():
                        d.locator("summary").first.click(timeout=3000)
                        page.wait_for_timeout(150)
                    b.click(timeout=5000)
                    return True, visible_texts
        except Exception:  # noqa: BLE001
            continue
    return False, visible_texts


def stages_map(ws: dict) -> dict:
    return {s["stage"]: s["state"] for s in (ws.get("stages") or [])}


def wait_attempt_settled(api, pid: int, task_id: int, *, expected_attempt_id: int | None = None, timeout_s: float = 1500) -> dict:
    deadline = time.time() + timeout_s
    ws: dict = {}
    while time.time() < deadline:
        ws = api.get(f"/projects/{pid}/validation-tasks/{task_id}/workspace", timeout=60)
        att = ws.get("attempt") or {}
        sb = (ws.get("sandbox") or {}).get("id")
        if sb:
            record_created(Path(mc.ROOT / OUT_DEFAULT), sandbox_ids=[sb])
        if expected_attempt_id is not None and att.get("id") != expected_attempt_id:
            time.sleep(3)
            continue
        stg = stages_map(ws)
        jobs = att.get("jobs") or []
        jobs_done = bool(jobs) and all(j.get("status") in TERMINAL_JOB_STATUSES for j in jobs)
        settled = not any(s in {"RUNNING", "PENDING"} for s in stg.values())
        if jobs_done and settled and "deploy" in stg:
            return ws
        time.sleep(4)
    return ws


# ---------------------------------------------------------------------------
# V09：4.3GiB 真实字节 限速 → 暂停/续传 → 断网失败告警 → 恢复网络重试续传（同会话） → finalize → SHA 完成 + 错误哈希拒绝
# ---------------------------------------------------------------------------

def v09_supplemental(creds: dict, base_url: str, out_dir: Path) -> Res:
    r = Res("V09", "REAL_ARTIFACT")
    api = make_client(creds)
    pid = 1
    fix_dir = mc.ROOT / "artifacts" / "motion" / "fixtures"
    fix_dir.mkdir(parents=True, exist_ok=True)
    large_file = fix_dir / "real-4_3g-throttle-offline-test.bin"
    size = int(4.3 * 1024 ** 3)  # 4,616,613,683 B > 2^32
    meta_file = out_dir / "v09-supplemental-fixture-meta.json"
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    art_id = None
    session_id = None
    bad_session_ids: list[str] = []
    created_session_ids: list[str] = []
    t_start = time.monotonic()
    started_iso = mc.utcnow_iso()

    try:
        if not large_file.exists() or large_file.stat().st_size != size:
            block = os.urandom(8 * 1024 * 1024)
            with large_file.open("wb") as fh:
                written = 0
                while written < size:
                    n = min(len(block), size - written)
                    fh.write(block[:n])
                    written += n
        digest = sha256_file(large_file)
        meta_file.write_text(json.dumps({
            "name": large_file.name, "size_bytes": size, "sha256": digest,
            "note": "本机确定性生成 4.3GiB 大字节真实二进制负载（非公司商业专有授权包），用于真实浏览器分片协议限速/暂停/断网/续传/校验全链路实测。",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        r.fixtures.append(meta_file)
        r.check("测试负载大小 > 4GiB 且 > 2^32（真实字节量级，非截断模拟）", size > 4 * 1024 ** 3 and size > 2 ** 32, size)

        with sync_playwright() as p:
            browser = mc.launch_browser(p)
            ctx = mc.new_context(browser, 1440, 900, 1.0)
            page = ctx.new_page()
            errs = mc.attach_error_collector(page)

            def on_resp(resp):
                u = resp.url.split("?")[0]
                if resp.request.method == "POST" and u.endswith("/artifacts/upload-sessions"):
                    try:
                        body = resp.json()
                        if body.get("id"):
                            created_session_ids.append(body["id"])
                    except Exception:  # noqa: BLE001
                        pass

            page.on("response", on_resp)
            mc.login_browser(page, base_url, creds["username"], creds["password"])
            page.goto(base_url + "/projects/1/products?tab=artifacts", wait_until="domcontentloaded")
            page.wait_for_selector('.artifact-upload input[type="file"]', timeout=20000)
            page.wait_for_timeout(1000)
            page.locator('.artifact-upload input[type="file"]').set_input_files(str(large_file))
            page.locator(".artifact-upload button.primary").first.click()
            page.wait_for_selector('.transfer-progress[data-phase="upload"]', timeout=240000)
            page.wait_for_timeout(500)
            session_id = created_session_ids[-1] if created_session_ids else None
            record_created(out_dir, session_ids=[session_id] if session_id else [])
            r.check("浏览器创建真实 4.3GiB 分片上传会话", bool(session_id) and len(created_session_ids) == 1, {"session_id": session_id, "created_sessions": created_session_ids})

            cdp = ctx.new_cdp_session(page)

            def server_bytes() -> tuple[int, int]:
                st = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
                return int(st.get("received_bytes") or 0), len(st.get("received_chunks") or [])

            def ui_progress() -> dict:
                return page.evaluate("""() => {
                    const box = document.querySelector('.transfer-progress');
                    const p = box ? box.querySelector('progress') : null;
                    return {
                        phase: box ? box.getAttribute('data-phase') : null,
                        value: p ? p.value : null, max: p ? p.max : null,
                        hasValue: p ? p.hasAttribute('value') : false,
                        text: box ? box.innerText.slice(0, 260) : '',
                    };
                }""")

            # 1) 未限速基准速率
            deadline = time.time() + 90
            while time.time() < deadline:
                b0, _ = server_bytes()
                if b0 >= 32 * 1024 * 1024:
                    break
                time.sleep(0.4)
            u_b0, _ = server_bytes()
            t_u0 = time.monotonic()
            time.sleep(4.0)
            u_b1, _ = server_bytes()
            dt_u = max(0.1, time.monotonic() - t_u0)
            unthrottled_bps = max(1.0, (u_b1 - u_b0) / dt_u)
            log(f"V09 unthrottled rate: {unthrottled_bps / 1024 / 1024:.2f} MiB/s (delta {(u_b1 - u_b0) / 1024 / 1024:.1f} MiB)")

            # 2) 限速阶段（CDP Network.emulateNetworkConditions，uploadThroughput 2 MiB/s 每连接，并发 3 → 总吞吐显著受约束）
            # 服务端 received_bytes 与 UI 进度均按 8MiB 分片 ACK 粒度跳变；限速生效瞬间连接内已有预缓冲分片，
            # 故先等限速下真实确认 ≥4 个新分片（排空限速前预缓冲并进入稳态），再在 18s 稳态窗口内测量吞吐。
            throttle_cap_bps = 2 * 1024 * 1024
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 15,
                "downloadThroughput": 50 * 1024 * 1024, "uploadThroughput": throttle_cap_bps,
            })
            _, start_chunks = server_bytes()
            t_th_start = time.monotonic()
            drain_deadline = time.time() + 240
            drained = False
            while time.time() < drain_deadline:
                _, c_now = server_bytes()
                if c_now - start_chunks >= 4:
                    drained = True
                    break
                time.sleep(1.0)
            drain_seconds = round(time.monotonic() - t_th_start, 2)
            log(f"V09 throttle drain to steady state: drained={drained} seconds={drain_seconds}s")
            ui_th_before = ui_progress()
            th_b0, th_c0 = server_bytes()
            t_t0 = time.monotonic()
            time.sleep(18.0)
            ui_th_after = ui_progress()  # 先读 UI 再读服务端，保证服务端已确认字节不早于 UI 显示值
            th_b1, th_c1 = server_bytes()
            dt_t = max(0.1, time.monotonic() - t_t0)
            throttled_bps = max(0.0, (th_b1 - th_b0) / dt_t)
            chunks_delta = th_c1 - th_c0
            log(f"V09 throttled steady-state rate: {throttled_bps / 1024 / 1024:.2f} MiB/s (delta {(th_b1 - th_b0) / 1024 ** 2:.1f} MiB, chunks +{chunks_delta} in {dt_t:.2f}s)")
            sp_th = shots_dir / "V09-throttled-upload-progress.png"
            page.screenshot(path=str(sp_th))
            r.artifacts.append(sp_th)
            r.details["throttle"] = {
                "unthrottled_bps": round(unthrottled_bps), "unthrottled_mib_s": round(unthrottled_bps / 1024 ** 2, 2),
                "throttled_bps": round(throttled_bps), "throttled_mib_s": round(throttled_bps / 1024 ** 2, 2),
                "configured_upload_throughput_bytes_per_s_per_conn": throttle_cap_bps,
                "theoretical_aggregate_cap_mib_s": round(throttle_cap_bps * 3 / 1024 ** 2, 2),
                "steady_state_drain_reached": drained, "steady_state_drain_seconds": drain_seconds,
                "steady_state_window_seconds": round(dt_t, 2), "chunks_completed_in_window": chunks_delta,
                "ui_progress_before": ui_th_before, "ui_progress_after": ui_th_after,
                "server_received_before": th_b0, "server_received_after": th_b1,
            }
            r.check("限速生效：限速稳态窗口服务端吞吐显著低于未限速基准且持续推进（窗口内完成 ≥3 个分片）",
                    throttled_bps > 0 and throttled_bps < unthrottled_bps * 0.45 and chunks_delta >= 3,
                    {"unthrottled_mib_s": round(unthrottled_bps / 1024 ** 2, 2), "throttled_mib_s": round(throttled_bps / 1024 ** 2, 2),
                     "chunks_completed_in_window": chunks_delta, "window_seconds": round(dt_t, 2)})
            r.check("限速下 UI 进度为真实字节且不超过服务端已确认字节（无虚构进度）",
                    isinstance(ui_th_after["value"], (int, float)) and 0 < ui_th_after["value"] <= th_b1 and ui_th_after["phase"] == "upload",
                    {"ui_value": ui_th_after["value"], "server_received_bytes": th_b1, "text": ui_th_after["text"][:120]})

            # 恢复满速网络
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
            })
            try:
                cdp.detach()
            except Exception:  # noqa: BLE001
                pass

            # 3) 显式暂停与续传
            deadline = time.time() + 60
            while time.time() < deadline:
                b, _ = server_bytes()
                if b >= 128 * 1024 * 1024:
                    break
                time.sleep(0.5)
            page.locator("button", has_text="暂停传输").first.click()
            page.wait_for_function("document.body.innerText.includes('本地传输已暂停')", timeout=30000)
            time.sleep(1.0)
            p_bytes, p_chunks = server_bytes()
            p_ui = ui_progress()
            sp_p = shots_dir / "V09-paused-server-chunks-kept.png"
            page.screenshot(path=str(sp_p))
            r.artifacts.append(sp_p)
            r.check("暂停后服务端已收分片保留、界面为已暂停且提供继续上传入口",
                    p_chunks > 0 and p_ui["phase"] == "paused" and page.locator("button", has_text="继续上传").first.is_visible(),
                    {"received_bytes": p_bytes, "received_chunks": p_chunks, "ui_phase": p_ui["phase"]})

            page.locator("button", has_text="继续上传").first.click()
            page.wait_for_selector('.transfer-progress[data-phase="upload"]', timeout=240000)
            # 等到续传阶段确实开始确认新分片（或服务端字节增加），确保处于传输中进入断网
            deadline = time.time() + 60
            while time.time() < deadline:
                b_now, c_now = server_bytes()
                if c_now > p_chunks or b_now > p_bytes:
                    break
                time.sleep(0.5)
            ui_pre_off = ui_progress()

            # 4) 断网：浏览器离线 5s（超过分片内置 350/700ms 两次重试窗口 → 真实进入上传失败态），期间绝不误报完成
            ctx.set_offline(True)
            off_start = time.time()
            time.sleep(2.5)
            ui_during_off = ui_progress()
            st_during_off = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
            sp_off = shots_dir / "V09-during-network-offline.png"
            page.screenshot(path=str(sp_off))
            r.artifacts.append(sp_off)
            time.sleep(max(0.0, 5.2 - (time.time() - off_start)))
            ctx.set_offline(False)
            off_dur = round(time.time() - off_start, 2)
            ui_right_after_off = ui_progress()
            r.details["ui_immediately_after_offline_restore"] = ui_right_after_off

            r.check("断网期间进度不虚构完成（data-phase≠done 且 progress 未满载，服务端仍为未最终完成态）",
                    ui_during_off["phase"] != "done" and (ui_during_off["value"] or 0) < (ui_during_off["max"] or size)
                    and st_during_off.get("state") in ("UPLOADING", "INIT", "FAILED"),
                    {"ui_during_offline": ui_during_off, "server_state_during_offline": st_during_off.get("state"), "offline_seconds": off_dur})

            # 断网导致的真实请求失败必须在 UI 上立即给出错误告警与恢复入口（不掩盖失败）
            page.wait_for_selector('.inline-error[role="alert"]', state="visible", timeout=30000)
            err_text = page.locator('.inline-error[role="alert"]').first.inner_text()
            retry_btn = page.locator(".artifact-upload button.primary", has_text="重试上传").first
            failed_ui = ui_progress()
            sp_err = shots_dir / "V09-offline-error-alert-retry-btn.png"
            page.screenshot(path=str(sp_err))
            r.artifacts.append(sp_err)
            r.check("断网重试耗尽后 UI 立即显示失败告警（role=alert）与「重试上传」入口且进度不冒充完成",
                    bool(err_text.strip()) and retry_btn.is_visible() and failed_ui["phase"] == "failed",
                    {"error_text": err_text, "ui_phase": failed_ui["phase"], "ui_value": failed_ui["value"]})

            # 5) 恢复网络后点击「重试上传」→ 复用同一服务端会话、跳过已收分片续传
            retry_btn.click()
            page.wait_for_function(
                "document.body.innerText.includes('从服务端已收分片续传') || document.body.innerText.includes('服务端校验与分析') || !!document.querySelector('.transfer-progress[data-phase=\"done\"]')",
                timeout=300000,
            )
            time.sleep(0.5)
            st_after_retry = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
            ui_after_retry = ui_progress()
            sp_rec = shots_dir / "V09-network-recovered-resuming-same-session.png"
            page.screenshot(path=str(sp_rec))
            r.artifacts.append(sp_rec)
            r.check("恢复网络点击重试后复用同一上传会话（未新建会话/未从零重传）且服务端已收字节不回退",
                    len(created_session_ids) == 1 and created_session_ids[0] == session_id and st_after_retry.get("id") == session_id
                    and int(st_after_retry.get("received_bytes") or 0) >= int(st_during_off.get("received_bytes") or 0),
                    {"created_session_count": len(created_session_ids), "session_id": session_id,
                     "server_received_before_offline": st_during_off.get("received_bytes"), "server_received_after_retry": st_after_retry.get("received_bytes"),
                     "resumed_text": ui_after_retry["text"][:160], "pre_offline_ui": ui_pre_off})

            # 6) 等待服务端校验分析不定态阶段 → 最终完成与 SHA 核验
            page.wait_for_selector('.transfer-progress[data-phase="finalize"], .transfer-progress[data-phase="verify"]', timeout=600000)
            fin = page.evaluate("""() => {
                const box = document.querySelector('.transfer-progress');
                const p = box.querySelector('progress');
                return { phase: box.getAttribute('data-phase'), hasValue: p.hasAttribute('value'), pos: p.position, text: box.innerText };
            }""")
            sp_fin = shots_dir / "V09-finalize-indeterminate-sup.png"
            page.screenshot(path=str(sp_fin))
            r.artifacts.append(sp_fin)
            r.check("全部字节传完后服务端校验阶段为不定态且明确说明未最终完成",
                    fin["phase"] in ("finalize", "verify") and fin["hasValue"] is False and fin["pos"] == -1 and "服务端校验与分析" in fin["text"], fin)

            page.wait_for_selector('.transfer-progress[data-phase="done"]', timeout=1200000)
            page.wait_for_timeout(800)
            sp_done = shots_dir / "V09-done-sha-verified-sup.png"
            page.screenshot(path=str(sp_done))
            r.artifacts.append(sp_done)
            st_done = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
            art_id = st_done.get("artifact_id")
            r.check("后端会话终态 COMPLETED 且返回 artifact_id", st_done.get("state") == "COMPLETED" and bool(art_id), {"state": st_done.get("state"), "artifact_id": art_id})
            if art_id:
                record_created(out_dir, artifact_ids=[art_id])
                art = api.get(f"/projects/{pid}/artifacts/{art_id}")
                r.check("真实入库制品字节数与 SHA-256 与本地 4.3GiB 源文件精确一致",
                        int(art.get("size_bytes") or 0) == size and art.get("sha256") == digest and art.get("state") in ("READY", "ANALYZED_WITH_WARNINGS"),
                        {"state": art.get("state"), "size_bytes": art.get("size_bytes"), "sha_match": art.get("sha256") == digest})
            r.check("4.3GiB 限速/暂停/断网恢复全流程无未捕获 JS 异常", len(errs) == 0, errs)
            ctx.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        r.check("V09 4.3GiB 真实字节流程无未捕获 Python 异常", False, f"{type(exc).__name__}: {str(exc)[:400]}")
        r.details["exception_traceback"] = traceback.format_exc()[-2500:]
    finally:
        if art_id:
            try:
                resp = api.request("DELETE", f"/projects/{pid}/artifacts/{art_id}", expected=(200, 202, 204, 404, 409), timeout=180)
                r.cleanup_info["artifact_delete_status"] = resp.status_code
            except Exception as exc:  # noqa: BLE001
                r.cleanup_info["artifact_delete_error"] = str(exc)[:200]
        large_file.unlink(missing_ok=True)
        r.cleanup_info["local_large_file_deleted"] = not large_file.exists()
        r.cleanup_info["created_session_ids"] = created_session_ids

    # 错误哈希校验失败测试（服务端真实 SHA 核验拒绝）
    bad_file = out_dir / "v09-wrong-hash-sup.bin"
    bad_file.write_bytes(os.urandom(2 * 1024 * 1024))
    try:
        bsize = bad_file.stat().st_size
        sess = api.post(f"/projects/{pid}/artifacts/upload-sessions", {"filename": bad_file.name, "size_bytes": bsize, "sha256": "0" * 64})
        sid = sess["id"]
        bad_session_ids.append(sid)
        csz = sess["chunk_size"]
        with bad_file.open("rb") as fh:
            idx = 0
            while True:
                chunk = fh.read(csz)
                if not chunk:
                    break
                rr = api.client.put(f"{api.base_api}/projects/{pid}/artifacts/upload-sessions/{sid}/chunks/{idx}", headers=api.headers, content=chunk, timeout=120)
                rr.raise_for_status()
                idx += 1
        comp = api.request("POST", f"/projects/{pid}/artifacts/upload-sessions/{sid}/complete", json_body={"kind": "binary", "name": bad_file.name, "sha256": "0" * 64}, expected=(200, 202, 400, 409, 422, 500), timeout=60)
        verify_detail: dict = {"complete_http_status": comp.status_code}
        verify_failed = False
        if comp.status_code >= 400:
            verify_failed = True
            verify_detail["body"] = comp.text[:400]
        else:
            deadline = time.time() + 240
            last_st = {}
            while time.time() < deadline:
                last_st = api.get(f"/projects/{pid}/artifacts/upload-sessions/{sid}")
                if last_st.get("state") in ("FAILED", "ABORTED"):
                    break
                time.sleep(2)
            verify_detail["final_state"] = last_st.get("state")
            verify_detail["error"] = last_st.get("error") or last_st.get("error_message") or last_st.get("last_error")
            verify_failed = last_st.get("state") in ("FAILED", "ABORTED") and not last_st.get("artifact_id")
        r.details["checksum_failure"] = verify_detail
        r.check("服务端真实 SHA-256 对错误哈希拒绝/失败，绝不入库为完成制品", verify_failed, verify_detail)
    finally:
        bad_file.unlink(missing_ok=True)
        for sid in bad_session_ids:
            try:
                api.request("DELETE", f"/projects/{pid}/artifacts/upload-sessions/{sid}", expected=(200, 202, 204, 404, 409))
            except Exception:  # noqa: BLE001
                pass

    all_checks_passed = len(r.assertions) > 0 and all(a["passed"] for a in r.assertions)
    r.details["verified_subresults_status"] = "PASS" if all_checks_passed else "FAIL"
    r.details["real_byte_protocol_assertions"] = {"passed": sum(1 for a in r.assertions if a["passed"]), "total": len(r.assertions)}

    finished_iso = mc.utcnow_iso()
    dur_ms = (time.monotonic() - t_start) * 1000

    if all_checks_passed:
        # AGENTS §6 与任务书 §0/E04 明确要求：公司真实授权包/客户制品未提供时对应项标 BLOCKED，不得以合成大容量包标 PASS
        r.status = "BLOCKED"
        block_reason = (
            "公司真实商业专有授权包/客户专有授权制品未提供（AGENTS.md §6『公司真实授权包…未提供时对应项 BLOCKED』与任务书 E04 第358行『客户制品缺失时，主流程实机项标 BLOCKED』）。"
            "本项没有用合成包冒充真实授权包 PASS；已在 4.3GiB（>2^32）真实字节浏览器上传上完成限速、暂停续传、断网告警与同会话恢复续传、服务端不定态校验、SHA-256 精确核验及错误哈希拒绝全部子项验证（全部 PASS）。"
        )
        r.details["blocking_reason"] = block_reason
        r.details["blocked_precondition_code"] = "MISSING_COMPANY_COMMERCIAL_LICENSED_PACKAGE"
        # 真实字节子套件 PASS manifest（范围明确标注为子项验证）
        sub_dir = out_dir / "V09-real-byte-protocol-subchecks"
        sub_dir.mkdir(parents=True, exist_ok=True)
        (sub_dir / "v09-real-byte-results.json").write_text(json.dumps({
            "scope": "4.3GiB 真实字节协议子项验证（非公司商业授权包整项）", "overall_v09_status": "BLOCKED",
            "passed": r.details["real_byte_protocol_assertions"]["passed"], "total": r.details["real_byte_protocol_assertions"]["total"],
            "assertions": r.assertions, "details": {k: v for k, v in r.details.items() if k != "exception_traceback"},
        }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        sub_arts = [p for p in r.artifacts if p.is_file()] + [sub_dir / "v09-real-byte-results.json", meta_file]
        sub_manifest = mc.emit_manifest(
            sub_dir, "motion-v09-real-byte-protocol-subchecks", mode="REAL_ARTIFACT", status="PASS",
            command=["python", "scripts/e2e/motion_supplemental_real.py", "--stages", "v09"],
            artifacts=sub_arts, scenario_ids=[], fixture_paths=[meta_file],
            started_iso=started_iso, finished_iso=finished_iso, duration_ms=dur_ms,
            extra={"sub_scope": "V09 的 4.3GiB 真实字节协议子项（不含公司商业授权包本体）", "overall_v09_status": "BLOCKED"},
            cleanup={"performed": True, **r.cleanup_info},
            task_ids=["MOTION-C06", "MOTION-E04"],
        )
        blk_dir = out_dir / "V09-commercial-precondition-blocked"
        blk_dir.mkdir(parents=True, exist_ok=True)
        mc.emit_manifest(
            blk_dir, "motion-v09-company-commercial-package-blocked", mode="REAL_ARTIFACT", status="BLOCKED",
            command=["python", "scripts/e2e/motion_supplemental_real.py", "--stages", "v09"],
            artifacts=[p for p in sub_arts if p.is_file()] + [sub_manifest], fixture_paths=[meta_file],
            started_iso=started_iso, finished_iso=finished_iso, duration_ms=dur_ms,
            scenario_ids=["V09"], failure_reason=block_reason,
            extra={"blocking_reason": block_reason, "verified_subresults_manifest": str(sub_manifest.relative_to(mc.ROOT)).replace("\\", "/"), "sub_suite_result": "PASS"},
            cleanup={"performed": True, **r.cleanup_info},
            task_ids=["MOTION-E04", "MOTION-C06"],
        )
    else:
        r.status = "FAIL"
        fail_names = [a["name"] for a in r.assertions if not a["passed"]]
        r.details["blocking_reason"] = "真实字节子项出现失败断言（非外部 BLOCKED）：" + "；".join(fail_names[:5])
        blk_dir = out_dir / "V09-commercial-precondition-blocked"
        blk_dir.mkdir(parents=True, exist_ok=True)
        mc.emit_manifest(
            blk_dir, "motion-v09-real-byte-subchecks-failed", mode="REAL_ARTIFACT", status="FAIL",
            command=["python", "scripts/e2e/motion_supplemental_real.py", "--stages", "v09"],
            artifacts=[p for p in r.artifacts if p.is_file()], fixture_paths=[meta_file],
            started_iso=started_iso, finished_iso=finished_iso, duration_ms=dur_ms,
            scenario_ids=["V09"], failure_reason=r.details["blocking_reason"],
            cleanup={"performed": True, **r.cleanup_info},
            task_ids=["MOTION-C06", "MOTION-E04"],
        )
    return r


# ---------------------------------------------------------------------------
# V11：在原有失败/取消之上补齐真实 KVM 超时、真实重试（UI 重放 + 修复命令新尝试到成功）、健康/入口失败与手工 PTY 恢复
# ---------------------------------------------------------------------------

def v11_supplemental(creds: dict, base_url: str, out_dir: Path) -> Res:
    api = make_client(creds)
    bs = load_bs()
    pid = int(bs.get("project_id") or 1)
    tpl_id = int(bs["template_ids"]["ubuntu-22.04-kvm-2c4g"])
    node_id = int(bs.get("node_id") or 1)
    snap_id = int(bs["snapshot_ids"]["jammy_plain"]["id"])
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    t_start = time.monotonic()

    log("V11-A: 先运行既有真实 KVM 部署失败 + 取消 + 对话框 12 断言套件")
    r = v11_kvm_failure_and_cancel(creds, base_url, out_dir)
    ta = int(r.details["fail_run"]["task_id"])
    attempt_a = int(r.details["fail_run"]["attempt_id"])
    r.details["supplemental_started_at"] = mc.utcnow_iso()

    bsrc = out_dir / "v11-sup-bundle-src"
    bsrc.mkdir(parents=True, exist_ok=True)
    (bsrc / "cmd.sh").write_text("#!/usr/bin/env bash\necho MOTION_SUP_BUNDLE_READY\nexit 0\n", encoding="utf-8")
    bundle = build_bundle_from_dir(api, pid, bsrc, product_name="动效V11超时健康补测软件", version_name="1.0.0",
                                  bundle_name=f"motion-v11sup-{new_key('b')[:10]}", cache_path=out_dir / "bundle-cache-v11sup.json")
    record_created(out_dir, bundle_ids=[bundle["id"]], artifact_ids=[f["artifact_id"] for f in (bundle.get("files") or []) if f.get("artifact_id")])

    # 清理 A/B 遗留沙箱，确保后续阶段节点资源充足（vCPU ≤ 8、内存 ≤ 12GB）
    cl0 = cleanup_motion_sandboxes_now(api, pid)
    log(f"initial sandbox cleanup before timeout phase: {cl0}")

    # C. 超时（命令 timeout_seconds=20，真实 sleep 90 被平台超时中断）
    try:
        draft_to = {
            "snapshot_id": snap_id, "bundle_id": bundle["id"], "deploy_mode": "commands",
            "template_id": tpl_id, "node_id": node_id, "non_web": True, "endpoint_policy": "none",
            "commands": [{"name": "预期超时命令", "command": "echo MOTION_TIMEOUT_BEGIN; sleep 90", "timeout_seconds": 20, "required": True}],
            "entrypoints": [], "ttl_hours": 1,
        }
        t_to_task = api.post(f"/projects/{pid}/validation-tasks", {
            "title": f"motion-v11to-{new_key('t')[:8]}", "request_key": new_key("tsk"), "mode": "standard", "draft": draft_to,
        })
        tid_to = t_to_task["id"]
        record_created(out_dir, task_ids=[tid_to])
        pf_to = api.post(f"/projects/{pid}/validation-tasks/{tid_to}/preflight", {"draft_revision": t_to_task["draft_revision"]}, timeout=180)
        r.check("超时任务预检就绪（20s timeout_seconds 合法契约）", pf_to.get("ready") is True, pf_to.get("blockers"))
        api.post(f"/projects/{pid}/validation-tasks/{tid_to}/orchestrate", {
            "draft_revision": t_to_task["draft_revision"], "request_key": new_key("cnf"), "confirm_note": "动效 V11 超时实测",
            "acknowledge_risks": True, "template_id": tpl_id, "ttl_hours": 1,
        }, timeout=120)

        t_dep_run = None
        t_dep_end = None
        to_stage_row: dict = {}
        deadline = time.time() + 1200
        while time.time() < deadline:
            ws_to = api.get(f"/projects/{pid}/validation-tasks/{tid_to}/workspace")
            sb_to = (ws_to.get("sandbox") or {}).get("id")
            if sb_to:
                record_created(out_dir, sandbox_ids=[sb_to])
            stg_to = stages_map(ws_to)
            row = next((s for s in ws_to.get("stages", []) if s.get("stage") == "deploy"), {})
            if stg_to.get("deploy") == "RUNNING" and t_dep_run is None:
                t_dep_run = time.time()
            if t_dep_run is not None and stg_to.get("deploy") != "RUNNING" and stg_to.get("deploy") not in ("PENDING", None):
                t_dep_end = time.time()
                to_stage_row = row
                break
            time.sleep(2)
        dur_to = round((t_dep_end or time.time()) - (t_dep_run or time.time()), 2)
        ws_to_full = api.get(f"/projects/{pid}/validation-tasks/{tid_to}/workspace")
        jobs_txt = json.dumps((ws_to_full.get("attempt") or {}).get("jobs") or [], ensure_ascii=False)
        stage_txt = json.dumps(to_stage_row, ensure_ascii=False)
        combined_txt = stage_txt + jobs_txt
        r.details["timeout_run"] = {
            "task_id": tid_to, "deploy_state": stages_map(ws_to_full).get("deploy"), "deploy_running_to_terminal_seconds": dur_to,
            "stage_error": to_stage_row.get("error"), "stage_message": to_stage_row.get("message") or to_stage_row.get("status_message"),
            "stages": stages_map(ws_to_full), "evidence_excerpt": combined_txt[:900],
        }
        to_st = stages_map(ws_to_full).get("deploy")
        r.check("真实 KVM 命令 sleep 90 在 timeout_seconds=20 被超时中断并标记 deploy FAILED（未跑满 90s）",
                to_st == "FAILED" and t_dep_run is not None and 14.0 <= dur_to <= 85.0, {"deploy": to_st, "running_seconds": dur_to})
        r.check("超时原因在持久化阶段/Job 事实中明确可读（含超过 20s/超时/Timeout 信息）",
                ("超过" in combined_txt and "20" in combined_txt) or "Timeout" in combined_txt or "超时" in combined_txt,
                combined_txt[:500])

        with sync_playwright() as p:
            browser = mc.launch_browser(p)
            ctx_to = mc.new_context(browser, 1440, 900, 1.0)
            pg_to = ctx_to.new_page()
            errs_to = mc.attach_error_collector(pg_to)
            mc.login_browser(pg_to, base_url, creds["username"], creds["password"])
            pg_to.goto(f"{base_url}/projects/{pid}/validation/{tid_to}", wait_until="domcontentloaded")
            pg_to.wait_for_timeout(3500)
            body_txt = pg_to.locator("body").inner_text()
            busy_to = pg_to.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
            sp_to = shots_dir / "V11-timeout-failure-ui.png"
            pg_to.screenshot(path=str(sp_to))
            r.artifacts.append(sp_to)
            r.check("超时失败在工作区 UI 即时可见（失败卡片/失败原因可读）且忙碌旋转清零、无未捕获 JS 异常",
                    ("失败" in body_txt or "超过" in body_txt or "超时" in body_txt) and busy_to == 0 and len(errs_to) == 0,
                    {"busy_badges": busy_to, "js_errors": errs_to, "body_excerpt": body_txt[:300]})
            ctx_to.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        r.check("超时子场景执行无未捕获异常", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        r.details.setdefault("sub_exceptions", []).append({"phase": "timeout", "trace": traceback.format_exc()[-1500:]})
    finally:
        cl_to = cleanup_motion_sandboxes_now(api, pid)
        log(f"cleanup after timeout phase: ok={cl_to['ok']} virsh={cl_to['virsh_domains_after']}")

    # D. 真实重试：D1 通过 UI「新建干净尝试」对话框真实提交并跑完一次干净 Guest 重放；D2 修复命令后新尝试到 SUCCEEDED 且无旧失败残留
    try:
        with sync_playwright() as p:
            browser = mc.launch_browser(p)
            ctx_r = mc.new_context(browser, 1440, 900, 1.0)
            pg = ctx_r.new_page()
            errs_r = mc.attach_error_collector(pg)
            action_resps: list[dict] = []

            def on_action_resp(resp):
                if "/actions" in resp.url and resp.request.method == "POST":
                    try:
                        body = resp.json()
                        if isinstance(body, dict):
                            action_resps.append(body)
                    except Exception:  # noqa: BLE001
                        pass

            pg.on("response", on_action_resp)
            mc.login_browser(pg, base_url, creds["username"], creds["password"])
            pg.goto(f"{base_url}/projects/{pid}/validation/{ta}", wait_until="domcontentloaded")
            pg.wait_for_selector('[data-testid="ws-primary-cta"]', state="visible", timeout=45000)
            pg.wait_for_timeout(1500)

            clicked_new, visible_btns = click_ws_button_fuzzy(pg, r"新建(干净)?尝试")
            r.check("失败工作区 UI 提供「新建尝试/新建干净尝试」可点击入口", clicked_new, {"clicked": clicked_new, "visible_buttons": visible_btns})
            pg.wait_for_selector("#ws-new-attempt-title", state="visible", timeout=10000)
            pg.fill("#ws-new-attempt-note", "动效 V11 真实重试验证：干净环境重放")
            with pg.expect_response(lambda r: "/actions" in r.url and r.request.method == "POST", timeout=30000) as new_att_resp_info:
                pg.locator("dialog[open]", has=pg.locator("#ws-new-attempt-title")).locator('button[type="submit"]').click()
            try:
                body_na = new_att_resp_info.value.json()
                if isinstance(body_na, dict) and body_na.get("attempt_id"):
                    action_resps.append(body_na)
            except Exception:  # noqa: BLE001
                pass
            pg.wait_for_function("!document.querySelector('#ws-new-attempt-title') || !document.querySelector('#ws-new-attempt-title').closest('dialog').open", timeout=20000)

            deadline = time.time() + 90
            att2_id = next((b.get("attempt_id") for b in reversed(action_resps) if b.get("action") == "new-attempt" and b.get("attempt_id")), None)
            while not att2_id and time.time() < deadline:
                ws_now = api.get(f"/projects/{pid}/validation-tasks/{ta}/workspace")
                cur_id = (ws_now.get("attempt") or {}).get("id")
                if cur_id and int(cur_id) != attempt_a:
                    att2_id = int(cur_id)
                    break
                time.sleep(2)
            r.check("UI 对话框确认新建尝试后产生全新独立 attempt_id（非复用旧尝试）",
                    att2_id is not None and int(att2_id) != attempt_a, {"old_attempt_id": attempt_a, "new_attempt_id": att2_id})

            ws_a2 = wait_attempt_settled(api, pid, ta, expected_attempt_id=int(att2_id), timeout_s=1500)
            st_a2 = stages_map(ws_a2)
            att2_row = ws_a2.get("attempt") or {}
            r.details["retry_attempt2"] = {"attempt_id": att2_id, "stages": st_a2, "aggregate": att2_row.get("aggregate_state") or att2_row.get("state")}
            r.check("UI 新建的第 2 次尝试在干净 Guest 真实重放执行（precheck/sandbox 成功、命令真实执行至 deploy 终态 FAILED）",
                    st_a2.get("precheck") == "SUCCEEDED" and st_a2.get("sandbox") == "SUCCEEDED" and st_a2.get("deploy") == "FAILED",
                    st_a2)

            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_timeout(3500)
            body2 = pg.locator("body").inner_text()
            busy2 = pg.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
            sp2 = shots_dir / "V11-retry-ui-new-attempt2-replayed.png"
            pg.screenshot(path=str(sp2))
            r.artifacts.append(sp2)
            r.check("UI 显示第 2 次新尝试的失败结果且不再残留 RUNNING/旧忙碌态",
                    f"当前尝试 #{att2_id}" in body2 and pg.locator('[data-testid="ws-failure-card"]').count() > 0 and busy2 == 0,
                    {"has_attempt2_subtitle": f"当前尝试 #{att2_id}" in body2, "busy": busy2})
            ctx_r.close()

            # 删除第 2 次尝试的沙箱，释放节点资源给第 3 次尝试
            cleanup_motion_sandboxes_now(api, pid)

            # D2：修复命令后通过统一 /actions new-attempt（契约允许覆盖 commands）提交第 3 次尝试 → 真实跑通 SUCCEEDED
            resp3 = api.post(f"/projects/{pid}/validation-tasks/{ta}/actions", {
                "action": "new-attempt", "request_key": new_key("na3"), "confirm_note": "动效V11修复命令后第三次尝试",
                "acknowledge_risks": True, "template_id": tpl_id, "ttl_hours": 1,
                "commands": [{"name": "修复后验证命令", "command": "echo MOTION_RETRY_FIXED_OK", "timeout_seconds": 60, "required": True}],
            }, timeout=120)
            att3_id = int(resp3["attempt_id"])
            ws_a3 = wait_attempt_settled(api, pid, ta, expected_attempt_id=att3_id, timeout_s=1500)
            st_a3 = stages_map(ws_a3)
            r.details["retry_attempt3_fixed"] = {"attempt_id": att3_id, "stages": st_a3, "api_result": {k: resp3.get(k) for k in ("action", "attempt_id", "run_generation", "job_id")}}
            r.check("修复命令后新建第 3 次尝试真实执行成功（deploy SUCCEEDED，attempt_id 与 #1/#2 均不同）",
                    att3_id not in (attempt_a, int(att2_id)) and st_a3.get("deploy") == "SUCCEEDED"
                    and st_a3.get("precheck") == "SUCCEEDED" and st_a3.get("sandbox") == "SUCCEEDED",
                    {"attempt_ids": [attempt_a, att2_id, att3_id], "stages": st_a3})

            ctx_r3 = mc.new_context(browser, 1440, 900, 1.0)
            pg3 = ctx_r3.new_page()
            errs_r3 = mc.attach_error_collector(pg3)
            mc.login_browser(pg3, base_url, creds["username"], creds["password"])
            pg3.goto(f"{base_url}/projects/{pid}/validation/{ta}", wait_until="domcontentloaded")
            pg3.wait_for_timeout(4000)
            # 额外等待两个轮询周期（>5s），验证没有任何迟到旧回调/旧轮询结果把失败写回当前成功尝试
            pg3.wait_for_timeout(6000)
            body3 = pg3.locator("body").inner_text()
            busy3 = pg3.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
            fail_cards3 = pg3.locator('[data-testid="ws-failure-card"]').count()
            ws_final_check = api.get(f"/projects/{pid}/validation-tasks/{ta}/workspace")
            cur_att_final = (ws_final_check.get("attempt") or {}).get("id")
            sp3 = shots_dir / "V11-retry-attempt3-fixed-succeeded-ui.png"
            pg3.screenshot(path=str(sp3))
            r.artifacts.append(sp3)
            r.check("修复重试成功后 UI 立即切换为当前第 3 次尝试且无旧失败卡片残留、无忙碌旋转、迟到轮询不覆盖（无旧回调污染）",
                    f"当前尝试 #{att3_id}" in body3 and cur_att_final == att3_id and fail_cards3 == 0 and busy3 == 0,
                    {"cur_attempt_backend": cur_att_final, "expected": att3_id, "failure_cards": fail_cards3, "busy": busy3})
            r.check("重试子场景浏览器全程无未捕获 JS 异常", len(errs_r) == 0 and len(errs_r3) == 0, {"r": errs_r, "r3": errs_r3})
            ctx_r3.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        r.check("重试子场景执行无未捕获异常", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        r.details.setdefault("sub_exceptions", []).append({"phase": "retry", "trace": traceback.format_exc()[-1800:]})
    finally:
        cleanup_motion_sandboxes_now(api, pid)

    # E. 部署成功但健康检查失败 + 入口不可达 → UI 不误报成功/不开放签验 → 真实 PTY 手工输入命令启动服务 → UI 重检/重探测恢复 → 真实链接访问
    try:
        draft_h = {
            "snapshot_id": snap_id, "bundle_id": bundle["id"], "deploy_mode": "commands",
            "template_id": tpl_id, "node_id": node_id, "diagnostic": False,
            "commands": [{"name": "启动错误端口上的服务（8081）", "command": "P=$((8080+1)); nohup python3 -m http.server $P --bind 0.0.0.0 >/tmp/motion_h8081.log 2>&1 < /dev/null & sleep 2; exit 0", "timeout_seconds": 60, "required": True}],
            "entrypoints": [{"name": "Web 应用入口 8080", "port": 8080, "protocol": "http", "path": "/"}],
            "checks": [{"name": "HTTP 8080 健康检查", "type": "http", "url": "http://127.0.0.1:8080/", "status": 200, "timeout_seconds": 5, "required": True}],
            "ttl_hours": 2,
        }
        run_h = run_orchestrated_task_checked(api, pid, title=f"motion-v11h-{new_key('t')[:8]}", draft=draft_h)
        tid_h = run_h["task_id"]
        record_created(out_dir, task_ids=[tid_h])
        st_h = run_h.get("stage_states") or {}
        ws_h = api.get(f"/projects/{pid}/validation-tasks/{tid_h}/workspace")
        sb_h = (ws_h.get("sandbox") or {}).get("id")
        if sb_h:
            record_created(out_dir, sandbox_ids=[sb_h])
        r.details["health_fail_run"] = {"task_id": tid_h, "attempt_id": run_h.get("attempt_id"), "stages": st_h, "started": run_h.get("started")}
        r.check("健康/入口失败场景真实部署命令成功（deploy SUCCEEDED）但 8080 健康检查真实失败（checks FAILED）且入口探测不误报 SUCCEEDED",
                run_h.get("started") and st_h.get("deploy") == "SUCCEEDED" and st_h.get("checks") == "FAILED"
                and st_h.get("endpoints") in ("FAILED", "BLOCKED"), st_h)

        state_h = ws_h.get("state") or {}
        allowed_h = set(state_h.get("allowed_actions") or [])
        # 契约 state_contract.py:603-605：当首个失败阶段为 checks（FAILED）时，主恢复动作仅开放 retry-check；
        # retry-endpoint 在 checks 复检通过后才开放（state_contract.py:606-608 / 619-624）。
        r.check("健康/检查失败首阶段为 checks 时后端按契约开放「重新执行检查 retry-check」恢复动作且不提前放行重装",
                "retry-check" in allowed_h and state_h.get("aggregate_state") == "FAILED" and "rerun-install" not in allowed_h,
                {"allowed_actions": sorted(allowed_h), "aggregate_state": state_h.get("aggregate_state"),
                 "contract_note": "state_contract.py:603-605 checks 失败时仅开放 retry-check，retry-endpoint 待检查通过后开放"})

        with sync_playwright() as p:
            browser = mc.launch_browser(p)
            ctx_h = mc.new_context(browser, 1440, 900, 1.0)
            pg_h = ctx_h.new_page()
            errs_h = mc.attach_error_collector(pg_h)
            mc.login_browser(pg_h, base_url, creds["username"], creds["password"])
            pg_h.goto(f"{base_url}/projects/{pid}/validation/{tid_h}", wait_until="domcontentloaded")
            pg_h.wait_for_selector(".ws-primary-bar", state="visible", timeout=30000)
            pg_h.wait_for_timeout(3000)
            sign_btn_h = pg_h.locator("button", has_text="提交业务签验")
            sign_enabled_h = any(sign_btn_h.nth(i).is_enabled() for i in range(sign_btn_h.count())) if sign_btn_h.count() else False
            body_h_fail = pg_h.locator("body").inner_text()
            signed_banner_cnt = pg_h.locator("[data-testid='signoff-signed']").count()
            sp_hf = shots_dir / "V11-health-endpoint-failed-not-signed.png"
            pg_h.screenshot(path=str(sp_hf))
            r.artifacts.append(sp_hf)
            r.check("健康/入口失败时 UI 如实呈现未成功状态且不开放业务签验、不误显示已签验横幅",
                    not sign_enabled_h and signed_banner_cnt == 0 and ("失败" in body_h_fail or "未" in body_h_fail or "检查" in body_h_fail),
                    {"sign_enabled": sign_enabled_h, "signed_banner": signed_banner_cnt})

            # 1) 手工输入命令恢复：在真实 KVM Guest xterm 终端手工键入启动 8080 服务并 curl 验证
            pg_pty = ctx_h.new_page()
            errs_pty = mc.attach_error_collector(pg_pty)
            mc.login_browser(pg_pty, base_url, creds["username"], creds["password"])
            # 与 motion_terminal_pty.py 已验证流程一致：?panel=terminal 切到终端面板，点「连接终端」，等 .guest-terminal 已连接且 .xterm 可见
            pg_pty.goto(f"{base_url}/projects/{pid}/sandboxes/{sb_h}?panel=terminal", wait_until="domcontentloaded")
            pg_pty.wait_for_selector(".guest-terminal", state="visible", timeout=30000)
            pg_pty.wait_for_timeout(1000)
            connect = pg_pty.locator(".guest-terminal button", has_text="连接终端")
            connect.first.wait_for(state="visible", timeout=20000)
            connect.first.click()
            pg_pty.wait_for_selector(".guest-terminal .xterm", state="visible", timeout=45000)
            pg_pty.wait_for_function(
                "() => document.querySelector('.guest-terminal [role=status]')?.innerText?.trim() === '已连接'",
                timeout=45000,
            )
            pg_pty.wait_for_timeout(1000)
            pg_pty.locator(".guest-terminal .xterm").first.click()
            pg_pty.keyboard.type("nohup python3 -m http.server 8080 --bind 0.0.0.0 >/tmp/motion_manual8080.log 2>&1 &\n", delay=8)
            pg_pty.wait_for_timeout(3000)
            pg_pty.keyboard.type("curl -s -o /dev/null -w 'MANUAL_HTTP_8080=%{http_code}\\n' http://127.0.0.1:8080/\n", delay=8)
            term_txt = ""
            t_curl_deadline = time.time() + 25
            while time.time() < t_curl_deadline:
                term_txt = pg_pty.locator(".guest-terminal .xterm").first.inner_text()
                if re.search(r"MANUAL_HTTP_8080=200\b", term_txt):
                    break
                time.sleep(1.5)
            sp_term = shots_dir / "V11-manual-pty-command-http200.png"
            pg_pty.screenshot(path=str(sp_term))
            r.artifacts.append(sp_term)
            r.check("真实 KVM xterm PTY 手工键入命令启动 8080 服务后 Guest 内 curl 实测返回 HTTP 200（MANUAL_HTTP_8080=200）",
                    bool(re.search(r"MANUAL_HTTP_8080=200\b", term_txt)), term_txt[-700:])
            close_btn = pg_pty.locator(".guest-terminal button", has_text="关闭会话")
            if close_btn.count() and close_btn.first.is_visible():
                try:
                    close_btn.first.click(timeout=5000)
                    pg_pty.wait_for_timeout(800)
                except Exception:  # noqa: BLE001
                    pass
            pg_pty.close()

            # 2) 回到任务工作区，优先通过 UI 按钮触发「重新执行检查」（retry-check），再触发「重新探测入口」（retry-endpoint）
            pg_h.bring_to_front()
            pg_h.goto(f"{base_url}/projects/{pid}/validation/{tid_h}", wait_until="domcontentloaded")
            pg_h.wait_for_selector('[data-testid="ws-primary-cta"]', state="visible", timeout=30000)
            pg_h.wait_for_timeout(1500)

            chk_clicked = False
            chk_btns: list[str] = []
            chk_job_id = None
            chk_action_body: dict = {}
            # 先确保按钮可定位（若未找到则不开 expect_response 以免超时）
            vis_now = page_button_texts(pg_h)
            has_chk_btn = any(re.search(r"重新执行检查|重新检查|重新运行检查", t) for t in vis_now) or menu_has_button(pg_h, r"重新执行检查|重新检查|重新运行检查")
            if has_chk_btn:
                try:
                    with pg_h.expect_response(lambda r: "/actions" in r.url and r.request.method == "POST", timeout=45000) as chk_resp_info:
                        chk_clicked, chk_btns = click_ws_button_fuzzy(pg_h, r"重新执行检查|重新检查|重新运行检查")
                    try:
                        chk_action_body = chk_resp_info.value.json() or {}
                        chk_job_id = chk_action_body.get("job_id")
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as exc:  # noqa: BLE001
                    chk_action_body.setdefault("expect_error", str(exc)[:200])
            else:
                chk_clicked, chk_btns = False, vis_now
            r.check("健康失败恢复动作「重新执行检查」在 UI 可直接触发（不重复安装部署）",
                    chk_clicked and bool(chk_action_body.get("job_id")), {"visible_buttons": chk_btns, "action_body": chk_action_body})

            if chk_job_id:
                j_deadline = time.time() + 360
                while time.time() < j_deadline:
                    j_row = api.get(f"/projects/{pid}/jobs/{chk_job_id}")
                    if j_row.get("status") in TERMINAL_JOB_STATUSES:
                        break
                    time.sleep(3)
            time.sleep(3)
            ws_chk = api.get(f"/projects/{pid}/validation-tasks/{tid_h}/workspace")
            deadline = time.time() + 180
            while time.time() < deadline and stages_map(ws_chk).get("checks") in ("RUNNING", "PENDING", "QUEUED"):
                time.sleep(3)
                ws_chk = api.get(f"/projects/{pid}/validation-tasks/{tid_h}/workspace")
            stg_after_chk = stages_map(ws_chk)
            r.check("UI 触发重新执行检查后，Guest 内 8080 服务健康检查真实迁移为 SUCCEEDED", stg_after_chk.get("checks") == "SUCCEEDED", stg_after_chk)
            allowed_after_chk = set((ws_chk.get("state") or {}).get("allowed_actions") or [])
            r.check("健康检查复检通过后后端按契约开放「重新探测入口 retry-endpoint」恢复动作",
                    ("retry-endpoint" in allowed_after_chk) or stg_after_chk.get("endpoints") == "SUCCEEDED",
                    {"allowed_actions": sorted(allowed_after_chk), "stages": stg_after_chk, "aggregate_state": (ws_chk.get("state") or {}).get("aggregate_state")})

            pg_h.reload(wait_until="domcontentloaded")
            pg_h.wait_for_selector('[data-testid="ws-primary-cta"]', state="visible", timeout=30000)
            pg_h.wait_for_timeout(1500)
            ep_action_body: dict = {}
            ep_clicked = False
            ep_btns = page_button_texts(pg_h)
            if any(re.search(r"重新探测入口", t) for t in ep_btns) or menu_has_button(pg_h, r"重新探测入口"):
                try:
                    with pg_h.expect_response(lambda r: "/actions" in r.url and r.request.method == "POST", timeout=60000) as ep_resp_info:
                        ep_clicked, ep_btns = click_ws_button_fuzzy(pg_h, r"重新探测入口")
                    try:
                        ep_action_body = ep_resp_info.value.json() or {}
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as exc:  # noqa: BLE001
                    ep_action_body["expect_error"] = str(exc)[:200]
            r.check("入口恢复动作「重新探测入口」在 UI 可直接触发并返回服务端探测结果",
                    ep_clicked and (ep_action_body.get("endpoint_stage") is not None or bool(ep_action_body)), {"visible_buttons": ep_btns, "endpoint_stage": ep_action_body.get("endpoint_stage")})
            deadline = time.time() + 90
            ws_ep = {}
            while time.time() < deadline:
                ws_ep = api.get(f"/projects/{pid}/validation-tasks/{tid_h}/workspace")
                if stages_map(ws_ep).get("endpoints") == "SUCCEEDED":
                    break
                time.sleep(3)
            stg_after_ep = stages_map(ws_ep)
            r.check("UI 触发重新探测入口后 endpoints 阶段真实迁移为 SUCCEEDED（不重复安装）", stg_after_ep.get("endpoints") == "SUCCEEDED", stg_after_ep)

            att_h_final = ws_ep.get("attempt") or {}
            eps_resp = api.get(f"/projects/{pid}/application-endpoints", params={"attempt_id": att_h_final.get("id")})
            eps_list = eps_resp.get("items", eps_resp) if isinstance(eps_resp, dict) else eps_resp
            ep_8080 = next((e for e in eps_list if int(e.get("port") or 0) == 8080), eps_list[0] if eps_list else None)
            r.check("入口记录 probe_status 真实变为 REACHABLE", bool(ep_8080) and ep_8080.get("probe_status") == "REACHABLE", ep_8080)

            # 3) 真实固定 origin 链接访问手工启动的 Guest HTTP 服务
            if ep_8080:
                ticket = api.post(f"/projects/{pid}/application-endpoints/{ep_8080['id']}/session-ticket", {})
                launch_url = ticket.get("launch_url") or ticket.get("url")
                stable_url = ticket.get("url")
                ap_ctx = mc.new_context(browser, 1366, 820, 1.0)
                apg = ap_ctx.new_page()
                apg.goto(launch_url, wait_until="domcontentloaded", timeout=30000)
                apg.wait_for_timeout(1000)
                final_resp = apg.goto(stable_url or launch_url, wait_until="domcontentloaded", timeout=30000)
                apg.wait_for_timeout(1000)
                app_txt = apg.locator("body").inner_text()
                sp_app = shots_dir / "V11-manual-recovered-origin-opened.png"
                apg.screenshot(path=str(sp_app))
                r.artifacts.append(sp_app)
                r.check("通过 session-ticket 打开固定 origin 能真实访问手工 PTY 启动的 Guest 8080 HTTP 服务（HTTP 200 目录页）",
                        bool(final_resp) and final_resp.status == 200 and ("Directory listing" in app_txt or "directory listing" in app_txt.lower() or "index of" in app_txt.lower()),
                        {"status": final_resp.status if final_resp else None, "url": apg.url, "body_excerpt": app_txt[:240]})
                ap_ctx.close()

            pg_h.goto(f"{base_url}/projects/{pid}/validation/{tid_h}", wait_until="domcontentloaded")
            pg_h.wait_for_timeout(3500)
            body_rec = pg_h.locator("body").inner_text()
            busy_rec = pg_h.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
            sp_rec = shots_dir / "V11-health-recovered-workspace-ui.png"
            pg_h.screenshot(path=str(sp_rec))
            r.artifacts.append(sp_rec)
            r.check("恢复后工作区 UI 同步显示健康/入口成功且无失败卡片/无忙碌旋转，浏览器全程无未捕获 JS 异常",
                    pg_h.locator('[data-testid="ws-failure-card"]').count() == 0 and busy_rec == 0 and len(errs_h) == 0 and len(errs_pty) == 0,
                    {"busy": busy_rec, "fail_cards": pg_h.locator('[data-testid="ws-failure-card"]').count(), "errs": errs_h + errs_pty, "body_len": len(body_rec)})
            ctx_h.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        r.check("健康/入口失败与恢复子场景执行无未捕获异常", False, f"{type(exc).__name__}: {str(exc)[:300]}")
        r.details.setdefault("sub_exceptions", []).append({"phase": "health_endpoint", "trace": traceback.format_exc()[-1800:]})

    r.details["task_ids_all"] = sorted({int(x) for x in ((r.details.get("task_ids") or []) + [tid_h if "tid_h" in locals() else 0]) if x})
    r.details["duration_ms_supplemental_total"] = round((time.monotonic() - t_start) * 1000, 1)
    r.cleanup_info["sandboxes_cleanup"] = "由后续统一 cleanup 删除并核验 virsh 域数=0、active_sandboxes=0、active_preview=0、active_jobs=0"
    r.details["supplemental_finished_at"] = mc.utcnow_iso()
    return r


def run_orchestrated_task_checked(api, pid: int, *, title: str, draft: dict) -> dict:
    from v4_e2e_helpers import run_orchestrated_task

    return run_orchestrated_task(api, pid, title=title, draft=draft, timeout_s=1800.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stages", required=True, help="逗号分隔：v09,v11（可选末尾 cleanup 执行总清理）")
    ap.add_argument("--out-dir", default=OUT_DEFAULT)
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    (out_dir / "results").mkdir(parents=True, exist_ok=True)
    creds = mc.load_admin_creds()
    base_url = args.base_url.rstrip("/")
    stages = [s.strip().lower() for s in args.stages.split(",") if s.strip()]
    any_fail = False

    for st in stages:
        if st == "cleanup":
            cl = cleanup_all(creds, out_dir, include_ref_sandbox=False)
            print(f"[supp cleanup] ok={cl.get('ok')} final={json.dumps({k: v for k, v in cl['final'].items() if k != 'virsh_raw'}, ensure_ascii=False)} scan_errors={cl.get('scan_errors')}", flush=True)
            continue
        t0 = time.monotonic()
        started_iso = mc.utcnow_iso()
        if st == "v09":
            r = v09_supplemental(creds, base_url, out_dir)
            # 覆盖前保留旧 V09 结果文件副本到 artifacts/motion/perf-opt-archived 之外的独立审计归档目录
            v09_res_p = out_dir / "results" / "V09.json"
            if v09_res_p.is_file():
                arch_dir = mc.ROOT / "artifacts" / "motion" / "audit-archived-pre-supp"
                arch_dir.mkdir(parents=True, exist_ok=True)
                (arch_dir / f"V09-before-supp-{int(time.time())}.json").write_text(v09_res_p.read_text(encoding="utf-8"), encoding="utf-8")
            d = r.to_dict()
            d["duration_ms"] = round((time.monotonic() - t0) * 1000, 1)
            v09_res_p.write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            # V09 的独立 manifest 已在 v09_supplemental 内按 BLOCKED/FAIL 规则生成；此处再输出与 V09.json 绑定的结果索引
            print(f"[supp] V09 -> status={d['status']} sub_assertions={d['passed_count']}/{d['total_assertions']} mode={d['mode']}", flush=True)
            if d["status"] == "FAIL":
                any_fail = True
        elif st == "v11":
            r = v11_supplemental(creds, base_url, out_dir)
            v11_res_p = out_dir / "results" / "V11.json"
            if v11_res_p.is_file():
                arch_dir = mc.ROOT / "artifacts" / "motion" / "audit-archived-pre-supp"
                arch_dir.mkdir(parents=True, exist_ok=True)
                (arch_dir / f"V11-before-supp-{int(time.time())}.json").write_text(v11_res_p.read_text(encoding="utf-8"), encoding="utf-8")
            d = r.to_dict()
            d["duration_ms"] = round((time.monotonic() - t0) * 1000, 1)
            v11_res_p.write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            m_dir = out_dir / "V11-supplemental-real-kvm"
            m_dir.mkdir(parents=True, exist_ok=True)
            all_arts = [p for p in r.artifacts if p.is_file()] + [v11_res_p]
            mc.emit_manifest(
                m_dir, "motion-v11-full-real-kvm-suite", mode="REAL_KVM", status=d["status"],
                command=["python", "scripts/e2e/motion_supplemental_real.py", "--stages", "v11"],
                artifacts=all_arts, scenario_ids=["V11"], fixture_paths=[Path(__file__).resolve()],
                started_iso=started_iso, finished_iso=mc.utcnow_iso(), duration_ms=d["duration_ms"],
                extra={"results_status": {"V11": d["status"]}, "sub_scenarios": ["部署失败 exit=7", "取消 CANCELLED", "命令超时 timeout_seconds=20", "UI 新建尝试干净重放", "修复命令新建尝试 SUCCEEDED 无旧回调覆盖", "健康/入口失败与重检/重探测恢复", "手工 PTY 启动服务与真实 origin 访问"]},
                failure_reason=None if d["status"] == "PASS" else json.dumps(d["failed_assertions"], ensure_ascii=False),
                cleanup={"performed": False, "note": "沙箱清理由紧随的 cleanup 阶段统一执行并出具 virsh/活动资源归零报告"},
                task_ids=["MOTION-V11", "MOTION-C07", "MOTION-E04"],
            )
            print(f"[supp] V11 -> status={d['status']} assertions={d['passed_count']}/{d['total_assertions']} failed={d['failed_assertions']}", flush=True)
            if d["status"] == "FAIL":
                any_fail = True

    if any_fail:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
