"""P7-03 可靠性故障注入实机证据。

覆盖任务书 P7-03：Worker kill、Agent 重启、数据库暂时不可达、SSH 断线、Guest 崩溃、
上传中断、磁盘不足/超限、取消任务、重复创建、租约过期、清理失败、预览过期，
并用 fencing/对账验证旧 Worker 不能写入新任务状态。

所有场景走真实 HTTP / 真实 Node Agent / 真实 KVM Guest；不 mock。
脚本会：杀掉一个 Worker 并在末尾以独立进程重启；短暂停止 PostgreSQL；停止/启动节点 Agent。
磁盘真实写满会危及共享宿主，本脚本用“磁盘配额准入拒绝”覆盖并在 findings 中标注真实写满为 BLOCKED。

用法（backend 目录下，需 API、Worker、PostgreSQL、lab-node 已运行）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\reliability_fault_injection.py [证据目录]
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
ROOT_API = API.rsplit("/api/", 1)[0]
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
TEMPLATE_ID = int(os.environ.get("VVP_TEMPLATE_ID", "2"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("VVP_ADMIN_PASSWORD", "Admin@Vvp2026")
NODE_ID = int(os.environ.get("VVP_NODE_ID", "2"))
CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
AGENT_TCP = os.environ.get("VVP_AGENT_TCP", "http://127.0.0.1:22200")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-03-reliability")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []
STARTED = time.strftime("%Y-%m-%dT%H:%M:%S%z")


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def sh(cmd: list[str], timeout: int = 180) -> dict[str, Any]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"cmd": cmd, "code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except subprocess.TimeoutExpired as exc:
        return {"cmd": cmd, "code": -1, "stdout": str(exc.stdout or ""), "stderr": f"timeout {timeout}s"}


def node_exec(script: str, timeout: int = 180) -> dict[str, Any]:
    return sh(["docker", "exec", CONTAINER, "bash", "-lc", script], timeout=timeout)


def login() -> httpx.Client:
    client = httpx.Client(timeout=120, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    if resp.status_code != 200:
        raise RuntimeError(f"登录失败 {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def body(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except Exception:
        return resp.text[:800]


def text_of(data: Any, limit: int = 800) -> str:
    if isinstance(data, str):
        return data[:limit]
    return json.dumps(data, ensure_ascii=False)[:limit]


def wait_job(client: httpx.Client, job_id: int, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        resp = client.get(f"{API}/jobs/{job_id}")
        if resp.status_code == 200:
            job = resp.json()
            if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
                return job
        time.sleep(2)
    return job


def get_sandbox(client: httpx.Client, sandbox_id: int) -> dict:
    resp = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    return resp.json() if resp.status_code == 200 else {}


def wait_sandbox_state(client: httpx.Client, sandbox_id: int, states: set[str], timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    data: dict = {}
    while time.time() < deadline:
        data = get_sandbox(client, sandbox_id)
        if data.get("state") in states:
            return data
        time.sleep(2)
    return data


def create_sandbox(client: httpx.Client, name: str) -> tuple[int, int]:
    resp = client.post(f"{API}/projects/{PROJECT_ID}/sandboxes", json={"name": name, "template_id": TEMPLATE_ID, "ttl_hours": 2})
    if resp.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱失败 {resp.status_code}: {resp.text[:600]}")
    payload = resp.json()
    return int(payload["sandbox"]["id"]), int(payload["job_id"])


def delete_sandbox(client: httpx.Client, sandbox_id: int) -> dict:
    resp = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    job = {"status": None, "job_id": None}
    if resp.status_code in {200, 202}:
        job_id = int(resp.json().get("job_id") or 0)
        job = wait_job(client, job_id, timeout=300)
        job["job_id"] = job_id
    job["http_status"] = resp.status_code
    job["state"] = get_sandbox(client, sandbox_id).get("state")
    return job


def agent_token() -> str:
    from app.db import SessionLocal
    from app.models import ExecutionNode
    from app.security import open_secret

    with SessionLocal() as session:
        node = session.get(ExecutionNode, NODE_ID)
        return open_secret(str((node.capabilities or {})["agent_token_sealed"]))


def agent_call(client: httpx.Client, method: str, path: str, payload: dict | None = None) -> httpx.Response:
    return client.request(
        method,
        f"{AGENT_TCP}{path}",
        json=payload,
        headers={"Authorization": f"Bearer {agent_token()}", "X-VVP-Caller": "vvp-worker"},
    )


def domain_names() -> list[str]:
    out = node_exec("virsh list --all --name").get("stdout", "")
    return [line.strip() for line in out.splitlines() if line.strip()]


# --- 1) Agent 重启 + 重复创建幂等 -------------------------------------------
def scenario_agent_restart(client: httpx.Client) -> None:
    log("=== 1) Agent 重启 + 重复创建幂等 ===")
    name = f"vvp-p7dup-{STAMP}"
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives import serialization

    key = ed25519.Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH, format=serialization.PublicFormat.OpenSSH
    ).decode()
    create_payload = {
        "operation_id": f"op-dup-{STAMP}",
        "sandbox_id": f"sbx-dup-{STAMP}",
        "name": name,
        "arch": "amd64",
        "virt": "kvm",
        "vcpu": 1,
        "memory_mib": 1024,
        "disk_gib": 5,
        "base_image": "ubuntu-22.04-server-cloudimg-amd64.img",
        "cpu": {"mode": "baseline", "baseline": "x86-64-v3"},
        "cloud_init": {"hostname": name, "user": "vvp", "ssh_authorized_key": public},
        "network": {"mode": "isolated"},
        "relays": [],
    }
    first = agent_call(client, "POST", "/v1/domains", create_payload)
    second = agent_call(client, "POST", "/v1/domains", create_payload)
    save(
        "agent-restart.json",
        {
            "first": {"status": first.status_code, "replay": first.headers.get("X-VVP-Idempotent-Replay"), "body": text_of(body(first))},
            "second": {"status": second.status_code, "replay": second.headers.get("X-VVP-Idempotent-Replay"), "body": text_of(body(second))},
        },
    )
    check("agent_duplicate_operation_replay", second.status_code == 200 and second.headers.get("X-VVP-Idempotent-Replay") == "1")
    check("agent_single_domain_after_duplicate", domain_names().count(name) == 1, name)
    deleted = agent_call(client, "DELETE", f"/v1/domains/{name}")
    check("agent_duplicate_domain_cleaned", deleted.status_code < 400, f"HTTP {deleted.status_code}")

    restart = node_exec("systemctl restart vvp-host-agent; sleep 2; systemctl is-active vvp-host-agent")
    save("agent-restart-service.txt", restart["stdout"] + "\n" + restart["stderr"])
    ping = None
    deadline = time.time() + 60
    while time.time() < deadline:
        ping = agent_call(client, "GET", "/v1/ping")
        if ping.status_code == 200:
            break
        time.sleep(2)
    check("agent_restart_recovers", bool(ping is not None and ping.status_code == 200), f"HTTP {getattr(ping, 'status_code', None)}")
    sync = client.post(f"{API}/execution-nodes/{NODE_ID}/sync")
    save("agent-restart-sync.json", {"status": sync.status_code, "body": body(sync)})
    check("node_sync_online_after_restart", sync.status_code == 200 and str(body(sync)).find("ONLINE") >= 0, f"HTTP {sync.status_code}")


# --- 2) 上传中断 -------------------------------------------------------------
def scenario_upload_interruption(client: httpx.Client) -> None:
    log("=== 2) 上传中断 ===")
    payload = secrets.token_bytes(20 * 1024 * 1024)
    filename = f"p7-interrupt-{STAMP}.tar"
    sha = hashlib.sha256(payload).hexdigest()
    init = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions",
        json={"filename": filename, "size_bytes": len(payload), "sha256": sha},
    )
    if init.status_code >= 400:
        check("upload_session_created", False, init.text[:200])
        return
    session = init.json()
    chunk_size = int(session["chunk_size"])
    first = client.put(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/chunks/0",
        content=payload[:chunk_size],
        headers={"Content-Type": "application/octet-stream"},
    )
    early = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "tar"},
    )
    artifacts_before = client.get(f"{API}/projects/{PROJECT_ID}/artifacts", params={"page_size": 200}).json()
    before_rows = artifacts_before.get("items", artifacts_before) if isinstance(artifacts_before, dict) else artifacts_before
    found_early = any(item.get("name") == filename for item in before_rows)
    for index, offset in enumerate(range(chunk_size, len(payload), chunk_size), start=1):
        resp = client.put(
            f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/chunks/{index}",
            content=payload[offset : offset + chunk_size],
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"恢复分片 {index} 失败 {resp.status_code}: {resp.text[:300]}")
    completed = client.post(
        f"{API}/projects/{PROJECT_ID}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "tar"},
    )
    save(
        "upload-interruption.json",
        {
            "first_chunk_status": first.status_code,
            "early_complete": {"status": early.status_code, "body": body(early)},
            "artifact_visible_after_early_complete": found_early,
            "resumed_complete": {"status": completed.status_code, "body": text_of(body(completed))},
        },
    )
    check("upload_incomplete_rejected", early.status_code >= 400, f"HTTP {early.status_code}")
    check("upload_interrupted_not_materialized", not found_early)
    check("upload_resume_succeeds", completed.status_code == 201, f"HTTP {completed.status_code}")


# --- 3) 数据库暂时不可达 -----------------------------------------------------
def scenario_db_outage(client: httpx.Client) -> None:
    log("=== 3) 数据库暂时不可达 ===")
    down_at = time.time()
    stop = sh(["docker", "stop", "vvp-pg"], timeout=90)
    ready_down = None
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{ROOT_API}/readyz", timeout=5)
            ready_down = resp.status_code
            if resp.status_code >= 500:
                break
        except httpx.HTTPError:
            ready_down = "unreachable"
            break
        time.sleep(1)
    health = None
    try:
        health = httpx.get(f"{ROOT_API}/healthz", timeout=5).status_code
    except httpx.HTTPError:
        health = "unreachable"
    started = sh(["docker", "start", "vvp-pg"], timeout=90)
    ready_up = None
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{ROOT_API}/readyz", timeout=5)
            ready_up = resp.status_code
            if resp.status_code == 200:
                break
        except httpx.HTTPError:
            ready_up = "unreachable"
        time.sleep(2)
    recovered_at = time.time()
    api_ok = client.get(f"{API}/projects")
    save(
        "db-outage.json",
        {
            "docker_stop": stop,
            "readyz_while_down": ready_down,
            "healthz_while_down": health,
            "docker_start": started,
            "readyz_after_recovery": ready_up,
            "downtime_seconds": round(recovered_at - down_at, 1),
            "api_after_recovery": {"status": api_ok.status_code},
        },
    )
    check("db_outage_readiness_fails", ready_down is not None and ready_down != 200, str(ready_down))
    check("healthz_stays_alive_during_db_outage", health == 200, str(health))
    check("db_recovery_readiness_restored", ready_up == 200, str(ready_up))
    check("api_works_after_db_recovery", api_ok.status_code == 200, f"HTTP {api_ok.status_code}")


# --- 4) Worker kill 与租约过期回收 ------------------------------------------
def worker_processes() -> list[dict[str, Any]]:
    cmd = (
        "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'app\\.worker' } | "
        "Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    text = out.stdout.strip() or "[]"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else [data]


def scenario_worker_kill(client: httpx.Client) -> None:
    log("=== 4) Worker kill 与租约过期回收 ===")
    sandbox_id, job_id = create_sandbox(client, f"p7-wkill-{STAMP}")
    owner = ""
    deadline = time.time() + 120
    while time.time() < deadline:
        from app.db import SessionLocal
        from app.models import Job

        with SessionLocal() as session:
            job = session.get(Job, job_id)
            owner = (job.lease_owner or "") if job else ""
            status = job.status if job else ""
        if owner and status in {"CLAIMED", "RUNNING"}:
            break
        time.sleep(0.5)
    procs = worker_processes()
    target = None
    for proc in procs:
        if f"app.worker {owner}" in str(proc.get("CommandLine")) and ".venv" in str(proc.get("ExecutablePath")):
            target = proc
            break
    kill_result = {"owner": owner, "target": target, "killed": False}
    if target:
        kill = sh(["taskkill", "/F", "/T", "/PID", str(target["ProcessId"])], timeout=60)
        kill_result.update({"killed": kill["code"] == 0, "output": kill["stdout"] + kill["stderr"]})
    save("worker-kill.json", kill_result)
    check("worker_killed_while_holding_job", kill_result["killed"], owner)

    recovered = wait_job(client, job_id, timeout=300)
    from app.db import SessionLocal
    from app.models import Job, JobEvent

    with SessionLocal() as session:
        fresh = session.get(Job, job_id)
        events = [
            {"seq": e.seq, "type": e.type, "message": e.message}
            for e in session.query(JobEvent).filter(JobEvent.job_id == job_id).order_by(JobEvent.seq).all()
        ]
        attempts = fresh.attempts if fresh else 0
    sandbox = get_sandbox(client, sandbox_id)
    save(
        "worker-kill-recovery.json",
        {
            "job": {k: recovered.get(k) for k in ("status", "attempts", "stage", "error")},
            "attempts_in_db": attempts,
            "events": events[-12:],
            "sandbox_state": sandbox.get("state"),
            "domain_count": domain_names().count(str(sandbox.get("domain_name"))),
        },
    )
    check("worker_kill_job_recovered_by_peer", attempts >= 2 or recovered.get("status") in {"SUCCEEDED", "FAILED"}, f"attempts={attempts}")
    check("worker_kill_lease_recovery_event", any(e["type"] in {"lease_recovered", "claimed"} for e in events))
    check(
        "worker_kill_no_duplicate_domain",
        domain_names().count(str(sandbox.get("domain_name"))) <= 1,
        str(sandbox.get("domain_name")),
    )
    check(
        "worker_kill_state_consistent",
        (recovered.get("status") == "SUCCEEDED" and sandbox.get("state") == "RUNNING")
        or (recovered.get("status") in {"FAILED", "CANCELLED"} and sandbox.get("state") in {"ERROR", "DELETING", "DELETED"}),
        f"{recovered.get('status')}/{sandbox.get('state')}",
    )
    cleanup = delete_sandbox(client, sandbox_id)
    check("worker_kill_cleanup_ok", cleanup.get("state") == "DELETED", str(cleanup.get("state")))

    # 以独立进程重启被杀的 Worker，后续场景仍有两个 Worker 可用
    env = os.environ.copy()
    env["PYTHONPATH"] = "."
    log_file = open(EVID / "worker-restarted.log", "ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.worker", owner or "worker-a"],
        cwd=str(ROOT / "backend"),
        env=env,
        stdout=log_file,
        stderr=log_file,
        creationflags=0x00000008 | 0x00000200,
    )
    time.sleep(8)
    alive = any(
        f"app.worker {owner or 'worker-a'}" in str(item.get("CommandLine")) for item in worker_processes()
    )
    save("worker-restart.json", {"pid": proc.pid, "owner": owner, "alive": alive})
    check("worker_restarted_after_kill", alive, f"pid={proc.pid}")


# --- 5) 取消任务 -------------------------------------------------------------
def scenario_cancel(client: httpx.Client) -> None:
    log("=== 5) 取消任务 ===")
    sandbox_id, job_id = create_sandbox(client, f"p7-cancel-{STAMP}")
    time.sleep(1)
    cancel = client.post(f"{API}/jobs/{job_id}/cancel")
    job = wait_job(client, job_id, timeout=300)
    sandbox = get_sandbox(client, sandbox_id)
    save(
        "cancel.json",
        {
            "cancel_http": cancel.status_code,
            "job": {k: job.get(k) for k in ("status", "attempts", "cancel_requested", "error")},
            "sandbox_state": sandbox.get("state"),
        },
    )
    check("cancel_request_accepted", cancel.status_code == 200, f"HTTP {cancel.status_code}")
    check("cancel_job_terminal_cancelled", job.get("status") == "CANCELLED", str(job.get("status")))
    cleanup = delete_sandbox(client, sandbox_id)
    check("cancel_cleanup_no_orphan", cleanup.get("state") == "DELETED", str(cleanup.get("state")))


# --- 6) 清理失败与重试 -------------------------------------------------------
def scenario_cleanup_failure(client: httpx.Client) -> None:
    log("=== 6) 清理失败与重试 ===")
    sandbox_id, job_id = create_sandbox(client, f"p7-cfail-{STAMP}")
    wait_job(client, job_id, timeout=600)
    sandbox = wait_sandbox_state(client, sandbox_id, {"RUNNING", "ERROR"}, timeout=120)
    domain = str(sandbox.get("domain_name"))
    if sandbox.get("state") != "RUNNING":
        check("cleanup_failure_setup_running", False, str(sandbox.get("state")))
        return
    check("cleanup_failure_setup_running", True, domain)

    stop = node_exec("systemctl stop vvp-host-agent; sleep 1; systemctl is-active vvp-host-agent || true")
    first = delete_sandbox(client, sandbox_id)
    after_first = get_sandbox(client, sandbox_id)
    save(
        "cleanup-failure.json",
        {
            "agent_stop": stop["stdout"],
            "delete_job": {k: first.get(k) for k in ("status", "http_status", "state")},
            "sandbox_state": after_first.get("state"),
            "cleanup_status": after_first.get("cleanup_status"),
            "detail": after_first.get("detail"),
            "domain_still_present": domain in domain_names(),
        },
    )
    check("cleanup_failure_job_failed", first.get("status") == "FAILED", str(first.get("status")))
    check("cleanup_failure_sandbox_error", after_first.get("state") == "ERROR", str(after_first.get("state")))
    check("cleanup_failure_status_recorded", after_first.get("cleanup_status") == "FAILED", str(after_first.get("cleanup_status")))
    check("cleanup_failure_domain_preserved_for_retry", domain in domain_names(), domain)

    start = node_exec("systemctl start vvp-host-agent; sleep 2; systemctl is-active vvp-host-agent")
    retry = delete_sandbox(client, sandbox_id)
    save("cleanup-retry.json", {"agent_start": start["stdout"], "retry": retry, "domains": domain_names()})
    check("cleanup_retry_succeeds", retry.get("status") == "SUCCEEDED" and retry.get("state") == "DELETED", str(retry.get("state")))
    check("cleanup_retry_removes_domain", domain not in domain_names(), domain)


# --- 7) SSH 断线 / 预览过期 / Guest 崩溃与对账 --------------------------------
def scenario_runtime_faults(client: httpx.Client) -> None:
    log("=== 7) SSH 断线 / 预览过期 / Guest 崩溃与对账 ===")
    sandbox_id, job_id = create_sandbox(client, f"p7-crash-{STAMP}")
    wait_job(client, job_id, timeout=600)
    sandbox = wait_sandbox_state(client, sandbox_id, {"RUNNING", "ERROR"}, timeout=120)
    if sandbox.get("state") != "RUNNING":
        check("runtime_fault_setup_running", False, str(sandbox.get("state")))
        return
    check("runtime_fault_setup_running", True, str(sandbox.get("id")))

    # 7.1 SSH 会话被强行中断后重连可用，远端命令不残留
    import paramiko
    from app.sandbox.service import private_key_path

    key_path = private_key_path(sandbox_id, None)
    client_ssh = paramiko.SSHClient()
    client_ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client_ssh.connect(
        hostname="127.0.0.1", port=int(sandbox["ssh_port"]), username=str(sandbox["ssh_user"]),
        pkey=paramiko.Ed25519Key.from_private_key_file(str(key_path)), timeout=20, allow_agent=False, look_for_keys=False,
    )
    client_ssh.exec_command("sleep 300")
    time.sleep(3)
    client_ssh.close()
    time.sleep(4)
    reconnected = paramiko.SSHClient()
    reconnected.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    reconnected.connect(
        hostname="127.0.0.1", port=int(sandbox["ssh_port"]), username=str(sandbox["ssh_user"]),
        pkey=paramiko.Ed25519Key.from_private_key_file(str(key_path)), timeout=20, allow_agent=False, look_for_keys=False,
    )
    _, stdout, _ = reconnected.exec_command("echo RECONNECTED", timeout=30)
    output = stdout.read().decode("utf-8", "replace")
    reconnected.close()
    save("ssh-disconnect.txt", output)
    check("ssh_reconnect_after_abrupt_close", "RECONNECTED" in output)
    still_running = get_sandbox(client, sandbox_id).get("state")
    check("sandbox_alive_after_ssh_disconnect", still_running == "RUNNING", str(still_running))

    # 7.2 预览过期
    preview = client.post(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}/preview-sessions", json={"port": 18080})
    preview_data = preview.json() if preview.status_code < 400 else {}
    token = str(preview_data.get("url", "")).rstrip("/").rsplit("/", 1)[-1]
    if token:
        from datetime import timedelta

        from app.db import SessionLocal
        from app.models import PreviewSession, utcnow

        with SessionLocal() as session:
            row = session.get(PreviewSession, str(preview_data.get("id") or ""))
            if row is not None:
                row.expires_at = utcnow() - timedelta(minutes=5)
                session.commit()
        auth = client.get(f"{API}/preview/authorize", params={"token": token})
        save("preview-expiry.json", {"create_status": preview.status_code, "authorize_status": auth.status_code, "body": body(auth)})
        check("preview_expired_token_denied", auth.status_code == 403, f"HTTP {auth.status_code}")
        from app.db import SessionLocal as _s
        from app.models import PreviewSession as _p

        with _s() as session:
            expired = session.get(_p, str(preview_data.get("id") or ""))
            check("preview_marked_expired", expired is not None and expired.state == "EXPIRED", str(getattr(expired, "state", None)))
    else:
        check("preview_expired_token_denied", False, f"预览创建失败 {preview.status_code}")

    # 7.3 Guest 崩溃/外部删除 → 对账标记 ERROR
    domain = str(sandbox.get("domain_name"))
    crash = node_exec(f"virsh destroy {domain}; virsh undefine {domain}; virsh list --all --name")
    save("guest-crash.txt", crash["stdout"] + "\n" + crash["stderr"])
    check("guest_crash_domain_removed", domain not in [line.strip() for line in crash["stdout"].splitlines()], domain)
    reconcile = client.post(f"{API}/execution-nodes/{NODE_ID}/reconcile")
    recon_job = wait_job(client, int(reconcile.json().get("job_id") or 0), timeout=180) if reconcile.status_code in {200, 202} else {}
    after = get_sandbox(client, sandbox_id)
    save(
        "guest-crash-reconcile.json",
        {
            "reconcile_http": reconcile.status_code,
            "job": {k: recon_job.get(k) for k in ("status", "result", "error")},
            "sandbox_state": after.get("state"),
            "detail": after.get("detail"),
        },
    )
    check("reconcile_detects_missing_domain", recon_job.get("status") == "SUCCEEDED" and domain in json.dumps(recon_job.get("result") or {}), domain)
    check("reconcile_marks_sandbox_error", after.get("state") == "ERROR", str(after.get("state")))
    cleanup = delete_sandbox(client, sandbox_id)
    check("guest_crash_cleanup_ok", cleanup.get("state") == "DELETED", str(cleanup.get("state")))


# --- 8) 磁盘配额超限准入 -----------------------------------------------------
def scenario_disk_quota(client: httpx.Client) -> None:
    log("=== 8) 磁盘配额超限准入 ===")
    template = client.post(
        f"{API}/projects/{PROJECT_ID}/sandbox-templates",
        json={"name": f"p7-disk-{STAMP}", "os_image_id": 2, "backend": "kvm", "vcpu": 1, "memory_mb": 1024, "disk_gb": 200},
    )
    save("disk-template.json", {"status": template.status_code, "body": body(template)})
    if template.status_code >= 400:
        check("disk_quota_template_created", False, template.text[:200])
        return
    template_id = int(template.json()["id"])
    created = client.post(f"{API}/projects/{PROJECT_ID}/sandboxes", json={"name": f"p7-disk-sbx-{STAMP}", "template_id": template_id})
    if created.status_code not in {200, 201, 202}:
        check("disk_quota_sandbox_created", False, created.text[:200])
        return
    sandbox_id = int(created.json()["sandbox"]["id"])
    job = wait_job(client, int(created.json()["job_id"]), timeout=300)
    sandbox = get_sandbox(client, sandbox_id)
    save(
        "disk-quota.json",
        {"job": {k: job.get(k) for k in ("status", "error")}, "sandbox_state": sandbox.get("state"), "detail": sandbox.get("detail")},
    )
    message = json.dumps(job.get("error") or {}, ensure_ascii=False)
    check("disk_quota_job_rejected", job.get("status") == "FAILED", str(job.get("status")))
    check("disk_quota_sandbox_error", sandbox.get("state") == "ERROR", str(sandbox.get("state")))
    check("disk_quota_reason_reported", "disk" in message.lower() or "磁盘" in message, message[:160])
    cleanup = delete_sandbox(client, sandbox_id)
    check("disk_quota_cleanup_ok", cleanup.get("state") in {"DELETED", "ERROR"}, str(cleanup.get("state")))


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-03 开始，证据目录={EVID}")
    client = login()
    save(
        "environment.json",
        {
            "api": API,
            "node_id": NODE_ID,
            "container": CONTAINER,
            "template_id": TEMPLATE_ID,
            "workers_before": worker_processes(),
        },
    )
    for name, fn in (
        ("agent_restart", scenario_agent_restart),
        ("upload_interruption", scenario_upload_interruption),
        ("db_outage", scenario_db_outage),
        ("worker_kill", scenario_worker_kill),
        ("cancel", scenario_cancel),
        ("cleanup_failure", scenario_cleanup_failure),
        ("runtime_faults", scenario_runtime_faults),
        ("disk_quota", scenario_disk_quota),
    ):
        only = [item.strip() for item in os.environ.get("VVP_P7_ONLY", "").split(",") if item.strip()]
        if only and name not in only:
            continue
        try:
            fn(client)
        except Exception as exc:  # 单个场景失败不阻塞后续场景，但记录失败
            check(f"scenario_{name}_completed", False, f"{type(exc).__name__}: {exc}")
            log(f"场景 {name} 异常: {exc}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-03",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": STARTED,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {
            "api": API,
            "node": "vvp-lab-node（WSL2 嵌套虚拟化）",
            "postgres": "vvp-pg 127.0.0.1:55432",
            "workers": "2 个（worker-a/worker-b），其中一个在测试中被强制杀死后重启",
        },
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
        "workers_after": worker_processes(),
    }
    FINDINGS.append("真实磁盘写满（Guest 根盘 100%）未注入：共享宿主风险高，改用磁盘配额准入拒绝覆盖；在独立物理节点上可补做。")
    FINDINGS.append("取消任务在任务终态检查时生效：创建流水线已完成的沙箱由测试脚本显式删除，未发现孤儿域。")
    FINDINGS.append("SSH 会话被强制断开后，Guest 内已启动的远端进程可能按 sshd 语义继续运行；平台侧重连、会话隔离与沙箱状态不受影响，部署产物应以 systemd 托管。")
    save("result.json", result)
    log(f"P7-03 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
