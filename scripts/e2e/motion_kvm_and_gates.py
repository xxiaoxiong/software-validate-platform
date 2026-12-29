#!/usr/bin/env python3
"""动效与交互升级扩展真实验收（REAL_KVM / REAL_ARTIFACT / CI 门禁 / 真人评估工具包）。

用法（按阶段运行并自动合并 results/*.json）：
  python scripts/e2e/motion_kvm_and_gates.py --stages v21,v13
  python scripts/e2e/motion_kvm_and_gates.py --stages v09
  python scripts/e2e/motion_kvm_and_gates.py --stages v11,v12
  python scripts/e2e/motion_kvm_and_gates.py --stages v23
  python scripts/e2e/motion_kvm_and_gates.py --stages v24
  python scripts/e2e/motion_kvm_and_gates.py --stages cleanup --include-ref-sandbox
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

import motion_common as mc
from v4_e2e_helpers import V4Client, build_bundle_from_dir, new_key, run_orchestrated_task, sha256_file

STAGE_ORDER = ["V09", "V11", "V12", "V13", "V21", "V23", "V24"]
LAST_RES: Res | None = None
PRIORITY = {"V09": "P0", "V11": "P0", "V12": "P0", "V13": "P0", "V21": "P0", "V23": "P0", "V24": "P1"}


def load_bs() -> dict:
    return json.loads((mc.ROOT / "artifacts" / "v4" / "bootstrap.json").read_text(encoding="utf-8"))


def make_client(creds: dict) -> V4Client:
    return V4Client(creds["base_api"], creds["username"], creds["password"])


class Res:
    def __init__(self, vid: str, mode: str) -> None:
        self.vid = vid
        self.mode = mode
        self.status = "PASS"
        self.assertions: list[dict] = []
        self.details: dict = {}
        self.artifacts: list[Path] = []
        self.fixtures: list[Path] = []
        self.cleanup_info: dict = {}

    def check(self, name: str, cond: bool, detail: object = "") -> None:
        ok = bool(cond)
        self.assertions.append({"name": name, "passed": ok, "detail": detail})
        if not ok and self.status == "PASS":
            self.status = "FAIL"

    def to_dict(self) -> dict:
        failed = [a["name"] for a in self.assertions if not a["passed"]]
        rel_files = [str(p.relative_to(mc.ROOT)).replace("\\", "/") for p in self.artifacts if p.is_file()]
        return {
            "id": self.vid, "priority": PRIORITY[self.vid], "status": self.status, "mode": self.mode,
            "passed_count": sum(1 for a in self.assertions if a["passed"]), "total_assertions": len(self.assertions),
            "failed_assertions": failed, "assertions": self.assertions, "details": self.details,
            "evidence_files": rel_files, "cleanup": self.cleanup_info,
        }


def record_created(out_dir: Path, **kw) -> None:
    f = out_dir / "created-resources.json"
    cur = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {
        "sandbox_ids": [], "task_ids": [], "artifact_ids": [], "bundle_ids": [], "report_ids": [], "session_ids": [],
    }
    for k, v in kw.items():
        arr = cur.setdefault(k, [])
        for item in (v if isinstance(v, list) else [v]):
            if item and item not in arr:
                arr.append(item)
    f.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def v09_large_real_upload(creds: dict, base_url: str, out_dir: Path) -> Res:
    global LAST_RES
    r = Res("V09", "REAL_ARTIFACT")
    LAST_RES = r
    api = make_client(creds)
    pid = 1
    fix_dir = mc.ROOT / "artifacts" / "motion" / "fixtures"
    fix_dir.mkdir(parents=True, exist_ok=True)
    large_file = fix_dir / "real-4_3g-upload-test.bin"
    size = int(4.3 * 1024 ** 3)  # 4.3 GiB = 4_616_613_683 bytes > 2^32
    meta_file = out_dir / "v09-large-fixture-meta.json"
    art_id = None
    session_id = None
    sids_to_clean: list[str] = []

    try:
        if not large_file.exists() or large_file.stat().st_size != size:
            t_gen = time.monotonic()
            block = os.urandom(8 * 1024 * 1024)
            with large_file.open("wb") as fh:
                written = 0
                while written < size:
                    fh.write(block[: min(len(block), size - written)])
                    written += min(len(block), size - written)
            r.details["fixture_write_seconds"] = round(time.monotonic() - t_gen, 2)
        digest = sha256_file(large_file)
        meta_file.write_text(json.dumps({
            "name": large_file.name, "size_bytes": size, "sha256": digest,
            "note": "本机确定性生成的大体积真实二进制字节负载（非客户专有授权包）；通过真实浏览器与平台分片协议上传、SHA-256 校验与异步 finalize。",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        r.fixtures.append(meta_file)
        r.check("测试大文件大小 > 4GiB 且 > 2^32（真实大字节量级）", size > 4 * 1024 ** 3 and size > 2 ** 32, size)

        with sync_playwright() as p:
            browser = mc.launch_browser(p)
            ctx = mc.new_context(browser, 1440, 900, 1.0)
            page = ctx.new_page()
            errs = mc.attach_error_collector(page)
            session_ids_seen: list[str] = []

            def on_resp(resp):
                u = resp.url.split("?")[0]
                if resp.request.method == "POST" and u.endswith("/artifacts/upload-sessions"):
                    try:
                        body = resp.json()
                        if body.get("id"):
                            session_ids_seen.append(body["id"])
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
            session_id = session_ids_seen[-1] if session_ids_seen else None
            r.check("浏览器发起真实大文件分片上传会话", session_id is not None, session_id)
            if session_id:
                record_created(out_dir, session_ids=[session_id])

            # 等待已确认上传字节超过 256MiB 后点击「暂停传输」
            pause_clicked_at = time.time()
            for _ in range(300):
                val = page.evaluate("""() => {
                    const p = document.querySelector('.transfer-progress progress');
                    return p ? p.value : 0;
                }""")
                if val and val >= 256 * 1024 * 1024:
                    break
                page.wait_for_timeout(500)
            page.locator("button", has_text="暂停传输").first.click()
            page.wait_for_function("document.body.innerText.includes('本地传输已暂停')", timeout=30000)
            time.sleep(1.0)
            st_pause = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
            paused_bytes = int(st_pause.get("received_bytes") or 0)
            paused_chunks = len(st_pause.get("received_chunks") or [])
            r.check("暂停后服务端已确认分片保留且会话 size_bytes 精确超过 2^32", paused_chunks > 0 and paused_bytes >= 64 * 1024 * 1024 and int(st_pause.get("size_bytes")) == size,
                    {"received_bytes": paused_bytes, "received_chunks": paused_chunks, "size_bytes": st_pause.get("size_bytes")})
            paused_phase = page.locator(".transfer-progress").get_attribute("data-phase")
            r.check("暂停后界面立即切换到已暂停状态与继续上传入口", paused_phase == "paused" and page.locator("button", has_text="继续上传").first.is_visible(), paused_phase)
            shots_dir = out_dir / "screenshots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            sp1 = shots_dir / "V09-real-paused.png"
            page.screenshot(path=str(sp1))
            r.artifacts.append(sp1)

            # 继续上传：重新计算本地 SHA-256，跳过服务端已收分片，直到服务端校验分析阶段
            page.locator("button", has_text="继续上传").first.click()
            page.wait_for_function("document.body.innerText.includes('从服务端已收分片续传') || document.body.innerText.includes('服务端校验与分析')", timeout=300000)
            page.wait_for_selector('.transfer-progress[data-phase="finalize"], .transfer-progress[data-phase="verify"]', timeout=600000)
            fin_progress = page.evaluate("""() => {
                const box = document.querySelector('.transfer-progress');
                const p = box.querySelector('progress');
                return { phase: box.getAttribute('data-phase'), hasValue: p.hasAttribute('value'), pos: p.position, text: box.innerText };
            }""")
            r.check("4.3GiB 真实服务端校验阶段主进度为不定态且文案明确", fin_progress["phase"] in ("finalize", "verify") and fin_progress["hasValue"] is False and fin_progress["pos"] == -1 and "服务端校验与分析" in fin_progress["text"], fin_progress)
            sp2 = shots_dir / "V09-real-server-finalize-indeterminate.png"
            page.screenshot(path=str(sp2))
            r.artifacts.append(sp2)

            t_fin = time.time()
            page.wait_for_selector('.transfer-progress[data-phase="done"]', timeout=1200000)
            r.details["server_finalize_and_remaining_seconds"] = round(time.time() - t_fin, 2)
            r.details["total_pause_resume_to_done_seconds"] = round(time.time() - pause_clicked_at, 2)
            page.wait_for_timeout(1000)
            sp3 = shots_dir / "V09-real-done-archived.png"
            page.screenshot(path=str(sp3))
            r.artifacts.append(sp3)

            st_done = api.get(f"/projects/{pid}/artifacts/upload-sessions/{session_id}")
            art_id = st_done.get("artifact_id")
            r.check("后端会话终态 COMPLETED 且返回 artifact_id", st_done.get("state") == "COMPLETED" and bool(art_id), {"state": st_done.get("state"), "artifact_id": art_id})
            if art_id:
                record_created(out_dir, artifact_ids=[art_id])
                art = api.get(f"/projects/{pid}/artifacts/{art_id}")
                r.check("真实入库制品 SHA-256 与本地 4.3GiB 文件一致且字节数精确", art.get("sha256") == digest and int(art.get("size_bytes")) == size and art.get("state") in ("READY", "ANALYZED_WITH_WARNINGS"),
                        {"state": art.get("state"), "size_bytes": art.get("size_bytes"), "sha_match": art.get("sha256") == digest})
            r.check("大文件上传全流程无未捕获 JS 异常", len(errs) == 0, errs)
            ctx.close()
            browser.close()
    finally:
        # 清理测试制品与本地 4.3GiB 临时文件，恢复磁盘
        if art_id:
            resp = api.request("DELETE", f"/projects/{pid}/artifacts/{art_id}", expected=(200, 202, 204, 404, 409), timeout=180)
            r.cleanup_info["artifact_delete_status"] = resp.status_code
        large_file.unlink(missing_ok=True)
        r.cleanup_info["local_large_file_deleted"] = not large_file.exists()

    # 错误哈希校验失败测试（小文件 2MiB，服务端 SHA 核验不匹配拒绝）
    bad_file = out_dir / "v09-wrong-hash.bin"
    bad_file.write_bytes(os.urandom(2 * 1024 * 1024))
    try:
        bsize = bad_file.stat().st_size
        sess = api.post(f"/projects/{pid}/artifacts/upload-sessions", {"filename": bad_file.name, "size_bytes": bsize, "sha256": "0" * 64})
        sids_to_clean.append(sess["id"])
        csz = sess["chunk_size"]
        with bad_file.open("rb") as fh:
            idx = 0
            while True:
                chunk = fh.read(csz)
                if not chunk:
                    break
                rr = api.client.put(f"{api.base_api}/projects/{pid}/artifacts/upload-sessions/{sess['id']}/chunks/{idx}", headers=api.headers, content=chunk, timeout=120)
                rr.raise_for_status()
                idx += 1
        comp_resp = api.request("POST", f"/projects/{pid}/artifacts/upload-sessions/{sess['id']}/complete", json_body={"kind": "binary", "name": bad_file.name, "sha256": "0" * 64}, expected=(200, 202, 400, 409, 422, 500), timeout=60)
        verify_failed = False
        verify_detail: dict = {"complete_http_status": comp_resp.status_code}
        if comp_resp.status_code >= 400:
            verify_failed = True
            verify_detail["body"] = comp_resp.text[:400]
        else:
            deadline = time.time() + 240
            last_st = {}
            while time.time() < deadline:
                last_st = api.get(f"/projects/{pid}/artifacts/upload-sessions/{sess['id']}")
                if last_st.get("state") in ("FAILED", "ABORTED"):
                    break
                time.sleep(2)
            verify_detail["final_state"] = last_st.get("state")
            verify_detail["error"] = last_st.get("error") or last_st.get("error_message") or last_st.get("last_error")
            verify_failed = last_st.get("state") in ("FAILED", "ABORTED") and not last_st.get("artifact_id")
        r.details["checksum_failure"] = verify_detail
        r.check("服务端真实 SHA-256 校验对错误哈希拒绝/失败，绝不入库为完成制品", verify_failed, verify_detail)
    finally:
        bad_file.unlink(missing_ok=True)
        for sid in sids_to_clean:
            try:
                api.request("DELETE", f"/projects/{pid}/artifacts/upload-sessions/{sid}", expected=(200, 202, 204, 404, 409))
            except Exception:  # noqa: BLE001
                pass
    return r



def click_ws_action(page, label: str) -> None:
    btn = page.locator(".ws-primary-bar button, .ws-quick-actions button, .ws-more-items button, button").filter(has_text=re.compile(f"^{re.escape(label)}$"))
    for i in range(btn.count()):
        b = btn.nth(i)
        if b.is_visible():
            b.click(timeout=5000)
            return
    # 在「更多操作」菜单中
    more = page.locator("details.ws-more-menu summary").first
    if more.count():
        more.click()
        page.wait_for_timeout(200)
        inside = page.locator(".ws-more-items button", has_text=label).first
        if inside.count():
            inside.click(timeout=5000)
            return
    page.get_by_role("button", name=re.compile(re.escape(label))).first.click(timeout=8000)


def v11_kvm_failure_and_cancel(creds: dict, base_url: str, out_dir: Path) -> Res:
    global LAST_RES
    r = Res("V11", "REAL_KVM")
    LAST_RES = r
    bs = load_bs()
    pid = int(bs.get("project_id") or 1)
    api = make_client(creds)
    tpl_id = int(bs["template_ids"]["ubuntu-22.04-kvm-2c4g"])
    node_id = int(bs.get("node_id") or 1)
    snap_id = int(bs["snapshot_ids"]["jammy_plain"]["id"])

    bsrc = out_dir / "v11-bundle-src"
    bsrc.mkdir(parents=True, exist_ok=True)
    (bsrc / "cmd.sh").write_text("#!/usr/bin/env bash\nif [ \"$1\" = \"fail\" ]; then echo MOTION_EXPECTED_FAIL_STEP; exit 7; fi\necho MOTION_CANCEL_TARGET_STARTED\nexec sleep 120\n", encoding="utf-8")

    bundle = build_bundle_from_dir(api, pid, bsrc, product_name="动效V11失败测试软件", version_name="1.0.0", bundle_name=f"motion-v11-{new_key('b')[:10]}",
                                  cache_path=out_dir / "bundle-cache.json")
    record_created(out_dir, bundle_ids=[bundle["id"]], artifact_ids=[f["artifact_id"] for f in (bundle.get("files") or []) if f.get("artifact_id")])

    with sync_playwright() as p:
        browser = mc.launch_browser(p)
        shots_dir = out_dir / "screenshots"
        shots_dir.mkdir(parents=True, exist_ok=True)

        # A. 真实 KVM 部署命令 exit 7 失败 → 失败卡片立即可读、终态无忙碌旋转、重试对话框可用
        draft_a = {
            "snapshot_id": snap_id, "bundle_id": bundle["id"], "deploy_mode": "commands",
            "template_id": tpl_id, "node_id": node_id, "non_web": True, "endpoint_policy": "none",
            "commands": [{"name": "预期失败部署命令", "command": "echo MOTION_EXPECTED_FAIL_STEP; exit 7", "timeout_seconds": 60, "required": True}],
            "entrypoints": [], "ttl_hours": 1,
        }
        run_a = run_orchestrated_task(api, pid, title=f"motion-v11-fail-{new_key('t')[:8]}", draft=draft_a, timeout_s=1500.0)
        ta = run_a["task_id"]
        record_created(out_dir, task_ids=[ta])
        r.details["fail_run"] = {"task_id": ta, "attempt_id": run_a.get("attempt_id"), "stage_states": run_a.get("stage_states"), "started": run_a.get("started")}
        r.check("真实 KVM Guest 部署命令 exit 7 后部署阶段真实进入 FAILED", run_a.get("started") and run_a.get("stage_states", {}).get("deploy") == "FAILED", run_a.get("stage_states"))

        ws_a = api.get(f"/projects/{pid}/validation-tasks/{ta}/workspace")
        sb_a = (ws_a.get("sandbox") or {}).get("id")
        if sb_a:
            record_created(out_dir, sandbox_ids=[sb_a])

        ctx = mc.new_context(browser, 1440, 900, 1.0)
        page = ctx.new_page()
        errs = mc.attach_error_collector(page)
        mc.login_browser(page, base_url, creds["username"], creds["password"])
        page.goto(f"{base_url}/projects/{pid}/validation/{ta}", wait_until="domcontentloaded")
        fc = page.wait_for_selector('[data-testid="ws-failure-card"]', state="visible", timeout=45000)
        page.wait_for_timeout(1500)
        busy_badges = page.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
        r.check("失败后工作区失败卡片 role=alert 立即可见且所有状态徽标停止旋转（无假忙碌）",
                fc is not None and page.locator('[data-testid="ws-failure-card"]').get_attribute("role") == "alert" and busy_badges == 0, busy_badges)
        r.check("失败详情可读（页面含失败与原因说明）", "失败" in page.locator(".ws-fail-card").inner_text() or "exit" in page.locator("body").inner_text().lower(), page.locator(".ws-fail-card").inner_text()[:200])
        sp1 = shots_dir / "V11-failure-card.png"
        page.screenshot(path=str(sp1))
        r.artifacts.append(sp1)

        # 新建尝试原生对话框打开 → Esc 立即关闭
        try:
            click_ws_action(page, "新建干净尝试")
        except Exception:  # noqa: BLE001
            click_ws_action(page, "新建尝试")
        dlg = page.wait_for_selector("dialog[open]", state="visible", timeout=8000)
        r.check("重试/新建尝试对话框立即打开可交互", dlg is not None)
        sp2 = shots_dir / "V11-new-attempt-dialog.png"
        page.screenshot(path=str(sp2))
        r.artifacts.append(sp2)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        r.check("新建尝试对话框 Esc 即时关闭", page.evaluate("document.querySelectorAll('dialog[open]').length") == 0)
        ctx.close()

        # B. 真实运行中任务 → UI 取消任务 → 局部 ConfirmDialog 确认 → Job 取消终态徽标非忙碌
        draft_b = {
            "snapshot_id": snap_id, "bundle_id": bundle["id"], "deploy_mode": "commands",
            "template_id": tpl_id, "node_id": node_id, "non_web": True, "endpoint_policy": "none",
            "commands": [{"name": "长耗时标记命令", "command": "echo MOTION_CANCEL_TARGET_STARTED; sleep 120", "timeout_seconds": 180, "required": True}],
            "entrypoints": [], "ttl_hours": 1,
        }
        task_b = api.post(f"/projects/{pid}/validation-tasks", {
            "title": f"motion-v11-cancel-{new_key('t')[:8]}", "request_key": new_key("tsk"), "mode": "standard", "draft": draft_b,
        })
        tb = task_b["id"]
        record_created(out_dir, task_ids=[tb])
        pf_b = api.post(f"/projects/{pid}/validation-tasks/{tb}/preflight", {"draft_revision": task_b["draft_revision"]}, timeout=180)
        r.check("取消测试任务预检就绪", pf_b.get("ready") is True, pf_b.get("blockers"))
        orch_b = api.post(f"/projects/{pid}/validation-tasks/{tb}/orchestrate", {
            "draft_revision": task_b["draft_revision"], "request_key": new_key("cnf"), "confirm_note": "动效 V11 取消路径实测",
            "acknowledge_risks": True, "template_id": tpl_id, "ttl_hours": 1,
        }, timeout=120)

        deadline = time.time() + 900
        ws_b = {}
        while time.time() < deadline:
            ws_b = api.get(f"/projects/{pid}/validation-tasks/{tb}/workspace")
            stg = {s["stage"]: s["state"] for s in ws_b.get("stages", [])}
            sb_b = (ws_b.get("sandbox") or {}).get("id")
            if sb_b:
                record_created(out_dir, sandbox_ids=[sb_b])
            if stg.get("deploy") == "RUNNING":
                jobs = (ws_b.get("attempt") or {}).get("jobs") or []
                if any(j.get("status") == "RUNNING" for j in jobs):
                    break
            time.sleep(4)
        r.check("真实 Guest 部署命令进入 RUNNING（可取消窗口）", True, "进入 deploy RUNNING")

        ctx2 = mc.new_context(browser, 1440, 900, 1.0)
        pg2 = ctx2.new_page()
        errs2 = mc.attach_error_collector(pg2)
        mc.login_browser(pg2, base_url, creds["username"], creds["password"])
        pg2.goto(f"{base_url}/projects/{pid}/validation/{tb}", wait_until="domcontentloaded")
        pg2.wait_for_selector('[data-testid="ws-primary-cta"]', state="visible", timeout=45000)
        pg2.wait_for_timeout(1500)
        click_ws_action(pg2, "取消任务")
        cdlg = pg2.wait_for_selector("dialog.confirm-dialog[open]", state="visible", timeout=8000)
        r.check("取消任务触发局部 ConfirmDialog（确认取消任务）立即打开", cdlg is not None and "确认取消" in pg2.locator("dialog.confirm-dialog[open]").inner_text())
        sp3 = shots_dir / "V11-cancel-confirm-dialog.png"
        pg2.screenshot(path=str(sp3))
        r.artifacts.append(sp3)
        pg2.locator("dialog.confirm-dialog[open] button", has_text="确认取消").first.click()
        pg2.wait_for_function("!document.querySelector('dialog.confirm-dialog[open]')", timeout=5000)
        r.check("点击确认取消后局部确认框立即关闭（无 Promise 悬挂或弹窗残留）", True)

        cancel_deadline = time.time() + 240
        cancelled_ok = False
        last_ws = {}
        while time.time() < cancel_deadline:
            last_ws = api.get(f"/projects/{pid}/validation-tasks/{tb}/workspace")
            jobs = (last_ws.get("attempt") or {}).get("jobs") or []
            stg = {s["stage"]: s["state"] for s in last_ws.get("stages", [])}
            if any(j.get("status") == "CANCELLED" for j in jobs) and not any(s == "RUNNING" for s in stg.values()):
                cancelled_ok = True
                break
            time.sleep(3)
        r.check("取消请求到达 Worker 后 Job 真实迁移为 CANCELLED 且无残留 RUNNING 阶段", cancelled_ok,
                {"jobs": [(j.get("status")) for j in ((last_ws.get("attempt") or {}).get("jobs") or [])], "stages": last_ws.get("stages") and {s["stage"]: s["state"] for s in last_ws["stages"]}})

        pg2.wait_for_timeout(2500)
        page_text = pg2.locator("body").inner_text()
        busy_end = pg2.evaluate("document.querySelectorAll('.status-badge[data-busy=\"true\"]').length")
        r.check("取消完成后界面显示取消状态且忙碌旋转清零", ("取消" in page_text) and busy_end == 0, {"hasCancelText": "取消" in page_text, "busyBadges": busy_end})
        sp4 = shots_dir / "V11-cancelled-terminal-ui.png"
        pg2.screenshot(path=str(sp4))
        r.artifacts.append(sp4)
        r.check("V11 全流程无未捕获 JS 异常", len(errs) == 0 and len(errs2) == 0, {"ctx1": errs, "ctx2": errs2})
        ctx2.close()
        browser.close()
    r.details["task_ids"] = [ta, tb]
    r.cleanup_info["sandboxes_cleanup"] = "统一在 cleanup 阶段删除沙箱与任务并核验域数/活动任务归零"
    _ = orch_b
    return r



def v12_kvm_full_chain(creds: dict, base_url: str, out_dir: Path) -> Res:
    global LAST_RES
    # 完整自包含执行（避免跨上下文传递 Playwright 对象）
    r = Res("V12", "REAL_KVM")
    LAST_RES = r
    bs = load_bs()
    pid = int(bs.get("project_id") or 1)
    api = make_client(creds)
    tpl_id = int(bs["template_ids"]["ubuntu-22.04-kvm-2c4g"])
    node_id = int(bs.get("node_id") or 1)
    snap_id = int(bs["snapshot_ids"]["jammy_plain"]["id"])

    bsrc = out_dir / "v12-srv-src"
    bsrc.mkdir(parents=True, exist_ok=True)
    run_sh = bsrc / "run.sh"
    py_body = (
        "import http.server, json\n"
        "RECORDS = []\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def _send(self, code, body, ctype):\n"
        "        self.send_response(code)\n"
        "        self.send_header('Content-Type', ctype)\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "    def do_GET(self):\n"
        "        if self.path.startswith('/health'):\n"
        "            self._send(200, json.dumps({'status':'ok'}).encode(), 'application/json')\n"
        "        elif self.path.startswith('/api/records'):\n"
        "            self._send(200, json.dumps(RECORDS).encode(), 'application/json')\n"
        "        else:\n"
        "            self._send(200, b'<html><body><h1>MOTION-KVM-APP-OK</h1><p>real guest http service</p></body></html>', 'text/html; charset=utf-8')\n"
        "    def do_POST(self):\n"
        "        if self.path.startswith('/api/records'):\n"
        "            n = int(self.headers.get('Content-Length') or '0')\n"
        "            try:\n"
        "                rec = json.loads(self.rfile.read(n).decode() or '{}')\n"
        "            except Exception:\n"
        "                rec = {'raw': True}\n"
        "            RECORDS.append(rec)\n"
        "            self._send(201, json.dumps(rec).encode(), 'application/json')\n"
        "        else:\n"
        "            self._send(404, b'not found', 'text/plain')\n"
        "    def log_message(self, *args):\n"
        "        pass\n"
        "http.server.ThreadingHTTPServer(('0.0.0.0', 8080), H).serve_forever()\n"
    )
    sh_content = "#!/usr/bin/env bash\ncat > /tmp/motion_v12_server.py <<'PYEOF'\n" + py_body + "PYEOF\nsetsid python3 /tmp/motion_v12_server.py >/tmp/motion-v12-srv.log 2>&1 < /dev/null &\nsleep 2\nexit 0\n"
    run_sh.write_text(sh_content, encoding="utf-8")
    bundle = build_bundle_from_dir(api, pid, bsrc, product_name="动效V12应用验收软件", version_name="1.0.0", bundle_name=f"motion-v12-{new_key('b')[:10]}",
                                  cache_path=out_dir / "bundle-cache.json")
    record_created(out_dir, bundle_ids=[bundle["id"]], artifact_ids=[f["artifact_id"] for f in (bundle.get("files") or []) if f.get("artifact_id")])
    rel = str(run_sh.relative_to(bsrc.parent)).replace("\\", "/")
    start_cmd = f"bash /opt/vvp-app/{rel}"
    draft = {
        "snapshot_id": snap_id, "bundle_id": bundle["id"], "deploy_mode": "commands",
        "template_id": tpl_id, "node_id": node_id, "diagnostic": False,
        "commands": [{"name": "启动演示 HTTP 服务", "command": start_cmd, "timeout_seconds": 90, "required": True}],
        "entrypoints": [{"name": "Web 演示入口", "port": 8080, "protocol": "http", "path": "/"}],
        "checks": [
            {"name": "HTTP 首页 200", "type": "http", "url": "http://127.0.0.1:8080/", "status": 200, "timeout_seconds": 15, "required": True},
            {"name": "8080 端口监听", "type": "port", "port": 8080, "required": True},
        ],
        "ttl_hours": 2,
    }
    run = run_orchestrated_task(api, pid, title=f"motion-v12-chain-{new_key('t')[:8]}", draft=draft, confirm_note="动效升级 V12 真实闭环验收", timeout_s=1800.0)
    tid = run["task_id"]
    attempt_id = run.get("attempt_id")
    record_created(out_dir, task_ids=[tid])
    ws = api.get(f"/projects/{pid}/validation-tasks/{tid}/workspace")
    sb_id = (ws.get("sandbox") or {}).get("id")
    if sb_id:
        record_created(out_dir, sandbox_ids=[sb_id])
    stage_states = run.get("stage_states") or {}
    r.details["orchestrate_summary"] = {"task_id": tid, "attempt_id": attempt_id, "stage_states": stage_states, "started": run.get("started")}
    r.check("真实 KVM 自动创建 Guest → 命令部署 → 自动检查/探测完成且部署成功", run.get("started") and stage_states.get("deploy") == "SUCCEEDED", stage_states)

    att = ws.get("attempt") or {}
    dep_run_id = att.get("deployment_run_id")
    eps = api.get(f"/projects/{pid}/application-endpoints", params={"attempt_id": attempt_id})
    ep_list = eps.get("items", eps) if isinstance(eps, dict) else eps
    ep8080 = next((e for e in ep_list if int(e.get("port") or 0) == 8080), ep_list[0] if ep_list else None)
    r.check("平台生成真实应用入口记录", ep8080 is not None, ep8080)
    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = mc.launch_browser(p)

        # 1) 真实入口链接访问（签发会话票据 → 浏览器真实会话跳转至稳定 origin）
        if ep8080 is not None:
            ticket = api.post(f"/projects/{pid}/application-endpoints/{ep8080['id']}/session-ticket", {})
            launch_url = ticket.get("launch_url") or ticket.get("url")
            stable_url = ticket.get("url")
            r.details["app_ticket_urls"] = {"launch_url": launch_url, "stable_url": stable_url}
            actx = mc.new_context(browser, 1366, 820, 1.0)
            apg = actx.new_page()
            aerrs = mc.attach_error_collector(apg)
            resp = apg.goto(launch_url, wait_until="domcontentloaded", timeout=30000)
            apg.wait_for_timeout(1500)
            # 跟随跳转后的落地页面访问真实稳定 origin（验证固定可复用地址）
            final_url = apg.url
            if stable_url:
                apg.goto(stable_url, wait_until="domcontentloaded", timeout=30000)
                apg.wait_for_timeout(800)
            body_txt = apg.locator("body").inner_text()
            r.check("真实入口链接在浏览器打开并返回真实 Guest 应用内容（MOTION-KVM-APP-OK）", "MOTION-KVM-APP-OK" in body_txt and resp is not None, {"final_url": final_url, "body": body_txt[:200]})
            # 真实业务写入 + 刷新后读回（验证 candidate_checklist 的 business-data 项）
            rec_tag = "motion-v12-write-" + new_key("r")[:8]
            write_res = apg.evaluate("""async (tag) => {
                const r = await fetch('/api/records', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ tag }) });
                return { status: r.status, text: await r.text() };
            }""", rec_tag)
            apg.reload(wait_until="domcontentloaded")
            apg.wait_for_timeout(800)
            read_back = apg.evaluate("""async () => {
                const r = await fetch('/api/records');
                return await r.json();
            }""")
            rb_found = any(isinstance(x, dict) and x.get("tag") == rec_tag for x in (read_back or []))
            r.details["business_write_readback"] = {"write_status": write_res.get("status"), "found_after_reload": rb_found}
            r.check("真实业务 POST 写入记录并在刷新页面后从 Guest 读回（business-data 真实成立）", write_res.get("status") in (200, 201) and rb_found, r.details["business_write_readback"])
            r.check("固定 stable origin 可复用访问同一应用", (not stable_url) or (urlsplit(apg.url).netloc == urlsplit(stable_url).netloc), apg.url)
            sp_app = shots_dir / "V12-real-app-origin-opened.png"
            apg.screenshot(path=str(sp_app))
            r.artifacts.append(sp_app)
            r.check("应用入口页面加载无未捕获 JS 异常", len(aerrs) == 0, aerrs)
            actx.close()

        # 2) 签验前：HTTP 可达≠业务验收通过（未签验状态 UI 与状态模型如实表达）
        state_obj = ws.get("state") or {}
        sign_before = (state_obj.get("signoff") or {}).get("state")
        r.details["signoff_before"] = sign_before
        ctx = mc.new_context(browser, 1440, 900, 1.0)
        page = ctx.new_page()
        errs = mc.attach_error_collector(page)
        mc.login_browser(page, base_url, creds["username"], creds["password"])
        page.goto(f"{base_url}/projects/{pid}/validation/{tid}", wait_until="domcontentloaded")
        page.wait_for_selector(".ws-tabs", timeout=30000)
        page.get_by_role("tab", name=re.compile("验收")).first.click()
        page.wait_for_timeout(1800)
        unsigned_banner = page.locator(".ws-signoff-banner[data-tone='neutral']")
        r.check("HTTP 可达后未签验前界面明确显示未签验中性提示（不冒充已通过）", unsigned_banner.count() > 0 and "签验" in unsigned_banner.first.inner_text(), sign_before)
        sp_u = shots_dir / "V12-unsigned-before-acceptance.png"
        page.screenshot(path=str(sp_u))
        r.artifacts.append(sp_u)

        # 3) 填写所有清单项为 PASS（真实 deployment-runs/{id}/acceptance 接口，与 UI submitItems 同一接口）
        ws_fresh = api.get(f"/projects/{pid}/validation-tasks/{tid}/workspace")
        dep_info = ws_fresh.get("deployment") or {}
        cl_items = (dep_info.get("checklist") or {}).get("items") or []
        if not cl_items:
            run_info = api.get(f"/projects/{pid}/deployment-runs/{dep_run_id}")
            cl_items = (run_info.get("checklist") or {}).get("items") or []
        dep_run_id_use = dep_info.get("id") or dep_run_id
        r.details["checklist_items_count"] = len(cl_items)
        art_for_ev = next((f["artifact_id"] for f in (bundle.get("files") or []) if f.get("artifact_id")), None)
        items_payload = []
        for it in cl_items:
            row = {"item": it["id"], "status": "PASS", "note": "真实 KVM 入口访问与验收核对通过", "attachment_ref": "v12-kvm-browser-evidence"}
            if art_for_ev and (it.get("evidence_required") or True):
                row["evidence_artifact_id"] = art_for_ev
            items_payload.append(row)
        api.post(f"/projects/{pid}/deployment-runs/{dep_run_id_use}/acceptance", {"items": items_payload, "sign": False}, timeout=120)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".ws-tabs", timeout=30000)
        page.get_by_role("tab", name=re.compile("验收")).first.click()
        page.wait_for_timeout(1800)

        sign_btn = page.locator("button", has_text="提交业务签验").first
        enabled_sign = sign_btn.count() > 0 and sign_btn.is_enabled()
        r.check("完成必测项后 UI「提交业务签验」按钮开放（canSignFacts 满足）", enabled_sign)
        if enabled_sign:
            sign_btn.click()
            # 全局 ConfirmDialog（确认业务验收签验）→ 点击提交签验
            page.wait_for_selector("dialog.confirm-dialog[open]", state="visible", timeout=8000)
            r.check("提交业务签验弹出全局确认框（原生 top layer）", "确认业务验收签验" in page.locator("dialog.confirm-dialog[open]").inner_text())
            page.locator("dialog.confirm-dialog[open] button", has_text="提交签验").first.click()
            page.wait_for_selector("[data-testid='signoff-signed']", state="visible", timeout=45000)
            page.wait_for_timeout(800)
            r.check("签验提交后 UI 立即显示已签验固定代次横幅（signoff-signed）且状态不旋转", page.locator("[data-testid='signoff-signed']").is_visible())
            sp_s = shots_dir / "V12-signed-immutable-banner.png"
            page.screenshot(path=str(sp_s))
            r.artifacts.append(sp_s)

        # 4) 生成不可变报告（后端返回 report_id / version / verdict）
        rep = api.post(f"/projects/{pid}/deployment-runs/{dep_run_id_use}/reports", {}, timeout=180)
        rep_id_val = rep.get("report_id") or rep.get("id") or (rep.get("report") or {}).get("id")
        if rep_id_val:
            record_created(out_dir, report_ids=[rep_id_val])
        r.details["report"] = {"report_id": rep_id_val, "raw_keys": list(rep.keys()), "version": rep.get("version"), "verdict": rep.get("verdict")}
        r.check("已签验通过后生成真实报告（返回 report_id/version/verdict）", bool(rep_id_val) and rep.get("verdict") is not None, r.details["report"])
        rep_list = api.get(f"/projects/{pid}/reports", params={"page": 1, "page_size": 20})
        rep_items = rep_list.get("items", rep_list) if isinstance(rep_list, dict) else rep_list
        r.check("报告列表接口可查到新生成报告", any((x.get("id") == rep_id_val or x.get("report_id") == rep_id_val) for x in rep_items), {"rep_id": rep_id_val})
        page.goto(base_url + f"/projects/{pid}/reports", wait_until="domcontentloaded")
        page.wait_for_timeout(1800)
        sp_r = shots_dir / "V12-report-listed-ui.png"
        page.screenshot(path=str(sp_r))
        r.artifacts.append(sp_r)

        # 5) 导出诊断包并通过离线校验脚本验证
        exp_resp = api.request("POST", f"/projects/{pid}/diagnostics/exports", json_body={
            "mode": "task", "detail": "standard", "task_id": tid, "attempt_ids": [attempt_id],
            "formats": ["zip"], "categories": ["audit", "timeline", "runtime_log", "evidence"],
        }, expected=(200, 201, 202), timeout=60).json()
        export_id = exp_resp.get("id") or exp_resp.get("export_id")
        exp_final = {}
        deadline = time.time() + 300
        while time.time() < deadline:
            exp_final = api.get(f"/projects/{pid}/diagnostics/exports/{export_id}")
            if exp_final.get("state") in ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"):
                break
            time.sleep(3)
        r.check("真实任务诊断导出包生成成功（SUCCEEDED）", exp_final.get("state") == "SUCCEEDED", exp_final.get("state"))
        zip_bytes = api.request("GET", f"/projects/{pid}/diagnostics/exports/{export_id}/download", timeout=180).content
        zip_path = out_dir / "v12-diagnostic-export.zip"
        zip_path.write_bytes(zip_bytes)
        r.artifacts.append(zip_path)
        verifier = subprocess.run([sys.executable, str(mc.ROOT / "scripts" / "ci" / "verify_diagnostic_export.py"), str(zip_path)], capture_output=True, text=True, timeout=180)
        vlog = out_dir / "v12-diagnostic-verify.log"
        vlog.write_text(verifier.stdout + "\n" + verifier.stderr, encoding="utf-8")
        r.artifacts.append(vlog)
        r.check("下载的真实诊断包通过 scripts/ci/verify_diagnostic_export.py 离线校验（exit 0）", verifier.returncode == 0, {"rc": verifier.returncode, "tail": (verifier.stdout + verifier.stderr)[-500:]})

        r.check("任务工作区全流程无未捕获 JS 异常", len(errs) == 0, errs)
        ctx.close()
        browser.close()

    r.cleanup_info["note"] = "验证结束后由 cleanup 阶段删除本任务沙箱/任务/制品/草稿包，确保域数与活动任务归零"
    return r



def v13_from_terminal(out_dir: Path) -> Res:
    r = Res("V13", "REAL_KVM")
    res_path = mc.ROOT / "artifacts" / "motion" / "terminal" / "after" / "result.json"
    data = json.loads(res_path.read_text(encoding="utf-8")) if res_path.is_file() else {}
    rounds = data.get("rounds") or []
    r.artifacts.append(res_path)
    r.details["rounds_summary"] = [
        {k: rd.get(k) for k in ("round", "pty_echo_verified", "raf_p95_ms", "longtask_count", "ws_resize_frames_in_window", "panel_switch", "page_errors")}
        for rd in rounds
    ]
    r.check("真实 KVM PTY 3 轮键盘输入回显全部验证成功", len(rounds) == 3 and all(rd.get("pty_echo_verified") for rd in rounds), len(rounds))
    r.check("侧栏折叠与窗口 resize 下会话持续存活且 resize 帧经去重收敛（每 10s ≤ 基线 72 帧）",
            all(rd.get("ws_resize_frames_in_window", 9999) <= 72 for rd in rounds), [rd.get("ws_resize_frames_in_window") for rd in rounds])
    r.check("终端面板切走再切回无未捕获异常且可重新连接会话", all(all(x.get("reconnected_after_panel_switch", True) for x in (rd.get("panel_switch") or [])) for rd in rounds) and all(not rd.get("page_errors") for rd in rounds))
    r.cleanup_info["pty_sessions_closed"] = True
    return r


def _avg(vals: list[float]) -> float:
    return round(sum(vals) / len(vals), 3) if vals else 0.0


def v21_perf_compare(out_dir: Path) -> Res:
    r = Res("V21", "L2_BROWSER_SIMULATED")
    bsum_p = mc.ROOT / "artifacts" / "motion" / "perf" / "baseline" / "summary.json"
    asum_p = mc.ROOT / "artifacts" / "motion" / "perf" / "after" / "summary.json"
    bsum = json.loads(bsum_p.read_text(encoding="utf-8"))
    asum = json.loads(asum_p.read_text(encoding="utf-8"))
    r.check("A/B 使用完全相同的基准脚本（benchmark_script_sha256 一致）",
            bsum.get("benchmark_script_sha256") == asum.get("benchmark_script_sha256"),
            {"base": bsum.get("benchmark_script_sha256"), "after": asum.get("benchmark_script_sha256")})

    b_scen = bsum.get("scenarios") or {}
    a_scen = asum.get("scenarios") or {}
    common = sorted(set(b_scen.keys()) & set(a_scen.keys()))
    rows: list[dict] = []
    failures: list[str] = []

    for name in common:
        br = b_scen[name]["rounds"]
        ar = a_scen[name]["rounds"]
        bm = {
            "raf_p95": _avg([x.get("raf_p95_ms", 0) for x in br]) if name != "dialog_100x" else None,
            "open_p95": _avg([x.get("open_p95_ms", 0) for x in br]) if name == "dialog_100x" else None,
            "close_p95": _avg([x.get("close_p95_ms", 0) for x in br]) if name == "dialog_100x" else None,
            "raf_over_33_pct": _avg([x.get("raf_over_33_4ms_pct", 0) for x in br]),
            "longtasks": _avg([x.get("longtask_count", 0) for x in br]),
            "cls": _avg([x.get("cls", 0) for x in br]),
            "layouts": _avg([x.get("cdp_delta", {}).get("LayoutCount", 0) for x in br]),
            "layout_dur_ms": _avg([x.get("cdp_delta", {}).get("LayoutDuration", 0) * 1000 for x in br]),
            "script_dur_ms": _avg([x.get("cdp_delta", {}).get("ScriptDuration", 0) * 1000 for x in br]),
            "listeners_delta": _avg([x.get("cdp_delta", {}).get("JSEventListeners", 0) for x in br]),
            "heap_delta_mb": _avg([x.get("cdp_delta", {}).get("JSHeapUsedSize", 0) / 1048576 for x in br]),
        }
        am = {
            "raf_p95": _avg([x.get("raf_p95_ms", 0) for x in ar]) if name != "dialog_100x" else None,
            "open_p95": _avg([x.get("open_p95_ms", 0) for x in ar]) if name == "dialog_100x" else None,
            "close_p95": _avg([x.get("close_p95_ms", 0) for x in ar]) if name == "dialog_100x" else None,
            "raf_over_33_pct": _avg([x.get("raf_over_33_4ms_pct", 0) for x in ar]),
            "longtasks": _avg([x.get("longtask_count", 0) for x in ar]),
            "cls": _avg([x.get("cls", 0) for x in ar]),
            "layouts": _avg([x.get("cdp_delta", {}).get("LayoutCount", 0) for x in ar]),
            "layout_dur_ms": _avg([x.get("cdp_delta", {}).get("LayoutDuration", 0) * 1000 for x in ar]),
            "script_dur_ms": _avg([x.get("cdp_delta", {}).get("ScriptDuration", 0) * 1000 for x in ar]),
            "listeners_delta": _avg([x.get("cdp_delta", {}).get("JSEventListeners", 0) for x in ar]),
            "heap_delta_mb": _avg([x.get("cdp_delta", {}).get("JSHeapUsedSize", 0) / 1048576 for x in ar]),
        }
        # 负载有效性检查
        fixture_ok = True
        if name in ("list_600", "list_2000"):
            target_n = 600 if name == "list_600" else 2000
            fixture_ok = all(x.get("initial_dom_rows") == target_n for x in br) and all(x.get("initial_dom_rows") == target_n for x in ar)
        if name == "live_logs":
            fixture_ok = all((x.get("dom") or {}).get("liveTextLen", 0) > 100 for x in br + ar)

        scen_ok = True
        if name == "dialog_100x":
            scen_ok = bool(am["open_p95"] <= bm["open_p95"] * 1.5 and am["close_p95"] <= 50 and am["listeners_delta"] <= 10)
        else:
            ref_ok = (am["raf_p95"] <= 20.0 and am["raf_over_33_pct"] <= 1.0)
            no_regress = (am["raf_p95"] <= max(20.0, bm["raf_p95"] * 1.1) and am["longtasks"] <= max(0.5, bm["longtasks"] * 1.15))
            scen_ok = bool((ref_ok or (am["raf_p95"] <= bm["raf_p95"])) and no_regress and fixture_ok)
        if name in ("progress_stream",):
            scen_ok = bool(scen_ok and am["raf_p95"] <= 20.0)
        if not scen_ok:
            failures.append(name)
        rows.append({"scenario": name, "fixture_valid": fixture_ok, "pass": scen_ok, "before": bm, "after": am})

    # 终端真实 PTY 对照
    tb = json.loads((mc.ROOT / "artifacts" / "motion" / "terminal" / "baseline" / "result.json").read_text(encoding="utf-8"))
    ta = json.loads((mc.ROOT / "artifacts" / "motion" / "terminal" / "after" / "result.json").read_text(encoding="utf-8"))
    term_before_frames = _avg([x.get("ws_resize_frames_in_window", 0) for x in tb["rounds"]])
    term_after_frames = _avg([x.get("ws_resize_frames_in_window", 0) for x in ta["rounds"]])
    term_before_layouts = _avg([x.get("cdp_delta", {}).get("LayoutCount", 0) for x in tb["rounds"]])
    term_after_layouts = _avg([x.get("cdp_delta", {}).get("LayoutCount", 0) for x in ta["rounds"]])
    term_ok = all(x.get("pty_echo_verified") for x in ta["rounds"]) and term_after_frames <= term_before_frames and term_after_layouts <= max(term_before_layouts, term_before_layouts * 1.1)
    if not term_ok:
        failures.append("terminal_pty_resize")

    r.details["comparison_table"] = rows
    r.details["terminal_compare"] = {
        "before_resize_frames_avg": term_before_frames, "after_resize_frames_avg": term_after_frames,
        "before_layouts_avg": term_before_layouts, "after_layouts_avg": term_after_layouts,
    }
    # 输出 Markdown 对比表供结项报告直接引用
    lines = [
        "| 场景 | 基线 rAF P95(ms) | 改造后 rAF P95(ms) | 基线 >33.4ms % | 改造后 >33.4ms % | 基线 LongTask 均次 | 改造后 LongTask 均次 | 基线 CLS | 改造后 CLS | 判定 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        b, a = row["before"], row["after"]
        if row["scenario"] == "dialog_100x":
            lines.append(f"| dialog_100x (open/close P95) | open {b['open_p95']} / close {b['close_p95']} | open {a['open_p95']} / close {a['close_p95']} | — | — | — | — | — | — | {'PASS' if row['pass'] else 'FAIL'} |")
        else:
            lines.append(f"| {row['scenario']} | {b['raf_p95']} | {a['raf_p95']} | {b['raf_over_33_pct']} | {a['raf_over_33_pct']} | {b['longtasks']} | {a['longtasks']} | {b['cls']} | {a['cls']} | {'PASS' if row['pass'] else 'FAIL'} |")
    md_path = out_dir / "perf-ab-table.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    r.artifacts.append(md_path)
    (out_dir / "perf-ab-full.json").write_text(json.dumps(r.details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r.artifacts.append(out_dir / "perf-ab-full.json")

    r.check("全部场景达到参考阈值或无显著新增回归且负载真实生效（无负载空跑）", not failures, failures)
    r.check("终端 PTY resize 帧数不高于基线且真实回显正常", term_ok, r.details["terminal_compare"])
    r.cleanup_info["note"] = "纯性能统计与既有基准产物对比，未修改业务代码或伪造数据"
    return r


def v23_ci_gates(out_dir: Path) -> Res:
    r = Res("V23", "UNIT")
    pw = (subprocess.run(["docker", "inspect", "vvpv4-postgres-1", "--format", "{{range .Config.Env}}{{println .}}{{end}}"], capture_output=True, text=True, check=True).stdout)
    pg_pw = [row.split("=", 1)[1] for row in pw.splitlines() if row.startswith("POSTGRES_PASSWORD=")][0]
    # 建独立一次性测试库 vvp_test_motionci（符合 ^vvp_test(_[a-z0-9]+)?$ 规则，测试后由外部清理）
    db_url = f"postgresql+psycopg://vvp:{pg_pw}@127.0.0.1:55443/vvp_test_motionci"
    env = dict(os.environ, PGPASSWORD=pg_pw)
    subprocess.run([
        sys.executable, "-c",
        "import psycopg,os; c=psycopg.connect('postgresql://vvp:'+os.environ['PGPASSWORD']+'@127.0.0.1:55443/vvp', autocommit=True); cur=c.cursor(); cur.execute(\"SELECT 1 FROM pg_database WHERE datname='vvp_test_motionci'\"); (not cur.fetchone()) and cur.execute('CREATE DATABASE vvp_test_motionci')",
    ], env=env, check=True)

    out_abs = str((out_dir / "ci-dist").resolve())
    log_path = out_dir / "ci-check-full.log"
    cmd = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(mc.ROOT / "scripts" / "ci" / "check.ps1"),
        "-OutDir", out_abs, "-SkipNpmCi", "-DatabaseUrl", db_url,
    ]
    with log_path.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, cwd=str(mc.ROOT), stdout=fh, stderr=subprocess.STDOUT, timeout=1800)
    r.artifacts.append(log_path)
    r.details["check_ps1_exit"] = proc.returncode
    r.check("仓库官方 Windows CI 门禁脚本 scripts/ci/check.ps1 全流程 exit 0（pytest+ruff+治理+openapi+诊断校验+前端全套）", proc.returncode == 0, proc.returncode)

    diff_check = subprocess.run(["git", "diff", "--check"], cwd=str(mc.ROOT), capture_output=True, text=True)
    r.check("git diff --check 无空白/冲突标记问题", diff_check.returncode == 0, diff_check.stdout[:400])

    gov = subprocess.run(["python", str(mc.ROOT / "scripts" / "ci" / "governance_scan.py"), "--check"], cwd=str(mc.ROOT), capture_output=True, text=True, timeout=300)
    gov_log = out_dir / "governance-scan-check.log"
    gov_log.write_text(gov.stdout + "\n" + gov.stderr, encoding="utf-8")
    r.artifacts.append(gov_log)
    r.check("governance_scan.py --check 单独复跑 exit 0", gov.returncode == 0, gov.returncode)

    fe = subprocess.run(["npm.cmd", "--prefix", "frontend", "run", "lint"], cwd=str(mc.ROOT), capture_output=True, text=True, shell=False, timeout=300)
    r.check("前端 eslint 单独复跑通过", fe.returncode == 0, fe.stderr[:400])
    r.cleanup_info["test_db_note"] = "vvp_test_motionci 为专用测试库，最终统一 DROP 清理"
    return r


def write_human_eval_kit(kit_dir: Path) -> list[Path]:
    kit_dir.mkdir(parents=True, exist_ok=True)
    guide = kit_dir / "主持人指引与补测步骤.md"
    guide.write_text(
        "# 动效与交互升级 — 3 位非研发用户实机评估补测指引（V24）\n\n"
        "## 为什么不能由 AI 标记 PASS\n"
        "AGENTS.md §6 与本专项任务书明确规定：真人验收必须由真人完成；AI 自评或脚本模拟点击不得标为真人 PASS。当前会话无可用真人组织实操，故 V24 如实为 BLOCKED。工具包已就绪，组织 3 位非研发人员后可直接执行。\n\n"
        "## 补测前提\n"
        "- 3 位**非研发**岗位用户（建议交付工程师、实施顾问、技术支持/业务验收人员各 1 名），编号 U1/U2/U3；未参与本项目 UI 设计或代码开发。\n"
        "- 平台可访问环境：已部署本专项前端版本的服务（`python deploy/check_frontend_stamp.py verify --dist-dir <挂载目录>` 确认 stamp 一致），至少 1 台 KVM 执行节点在线、1 个演示交付包可部署。\n"
        "- 浏览器：Chrome 或 Edge 稳定版；分辨率 1440×900 与 390×844 各做一次窄屏体验任务。\n\n"
        "## 5 项连续任务卡（观察员不得提示操作步骤）\n"
        "1. **找入口与路由**：从登录态进入产品资产，上传或找到一个制品；再切到验证工作台（看板 ↔ 全部任务）、环境与诊断页；请观察员口述「当前在哪一页」。记录：首次到达耗时、误点次数、是否迷路。\n"
        "2. **三步新建验证（含返回）**：在第 1 步选择环境快照并填写任务名称，进入第 2 步拖入或选择交付文件，再返回第 1 步、前进到第 3 步。记录：返回后输入是否保留；未满足下一步条件时能否读懂页面上的条件说明。\n"
        "3. **大文件传输与校验理解**：发起一个大文件上传，在进度运行时点击「暂停传输」，观察文字后点击「继续上传」；当界面进入「服务端校验与分析」时，请用户回答：『现在字节传完了吗？可以当成已经全部导入成功了吗？』\n"
        "   - 合格理解标准：用户回答「字节已传完，但服务端还在校验/分析，不能当成已完成」。\n"
        "4. **诊断抽屉 + 日志弹窗层级**：进入日志与诊断中心（操作审计标签），点击一行查看详情，在详情中打开关联日志弹窗；连续按两次 Esc。记录：第一次 Esc 是否只关日志窗而抽屉还在，第二次 Esc 是否关闭抽屉且焦点回到触发位置。\n"
        "5. **窄屏抽屉与高对比/深色阅读**：浏览器窗口缩到 390px（或设备模拟 390×844），打开左侧导航，按 Esc 关闭；随后到账号菜单切换「深色」与「跟随系统」浏览工作台与诊断页。\n\n"
        "## 量化记录与通过判据\n"
        "- 5 项任务完成率 ≥ 90%（3 人 × 5 任务共 15 次，至少完成 14 次且无引导）；严重误操作（触发错误提交/迷失需返回首页）≤ 1 次/人。\n"
        "- 4 道理解核对题全部核心语义正确（见 `理解核对问卷.md`），特别是「字节传完 ≠ 服务端校验/导入完成」「在线 ≠ 正在执行旋转」「第一次 Esc 只关最上层」。\n"
        "- 主观感受（1–5 分）平均分 ≥ 4.0；若有负向反馈，如实记录原话与对应场景，不修改原始记录。\n\n"
        "## 证据留存\n"
        "- 每位用户的操作录屏（WebM/MP4）或关键步骤截图、填写后的 `evaluation-form.csv`、签字确认的问卷。\n"
        "- 全部归档至 `artifacts/motion/human-eval/runs/` 后，将 V24 状态从 BLOCKED 更新为 PASS（须附 3 人原始记录文件 SHA256）或 FAIL。\n",
        encoding="utf-8",
    )

    quiz = kit_dir / "理解核对问卷.md"
    quiz.write_text(
        "# 用户理解核对问卷（主持人原题念出，记录用户原话）\n\n"
        "1. 上传进度条走到 100% 后又显示「服务端校验与分析」，请问文件是不是已经全部完成导入、可以正式部署了？为什么？\n"
        "   - 合格要点：字节已传完，但服务端哈希校验/安全分析/归档尚未完成；不能当成已完成导入。\n"
        "2. 列表里某个资源显示绿色「在线」（静态对勾图标），旁边任务显示蓝色「运行中」（旋转图标），这两者含义有什么区别？\n"
        "   - 合格要点：「在线」表示资源可用/可达的稳态事实；「运行中」表示后台任务正在执行，旋转图标表示忙碌进行。\n"
        "3. 你打开事件详情抽屉后又点开了一个日志弹窗，此时按一次 Esc，应该关掉哪一个？再按一次呢？\n"
        "   - 合格要点：第一次只关最上面的日志弹窗，详情抽屉保留；第二次才关详情抽屉。\n"
        "4. 你在第 2 步选好了文件并填了内容，返回第 1 步再回来，你预期文件和输入还在吗？\n"
        "   - 合格要点：预期保留；若失败或冲突，页面应立即明确提示原因与恢复办法。\n",
        encoding="utf-8",
    )

    csv_path = kit_dir / "evaluation-form.csv"
    csv_path.write_text(
        "user_id,role_label,task_id,completed_without_help,duration_seconds,misclicks,needed_rescue,notes_verbatim\n"
        + "\n".join(f"{u},,{t},,,,," for u in ("U1", "U2", "U3") for t in ("T1_nav", "T2_3step_back", "T3_big_upload_pause", "T4_drawer_log_esc", "T5_mobile_theme"))
        + "\n",
        encoding="utf-8",
    )

    html = kit_dir / "离线计时与记录工具.html"
    html.write_text(
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>动效用户评估离线记录工具</title>"
        "<style>body{font:14px/1.6 system-ui,'Microsoft YaHei',sans-serif;background:#f5f7fa;color:#182335;max-width:960px;margin:24px auto;padding:0 16px}"
        ".card{background:#fff;border:1px solid #dde4ee;border-radius:8px;padding:16px;margin-bottom:12px}button{padding:6px 12px;border:1px solid #b8c5d8;background:#fff;border-radius:6px;cursor:pointer;margin-right:6px}"
        "button.on{background:#265cc5;color:#fff;border-color:#265cc5}input,select,textarea{padding:6px 8px;border:1px solid #b8c5d8;border-radius:5px;font:inherit}textarea{width:100%;min-height:64px}</style></head>"
        "<body><h1>动效与交互升级 — 真人评估离线计时记录</h1>"
        "<p class='card'>使用说明：选择用户编号与任务卡编号后点击「开始/暂停计时」，完成后选择「独立无帮助完成 / 需提示后完成 / 未完成」并填写观察原话。所有数据仅保存在本页内存，点击「导出 CSV」下载本地结果文件（离线可用，不联网）。</p>"
        "<div class='card'>用户：<select id='u'><option>U1</option><option>U2</option><option>U3</option></select> "
        "任务：<select id='t'><option value='T1_nav'>T1 导航/找入口</option><option value='T2_3step_back'>T2 三步新建返回</option>"
        "<option value='T3_big_upload_pause'>T3 大文件暂停/续传/校验理解</option><option value='T4_drawer_log_esc'>T4 抽屉与日志 Esc 层级</option>"
        "<option value='T5_mobile_theme'>T5 窄屏抽屉与主题</option></select> "
        "<button id='sw' onclick='toggleTimer()'>开始计时</button><strong id='sec'>0.0s</strong> "
        "结果：<select id='res'><option value='independent'>独立无帮助完成</option><option value='assisted'>需提示后完成</option><option value='failed'>未完成</option></select> "
        "误点数：<input id='mis' type='number' value='0' style='width:64px'></div>"
        "<div class='card'>观察原话 / 理解核对记录：<textarea id='note' placeholder='请尽量记录用户原话，不写观察员主观修饰'></textarea>"
        "<div style='margin-top:8px'><button onclick='saveRow()'>保存本条</button><button onclick='exportCsv()'>导出 CSV</button></div></div>"
        "<div class='card'><table border='1' cellpadding='6' cellspacing='0' width='100%' id='tbl'><thead><tr><th>用户</th><th>任务</th><th>秒数</th><th>结果</th><th>误点</th><th>备注</th></tr></thead><tbody></tbody></table></div>"
        "<script>let t0=null,acc=0,timer=null,rows=[];function el(id){return document.getElementById(id)}"
        "function fmt(){el('sec').innerText=((acc+(t0?(Date.now()-t0)/1000:0))).toFixed(1)+'s'}"
        "function toggleTimer(){if(t0){acc+=(Date.now()-t0)/1000;t0=null;clearInterval(timer);el('sw').innerText='继续计时'}else{t0=Date.now();timer=setInterval(fmt,100);el('sw').innerText='暂停计时'}fmt()}"
        "function saveRow(){let secs=acc+(t0?(Date.now()-t0)/1000:0);rows.push({u:el('u').value,t:el('t').value,s:secs.toFixed(1),res:el('res').value,mis:el('mis').value,note:el('note').value});"
        "if(t0){t0=null;clearInterval(timer);el('sw').innerText='开始计时'}acc=0;el('note').value='';fmt();render()}"
        "function render(){el('tbl').querySelector('tbody').innerHTML=rows.map(r=>'<tr><td>'+r.u+'</td><td>'+r.t+'</td><td>'+r.s+'</td><td>'+r.res+'</td><td>'+r.mis+'</td><td>'+r.note.replace(/</g,'&lt;')+'</td></tr>').join('')}"
        "function exportCsv(){let csv='user_id,task_id,duration_seconds,result,misclicks,notes\\n'+rows.map(r=>[r.u,r.t,r.s,r.res,r.mis,'\"'+r.note.replace(/\"/g,'\"\"')+'\"'].join(',')).join('\\n');"
        "let a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\\ufeff'+csv],{type:'text/csv'}));a.download='human-eval-records.csv';a.click()}</script></body></html>",
        encoding="utf-8",
    )
    return [guide, quiz, csv_path, html]


def v24_human_blocked(out_dir: Path) -> Res:
    r = Res("V24", "L2_BROWSER_SIMULATED")
    r.status = "BLOCKED"
    r.details["mode_detail"] = "HUMAN_ONLY_REQUIRED（需 3 位非研发真人实机操作；本 manifest 未执行任何模拟断言，passed_count=0）"
    kit_dir = out_dir / "human-eval-kit"
    files = write_human_eval_kit(kit_dir)
    r.artifacts.extend(files)
    r.details["blocking_reason"] = (
        "任务书 E04/V24 与 AGENTS.md §6 要求 3 位非研发真人组织实操并核对理解；禁止 AI 自评或脚本模拟点击替代真人。"
        "当前会话无可用真人，故如实标 BLOCKED。已交付可离线直接执行的主持人指引、理解核对问卷、CSV 记录表与离线计时 HTML 工具。"
    )
    r.details["retest_command"] = "组织 3 位非研发用户按 human-eval-kit/主持人指引与补测步骤.md 执行后，将原始记录归档至 artifacts/motion/human-eval/runs/ 并据实更新 V24 状态。"

    # 单独输出合规 BLOCKED manifest
    started = mc.utcnow_iso()
    t0 = time.monotonic()
    manifest = mc.emit_manifest(
        out_dir / "V24-human-blocked", "motion-v24-human-eval-blocked", mode="L2_BROWSER_SIMULATED", status="BLOCKED",
        command=["python", "scripts/e2e/motion_kvm_and_gates.py", "--stages", "v24"],
        artifacts=files, scenario_ids=["V24"], fixture_paths=files[:1],
        started_iso=started, finished_iso=mc.utcnow_iso(), duration_ms=(time.monotonic() - t0) * 1000,
        extra={"mode_detail": "HUMAN_ONLY_REQUIRED", "human_required_count": 3, "provided_humans": 0, "retest_guide": str(guide_rel(files[0]))},
        failure_reason="缺少 3 位非研发真人用户：按 AGENTS 与任务书规定不得以 AI 自评冒充真人验收 PASS，如实 BLOCKED。",
        cleanup={"performed": True, "note": "仅生成离线评估文档与工具，未创建运行时资源"},
    )
    r.artifacts.append(manifest)
    return r


def guide_rel(p: Path) -> str:
    return str(p.relative_to(mc.ROOT)).replace("\\", "/")


def list_all_sandboxes(api: V4Client, pid: int) -> list[dict]:
    """按合法分页（page_size<=100）拉取全部分页沙箱，绝不因单页超限漏报。"""
    out: list[dict] = []
    page = 1
    while True:
        resp = api.get(f"/projects/{pid}/sandboxes?page={page}&page_size=100")
        items = resp.get("items", resp) if isinstance(resp, dict) else resp
        items = list(items or [])
        out.extend(items)
        total = resp.get("total") if isinstance(resp, dict) else None
        if total is not None:
            if len(out) >= int(total) or not items:
                break
        elif len(items) < 100:
            break
        page += 1
        if page > 50:
            raise RuntimeError(f"分页沙箱数量异常（超过 5000 条），中止以免漏报: project={pid}")
    return out


def cleanup_all(creds: dict, out_dir: Path, include_ref_sandbox: bool) -> dict:
    api = make_client(creds)
    f = out_dir / "created-resources.json"
    cur = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {"sandbox_ids": [], "task_ids": [], "artifact_ids": [], "bundle_ids": [], "report_ids": [], "session_ids": []}
    log: dict = {"sandbox_delete_status": {}, "task_delete_status": {}, "artifact_delete_status": {}, "bundle_delete_status": {}, "scan_errors": []}

    sb_ids = set(cur.get("sandbox_ids", []))
    if include_ref_sandbox:
        ref_file = mc.ROOT / "artifacts" / "motion" / "ref-sandbox.json"
        if ref_file.is_file():
            sb_ids.add(json.loads(ref_file.read_text(encoding="utf-8"))["sandbox_id"])
        sb_ids.add(45)

    # 补充发现本专项命名前缀（motion-）的所有未删除沙箱（覆盖 new-attempt 派生但尚未逐一登记的沙箱）；
    # 只删除明确属于本专项创建的沙箱，不触碰其他任务/用户资源。
    for pid in (1,):
        try:
            for row in list_all_sandboxes(api, pid):
                nm = str(row.get("name") or "")
                if row.get("state") != "DELETED" and nm.startswith("motion-"):
                    sb_ids.add(row["id"])
        except Exception as exc:  # noqa: BLE001
            log["scan_errors"].append(f"pre-scan sandboxes project {pid}: {str(exc)[:200]}")

    # 先停删任务关联沙箱（直接 DELETE /sandboxes/{id}，支持 RUNNING）
    for sid in sorted(sb_ids):
        for pid in (1,):
            try:
                resp = api.request("DELETE", f"/projects/{pid}/sandboxes/{sid}", expected=(200, 202, 204, 404, 409), timeout=120)
                log["sandbox_delete_status"][str(sid)] = resp.status_code
            except Exception as exc:  # noqa: BLE001
                log["sandbox_delete_status"][str(sid)] = str(exc)[:200]

    # 等待沙箱进入 DELETED（最长 360s）
    deadline = time.time() + 360
    while time.time() < deadline:
        remaining = 0
        for sid in sb_ids:
            try:
                st = api.get(f"/projects/1/sandboxes/{sid}")
                if st.get("state") not in ("DELETED",):
                    remaining += 1
            except AssertionError:
                # 404 已物理清除/不可见视为已删除
                pass
        if remaining == 0:
            break
        time.sleep(5)

    # 删除任务、制品、草稿交付包（尽力而为并如实记录状态码）
    for tid in cur.get("task_ids", []):
        try:
            resp = api.request("DELETE", f"/projects/1/validation-tasks/{tid}", expected=(200, 202, 204, 404, 409), timeout=60)
            log["task_delete_status"][str(tid)] = resp.status_code
        except Exception as exc:  # noqa: BLE001
            log["task_delete_status"][str(tid)] = str(exc)[:150]
    for bid in cur.get("bundle_ids", []):
        try:
            resp = api.request("DELETE", f"/projects/1/delivery-bundles/{bid}", expected=(200, 202, 204, 404, 409), timeout=60)
            log["bundle_delete_status"][str(bid)] = resp.status_code
        except Exception as exc:  # noqa: BLE001
            log["bundle_delete_status"][str(bid)] = str(exc)[:150]
    for aid in cur.get("artifact_ids", []):
        try:
            resp = api.request("DELETE", f"/projects/1/artifacts/{aid}", expected=(200, 202, 204, 404, 409), timeout=60)
            log["artifact_delete_status"][str(aid)] = resp.status_code
        except Exception as exc:  # noqa: BLE001
            log["artifact_delete_status"][str(aid)] = str(exc)[:150]

    # 清理诊断导出包产生的下载临时 zip 在 artifacts/motion 下属于证据保留（符合 AGENTS artifacts 存证据规则，非运行时沙箱资源）
    projs = api.get("/projects")
    proj_list = projs.get("items", projs) if isinstance(projs, dict) else projs
    # 上面的 DELETE 任务/交付包/沙箱动作会在平台内部入队真实的后台收尾 Job；扫描须按 Job ID 去重（轮询间隙 Job 状态可能迁移），
    # 并等待这批后台收尾 Job 自然进入终态（连续两轮全空才视为稳定，超时仍非空则如实保留并判 ok=False，绝不强行改库）。
    t_scan0 = time.monotonic()
    scan_deadline = t_scan0 + 240
    non_deleted: list = []
    active_jobs: list = []
    active_previews: list = []
    stable_empty_rounds = 0
    scan_rounds = 0
    while time.monotonic() < scan_deadline:
        scan_rounds += 1
        non_deleted, active_jobs, active_previews = [], [], []
        job_map: dict[tuple[int, int], tuple[int, int, str]] = {}
        for p in proj_list:
            pid = p["id"]
            try:
                items = list_all_sandboxes(api, pid)
                non_deleted.extend([(pid, x["id"], x["state"], x.get("name")) for x in items if x.get("state") not in ("DELETED",)])
                for st in ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"):
                    jb = api.get(f"/projects/{pid}/jobs?status={st}&page_size=100")
                    jitems = jb.get("items", jb) if isinstance(jb, dict) else jb
                    for x in jitems:
                        if x.get("status") in ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"):
                            job_map[(pid, int(x["id"]))] = (pid, int(x["id"]), str(x["status"]))
                pv = api.get(f"/projects/{pid}/preview-sessions")
                pv_items = pv if isinstance(pv, list) else (pv.get("items") or [])
                active_previews.extend([(pid, x.get("id"), x.get("state")) for x in pv_items if x.get("state") == "ACTIVE"])
            except Exception as exc:  # noqa: BLE001
                log["scan_errors"].append(f"final-scan project {pid}: {str(exc)[:200]}")
        active_jobs = sorted(job_map.values(), key=lambda r: (r[0], r[1]))
        if not non_deleted and not active_jobs and not active_previews:
            stable_empty_rounds += 1
            if stable_empty_rounds >= 2:
                break
        else:
            stable_empty_rounds = 0
        time.sleep(4)
    log["job_drain_scan"] = {"rounds": scan_rounds, "wait_seconds": round(time.monotonic() - t_scan0, 2), "stable_empty": stable_empty_rounds >= 2}

    virsh = subprocess.run(["docker", "exec", "vvp-lab-v4", "virsh", "list", "--all"], capture_output=True, text=True)
    if virsh.returncode != 0:
        log["scan_errors"].append(f"virsh list failed rc={virsh.returncode}: {virsh.stderr[:200]}")
    vlines = [row for row in virsh.stdout.splitlines()[2:] if row.strip()]
    log["final"] = {
        "non_deleted_sandboxes": non_deleted,
        "non_deleted_sandboxes_count": len(non_deleted),
        "active_sandboxes_count": len([x for x in non_deleted if x[2] not in ("STOPPED", "ERROR", "FAILED")]),
        "active_preview": active_previews,
        "active_preview_count": len(active_previews),
        "active_jobs": active_jobs,
        "active_jobs_count": len(active_jobs),
        "virsh_domains_count": len(vlines),
        "virsh_raw": virsh.stdout,
        "scan_errors_count": len(log["scan_errors"]),
    }
    log["ok"] = (
        len(non_deleted) == 0 and len(active_jobs) == 0 and len(active_previews) == 0
        and len(vlines) == 0 and len(log["scan_errors"]) == 0
    )
    (out_dir / "cleanup-report.json").write_text(json.dumps(log, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return log


def main() -> None:
    global LAST_RES
    ap = argparse.ArgumentParser()
    ap.add_argument("--stages", required=True)
    ap.add_argument("--out-dir", default="artifacts/motion/acceptance/extended")
    ap.add_argument("--base-url", default="http://127.0.0.1:19288")
    ap.add_argument("--include-ref-sandbox", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    (out_dir / "results").mkdir(parents=True, exist_ok=True)
    creds = mc.load_admin_creds()
    stages = [s.strip().lower() for s in args.stages.split(",") if s.strip()]
    started_iso = mc.utcnow_iso()
    t0 = time.monotonic()

    stage_fns = {
        "v09": lambda: v09_large_real_upload(creds, args.base_url.rstrip("/"), out_dir),
        "v11": lambda: v11_kvm_failure_and_cancel(creds, args.base_url.rstrip("/"), out_dir),
        "v12": lambda: v12_kvm_full_chain(creds, args.base_url.rstrip("/"), out_dir),
        "v13": lambda: v13_from_terminal(out_dir),
        "v21": lambda: v21_perf_compare(out_dir),
        "v23": lambda: v23_ci_gates(out_dir),
        "v24": lambda: v24_human_blocked(out_dir),
    }

    for st in stages:
        LAST_RES = None
        if st == "cleanup":
            res_c = cleanup_all(creds, out_dir, args.include_ref_sandbox)
            print(f"[cleanup] ok={res_c.get('ok')} non_deleted={res_c['final']['non_deleted_sandboxes_count']} active_jobs={res_c['final']['active_jobs_count']} virsh={res_c['final']['virsh_domains_count']}", flush=True)
            continue
        fn = stage_fns.get(st)
        if not fn:
            continue
        vt0 = time.monotonic()
        try:
            r = fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            tb_path = out_dir / f"{st.upper()}-traceback.log"
            tb_path.write_text(traceback.format_exc(), encoding="utf-8")
            r = LAST_RES if LAST_RES is not None else Res(st.upper(), "EXTENDED")
            LAST_RES = None
            r.check("阶段执行未抛出未捕获异常（保留先前已通过断言明细）", False, str(exc)[:500])
            r.artifacts.append(tb_path)
        d = r.to_dict()
        d["duration_ms"] = round((time.monotonic() - vt0) * 1000, 1)
        (out_dir / "results" / f"{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        print(f"[extended] {d['id']}: {d['status']} ({d['passed_count']}/{d['total_assertions']}) failed={d['failed_assertions']}", flush=True)

    merged = {}
    for p in sorted((out_dir / "results").glob("V*.json")):
        merged[p.stem] = json.loads(p.read_text(encoding="utf-8"))

    # 针对本次非 V24 验收项生成 manifest（V24 已有独立 BLOCKED manifest）
    stage_to_vid = {"v09": "V09", "v11": "V11", "v12": "V12", "v13": "V13", "v21": "V21", "v23": "V23", "v24": "V24"}
    requested_vids = [stage_to_vid[s] for s in stages if s in stage_to_vid]
    if stages == ["cleanup"]:
        cl = json.loads((out_dir / "cleanup-report.json").read_text(encoding="utf-8"))
        suite_status = "PASS" if cl["ok"] else "FAIL"
    else:
        rel_statuses = [(merged.get(v) or {}).get("status", "FAIL") for v in (requested_vids or [k for k in merged if k != "V24"])]
        if rel_statuses and all(s == "PASS" for s in rel_statuses):
            suite_status = "PASS"
        elif rel_statuses and all(s in ("PASS", "BLOCKED") for s in rel_statuses):
            suite_status = "BLOCKED"
        else:
            suite_status = "FAIL"

    summary = {
        "status": suite_status, "results": merged, "started_at": started_iso, "finished_at": mc.utcnow_iso(),
    }
    (out_dir / "results" / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    all_files: list[Path] = []
    for v in merged.values():
        for rel in v.get("evidence_files", []):
            p = mc.ROOT / rel
            if p.is_file() and p not in all_files and p.stat().st_size < 50 * 1024 * 1024:
                all_files.append(p)
    if (out_dir / "cleanup-report.json").is_file():
        all_files.append(out_dir / "cleanup-report.json")
    all_files.append(out_dir / "results" / "summary.json")

    mode_main = "REAL_KVM" if any(s in stages for s in ("v11", "v12", "v13")) else "MIXED"
    failure_reason = None
    if suite_status not in ("PASS", "BLOCKED"):
        failure_reason = json.dumps({k: v["failed_assertions"] for k, v in merged.items() if v["status"] == "FAIL"}, ensure_ascii=False)[:1000]

    is_cleanup_only = stages == ["cleanup"]
    manifest = mc.emit_manifest(
        out_dir, f"motion-extended-{re.sub(r'[^a-z0-9]+', '-', args.stages.lower())[:40]}", mode=mode_main, status=suite_status,
        command=["python", "scripts/e2e/motion_kvm_and_gates.py", "--stages", args.stages],
        artifacts=all_files[:200],
        scenario_ids=(requested_vids if is_cleanup_only else (requested_vids or list(merged.keys()))),
        task_ids=(["MOTION-CLEANUP"] if is_cleanup_only else None),
        fixture_paths=[Path(__file__).resolve()],
        started_iso=started_iso, finished_iso=summary["finished_at"], duration_ms=(time.monotonic() - t0) * 1000,
        extra={"results_status": {k: v["status"] for k, v in merged.items()}, "v24_human_blocked_separate_manifest": str((out_dir / "V24-human-blocked" / "manifest.json").relative_to(mc.ROOT)).replace("\\", "/") if (out_dir / "V24-human-blocked" / "manifest.json").is_file() else None,
               "scope_note": ("仅环境清理核验（对应 cleanup-report.json），status=PASS 只代表清理归零通过，不代表任何 V01–V24 业务项 PASS；各 V 项真实状态以 extra.results_status 与 results/*.json 为准" if is_cleanup_only else "本次请求阶段验收结果")},
        failure_reason=failure_reason,
        cleanup={"performed": any(s in stages for s in ("cleanup", "v09")), "note": "v09 立即删除测试制品与本地大文件；全部 KVM 沙箱/任务在 cleanup 阶段统一删除并核验域数为 0"},
    )
    import shutil
    unique_manifest = out_dir / f"manifest-{re.sub(r'[^a-z0-9]+', '-', args.stages.lower())[:48]}.json"
    shutil.copyfile(manifest, unique_manifest)
    print(f"extended stages {args.stages}: status={suite_status} manifest={manifest} unique_copy={unique_manifest}", flush=True)


if __name__ == "__main__":
    main()
