"""P4-10 回收（Reaper）与对账（Reconcile）实机证据。

真实链路：平台 API → Job 队列 → Worker → Host Agent/libvirt。
  1) 到期回收：真实沙箱到期后由 /system/reap 清理，核对域/overlay/relay 端口/预留全部释放；
  2) 漂移对账：人为在节点上删除域，node.reconcile 必须识别 missing 并把沙箱标记 ERROR；
  3) 孤儿域：绕过平台直接在节点创建域，reconcile 必须报 orphan，且不得把 Agent 内部中继域误报为孤儿。

用法（需在 backend 目录下运行，读取 .env/数据库）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p4\reaper_reconcile_evidence.py artifacts\test-evidence\\p4-10-reaper
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
CONTAINER = os.environ.get("VVP_LAB_CONTAINER", "vvp-lab-node")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p4-10-reaper")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

sys.path.insert(0, str(ROOT / "backend"))

from app.db import SessionLocal  # noqa: E402
from app.models import ExecutionNode, Reservation, Sandbox, utcnow  # noqa: E402
from app.sandbox.agent_client import HostAgentClient, new_operation_id  # noqa: E402


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def agent_client() -> HostAgentClient:
    with SessionLocal() as session:
        node = session.query(ExecutionNode).filter(ExecutionNode.status == "ONLINE").first()
        assert node is not None, "没有 ONLINE 执行节点"
        return HostAgentClient(node)


def node_state(tag: str) -> str:
    subprocess.run(["docker", "cp", str(ROOT / "scripts/p4/node_state.sh"), f"{CONTAINER}:/tmp/node_state.sh"], check=True, capture_output=True)
    proc = subprocess.run(["docker", "exec", CONTAINER, "bash", "/tmp/node_state.sh"], capture_output=True, text=True)
    text = proc.stdout + ("\n" + proc.stderr if proc.stderr.strip() else "")
    save(f"node-state-{tag}.txt", text)
    return text


def dispatch(client: httpx.Client) -> tuple[httpx.Client, int]:
    resp = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    resp.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    return client, pid


def wait_job(client: httpx.Client, job_id: int, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def image_and_template(client: httpx.Client, pid: int) -> dict:
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next(i for i in images if i["name"] == "ubuntu-22.04-amd64" and i["verified"])
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next(t for t in templates if t["name"] == "ubuntu2204-2c2g")
    return {"image": image, "template": template, "image_file": os.path.basename(image["path"])}


def create_sandbox(client: httpx.Client, pid: int, template_id: int, name: str) -> dict:
    resp = client.post(f"{API}/projects/{pid}/sandboxes", json={"name": name, "template_id": template_id, "ttl_hours": 2})
    if resp.status_code >= 400:
        raise RuntimeError(f"创建沙箱失败 {resp.status_code}: {resp.text[:400]}")
    body = resp.json()
    sandbox_id = body["sandbox"]["id"]
    job = wait_job(client, body["job_id"])
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    log(f"沙箱 id={sandbox_id} job={job['status']} state={detail['state']} domain={detail['domain_name']} relay={detail['ssh_port']}")
    if job["status"] != "SUCCEEDED":
        raise RuntimeError(f"沙箱创建失败: {job.get('error')}")
    return {"sandbox_id": sandbox_id, "detail": detail, "job": job}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"API={API} 容器={CONTAINER} 证据目录={EVID}")
    client, pid = dispatch(httpx.Client(timeout=120))
    nodes = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in nodes if n["name"] == "lab-node-1")
    client.post(f"{API}/execution-nodes/{node['id']}/sync").raise_for_status()
    log(f"节点 id={node['id']} 已同步")
    env = image_and_template(client, pid)
    agent = agent_client()
    stamp = time.strftime("%H%M%S")

    node_state("before")
    before_domains = {d["name"] for d in agent.list_domains().get("domains", [])}
    log(f"初始域: {sorted(before_domains)}")

    # ---- 1) 到期回收 ------------------------------------------------------
    sbx = create_sandbox(client, pid, env["template"]["id"], f"reap-{stamp}")
    sandbox_id = sbx["sandbox_id"]
    detail = sbx["detail"]
    domain = detail["domain_name"]
    relay_port = int(detail["ssh_port"])
    overlay_path = next(
        (d.get("overlay_path") for d in agent.list_domains().get("domains", []) if d["name"] == domain), ""
    )
    overlay_file = ROOT / "artifacts" / "images" / os.path.basename(overlay_path) if overlay_path else None
    save("sandbox-created.json", detail)
    log(f"到期前：域 {domain} 存在，overlay={overlay_path} relay={relay_port}")

    with SessionLocal() as session:
        row = session.get(Sandbox, sandbox_id)
        assert row is not None
        row.expires_at = utcnow() - dt.timedelta(hours=1)
        session.commit()
    log("已将 expires_at 置为过期（模拟 TTL 到期）")

    reap = client.post(f"{API}/system/reap")
    if reap.status_code >= 400:
        raise RuntimeError(f"触发回收失败 {reap.status_code}: {reap.text[:400]}")
    reap_job = wait_job(client, reap.json()["job_id"])
    save("reap-job.json", reap_job)
    log(f"回收 Job={reap_job['status']} result={json.dumps(reap_job.get('result'), ensure_ascii=False)[:300]}")

    after = node_state("after-reap")
    after_detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox-after-reap.json", after_detail)
    with SessionLocal() as session:
        reservations = [
            {"id": r.id, "state": r.state}
            for r in session.query(Reservation).filter(Reservation.sandbox_id == sandbox_id).all()
        ]
    agent_domains_after = {d["name"] for d in agent.list_domains().get("domains", [])}
    overlay_exists = bool(overlay_file and overlay_file.exists())
    port_still_listening = f":{relay_port}" in after
    log(
        f"回收后：state={after_detail['state']} cleanup={after_detail['cleanup_status']} "
        f"域存在={domain in agent_domains_after} overlay存在={overlay_exists} 端口仍在监听={port_still_listening} 预留={reservations}"
    )

    # ---- 2) 漂移对账：域被外部删除 ---------------------------------------
    sbx2 = create_sandbox(client, pid, env["template"]["id"], f"drift-{stamp}")
    domain2 = sbx2["detail"]["domain_name"]
    agent.delete_domain(domain2)
    log(f"已在节点上直接删除域 {domain2}（模拟外部漂移）")
    recon = client.post(f"{API}/execution-nodes/{node['id']}/reconcile")
    if recon.status_code >= 400:
        raise RuntimeError(f"触发对账失败 {recon.status_code}: {recon.text[:400]}")
    recon_job = wait_job(client, recon.json()["job_id"])
    save("reconcile-job-drift.json", recon_job)
    drifted = client.get(f"{API}/projects/{pid}/sandboxes/{sbx2['sandbox_id']}").json()
    save("sandbox-after-drift-reconcile.json", drifted)
    log(f"对账结果={json.dumps(recon_job.get('result'), ensure_ascii=False)[:400]} 沙箱 state={drifted['state']}")

    delete_drift = client.delete(f"{API}/projects/{pid}/sandboxes/{sbx2['sandbox_id']}")
    cleanup_ok = False
    if delete_drift.status_code < 400:
        del_job = wait_job(client, delete_drift.json()["job_id"], timeout=300)
        after_del = client.get(f"{API}/projects/{pid}/sandboxes/{sbx2['sandbox_id']}").json()
        save("sandbox-drift-after-delete.json", {"job": del_job, "sandbox": after_del})
        cleanup_ok = after_del["state"] == "DELETED" and after_del["cleanup_status"] == "DONE"
        log(f"漂移沙箱删除：job={del_job['status']} state={after_del['state']} cleanup={after_del['cleanup_status']}")

    # ---- 3) 孤儿域：绕过平台直接创建，再对账 -------------------------------
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    pub = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    orphan_name = f"vvp-orphan-{stamp}"
    orphan_payload = {
        "operation_id": new_operation_id(),
        "sandbox_id": f"orphan-{stamp}",
        "name": orphan_name,
        "arch": "amd64",
        "virt": "kvm",
        "vcpu": 1,
        "memory_mib": 1024,
        "disk_gib": 10,
        "base_image": env["image_file"],
        "cpu": {"mode": "baseline", "baseline": "x86-64-v3"},
        "cloud_init": {"hostname": f"orphan-{stamp}", "user": "vvp", "ssh_authorized_key": pub},
        "network": {"mode": "isolated"},
        "relays": [{"guest_port": 22, "host_port": 22198}],
        "metadata": {"sandbox_id": "orphan", "source": "p4-10-negative-control"},
    }
    agent.create_domain(orphan_payload)
    log(f"已在节点上直接创建孤儿域 {orphan_name}")
    recon2 = client.post(f"{API}/execution-nodes/{node['id']}/reconcile")
    recon2.raise_for_status()
    recon_job2 = wait_job(client, recon2.json()["job_id"])
    save("reconcile-job-orphan.json", recon_job2)
    orphans = (recon_job2.get("result") or {}).get("orphans") or []
    log(f"孤儿对账结果={json.dumps(recon_job2.get('result'), ensure_ascii=False)[:400]}")
    agent.delete_domain(orphan_name)
    orphan_cleaned = orphan_name not in {d["name"] for d in agent.list_domains().get("domains", [])}
    node_state("final")
    save("agent-domains-final.json", agent.list_domains())
    log(f"孤儿域已清理={orphan_cleaned}")

    checks = {
        "reap_job_succeeded": reap_job["status"] == "SUCCEEDED",
        "reap_deleted_sandbox": after_detail["state"] == "DELETED" and after_detail["cleanup_status"] == "DONE",
        "reap_domain_removed": domain not in agent_domains_after,
        "reap_overlay_removed": not overlay_exists,
        "reap_relay_port_released": not port_still_listening,
        "reap_reservation_released": all(r["state"] == "RELEASED" for r in reservations) and bool(reservations),
        "reconcile_detects_missing_domain": domain2 in ((recon_job.get("result") or {}).get("missing") or []),
        "drift_sandbox_marked_error": drifted["state"] == "ERROR"
        and (drifted.get("detail") or {}).get("reconcile") == "域在节点上不存在",
        "delete_idempotent_after_drift": cleanup_ok,
        "reconcile_detects_orphan": orphan_name in orphans,
        "internal_relay_not_orphan": "vvp-sbx-relay" not in orphans,
        "orphan_cleaned": orphan_cleaned,
    }
    result = {"checks": checks, "passed": all(checks.values()), "evidence": {"relay_port": relay_port, "domain": domain}}
    save("result.json", result)
    log(f"结果 {json.dumps(checks, ensure_ascii=False)} passed={result['passed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
