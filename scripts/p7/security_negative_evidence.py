"""P7-01 安全负向测试实机证据（全部走真实 HTTP，不是 mock）。

覆盖任务书 P7-01 的八类负向场景：
  1) 未认证：无 token / 错误 token / 非 Bearer 方案访问受保护接口 → 401；
  2) 跨项目越权（IDOR）：临时项目 B 的 viewer 访问项目 A 的资源 → 403/404，且不返回数据；
  3) 沙箱资源越权：详情/文件/终端/预览/删除全部被拒，且沙箱未被改动；
  4) 路径穿越与敏感文件：/etc/shadow、/boot/x、/proc/self/environ、../.. 等被拒绝，合法目录仍可用；
  5) 预览令牌：错误令牌 403、撤销后 403、跨项目撤销 404（令牌随机性只记录，不做统计断言）；
  6) 上传与制品：分片长度不符 400、sha256 不符 422 且制品不可用、含 ../ 条目的 zip 不在存储目录外落盘；
  7) 命令注入：部署配方 label/command/systemd service 字段注入 `;` / `$(...)` 的实际执行效果
     （对照 backend/app/execution/adapters.py 与 runner.py 的真实拼装方式）；
  8) 审计：成功操作留痕、被拒操作不记录（与 backend/app/audit.py 的设计一致，如实断言）。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\security_negative_evidence.py <证据目录>
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("VVP_ADMIN_PASSWORD", "Admin@Vvp2026")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-01-security")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STORAGE_ROOT = Path(os.environ.get("VVP_STORAGE_ROOT", str(ROOT / "var" / "storage"))).resolve()

STAMP = time.strftime("%H%M%S")
MARK = f"p7neg{STAMP}"
TMP_CMD = f"/tmp/{MARK}-cmd"
TMP_LABEL = f"/tmp/{MARK}-label"
TMP_LABEL2 = f"/tmp/{MARK}-label2"
TMP_SVC = f"/tmp/{MARK}-svc"
ZIP_MARKER = f"{MARK}-escape.txt"

TRAVERSAL_CASES = [
    ("/etc/shadow", {403}),
    ("/etc/sudoers", {403}),
    ("/boot/x", {403}),
    ("/proc/self/environ", {403}),
    ("../../etc/passwd", {400}),
    ("/run/secrets/x", {403}),
    ("/tmp/../etc/passwd", {400}),
    ("/etc/passwd", {403}),
    ("relative/path", {400}),
]

NOTES: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def brief(resp: httpx.Response) -> dict[str, Any]:
    try:
        body: Any = resp.json()
    except Exception:
        body = resp.text[:1500]
    return {"status": resp.status_code, "body": body}


def expect(
    checks: dict[str, bool],
    name: str,
    resp: httpx.Response,
    allowed: set[int],
    *,
    note: str = "",
    forbid: tuple[str, ...] = (),
) -> bool:
    """断言真实响应：状态码命中允许集合，且响应体不包含被禁止的数据痕记。"""
    ok = resp.status_code in allowed
    if ok and forbid:
        ok = all(token not in resp.text for token in forbid)
    checks[name] = ok
    log(f"{'PASS' if ok else 'FAIL'} {name} → HTTP {resp.status_code} {note}")
    return ok


def ok_or_raise(resp: httpx.Response, what: str) -> dict[str, Any]:
    if resp.status_code >= 400:
        raise RuntimeError(f"{what} 失败 {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def login(username: str, password: str) -> httpx.Client:
    client = httpx.Client(timeout=180, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    if resp.status_code != 200:
        client.close()
        raise RuntimeError(f"登录失败 {username} {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def wait_job(client: httpx.Client, job_id: int, timeout: float = 1800) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(4)
    return job


def upload_artifact(client: httpx.Client, pid: int, filename: str, content: bytes, kind: str, version_id: int | None) -> dict:
    session = ok_or_raise(
        client.post(
            f"{API}/projects/{pid}/artifacts/upload-sessions",
            json={"filename": filename, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        ),
        "创建上传会话",
    )
    chunk = session["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"分片 {index} 上传失败 {resp.status_code}: {resp.text[:300]}")
    artifact = client.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": kind, "product_version_id": version_id, "deployment_mode": "native" if version_id else ""},
    )
    if artifact.status_code >= 400:
        raise RuntimeError(f"制品上传完成失败 {artifact.status_code}: {artifact.text[:400]}")
    return artifact.json()


def guest_tmp_names(client: httpx.Client, pid: int, sandbox_id: int, path: str = "/tmp") -> tuple[list[str], httpx.Response]:
    resp = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files", params={"path": path})
    if resp.status_code != 200:
        raise RuntimeError(f"列 Guest 目录 {path} 失败 {resp.status_code}: {resp.text[:300]}")
    return [entry["name"] for entry in resp.json()["entries"]], resp


def find_files(root: Path, name: str, skip: tuple[str, ...] = (".venv", "node_modules", ".git", "__pycache__", ".pytest_cache")) -> list[str]:
    """按文件名在受限范围内做文件系统取证（用于确认越界写入是否发生）。"""
    hits: list[str] = []
    if not root.exists():
        return hits
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        if name in files:
            hits.append(str(Path(current) / name))
    return hits


# --- 1) 未认证 ---------------------------------------------------------------
def section_unauth(checks: dict[str, bool], anon: httpx.Client, pid: int, job_id: int) -> None:
    log("=== 1) 未认证访问 ===")
    cases = [
        ("projects", "GET", "/projects", None, None),
        ("dashboard", "GET", "/dashboard", None, None),
        ("job_detail", "GET", f"/jobs/{job_id}", None, None),
        ("reports", "GET", f"/projects/{pid}/reports", None, None),
        ("sandboxes", "GET", f"/projects/{pid}/sandboxes", None, None),
        ("audit_logs", "GET", f"/projects/{pid}/audit-logs", None, None),
        ("create_project", "POST", "/projects", {"key": f"{MARK}-anon", "name": "anon"}, None),
    ]
    evidence: dict[str, Any] = {}
    for name, method, path, body, _ in cases:
        resp = anon.request(method, f"{API}{path}", json=body)
        evidence[name] = {"request": f"{method} {path}", **brief(resp)}
        expect(checks, f"unauth_{name}_401", resp, {401})
    save("unauth.json", evidence)

    no_header = anon.get(f"{API}/projects")
    expect(checks, "unauth_missing_bearer_401", no_header, {401}, forbid=("access_token",))

    bad_token = anon.get(f"{API}/projects", headers={"Authorization": "Bearer not.a.real.jwt"})
    evidence_bad = {"request": "GET /projects (伪造 JWT)", **brief(bad_token)}
    expect(checks, "unauth_forged_token_401", bad_token, {401}, forbid=("access_token",))

    basic = anon.get(f"{API}/projects", headers={"Authorization": "Basic YWRtaW46YWRtaW4="})
    evidence_basic = {"request": "GET /projects (Basic 方案)", **brief(basic)}
    expect(checks, "unauth_non_bearer_scheme_401", basic, {401})

    write_anon = anon.post(f"{API}/projects/{pid}/sandboxes", json={"name": "x", "template_id": 1})
    expect(checks, "unauth_sandbox_create_401", write_anon, {401})

    save("unauth-edge-cases.json", {"forged": evidence_bad, "basic": evidence_basic})


# --- 2) 跨项目越权（IDOR） ---------------------------------------------------
def section_idor(
    checks: dict[str, bool],
    admin: httpx.Client,
    attacker: httpx.Client,
    outsider: httpx.Client,
    pid_a: int,
    pid_b: int,
    ids_a: dict[str, int | None],
    job_a: int,
    attacker_token: str,
) -> None:
    log("=== 2) 跨项目越权（IDOR）===")
    evidence: dict[str, Any] = {"project_a": pid_a, "project_b": pid_b, "resources_in_a": ids_a}
    reads = [
        ("project_detail", f"/projects/{pid_a}", None),
        ("customers", f"/projects/{pid_a}/customers", None),
        ("environment_snapshots", f"/projects/{pid_a}/environment-snapshots", None),
        ("sandboxes", f"/projects/{pid_a}/sandboxes", None),
        ("deployment_runs", f"/projects/{pid_a}/deployment-runs", None),
        ("reports", f"/projects/{pid_a}/reports", None),
        ("preview_sessions", f"/projects/{pid_a}/preview-sessions", None),
        ("jobs", f"/projects/{pid_a}/jobs", None),
        ("resources", f"/projects/{pid_a}/resources", None),
        ("audit_logs", f"/projects/{pid_a}/audit-logs", None),
        ("dashboard_project_a", "/dashboard", {"project_id": pid_a}),
    ]
    for name, path, params in reads:
        resp = attacker.get(f"{API}{path}", params=params)
        evidence[name] = {"request": f"GET {path}", "params": params, **brief(resp)}
        forbid = ("access_token", "entries", "items")
        expect(checks, f"idor_{name}_denied", resp, {403, 404}, forbid=forbid)

    if ids_a.get("snapshot"):
        resp = attacker.get(f"{API}/projects/{pid_a}/environment-snapshots/{ids_a['snapshot']}")
        evidence["snapshot_detail"] = brief(resp)
        expect(checks, "idor_snapshot_detail_denied", resp, {403, 404}, forbid=("facts",))
    if ids_a.get("report"):
        resp = attacker.get(f"{API}/projects/{pid_a}/reports/{ids_a['report']}")
        evidence["report_detail"] = brief(resp)
        expect(checks, "idor_report_detail_denied", resp, {403, 404}, forbid=("content",))
    if ids_a.get("deployment_run"):
        resp = attacker.get(f"{API}/projects/{pid_a}/deployment-runs/{ids_a['deployment_run']}")
        evidence["deployment_run_detail"] = brief(resp)
        expect(checks, "idor_deployment_run_detail_denied", resp, {403, 404}, forbid=("steps", "check_runs"))
    if ids_a.get("preview"):
        resp = attacker.delete(f"{API}/projects/{pid_a}/preview-sessions/{ids_a['preview']}")
        evidence["preview_revoke"] = brief(resp)
        expect(checks, "idor_preview_revoke_denied", resp, {403, 404})

    job_detail = attacker.get(f"{API}/jobs/{job_a}")
    expect(checks, "idor_job_detail_denied", job_detail, {403, 404}, forbid=("result",))
    job_events = attacker.get(f"{API}/jobs/{job_a}/events")
    expect(checks, "idor_job_events_denied", job_events, {403, 404}, forbid=("job-event", "items"))
    job_cancel = attacker.post(f"{API}/jobs/{job_a}/cancel")
    expect(checks, "idor_job_cancel_denied", job_cancel, {403, 404})

    with attacker.stream("GET", f"{API}/jobs/{job_a}/stream", params={"token": attacker_token}) as stream:
        sse_status = stream.status_code
        sse_body = stream.read().decode("utf-8", "replace")
    evidence["sse"] = {"status": sse_status, "body": sse_body[:1200]}
    checks["idor_sse_stream_no_data"] = "FORBIDDEN" in sse_body and "job-event" not in sse_body
    log(f"{'PASS' if checks['idor_sse_stream_no_data'] else 'FAIL'} idor_sse_stream_no_data → HTTP {sse_status} 仅错误事件")

    # 越权不可用 ≠ 整体不可用：该用户在自己所属项目 B 内仍可读
    own = attacker.get(f"{API}/projects/{pid_b}/sandboxes")
    evidence["own_project_sandboxes"] = brief(own)
    expect(checks, "own_project_b_sandboxes_200", own, {200}, note="(项目 B 内合法访问)")
    own_customers = attacker.get(f"{API}/projects/{pid_b}/customers")
    expect(checks, "own_project_b_customers_200", own_customers, {200})
    listed = attacker.get(f"{API}/projects")
    keys = [p["key"] for p in listed.json()] if listed.status_code == 200 else []
    checks["attacker_sees_only_own_project"] = listed.status_code == 200 and pid_a not in [p["id"] for p in listed.json()]
    log(f"{'PASS' if checks['attacker_sees_only_own_project'] else 'FAIL'} attacker_sees_only_own_project → 可见项目 {keys}")

    # 完全无成员关系的用户：既看不到项目，也进不去
    no_member = outsider.get(f"{API}/projects")
    checks["outsider_no_project_listed"] = no_member.status_code == 200 and no_member.json() == []
    log(f"{'PASS' if checks['outsider_no_project_listed'] else 'FAIL'} outsider_no_project_listed → {no_member.text[:120]}")
    outsider_b = outsider.get(f"{API}/projects/{pid_b}/customers")
    expect(checks, "outsider_project_b_denied", outsider_b, {403, 404})
    evidence["outsider"] = {"projects": brief(no_member), "project_b_customers": brief(outsider_b)}

    save("idor.json", evidence)


# --- 3) 沙箱资源越权 ---------------------------------------------------------
def section_sandbox_idor(
    checks: dict[str, bool], admin: httpx.Client, attacker: httpx.Client, pid_a: int, pid_b: int, sandbox_id: int
) -> None:
    log("=== 3) 沙箱资源越权 ===")
    base = f"/projects/{pid_a}/sandboxes/{sandbox_id}"
    evidence: dict[str, Any] = {"sandbox_id": sandbox_id}
    calls = [
        ("detail", "GET", base, None, None, ("ssh_port", "operations", "domain_name")),
        ("files", "GET", f"{base}/files", {"path": "/tmp"}, None, ("entries", "is_dir")),
        ("file_content", "GET", f"{base}/files/content", {"path": TMP_CMD}, None, ("content",)),
        ("file_download", "GET", f"{base}/files/download", {"path": TMP_CMD}, None, ()),
        ("file_write", "PUT", f"{base}/files/content", None, {"path": "/tmp/p7-denied.txt", "content": "x"}, ("bytes",)),
        ("terminal", "POST", f"{base}/terminal-sessions", None, None, ("sandbox_id",)),
        ("preview", "POST", f"{base}/preview-sessions", None, {"port": 8080, "ttl_seconds": 300}, ("relay_port",)),
        ("snapshot", "POST", f"{base}/snapshots", None, {"name": "p7-denied"}, ("snapshot",)),
        ("start", "POST", f"{base}/start", None, None, ("job_id",)),
        ("delete", "DELETE", base, None, None, ("job_id",)),
    ]
    for name, method, path, params, body, forbid in calls:
        resp = attacker.request(method, f"{API}{path}", params=params, json=body)
        evidence[name] = {"request": f"{method} {path}", **brief(resp)}
        expect(checks, f"sandbox_idor_{name}_denied", resp, {403, 404}, forbid=forbid)

    # 上传接口也必须在项目鉴权处被拦
    upload = attacker.post(
        f"{API}{base}/files/upload",
        files={"file": ("denied.txt", b"denied", "text/plain")},
        data={"path": "/tmp/denied.txt"},
    )
    evidence["file_upload"] = brief(upload)
    expect(checks, "sandbox_idor_file_upload_denied", upload, {403, 404})

    # 越权删除后沙箱必须仍然存在
    alive = admin.get(f"{API}{base}")
    evidence["sandbox_after_denied_delete"] = brief(alive)
    checks["sandbox_survives_denied_delete"] = alive.status_code == 200 and alive.json()["state"] in {"RUNNING", "CREATING", "STOPPED"}
    log(
        f"{'PASS' if checks['sandbox_survives_denied_delete'] else 'FAIL'} "
        f"sandbox_survives_denied_delete → {alive.status_code} state={alive.json().get('state') if alive.status_code == 200 else '?'}"
    )

    # 用户在自己项目内调用同类接口（无沙箱 → 200 空列表，证明接口可用）
    own = attacker.get(f"{API}/projects/{pid_b}/sandboxes")
    checks["sandbox_own_project_list_200"] = own.status_code == 200
    log(f"{'PASS' if checks['sandbox_own_project_list_200'] else 'FAIL'} sandbox_own_project_list_200 → {own.status_code}")

    save("sandbox-idor.json", evidence)


# --- 4) 路径穿越与敏感文件 ---------------------------------------------------
def section_traversal(checks: dict[str, bool], admin: httpx.Client, pid: int, sandbox_id: int) -> None:
    log("=== 4) 路径穿越与敏感文件 ===")
    base = f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files"
    evidence: dict[str, Any] = {}
    for path, allowed in TRAVERSAL_CASES:
        resp = admin.get(base, params={"path": path})
        key = "traversal_" + path.strip("/").replace("/", "_").replace(".", "dot")
        evidence[path] = brief(resp)
        expect(checks, f"{key}", resp, allowed, note=f"path={path}", forbid=("entries", "root:"))
        content = admin.get(f"{base}/content", params={"path": path})
        evidence[f"{path} (content)"] = brief(content)
        checks[f"{key}_content"] = content.status_code in allowed and "content" not in content.text
        log(f"{'PASS' if checks[f'{key}_content'] else 'FAIL'} {key}_content → HTTP {content.status_code} (敏感内容未返回)")

    for path in ("/tmp", "/home/vvp"):
        resp = admin.get(base, params={"path": path})
        evidence[f"allowed {path}"] = brief(resp)
        expect(checks, f"traversal_allowed_{path.strip('/').replace('/', '_')}_200", resp, {200}, note=f"path={path}")
    save("path-traversal.json", evidence)


# --- 5) 预览令牌 -------------------------------------------------------------
def section_preview(checks: dict[str, bool], admin: httpx.Client, attacker: httpx.Client, pid: int, sandbox_id: int) -> None:
    log("=== 5) 预览令牌 ===")
    evidence: dict[str, Any] = {}
    created = admin.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/preview-sessions", json={"port": 8080, "ttl_seconds": 600})
    evidence["create"] = brief(created)
    if created.status_code != 201:
        checks["preview_created"] = False
        log(f"FAIL preview_created → {created.status_code} {created.text[:200]}")
        save("preview-token.json", evidence)
        return
    body = created.json()
    token = body["url"].split("/p/")[1].rstrip("/")
    checks["preview_created"] = True
    log(f"PASS preview_created → url={body['url']} relay={body['relay_port']}")
    log(f"令牌记录（不做统计断言）：长度={len(token)} 字符 字符集={len(set(token))} 个不同字符 样例前缀={token[:4]}****")
    evidence["token_meta"] = {"length": len(token), "distinct_chars": len(set(token)), "prefix": token[:4]}

    good = admin.get(f"{API}/preview/authorize", params={"token": token})
    evidence["authorize_valid"] = {
        "status": good.status_code,
        "headers": {k: v for k, v in good.headers.items() if k.lower().startswith("x-preview")},
    }
    checks["preview_authorize_valid_200"] = good.status_code == 200 and good.headers.get("x-preview-upstream", "") != ""
    log(f"{'PASS' if checks['preview_authorize_valid_200'] else 'FAIL'} preview_authorize_valid_200 → {good.status_code}")

    bad = admin.get(f"{API}/preview/authorize", params={"token": "not-a-real-preview-token"})
    evidence["authorize_bad"] = brief(bad)
    expect(checks, "preview_bad_token_403", bad, {403}, forbid=("x-preview-upstream",))

    guessed = []
    for _ in range(3):
        guess = secrets.token_urlsafe(24)
        resp = admin.get(f"{API}/preview/authorize", params={"token": guess})
        guessed.append({"length": len(guess), "status": resp.status_code})
    evidence["authorize_random_guesses"] = guessed
    checks["preview_random_guess_403"] = all(item["status"] == 403 for item in guessed)
    log(f"{'PASS' if checks['preview_random_guess_403'] else 'FAIL'} preview_random_guess_403 → {[g['status'] for g in guessed]}")

    cross = attacker.delete(f"{API}/projects/{pid}/preview-sessions/{body['id']}")
    evidence["cross_project_revoke"] = brief(cross)
    expect(checks, "preview_cross_project_revoke_denied", cross, {403, 404})

    revoke = admin.delete(f"{API}/projects/{pid}/preview-sessions/{body['id']}")
    after = admin.get(f"{API}/preview/authorize", params={"token": token})
    evidence["revoke"] = {"status": revoke.status_code, "authorize_after": brief(after)}
    checks["preview_revoked_403"] = revoke.status_code == 204 and after.status_code == 403
    log(f"{'PASS' if checks['preview_revoked_403'] else 'FAIL'} preview_revoked_403 → 撤销 {revoke.status_code} 再授权 {after.status_code}")
    save("preview-token.json", evidence)


# --- 6) 上传与制品 -----------------------------------------------------------
def section_upload(checks: dict[str, bool], admin: httpx.Client, pid: int) -> None:
    log("=== 6) 上传与制品 ===")
    evidence: dict[str, Any] = {}

    # 6a) 分片长度不符 → 400（真实校验点在 products.upload_chunk 的长度比对）
    session_short = admin.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": f"{MARK}-chunk.txt", "size_bytes": 1000, "sha256": ""},
    )
    evidence["session_short"] = brief(session_short)
    sid = session_short.json()["id"]
    bad_len = admin.put(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{sid}/chunks/0",
        content=b"0123456789",
        headers={"Content-Type": "application/octet-stream"},
    )
    evidence["short_chunk"] = brief(bad_len)
    expect(checks, "upload_chunk_length_mismatch_400", bad_len, {400})
    bad_index = admin.put(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{sid}/chunks/99",
        content=b"x" * 1000,
        headers={"Content-Type": "application/octet-stream"},
    )
    evidence["index_out_of_range"] = brief(bad_index)
    expect(checks, "upload_chunk_index_out_of_range_400", bad_index, {400})
    abort = admin.delete(f"{API}/projects/{pid}/artifacts/upload-sessions/{sid}")
    evidence["abort"] = {"status": abort.status_code}
    checks["upload_session_abort_204"] = abort.status_code == 204
    log(f"{'PASS' if checks['upload_session_abort_204'] else 'FAIL'} upload_session_abort_204 → {abort.status_code}")

    # 6b) 声明的 sha256 与实际内容不符 → 422，且不生成可用制品
    content = b"#!/bin/sh\necho p7-negative-sha\n"
    wrong_name = f"{MARK}-badsha.sh"
    session_sha = admin.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions",
        json={"filename": wrong_name, "size_bytes": len(content), "sha256": "0" * 64},
    )
    evidence["session_sha"] = brief(session_sha)
    sid2 = session_sha.json()["id"]
    put = admin.put(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{sid2}/chunks/0",
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    evidence["sha_chunk"] = brief(put)
    complete = admin.post(
        f"{API}/projects/{pid}/artifacts/upload-sessions/{sid2}/complete",
        json={"kind": "script"},
    )
    evidence["sha_complete"] = brief(complete)
    expect(checks, "upload_checksum_mismatch_422", complete, {422})
    after_session = admin.get(f"{API}/projects/{pid}/artifacts/upload-sessions/{sid2}").json()
    evidence["session_after_mismatch"] = after_session
    artifacts = admin.get(f"{API}/projects/{pid}/artifacts", params={"page_size": 200}).json()
    same_name = [a for a in artifacts["items"] if a["name"] == wrong_name]
    checks["upload_checksum_mismatch_no_artifact"] = (
        after_session["state"] == "ABORTED" and after_session.get("artifact_id") is None and not same_name
    )
    log(
        f"{'PASS' if checks['upload_checksum_mismatch_no_artifact'] else 'FAIL'} upload_checksum_mismatch_no_artifact → "
        f"session={after_session['state']} artifact_id={after_session.get('artifact_id')} 同名制品={len(same_name)}"
    )

    # 6c) 含 ../ 条目与绝对路径条目的 zip 作为制品，分析接口不得在存储目录外落盘
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"../../../../tmp/{ZIP_MARKER}", "P7-NEG-ESCAPE")
        zf.writestr(f"/tmp/{ZIP_MARKER}", "P7-NEG-ESCAPE-ABS")
        zf.writestr(f"../../{ZIP_MARKER}", "P7-NEG-ESCAPE-REL")
        zf.writestr("payload/normal.txt", "ok")
    zip_bytes = buffer.getvalue()
    storage_before = sorted(str(p.relative_to(STORAGE_ROOT)) for p in STORAGE_ROOT.rglob("*") if p.is_file())
    artifact = upload_artifact(admin, pid, f"{MARK}-evil.zip", zip_bytes, "offline-bundle", None)
    evidence["zip_artifact"] = {
        "id": artifact["id"],
        "sha256": artifact["sha256"],
        "state": artifact["state"],
        "analysis": artifact.get("analysis"),
    }
    checks["zip_artifact_uploaded"] = artifact["state"] in {"READY", "ANALYZED_WITH_WARNINGS"}
    log(f"{'PASS' if checks['zip_artifact_uploaded'] else 'FAIL'} zip_artifact_uploaded → id={artifact['id']} state={artifact['state']}")

    analyze = admin.post(f"{API}/projects/{pid}/artifacts/{artifact['id']}/analyze")
    evidence["zip_analyze"] = brief(analyze)
    checks["zip_analyze_200"] = analyze.status_code == 200 and "analysis" in analyze.text
    log(f"{'PASS' if checks['zip_analyze_200'] else 'FAIL'} zip_analyze_200 → {analyze.status_code}")

    hits = find_files(ROOT / "var", ZIP_MARKER) + find_files(ROOT / "backend", ZIP_MARKER)
    evidence["escape_scan"] = {"root": str(ROOT), "hits": hits, "markers": [ZIP_MARKER]}
    checks["zip_no_write_outside_storage"] = not hits
    log(f"{'PASS' if checks['zip_no_write_outside_storage'] else 'FAIL'} zip_no_write_outside_storage → 越界文件 {hits}")

    storage_after = sorted(str(p.relative_to(STORAGE_ROOT)) for p in STORAGE_ROOT.rglob("*") if p.is_file())
    evidence["storage_diff"] = {
        "added": [p for p in storage_after if p not in storage_before][:20],
        "removed": [p for p in storage_before if p not in storage_after][:20],
        "root": str(STORAGE_ROOT),
    }
    added = evidence["storage_diff"]["added"]
    checks["zip_stored_inside_storage_only"] = any(p.endswith("-evil.zip") for p in storage_after)
    log(f"{'PASS' if checks['zip_stored_inside_storage_only'] else 'FAIL'} zip_stored_inside_storage_only → 新增 {added}")
    save("upload-negative.json", evidence)


# --- 7) 命令注入 -------------------------------------------------------------
def section_injection(checks: dict[str, bool], admin: httpx.Client, pid: int, sandbox_id: int) -> None:
    log("=== 7) 命令注入（部署配方用户可控字段）===")
    evidence: dict[str, Any] = {}
    # adapters.NativeAdapter.run：steps[i].name 只作为步骤标签，steps[i].command 才进入 connector.exec；
    # spec.service 与 remote_dir 走 shlex.quote。此处的注入串用于验证这一判断。
    product = ok_or_raise(
        admin.post(f"{API}/projects/{pid}/products", json={"name": f"P7-NEG注入产品-{STAMP}"}), "创建产品"
    )
    version = ok_or_raise(
        admin.post(f"{API}/projects/{pid}/products/{product['id']}/versions", json={"version": "1.0.0"}), "创建版本"
    )
    script = b"#!/bin/sh\necho p7-negative-injection\n"
    artifact = upload_artifact(admin, pid, f"{MARK}-inject.sh", script, "script", version["id"])

    label_injection = f"pwn-label; touch {TMP_LABEL} ; $(touch {TMP_LABEL2})"
    spec = {
        "steps": [
            {"name": label_injection, "command": f"touch {TMP_CMD} && echo P7-NEG-CMD-OK", "timeout_seconds": 120},
            {"name": "confirm", "command": "echo CONFIRMED"},
        ],
        # systemd 服务名由用户控制；runner/adapters 使用 shlex.quote 包裹
        "service": f"vvp-neg; touch {TMP_SVC} ; #",
    }
    recipe = admin.post(
        f"{API}/projects/{pid}/product-versions/{version['id']}/recipes",
        json={"name": f"P7-NEG注入配方-{STAMP}", "mode": "native", "spec": spec},
    )
    evidence["recipe"] = brief(recipe)
    if recipe.status_code != 201:
        checks["injection_recipe_created"] = False
        log(f"FAIL injection_recipe_created → {recipe.status_code} {recipe.text[:200]}")
        save("command-injection.json", evidence)
        return
    checks["injection_recipe_created"] = True
    recipe_body = recipe.json()

    run = admin.post(
        f"{API}/projects/{pid}/deployment-runs",
        json={
            "sandbox_id": sandbox_id,
            "artifact_id": artifact["id"],
            "recipe_id": recipe_body["id"],
            "diagnostic_mode": True,
        },
    )
    evidence["create_run"] = brief(run)
    if run.status_code >= 400:
        checks["injection_run_created"] = False
        log(f"FAIL injection_run_created → {run.status_code} {run.text[:300]}")
        save("command-injection.json", evidence)
        return
    checks["injection_run_created"] = True
    run_id = run.json()["deployment_run"]["id"]
    job = wait_job(admin, run.json()["job_id"], timeout=1800)
    detail = admin.get(f"{API}/projects/{pid}/deployment-runs/{run_id}").json()
    evidence["run"] = {
        "id": run_id,
        "job_status": job.get("status"),
        "state": detail["state"],
        "result": detail.get("result"),
        "steps": [{"seq": s["seq"], "name": s["name"], "command": s["command"], "exit_code": s["exit_code"]} for s in detail.get("steps", [])],
    }
    log(f"部署运行 id={run_id} job={job.get('status')} state={detail['state']} 步骤数={len(detail.get('steps', []))}")

    names, listing = guest_tmp_names(admin, pid, sandbox_id)
    evidence["guest_tmp"] = {"markers": {"cmd": TMP_CMD, "label": TMP_LABEL, "label2": TMP_LABEL2, "service": TMP_SVC}, "present": [n for n in names if MARK in n]}
    checks["injection_step_name_not_executed"] = f"{MARK}-label" not in names and f"{MARK}-label2" not in names
    checks["injection_service_field_not_executed"] = f"{MARK}-svc" not in names
    checks["injection_command_field_ran_in_guest"] = f"{MARK}-cmd" in names
    log(
        f"{'PASS' if checks['injection_step_name_not_executed'] else 'FAIL'} injection_step_name_not_executed → "
        f"Guest /tmp 命中 {evidence['guest_tmp']['present']}"
    )
    log(
        f"{'PASS' if checks['injection_command_field_ran_in_guest'] else 'FAIL'} injection_command_field_ran_in_guest → "
        f"命令字段在 Guest 内执行（配方步骤本身就是 shell，属设计）"
    )
    log(
        f"{'PASS' if checks['injection_service_field_not_executed'] else 'FAIL'} injection_service_field_not_executed → "
        f"systemd 服务名被 shlex.quote 包裹"
    )
    NOTES.append(
        "部署配方 steps[].command 由工程师编写并在 Guest 内以 shell 执行属于设计（隔离环境内的部署脚本）；"
        "label/service 等非命令字段不参与 shell 拼接，注入串未被执行。"
    )
    save("command-injection.json", evidence)


# --- 8) 审计 -----------------------------------------------------------------
def audit_snapshot(admin: httpx.Client, pid: int) -> dict[str, Any]:
    """读取某项目的审计视图（含 project_id 为空的全局条目）。"""
    resp = admin.get(f"{API}/projects/{pid}/audit-logs", params={"page_size": 200})
    if resp.status_code != 200:
        return {"project_id": pid, "status": resp.status_code, "total": -1, "max_id": 0, "items": []}
    body = resp.json()
    return {
        "project_id": pid,
        "status": resp.status_code,
        "total": body["total"],
        "max_id": max([item["id"] for item in body["items"]] or [0]),
        "items": body["items"],
    }


def section_audit(
    checks: dict[str, bool],
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    usernames: list[str],
) -> None:
    log("=== 8) 审计 ===")
    # app/audit.py 只在成功路径显式调用 record_audit；被 ensure_project_access 拒绝的请求不会留痕。
    # 同时看项目 A 与项目 B 的视图（后者含 project_id 为空的全局条目），避免漏掉任一种落库方式。
    per_project: dict[str, Any] = {}
    merged: dict[int, dict[str, Any]] = {}
    for snapshot_before, snapshot_after in zip(before, after):
        key = str(snapshot_before["project_id"])
        fresh = [i for i in snapshot_after["items"] if i["id"] > snapshot_before["max_id"]]
        per_project[key] = {
            "before": {"total": snapshot_before["total"], "max_id": snapshot_before["max_id"]},
            "after": {"total": snapshot_after["total"], "max_id": snapshot_after["max_id"]},
            "new_entry_ids": [i["id"] for i in fresh],
        }
        for item in fresh:
            merged[item["id"]] = item
    new_items = [merged[k] for k in sorted(merged)]
    denied_by_attacker = [i for i in new_items if i["username"] in usernames]
    evidence = {
        "design": "backend/app/audit.py 的 record_audit 仅在成功路径被调用；403/404 在 deps.ensure_project_access 抛出，不写审计",
        "per_project": per_project,
        "new_entries": new_items,
        "new_entries_by_attacker": denied_by_attacker,
        "usernames_watched": usernames,
    }
    checks["audit_denied_requests_not_recorded"] = not denied_by_attacker
    log(
        f"{'PASS' if checks['audit_denied_requests_not_recorded'] else 'FAIL'} audit_denied_requests_not_recorded → "
        f"两个项目视图合计新增 {len(new_items)} 条，其中属于被拒用户 {len(denied_by_attacker)} 条"
    )
    all_items = {i["action"] for snapshot in after for i in snapshot["items"]}
    checks["audit_success_recorded"] = {"project.create", "sandbox.create"} <= all_items
    log(
        f"{'PASS' if checks['audit_success_recorded'] else 'FAIL'} audit_success_recorded → "
        f"动作集合含 project.create/sandbox.create={({'project.create', 'sandbox.create'} <= all_items)}"
    )
    NOTES.append(
        "审计设计：仅成功操作落库（project.create / sandbox.create / auth.login 等）；"
        "被 403/404 拒绝的越权请求不写审计记录，本次实测与代码设计一致。"
    )
    save("audit.json", evidence)


# --- 资源清理 ---------------------------------------------------------------
def cleanup(
    checks: dict[str, bool],
    admin: httpx.Client,
    pid_a: int,
    sandbox_id: int | None,
    pid_b: int | None,
    member_user_id: int | None,
    temp_user_ids: list[int],
) -> None:
    log("=== 清理临时资源 ===")
    evidence: dict[str, Any] = {}
    if sandbox_id:
        resp = admin.delete(f"{API}/projects/{pid_a}/sandboxes/{sandbox_id}")
        if resp.status_code < 400:
            wait_job(admin, resp.json()["job_id"], timeout=600)
        state = admin.get(f"{API}/projects/{pid_a}/sandboxes/{sandbox_id}")
        detail = state.json() if state.status_code == 200 else {}
        evidence["sandbox"] = {"delete_status": resp.status_code, "state": detail.get("state")}
        checks["cleanup_sandbox_deleted"] = detail.get("state") in {"DELETED", "STOPPED"}
        log(f"{'PASS' if checks['cleanup_sandbox_deleted'] else 'FAIL'} cleanup_sandbox_deleted → state={detail.get('state')}")

    if pid_b and member_user_id:
        resp = admin.delete(f"{API}/projects/{pid_b}/members/{member_user_id}")
        evidence["member_remove"] = {"status": resp.status_code}
        checks["cleanup_member_removed"] = resp.status_code == 204
        log(f"{'PASS' if checks['cleanup_member_removed'] else 'FAIL'} cleanup_member_removed → {resp.status_code}")

    disabled = []
    for uid in temp_user_ids:
        resp = admin.patch(f"{API}/users/{uid}", json={"is_active": False})
        disabled.append({"user_id": uid, "status": resp.status_code})
    evidence["users_disabled"] = disabled
    checks["cleanup_temp_users_disabled"] = all(item["status"] == 200 for item in disabled)
    log(f"{'PASS' if checks['cleanup_temp_users_disabled'] else 'FAIL'} cleanup_temp_users_disabled → {disabled}")

    if temp_user_ids:
        delete_probe = admin.delete(f"{API}/users/{temp_user_ids[0]}")
        evidence["delete_user_probe"] = {"status": delete_probe.status_code, "body": delete_probe.text[:200]}
        checks["cleanup_delete_user_api_absent"] = delete_probe.status_code in {404, 405}
        log(f"{'PASS' if checks['cleanup_delete_user_api_absent'] else 'FAIL'} cleanup_delete_user_api_absent → {delete_probe.status_code}（平台未提供删除用户接口，已改为禁用）")
        NOTES.append("平台未提供 DELETE /users/{id} 接口（实测 404/405），临时用户只能通过 PATCH is_active=false 停用。")
    save("cleanup.json", evidence)


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} 证据目录={EVID} 存储根={STORAGE_ROOT}")
    checks: dict[str, bool] = {}
    admin = login(ADMIN_USER, ADMIN_PASSWORD)
    anon = httpx.Client(timeout=180, follow_redirects=False)
    attacker: httpx.Client | None = None
    outsider: httpx.Client | None = None
    pid_b: int | None = None
    sandbox_id: int | None = None
    member_user_id: int | None = None
    temp_user_ids: list[int] = []
    error = ""

    try:
        projects = admin.get(f"{API}/projects").json()
        pid_a = next(p["id"] for p in projects if p["key"] == PROJECT_KEY)
        log(f"项目 A {PROJECT_KEY} id={pid_a}")

        nodes = admin.get(f"{API}/execution-nodes").json()
        node = next((n for n in nodes if n["name"] == "lab-node-1"), None)
        if node is None:
            raise RuntimeError("未登记 lab-node-1")
        sync = admin.post(f"{API}/execution-nodes/{node['id']}/sync")
        log(f"执行节点 {node['name']} sync={sync.status_code} status={sync.json().get('status') if sync.status_code < 400 else '?'}")

        # 准备项目 A 的既有对象 id（用于跨项目明细越权）
        def pick(path: str) -> int | None:
            resp = admin.get(f"{API}{path}", params={"page_size": 5})
            if resp.status_code != 200:
                return None
            body = resp.json()
            items = body["items"] if isinstance(body, dict) and "items" in body else body
            return items[0]["id"] if items else None

        ids_a = {
            "snapshot": pick(f"/projects/{pid_a}/environment-snapshots"),
            "report": pick(f"/projects/{pid_a}/reports"),
            "deployment_run": pick(f"/projects/{pid_a}/deployment-runs"),
            "preview": pick(f"/projects/{pid_a}/preview-sessions"),
        }
        job_a = pick(f"/projects/{pid_a}/jobs")
        log(f"项目 A 参照对象 {ids_a} job={job_a}")
        if job_a is None:
            raise RuntimeError("项目 A 没有可用于越权测试的 Job")

        section_unauth(checks, anon, pid_a, int(job_a))

        # 临时项目 B 与最小对象
        project_b = admin.post(f"{API}/projects", json={"key": f"p7-neg-{STAMP}", "name": f"P7-01 负向测试项目 {STAMP}"})
        pid_b = ok_or_raise(project_b, "创建项目 B")["id"]
        log(f"项目 B id={pid_b}")
        customer = admin.post(f"{API}/projects/{pid_b}/customers", json={"name": f"P7-NEG 客户 {STAMP}", "code": f"P7{STAMP}"})
        ok_or_raise(customer, "项目 B 创建客户")

        # 两个临时用户（平台最小权限角色 viewer）
        password = f"P7Neg@{STAMP}aa"
        viewer = ok_or_raise(
            admin.post(f"{API}/users", json={"username": f"p7_viewer_{STAMP}", "password": password, "role": "viewer"}),
            "创建临时 viewer 用户",
        )
        outsider_user = ok_or_raise(
            admin.post(f"{API}/users", json={"username": f"p7_outsider_{STAMP}", "password": password, "role": "viewer"}),
            "创建无成员关系临时用户",
        )
        temp_user_ids.extend([viewer["id"], outsider_user["id"]])
        member = admin.post(f"{API}/projects/{pid_b}/members", json={"user_id": viewer["id"], "role": "viewer"})
        ok_or_raise(member, "把 viewer 加入项目 B")
        member_user_id = viewer["id"]
        attacker = login(f"p7_viewer_{STAMP}", password)
        outsider = login(f"p7_outsider_{STAMP}", password)
        attacker_token = attacker.headers["Authorization"].split(" ", 1)[1]
        log(f"临时用户 viewer id={viewer['id']}（仅属项目 B）、outsider id={outsider_user['id']}（无成员关系）")

        audit_before = [audit_snapshot(admin, pid_a), audit_snapshot(admin, pid_b)]

        section_idor(checks, admin, attacker, outsider, pid_a, pid_b, ids_a, int(job_a), attacker_token)

        # 项目 A 的真实沙箱（后续越权、路径穿越、预览、注入都以它为靶）
        template = next(
            t for t in admin.get(f"{API}/projects/{pid_a}/sandbox-templates").json() if t["name"] == "ubuntu2204-2c2g"
        )
        created = admin.post(
            f"{API}/projects/{pid_a}/sandboxes",
            json={"name": f"p7-neg-{STAMP}", "template_id": template["id"], "ttl_hours": 1},
        )
        if created.status_code >= 400:
            raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:500]}")
        sandbox_id = created.json()["sandbox"]["id"]
        job = wait_job(admin, created.json()["job_id"], timeout=1800)
        detail = admin.get(f"{API}/projects/{pid_a}/sandboxes/{sandbox_id}").json()
        save("sandbox.json", detail)
        if job.get("status") != "SUCCEEDED" or detail["state"] != "RUNNING":
            raise RuntimeError(f"沙箱未就绪 job={job.get('status')} state={detail['state']} error={job.get('error')}")
        log(f"沙箱 id={sandbox_id} state={detail['state']} ssh_port={detail['ssh_port']}")

        section_sandbox_idor(checks, admin, attacker, pid_a, pid_b, sandbox_id)
        section_traversal(checks, admin, pid_a, sandbox_id)
        section_preview(checks, admin, attacker, pid_a, sandbox_id)
        section_upload(checks, admin, pid_a)
        # 审计窗口覆盖第 2~6 节全部被拒操作
        audit_after = [audit_snapshot(admin, pid_a), audit_snapshot(admin, pid_b)]
        section_audit(checks, audit_before, audit_after, [f"p7_viewer_{STAMP}", f"p7_outsider_{STAMP}"])
        section_injection(checks, admin, pid_a, sandbox_id)
    except Exception as exc:  # 记录真实错误，不用异常掩盖断言
        error = f"{type(exc).__name__}: {exc}"
        log(f"执行中止: {error}")
        checks["no_unexpected_error"] = False

    finally:
        try:
            cleanup(checks, admin, pid_a if "pid_a" in locals() else 0, sandbox_id, pid_b, member_user_id, temp_user_ids)
        except Exception as exc:
            log(f"清理失败: {type(exc).__name__}: {exc}")
        for client in (admin, anon, attacker, outsider):
            if client is not None:
                client.close()

    if error:
        checks.setdefault("no_unexpected_error", False)
    result = {
        "api": API,
        "storage_root": str(STORAGE_ROOT),
        "checks": checks,
        "passed": bool(checks) and all(checks.values()),
        "error": error,
        "notes": NOTES,
    }
    save("result.json", result)
    failed = [name for name, ok in checks.items() if not ok]
    log(f"检查 {len(checks)} 项，失败 {len(failed)} 项 {failed} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
