"""浏览器验收（V01–V24）共享工具：断言记录、WCAG 对比度与通用路由夹具。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import motion_common as mc
import motion_perf as mp

CONTRAST_HELPER_JS = r"""
window.__contrastInfo = function(el) {
  function rgba(str) {
    const m = String(str || '').match(/rgba?\(([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\)/);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] !== undefined ? Number(m[4]) : 1];
  }
  function effBg(node) {
    let cur = node;
    while (cur) {
      const c = rgba(getComputedStyle(cur).backgroundColor);
      if (c && c[3] >= 0.99) return c;
      cur = cur.parentElement;
    }
    return [255, 255, 255, 1];
  }
  function lum(rgb) {
    const cs = [rgb[0], rgb[1], rgb[2]].map(v => { const x = v / 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); });
    return 0.2126 * cs[0] + 0.7152 * cs[1] + 0.0722 * cs[2];
  }
  const fg = rgba(getComputedStyle(el).color) || [0, 0, 0, 1];
  const bg = effBg(el);
  const l1 = lum(fg), l2 = lum(bg);
  const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  return { ratio: Math.round(ratio * 100) / 100, fg: getComputedStyle(el).color, bg: 'rgba(' + bg.join(',') + ')' };
};
window.__contrastBatch = function(selectors) {
  return selectors.map(sel => {
    const el = document.querySelector(sel);
    if (!el) return { selector: sel, found: false };
    return { selector: sel, found: true, ...window.__contrastInfo(el) };
  });
};
"""


class CheckResult:
    def __init__(self, vid: str, priority: str, title: str, mode: str) -> None:
        self.vid = vid
        self.priority = priority
        self.title = title
        self.mode = mode
        self.assertions: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.artifacts: list[Path] = []
        self.extra: dict[str, Any] = {}
        self.status = "PASS"
        self.failure_reason: str | None = None

    def check(self, name: str, cond: bool, detail: Any = "") -> bool:
        ok = bool(cond)
        self.assertions.append({"name": name, "passed": ok, "detail": detail if isinstance(detail, (str, int, float, bool, type(None), list, dict)) else str(detail)[:400]})
        if not ok:
            self.status = "FAIL"
            self.failure_reason = f"{name} 失败: {str(detail)[:300]}"
        return ok

    def note(self, text: str) -> None:
        self.notes.append(text)

    def shot(self, page, shots_dir: Path, name: str) -> Path:
        shots_dir.mkdir(parents=True, exist_ok=True)
        p = shots_dir / f"{self.vid}-{name}.png"
        page.screenshot(path=str(p), full_page=False)
        self.artifacts.append(p)
        return p

    def to_dict(self) -> dict[str, Any]:
        failed = [a["name"] for a in self.assertions if not a["passed"]]
        return {
            "id": self.vid, "priority": self.priority, "title": self.title, "status": self.status, "mode": self.mode,
            "passed_count": sum(1 for a in self.assertions if a["passed"]), "total_assertions": len(self.assertions),
            "failed_assertions": failed, "assertions": self.assertions, "notes": self.notes, "extra": self.extra,
            "evidence_files": [str(p.relative_to(mc.ROOT)).replace("\\", "/") for p in self.artifacts if p.is_file()],
            "failure_reason": self.failure_reason,
        }


def save_shot(page, shots_dir: Path, name: str) -> Path:
    shots_dir.mkdir(parents=True, exist_ok=True)
    p = shots_dir / f"{name}.png"
    page.screenshot(path=str(p), full_page=False)
    return p


def make_context(browser, creds: dict[str, str], base_url: str, width: int = 1440, height: int = 900, init_scripts: list[str] | None = None, **ctx_kwargs):
    ctx = mc.new_context(browser, width, height, 1.0, **ctx_kwargs)
    if init_scripts:
        for script in init_scripts:
            ctx.add_init_script(script)
    ctx.add_init_script(CONTRAST_HELPER_JS)
    page = ctx.new_page()
    errors = mc.attach_error_collector(page)
    mc.login_browser(page, base_url, creds["username"], creds["password"])
    return ctx, page, errors


def check_contrasts(page, selectors: list[str]) -> list[dict]:
    return page.evaluate("(sels) => window.__contrastBatch(sels)", selectors)


def route_diagnostics_fixture(page, count: int = 40, detail_delay_routes: dict | None = None):
    """为诊断页提供确定性事件列表/详情/摘要夹具，返回状态字典。"""
    rows = mp.make_events(max(count, 60), seed=77)
    rows[0]["event_id"] = "ev-A"
    rows[1]["event_id"] = "ev-B"
    rows[1]["attributes"] = {"log_id": 777}
    state = {"held": {}, "list_calls": 0, "log_calls": 0}

    def on_events(route, request):
        path = urlsplit(request.url).path
        if path.endswith("/diagnostics/events"):
            qs = parse_qs(urlsplit(request.url).query)
            outcome = (qs.get("outcome") or [""])[0]
            only_fail = (qs.get("only_failures") or [""])[0] in ("1", "true", "True")
            items = rows[:count]
            if outcome:
                items = [r for r in items if r["outcome"] == outcome]
            elif only_fail:
                items = [r for r in items if r["outcome"] in ("FAILED", "DENIED", "BLOCKED")]
            state["list_calls"] += 1
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "items": items, "next_cursor": None, "count": len(items), "coverage": {},
            }))
        else:
            route.continue_()

    def on_detail(route, request):
        eid = urlsplit(request.url).path.rsplit("/", 1)[-1]
        if detail_delay_routes is not None and eid in detail_delay_routes:
            detail_delay_routes[eid].append(route)
            return
        if eid == "ev-A":
            body = dict(rows[0], message="EVENT_A_MESSAGE_UNIQUE", outcome="SUCCEEDED")
        else:
            body = dict(rows[1], message="EVENT_B_MESSAGE_UNIQUE", outcome="FAILED", attributes={"log_id": 777})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def on_log(route, _request):
        state["log_calls"] += 1
        if state["log_calls"] == 1:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "text": "SENSITIVE-LOG-CONTENT-TAIL", "offset": 0, "next_offset": 1024, "total_bytes": 4096, "sha256": "b" * 64,
            }))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "text": "SECOND-SLICE-CONTENT", "offset": 1024, "next_offset": 2048, "total_bytes": 4096, "sha256": "b" * 64,
            }))

    page.route(re.compile(r".*/api/v1/projects/1/diagnostics/events(\?.*)?$"), on_events)
    page.route(re.compile(r".*/api/v1/(?:projects/1|system)/diagnostics/events/[^/?]+(\?.*)?$"), on_detail)
    page.route(re.compile(r".*/api/v1/(?:projects/1|system)/diagnostics/logs/\d+(\?.*)?$"), on_log)
    page.route(re.compile(r".*/api/v1/(?:projects/1|system)/diagnostics/stream(\?.*)?$"), lambda r: r.fulfill(status=200, headers={"Content-Type": "text/event-stream"}, body=": keepalive\n\n"))
    return state


def cleanup_route(page, patterns: list[str]) -> None:
    for pat in patterns:
        try:
            page.unroute(pat)
        except Exception:  # noqa: BLE001
            pass
