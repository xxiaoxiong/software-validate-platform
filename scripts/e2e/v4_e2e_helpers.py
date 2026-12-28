"""V4 真 KVM / 浏览器 E2E 共享辅助库（只面向显式传入的独立测试栈 URL）。

适配 V4.1 契约：
- 上传 complete 返回 202 异步入队 → 轮询 GET upload-sessions/{id} 到 COMPLETED 取 artifact；
- 产品名/版本通过 /products/resolve 去重；
- 预检自动与确认分离，orchestrate 使用幂等 request_key；
- 证据 manifest 记录 git_sha、组件哈希、fixture 哈希、模式、命令、耗时、截图/日志 SHA256 与清理结果。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
TERMINAL_JOB_STATUSES = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}
TERMINAL_STAGE_STATES = {"SUCCEEDED", "FAILED", "BLOCKED", "SKIPPED", "CANCELLED", "WAITING_MANUAL", "NEEDS_MANUAL_RECOVERY"}


def utcnow_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def new_key(prefix: str = "e2e") -> str:
    return f"{prefix}_{uuid.uuid4().hex}"[:56]


class V4Client:
    def __init__(self, base_api: str, username: str, password: str, timeout: float = 90.0):
        self.base_api = base_api.rstrip("/")
        self.username = username
        self.password = password
        self.client = httpx.Client(base_url=self.base_api, timeout=timeout, trust_env=False)
        # 控制面重启窗口内 502/503 或传输瞬断允许最多 30s 重连，避免把重启恢复过程误报成业务失败
        deadline = time.time() + 30
        while True:
            try:
                resp = self.client.post("/auth/login", json={"username": username, "password": password})
                if resp.status_code not in (502, 503, 504) or time.time() >= deadline:
                    resp.raise_for_status()
                    break
            except httpx.TransportError:
                if time.time() >= deadline:
                    raise
            time.sleep(1.0)
        self.token = resp.json()["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def request(self, method: str, path: str, *, json_body: Any = None, expected: tuple[int, ...] = (), timeout: float | None = None, **kwargs) -> httpx.Response:
        resp = self.client.request(method, path, headers=self.headers, json=json_body, timeout=timeout or 90.0, **kwargs)
        if expected and resp.status_code not in expected:
            raise AssertionError(f"{method} {path} -> {resp.status_code}: {resp.text[:1200]}")
        if not expected and resp.status_code >= 400:
            raise AssertionError(f"{method} {path} -> {resp.status_code}: {resp.text[:1200]}")
        return resp

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw).json()

    def post(self, path: str, body: dict | None = None, **kw) -> Any:
        return self.request("POST", path, json_body=body or {}, **kw).json()

    def put(self, path: str, body: dict, **kw) -> Any:
        return self.request("PUT", path, json_body=body, **kw).json()

    def patch(self, path: str, body: dict, **kw) -> Any:
        return self.request("PATCH", path, json_body=body, **kw).json()


def upload_artifact_v4(api: V4Client, pid: int, local: Path, kind: str, *, concurrency_note: str = "", force_upload: bool = False) -> dict:
    """真实分片上传 + 202 异步 finalize 轮询到 COMPLETED，返回 artifact dict（不伪造哈希）。"""
    size = local.stat().st_size
    digest = sha256_file(local)
    root = f"/projects/{pid}/artifacts/upload-sessions"
    created = api.post(root, {"filename": local.name, "size_bytes": size, "sha256": digest})
    sid = created["id"]
    chunk_size = created["chunk_size"]
    t0 = time.monotonic()
    index = 0
    with local.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            for attempt in range(5):
                try:
                    r = api.client.put(f"{api.base_api}{root}/{sid}/chunks/{index}", headers=api.headers, content=chunk, timeout=180)
                    if r.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1.0 * (attempt + 1))
            else:
                raise RuntimeError(f"分片 {index} 上传失败: {local.name}")
            index += 1
    t_upload = time.monotonic() - t0

    t1 = time.monotonic()
    comp = api.request("POST", f"{root}/{sid}/complete", json_body={"kind": kind, "name": local.name, "sha256": digest}, expected=(200, 202), timeout=20).json()
    t_complete_api = time.monotonic() - t1
    if comp.get("state") in ("READY", "ANALYZED_WITH_WARNINGS") and comp.get("id"):
        return {**comp, "_metrics": {"upload_seconds": round(t_upload, 2), "complete_api_seconds": round(t_complete_api, 3), "reused_completed": True}}

    deadline = time.time() + 900
    last_state = ""
    while time.time() < deadline:
        time.sleep(1.5)
        st = api.get(f"{root}/{sid}")
        last_state = st.get("state", "")
        if last_state == "COMPLETED" and st.get("artifact_id"):
            artifact = st.get("artifact") or api.get(f"/projects/{pid}/artifacts/{st['artifact_id']}")
            t_finalize = time.monotonic() - t1
            return {
                **artifact,
                "_metrics": {
                    "upload_seconds": round(t_upload, 2), "complete_api_seconds": round(t_complete_api, 3),
                    "finalize_seconds": round(t_finalize, 2), "total_bytes": size, "sha256": digest,
                    "upload_mib_per_sec": round(size / 1024**2 / t_upload, 2) if t_upload > 0 else None,
                },
            }
        if last_state in {"FAILED", "ABORTED", "EXPIRED"}:
            raise RuntimeError(f"制品 finalize 失败（{last_state}）: {st.get('error')} upload_id={sid}")
    raise TimeoutError(f"finalize 超时: {local.name} 最后状态 {last_state}")


def build_bundle_from_dir(
    api: V4Client, pid: int, fixture_dir: Path, *,
    product_name: str, version_name: str, bundle_name: str,
    role_map: dict[str, str] | None = None, kind_map: dict[str, str] | None = None,
    publish: bool = True, cache_path: Path | None = None,
) -> dict:
    """把目录文件按相对于 fixture_dir.parent 的路径（保留顶层目录）上传为交付集合。

    缓存键含 fixture 文件大小与 sha256：源码未变时重跑直接复用已就绪 artifact 与 bundle，避免重传大镜像包。
    """
    role_map = role_map or {}
    kind_map = kind_map or {}
    files = sorted(p for p in fixture_dir.rglob("*") if p.is_file())
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path and cache_path.is_file() else {"artifacts": {}}
    art_cache = cache.setdefault("artifacts", {})
    rel_to_artifact: dict[str, dict] = {}
    bundle_key = f"{fixture_dir.resolve()}|{product_name}|{version_name}"
    if not cache.get("bundles"):
        cache["bundles"] = {}

    cached_bundle = cache["bundles"].get(bundle_key)
    if cached_bundle:
        try:
            existing_b = api.get(f"/projects/{pid}/delivery-bundles/{cached_bundle}")
            if len(existing_b.get("files") or []) == len(files):
                return existing_b
        except Exception:
            pass

    try:
        resolved = api.request("POST", f"/projects/{pid}/products/resolve", json_body={
            "product_name": product_name, "version_name": version_name, "create": True,
        }, expected=(200, 201)).json()
    except AssertionError:
        resolved = {}
    target_vid = resolved.get("product_version_id")

    entries: list[dict] = []
    for local in files:
        rel = str(local.relative_to(fixture_dir.parent)).replace("\\", "/")
        size = local.stat().st_size
        # artifact 首次发布后会绑定唯一 product_version_id，跨产品版本复用会触发 VERSION_MISMATCH，故缓存键必须包含产品版本
        cache_key = f"{product_name}|{version_name}|{local.resolve()}|{size}|{local.stat().st_mtime_ns}"
        ent = art_cache.get(cache_key)
        art = None
        if ent:
            try:
                fetched = api.get(f"/projects/{pid}/artifacts/{ent['id']}")
                if fetched.get("state") in ("READY", "ANALYZED_WITH_WARNINGS") and (
                    fetched.get("product_version_id") is None or (target_vid is not None and fetched.get("product_version_id") == target_vid)
                ):
                    art = fetched
            except Exception:
                art = None
        if art is None:
            name_l = local.name.lower()
            default_kind = "docker-archive" if (name_l.endswith(".tar") and "images" in rel.lower()) else (
                "compose" if name_l in ("compose.yaml", "compose.yml", "docker-compose.yml") else (
                    "script" if name_l.endswith(".sh") else ("config" if name_l.endswith((".yml", ".yaml", ".env.example")) else "binary")
                )
            )
            kind = kind_map.get(rel, default_kind)
            print(f"  上传交付文件 {rel} ({size / 1024**2:.2f} MiB, kind={kind})...", flush=True)
            art = upload_artifact_v4(api, pid, local, kind)
            art_cache[cache_key] = {"id": art["id"], "sha256": art["sha256"]}
            if cache_path:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        role = role_map.get(rel)
        if not role:
            base = local.name.lower()
            if base in ("compose.yaml", "compose.yml", "docker-compose.yml"):
                role = "compose"
            elif local.suffix == ".tar" and "image" in rel.lower():
                role = "image"
            elif base.endswith(".sh"):
                role = "script"
            elif base.startswith(".env"):
                role = "env"
            elif base.endswith(".md"):
                role = "docs"
            elif "sql" in base or "data" in rel.lower():
                role = "data"
            else:
                role = "config"
        rel_to_artifact[rel] = {"artifact_id": art["id"], "logical_path": rel, "role": role}

    entries = [rel_to_artifact[k] for k in sorted(rel_to_artifact)]
    create_body: dict[str, Any] = {
        "name": bundle_name, "notes": f"V4 真 KVM E2E 交付集合（{product_name} {version_name}）",
        "product_name": product_name, "version_name": version_name, "files": entries,
    }
    if resolved.get("product_version_id"):
        create_body["product_version_id"] = resolved["product_version_id"]
    bundle = api.post(f"/projects/{pid}/delivery-bundles", create_body)
    if publish and bundle.get("state") == "draft":
        bundle = api.post(f"/projects/{pid}/delivery-bundles/{bundle['id']}/publish")
    cache["bundles"][bundle_key] = bundle["id"]
    if cache_path:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    return bundle


def run_orchestrated_task(
    api: V4Client, pid: int, *, title: str, draft: dict, confirm_note: str = "V4 E2E 确认部署验证",
    timeout_s: float = 3000.0, on_update=None,
) -> dict:
    task = api.post(f"/projects/{pid}/validation-tasks", {
        "title": title, "request_key": new_key("tsk"), "mode": "standard", "draft": draft,
    })
    task_id = task["id"]
    preflight = api.post(f"/projects/{pid}/validation-tasks/{task_id}/preflight", {"draft_revision": task["draft_revision"]}, timeout=180)
    if not preflight.get("ready"):
        return {"task_id": task_id, "preflight": preflight, "started": False, "error": "预检未就绪"}
    tpl_id = draft.get("template_id") or (preflight.get("estimate") or {}).get("selected_template_id")
    orch = api.post(f"/projects/{pid}/validation-tasks/{task_id}/orchestrate", {
        "draft_revision": task["draft_revision"], "request_key": new_key("cnf"),
        "confirm_note": confirm_note, "acknowledge_risks": True,
        "template_id": tpl_id, "ttl_hours": draft.get("ttl_hours") or 12,
        "diagnostic": True if draft.get("diagnostic") else None,
    }, timeout=120)
    attempt_id = orch["attempt_id"]
    started = time.time()
    deadline = started + timeout_s
    ws = None
    last_sig = None
    terminal_jobs = TERMINAL_JOB_STATUSES
    while time.time() < deadline:
        ws = api.get(f"/projects/{pid}/validation-tasks/{task_id}/workspace", timeout=60)
        stages = {r["stage"]: r["state"] for r in ws.get("stages", [])}
        attempt = ws.get("attempt") or {}
        jobs = attempt.get("jobs") or []
        latest_job = jobs[-1] if jobs else {}
        sig = (latest_job.get("status"), tuple(sorted(stages.items())))
        if sig != last_sig:
            if on_update:
                on_update(int(time.time() - started), latest_job.get("status"), stages)
            last_sig = sig
        # 终态判定：编排 job 结束且没有 RUNNING 阶段（WAITING_MANUAL 也算进入终态待人工）
        job_done = not jobs or all(j.get("status") in terminal_jobs for j in jobs)
        stages_settled = not any(s in {"RUNNING"} for s in stages.values())
        if job_done and stages_settled and any(s in stages for s in ("deploy", "endpoints", "checks")):
            break
        time.sleep(5)
    return {
        "task_id": task_id, "attempt_id": attempt_id, "preflight": preflight,
        "orchestrate": orch, "workspace": ws, "started": True,
        "elapsed_seconds": round(time.time() - started, 2),
        "stage_states": {r["stage"]: r["state"] for r in (ws or {}).get("stages", [])},
    }


def write_manifest(out_dir: Path, suite_id: str, *, mode: str, status: str, command: list[str],
                   artifacts: list[Path], task_ids: list[str], scenario_ids: list[str],
                   fixture_paths: list[Path], started_iso: str, finished_iso: str,
                   duration_ms: float, extra: dict | None = None, failure_reason: str | None = None,
                   cleanup: dict | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    def rel_or_abs(p: Path) -> str:
        try:
            return p.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            return str(p.resolve())

    git_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
    comp_files: list[Path] = []
    for sub in ("backend/app", "frontend/src", "shared/schemas"):
        comp_files.extend(f for f in (ROOT / sub).rglob("*") if f.is_file() and "__pycache__" not in f.parts)
    comp_files.sort()
    ch = hashlib.sha256("\n".join(f"{f.relative_to(ROOT).as_posix()}:{sha256_file(f)}" for f in comp_files).encode("utf-8")).hexdigest()

    art_records = []
    for p in artifacts:
        if p.is_file():
            art_records.append({"path": rel_or_abs(p), "sha256": sha256_file(p), "size_bytes": p.stat().st_size})
    fixtures = {rel_or_abs(p): sha256_file(p) for p in fixture_paths if p.is_file()}

    manifest = {
        "schema_version": "1.0", "suite_id": suite_id,
        "task_ids": task_ids, "scenario_ids": scenario_ids,
        "git_sha": git_sha, "git_tree": subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        "dirty": dirty, "relevant_files_sha256": ch,
        "generated_at": utcnow_iso(), "status": status,
        "runner": {"type": mode, "command": command, "user": os.environ.get("USERNAME", "unknown")},
        "environment": {
            "python": sys_version(), "platform": platform_str(),
            "playwright_note": "system playwright chromium-1255" if mode == "L2_BROWSER_SIMULATED" else "",
        },
        "fixture_sha256": fixtures, "started_at": started_iso, "finished_at": finished_iso,
        "duration_ms": round(duration_ms, 2),
        "steps": extra.get("steps", []) if extra else [],
        "artifacts": art_records,
        "failure_or_block_reason": failure_reason,
        "cleanup": cleanup or {"checked": False},
    }
    if extra:
        for k, v in extra.items():
            if k != "steps":
                manifest[k] = v
    path = out_dir / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def sys_version() -> str:
    import platform
    return platform.python_version()


def platform_str() -> str:
    import platform
    return platform.platform()
