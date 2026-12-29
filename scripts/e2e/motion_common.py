"""动效与交互升级专项共享测试辅助库（A01/A02/E01–E04）。

仅用于测试：真实浏览器登录、性能探针（rAF/LongTask/CLS/定时器/WebSocket resize 计数）、
CDP 性能指标差值、几何/溢出断言与符合 acceptance-manifest.schema.json 的证据清单。
"""
from __future__ import annotations

import json
import math
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Page, Playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "e2e"))
from v4_e2e_helpers import sha256_file as sha256_file  # noqa: E402,F401
from v4_e2e_helpers import utcnow_iso as utcnow_iso  # noqa: E402,F401
from v4_e2e_helpers import write_manifest  # noqa: E402

RESOLVER_ARGS = [
    "--host-resolver-rules=MAP *.verify-v4.localhost 127.0.0.1,MAP verify-v4.localhost 127.0.0.1",
    "--disable-dev-shm-usage",
]

INIT_PROBE_JS = r"""
(() => {
  if (window.__motionProbe) return;
  const timeouts = new Set();
  const intervals = new Set();
  const rafs = new Set();
  const origST = window.setTimeout.bind(window);
  const origCT = window.clearTimeout.bind(window);
  const origSI = window.setInterval.bind(window);
  const origCI = window.clearInterval.bind(window);
  const origRAF = window.requestAnimationFrame.bind(window);
  const origCRAF = window.cancelAnimationFrame.bind(window);
  window.setTimeout = function(cb, ms, ...rest) {
    const id = origST((...args) => {
      timeouts.delete(id);
      if (typeof cb === 'function') cb(...args);
    }, ms, ...rest);
    timeouts.add(id);
    return id;
  };
  window.clearTimeout = function(id) { timeouts.delete(id); return origCT(id); };
  window.setInterval = function(cb, ms, ...rest) {
    const id = origSI(cb, ms, ...rest);
    intervals.add(id);
    return id;
  };
  window.clearInterval = function(id) { intervals.delete(id); return origCI(id); };
  window.requestAnimationFrame = function(cb) {
    const id = origRAF((t) => { rafs.delete(id); cb(t); });
    rafs.add(id);
    return id;
  };
  window.cancelAnimationFrame = function(id) { rafs.delete(id); return origCRAF(id); };

  const wsStats = { resizeFrames: 0, totalSent: 0 };
  if (window.WebSocket && window.WebSocket.prototype) {
    const origSend = window.WebSocket.prototype.send;
    window.WebSocket.prototype.send = function(data) {
      wsStats.totalSent += 1;
      if (typeof data === 'string' && data.indexOf('"resize"') >= 0) wsStats.resizeFrames += 1;
      return origSend.call(this, data);
    };
  }

  let frames = [];
  let longtasks = [];
  let cls = 0;
  let running = false;
  let rafId = null;
  let lastT = 0;
  try {
    const lt = new PerformanceObserver(list => {
      if (!running) return;
      for (const e of list.getEntries()) longtasks.push({ start: e.startTime, duration: e.duration });
    });
    lt.observe({ type: 'longtask', buffered: false });
  } catch (e) { /* longtask 不支持时留空 */ }
  try {
    const co = new PerformanceObserver(list => {
      if (!running) return;
      for (const e of list.getEntries()) { if (!e.hadRecentInput) cls += e.value; }
    });
    co.observe({ type: 'layout-shift', buffered: false });
  } catch (e) { /* layout-shift 不支持时留 0 */ }

  function loop(t) {
    if (!running) return;
    if (lastT) frames.push(t - lastT);
    lastT = t;
    rafId = origRAF(loop);
  }
  window.__motionProbe = {
    start() {
      frames = []; longtasks = []; cls = 0; lastT = 0;
      if (rafId) origCRAF(rafId);
      running = true;
      origRAF(loop);
    },
    stop() {
      running = false;
      if (rafId) { origCRAF(rafId); rafId = null; }
      return {
        frames, longtasks, cls,
        timers: { timeouts: timeouts.size, intervals: intervals.size, rafs: rafs.size },
        ws: { resizeFrames: wsStats.resizeFrames, totalSent: wsStats.totalSent },
      };
    },
    wsStats() { return { resizeFrames: wsStats.resizeFrames, totalSent: wsStats.totalSent }; },
    resetWs() { wsStats.resizeFrames = 0; wsStats.totalSent = 0; },
  };
})();
"""


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(p / 100.0 * len(sorted_vals)) - 1))
    return round(sorted_vals[idx], 3)


def summarize_probe(raw: dict[str, Any]) -> dict[str, Any]:
    frames = sorted(float(x) for x in raw.get("frames", []))
    n = len(frames)
    longs = raw.get("longtasks", [])
    return {
        "raf_samples": n,
        "raf_p50_ms": percentile(frames, 50),
        "raf_p95_ms": percentile(frames, 95),
        "raf_p99_ms": percentile(frames, 99),
        "raf_max_ms": round(frames[-1], 3) if frames else 0.0,
        "raf_over_20ms_pct": round(100.0 * sum(1 for f in frames if f > 20.0) / n, 3) if n else 0.0,
        "raf_over_33_4ms_pct": round(100.0 * sum(1 for f in frames if f > 33.4) / n, 3) if n else 0.0,
        "longtask_count": len(longs),
        "longtask_total_ms": round(sum(e["duration"] for e in longs), 2),
        "longtask_max_ms": round(max((e["duration"] for e in longs), default=0.0), 2),
        "cls": round(float(raw.get("cls", 0.0)), 5),
        "timers_end": raw.get("timers", {}),
        "ws_end": raw.get("ws", {}),
    }


class CdpMetrics:
    """复用同一 CDP session 读取引擎级 Performance 指标（避免每次重建 session 增加开销）。"""

    NAMES = (
        "LayoutCount", "RecalcStyleCount", "LayoutDuration", "RecalcStyleDuration",
        "ScriptDuration", "TaskDuration", "JSHeapUsedSize", "JSEventListeners", "Nodes", "Documents", "Frames",
    )

    def __init__(self, page: Page) -> None:
        self.client = page.context.new_cdp_session(page)
        self.client.send("Performance.enable")

    def read(self) -> dict[str, float]:
        data = self.client.send("Performance.getMetrics")
        vals = {m["name"]: float(m["value"]) for m in data.get("metrics", [])}
        return {k: vals.get(k, 0.0) for k in self.NAMES}

    def close(self) -> None:
        try:
            self.client.detach()
        except Exception:  # noqa: BLE001
            pass


def run_window(page: Page, cdp: CdpMetrics, duration_s: float, driver, request_counter: dict) -> dict[str, Any]:
    before = cdp.read()
    driver.start(page)
    page.evaluate("window.__motionProbe.start()")
    t0 = time.monotonic()
    driver.run(page, duration_s)
    elapsed = time.monotonic() - t0
    raw = page.evaluate("window.__motionProbe.stop()")
    after = cdp.read()
    delta = {k: round(after[k] - before[k], 5) for k in cdp.NAMES}
    summary = summarize_probe(raw)
    summary["wall_seconds"] = round(elapsed, 3)
    summary["cdp_delta"] = delta
    summary["requests_during"] = request_counter.get("count", 0) - driver.req_before
    return summary


class WindowDriver:
    def __init__(self) -> None:
        self.req_before = 0

    def start(self, page: Page) -> None:
        pass

    def run(self, page: Page, duration_s: float) -> None:
        page.wait_for_timeout(int(duration_s * 1000))


def launch_browser(p: Playwright, headless: bool = True, executable_path: str | None = None) -> Browser:
    kwargs: dict[str, Any] = {"headless": headless, "args": list(RESOLVER_ARGS)}
    if executable_path:
        kwargs["executable_path"] = executable_path
    return p.chromium.launch(**kwargs)


def new_context(browser: Browser, width: int = 1440, height: int = 900, dpr: float = 1.0, **kwargs) -> Any:
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=dpr,
        locale="zh-CN",
        **kwargs,
    )
    ctx.add_init_script(INIT_PROBE_JS)
    return ctx


def attach_error_collector(page: Page) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)[:400]))
    return errors


def attach_request_counter(page: Page) -> dict:
    counter = {"count": 0}
    page.on("request", lambda _req: counter.__setitem__("count", counter["count"] + 1))
    return counter


def login_browser(page: Page, base_web: str, username: str, password: str) -> None:
    page.goto(base_web.rstrip("/") + "/login", wait_until="domcontentloaded")
    page.wait_for_selector(".workbench, #login-username", timeout=20000)
    if page.locator(".workbench").count() and page.locator(".workbench").first.is_visible():
        return
    page.fill("#login-username", username)
    page.fill("#login-password", password)
    page.get_by_role("button", name="登录", exact=False).click()
    page.wait_for_url("**/projects/**", timeout=30000)
    page.wait_for_selector(".workbench", timeout=20000)


def horizontal_overflow_px(page: Page) -> int:
    return int(page.evaluate("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)"))


def gpu_and_env_info(page: Page) -> dict[str, Any]:
    info = page.evaluate(
        """() => {
            const c = document.createElement('canvas');
            const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
            let renderer = 'no-webgl';
            if (gl) {
                const ext = gl.getExtension('WEBGL_debug_renderer_info');
                renderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : String(gl.getParameter(gl.RENDERER));
            }
            return {
                ua: navigator.userAgent,
                hardware_concurrency: navigator.hardwareConcurrency,
                device_memory_gb: navigator.deviceMemory || null,
                webgl_renderer: renderer,
                screen: { w: screen.width, h: screen.height, dpr: window.devicePixelRatio },
            };
        }"""
    )
    sys_proc = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"], capture_output=True, text=True)
    cpu_name = sys_proc.stdout.strip().splitlines()[0] if sys_proc.stdout.strip() else "unknown"
    return {
        "os": platform.platform(),
        "cpu": cpu_name,
        "python": platform.python_version(),
        "node": subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip(),
        "browser": "chromium",
        **info,
    }


def load_admin_creds() -> dict[str, str]:
    """读取 vvpv4 本地测试凭据；兼容本机手动密码 123456。"""
    base_web = os.environ.get("MOTION_BASE_WEB", "http://127.0.0.1:19288")
    base_api = base_web.rstrip("/") + "/api/v1"
    import httpx

    candidates = []
    creds_file = ROOT / "artifacts" / "v4" / "credentials.local.json"
    if creds_file.is_file():
        c = json.loads(creds_file.read_text(encoding="utf-8"))
        candidates.append((c.get("username", "admin"), c.get("admin_password", "")))
    candidates.append(("admin", "123456"))
    for user, pw in candidates:
        if not pw:
            continue
        r = httpx.post(base_api + "/auth/login", json={"username": user, "password": pw}, timeout=15, trust_env=False)
        if r.status_code == 200:
            return {"username": user, "password": pw, "base_api": base_api, "base_web": base_web}
    raise RuntimeError("无法使用本地凭据登录 vvpv4 网关")


def compute_component_hashes() -> dict[str, str]:
    """按组件目录汇总 SHA256（满足 AGENTS component_hashes 可核对要求）。"""
    import hashlib

    out: dict[str, str] = {}
    for rel_dir in ("frontend/src", "backend/app", "shared/schemas", "scripts/e2e"):
        d = ROOT / rel_dir
        lines = []
        for f in sorted(d.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and ".pyc" not in f.name:
                lines.append(f"{f.relative_to(ROOT).as_posix()}:{sha256_file(f)}")
        out[rel_dir] = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return out


def emit_manifest(
    out_dir: Path, suite_id: str, *, mode: str, status: str, command: list[str],
    artifacts: list[Path], scenario_ids: list[str], fixture_paths: list[Path],
    started_iso: str, finished_iso: str, duration_ms: float,
    extra: dict | None = None, failure_reason: str | None = None, cleanup: dict | None = None,
    task_ids: list[str] | None = None,
) -> Path:
    merged_extra = dict(extra or {})
    norm_mode = "L2_BROWSER_SIMULATED" if mode == "MIXED" else mode
    merged_extra.setdefault("mode", norm_mode)
    merged_extra.setdefault("runner_type", mode)
    merged_extra.setdefault("component_hashes", compute_component_hashes())
    manifest = write_manifest(
        out_dir, suite_id, mode=mode, status=status, command=command,
        artifacts=artifacts, task_ids=task_ids or [f"MOTION-{x}" for x in scenario_ids], scenario_ids=scenario_ids,
        fixture_paths=fixture_paths, started_iso=started_iso, finished_iso=finished_iso,
        duration_ms=duration_ms, extra=merged_extra, failure_reason=failure_reason,
        cleanup=cleanup or {"performed": False},
    )
    import jsonschema

    schema = json.loads((ROOT / "shared" / "schemas" / "acceptance-manifest.schema.json").read_text(encoding="utf-8"))
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["mode"] = merged_extra["mode"]
    data.setdefault("runner_type", data.get("runner", {}).get("type", mode))
    data.setdefault("component_hashes", {"relevant_files_sha256": data.get("relevant_files_sha256")})
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    jsonschema.validate(data, schema)
    return manifest
