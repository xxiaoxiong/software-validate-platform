"""P4 真实链路端到端验证（不是 mock）。

链路：平台 API → Job 队列 → Worker → Host Agent(tcp) → libvirt → Guest → SSH 采集。
所需环境变量：
  VVP_AGENT_TOKEN   节点 /etc/vvp/agent.token 内容（tcp:// 方式必需）
可选：
  VVP_API_BASE      默认 http://127.0.0.1:8000/api/v1
  VVP_PROJECT_KEY   默认 demo
用法：python scripts/p4/e2e_sandbox.py artifacts/test-evidence/p4-e2e
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
AGENT_TOKEN = os.environ.get("VVP_AGENT_TOKEN", "")
AGENT_ENDPOINT = os.environ.get("VVP_AGENT_ENDPOINT", "tcp://127.0.0.1:22200")
IMAGE_NAME = os.environ.get("VVP_IMAGE_NAME", "jammy-server-cloudimg-amd64.img")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else "artifacts/test-evidence/p4-e2e")
EVID.mkdir(parents=True, exist_ok=True)

TIMELINE = EVID / "timeline.log"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    (EVID / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) if not isinstance(data, str) else data, encoding="utf-8"
    )


def main() -> int:
    log(f"API={API} agent={AGENT_ENDPOINT}")
    client = httpx.Client(timeout=120)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    client.headers.update(headers)

    projects = client.get(f"{API}/projects").json()
    project = next(p for p in projects if p["key"] == PROJECT_KEY)
    pid = project["id"]
    log(f"项目 {PROJECT_KEY} id={pid}")

    # 1) 注册执行节点：tcp:// 需要 Agent Bearer token；令牌加密入库，仅此处返回平台签发的节点令牌
    nodes = client.get(f"{API}/execution-nodes").json()
    existing = next((n for n in nodes if n["name"] == "lab-node-1"), None)
    if existing:
        node_id = existing["id"]
        log(f"复用执行节点 id={node_id}")
    else:
        created = client.post(
            f"{API}/execution-nodes",
            json={
                "name": "lab-node-1",
                "endpoint": AGENT_ENDPOINT,
                "agent_token": AGENT_TOKEN,
                "notes": "WSL2 嵌套虚拟化实验室节点",
            },
        )
        if created.status_code >= 400:
            log(f"注册节点失败 {created.status_code}: {created.text[:400]}")
            return 1
        body = created.json()
        node_id = body["id"]
        save("node-create.json", {k: v for k, v in body.items() if "token" not in k})
        log(f"注册节点 id={node_id}，平台签发 node_token 仅返回一次（长度 {len(body.get('node_token',''))}）")

    sync = client.post(f"{API}/execution-nodes/{node_id}/sync")
    if sync.status_code >= 400:
        log(f"节点同步失败 {sync.status_code}: {sync.text[:400]}")
        return 1
    node = sync.json()
    save("node-sync.json", node)
    log(
        f"节点同步 ONLINE arch={node['arch']} kvm={node['capabilities'].get('kvm')} "
        f"libvirt={node['capabilities'].get('libvirt')} qemu={node['capabilities'].get('qemu')}"
    )
    if "agent_token_sealed" in node["capabilities"] or "agent_token" in node["capabilities"]:
        log("严重问题：节点接口泄露了 Agent 令牌字段")
        return 1

    # 2) 镜像登记：未验证镜像必须拒绝创建沙箱（负向用例）
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next((i for i in images if i["name"] == "ubuntu-22.04-amd64"), None)
    if image is None:
        image = client.post(
            f"{API}/projects/{pid}/os-images",
            json={
                "name": "ubuntu-22.04-amd64",
                "arch": "x86_64",
                "os_version": "22.04.5",
                "source": "https://cloud-images.ubuntu.com/jammy/",
                "license": "Ubuntu cloud image",
                "path": IMAGE_NAME,
                "format": "qcow2",
                "sha256": os.environ["VVP_IMAGE_SHA256"],
                "boot_mode": "bios",
                "machine": "q35",
                "init_method": "cloud-init",
                "backend": "kvm",
            },
        ).json()
        save("image-create.json", image)
        log(f"登记镜像 id={image['id']} verified={image['verified']}")

    # 3) 模板
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next((t for t in templates if t["name"] == "ubuntu2204-2c2g"), None)
    if template is None:
        template = client.post(
            f"{API}/projects/{pid}/sandbox-templates",
            json={
                "name": "ubuntu2204-2c2g",
                "os_image_id": image["id"],
                "backend": "kvm",
                "vcpu": 2,
                "memory_mb": 2048,
                "disk_gb": 20,
                "cpu_model": "",
                "cpu_features": {"arch": "x86_64", "features": []},
                "network": {"mode": "isolated"},
                "init": {"packages": []},
                "tags": ["ubuntu", "22.04"],
            },
        ).json()
        save("template-create.json", template)
        log(f"创建模板 id={template['id']}")

    # 3.1) 负向：镜像未验证时禁止创建沙箱
    if not image["verified"]:
        bad = client.post(
            f"{API}/projects/{pid}/sandboxes",
            json={"name": "negative-unverified", "template_id": template["id"], "ttl_hours": 2},
        )
        save("negative-image-unverified.json", {"status": bad.status_code, "body": bad.text[:600]})
        log(f"负向用例：未验证镜像创建沙箱 -> {bad.status_code} {bad.text[:160]}")
        if bad.status_code != 409:
            log("预期 409，实际不是，失败")
            return 1
        evidence = Path(os.environ["VVP_IMAGE_EVIDENCE"])
        report = json.loads((evidence / "guest-environment-report.json").read_text(encoding="utf-8"))
        response = json.loads((evidence / "create-response.json").read_text(encoding="utf-8"))
        if not report.get("facts") or not response.get("ssh_host_key") or response["state"] != "running":
            raise RuntimeError("缺少启动、SSH 与采集记录")
        verify = client.post(f"{API}/projects/{pid}/os-images/{image['id']}/verify", json={
            "evidence_ref": str(evidence.resolve().relative_to(Path(__file__).resolve().parents[2])),
            "checks": {"boot": True, "ssh": True, "collector": True},
        })
        verify.raise_for_status()
        log("镜像已在节点实测（P0-02/P0-05），标记 verified")

    # 4) 创建沙箱（真实 Job → Agent → Guest）
    created = client.post(
        f"{API}/projects/{pid}/sandboxes", json={"name": "p4-e2e", "template_id": template["id"], "ttl_hours": 2}
    )
    if created.status_code >= 400:
        log(f"创建沙箱失败 {created.status_code}: {created.text[:600]}")
        return 1
    body = created.json()
    sandbox_id = body["sandbox"]["id"]
    job_id = body["job_id"]
    save("sandbox-create.json", body)
    log(f"创建沙箱 id={sandbox_id} job={job_id} ssh_port={body['sandbox']['ssh_port']}")

    deadline = time.time() + 900
    job = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            break
        time.sleep(5)
    save("job-sandbox-create.json", job)
    log(f"Job 结束 status={job['status']} error={str(job.get('error'))[:300]}")
    events = client.get(f"{API}/jobs/{job_id}/events").json()
    save("job-events.json", events)

    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox-detail.json", detail)
    log(f"沙箱 state={detail['state']} ip={detail['ip_address']} repro={detail['repro_status']} backend={detail['backend']}")

    result = {"job_status": job["status"], "sandbox_state": detail["state"], "repro_status": detail["repro_status"]}
    if job["status"] != "SUCCEEDED":
        save("result.json", result)
        return 1

    # 5) Guest 内文件/终端（真实 SSH）
    listing = client.get(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files", params={"path": "/home/vvp"}
    )
    save("files-list.json", {"status": listing.status_code, "body": listing.json() if listing.status_code < 400 else listing.text})
    log(f"列目录 /home/vvp -> {listing.status_code} entries={len(listing.json().get('entries', [])) if listing.status_code < 400 else 'n/a'}")

    write = client.put(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files/content",
        json={"path": "/home/vvp/p4-check.txt", "content": "vvp p4 e2e\n"},
    )
    read = client.get(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files/content", params={"path": "/home/vvp/p4-check.txt"}
    )
    save("file-roundtrip.json", {"write": write.json() if write.status_code < 400 else write.text, "read": read.json() if read.status_code < 400 else read.text})
    log(f"文件写读 -> write={write.status_code} read={read.status_code} content={read.json().get('content','').strip() if read.status_code < 400 else ''}")

    denied = client.get(
        f"{API}/projects/{pid}/sandboxes/{sandbox_id}/files/content", params={"path": "/etc/shadow"}
    )
    save("file-denied.json", {"status": denied.status_code, "body": denied.text[:400]})
    log(f"负向用例：读 /etc/shadow -> {denied.status_code}")

    terminal = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/terminal-sessions")
    save("terminal-create.json", {k: v for k, v in terminal.json().items() if k != "ticket"} if terminal.status_code < 400 else terminal.text)
    log(f"终端会话创建 -> {terminal.status_code}")

    # 6) 快照 / 停机 / 启动
    snap = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/snapshots", json={"name": f"snap-{int(time.time())}"})
    save("snapshot.json", {"status": snap.status_code, "body": snap.text[:800]})
    log(f"快照 -> {snap.status_code}")

    stop = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/stop")
    if stop.status_code < 400:
        stop_job = stop.json()["job_id"]
        for _ in range(60):
            st = client.get(f"{API}/jobs/{stop_job}").json()
            if st["status"] in {"SUCCEEDED", "FAILED"}:
                break
            time.sleep(3)
        log(f"停机 Job={st['status']}")

    start = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/start")
    if start.status_code < 400:
        start_job = start.json()["job_id"]
        for _ in range(120):
            st = client.get(f"{API}/jobs/{start_job}").json()
            if st["status"] in {"SUCCEEDED", "FAILED"}:
                break
            time.sleep(3)
        log(f"启动 Job={st['status']}")
        detail2 = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
        log(f"重启后 state={detail2['state']}")

    # 7) 删除
    delete = client.delete(f"{API}/projects/{pid}/sandboxes/{sandbox_id}")
    del_status = delete.status_code
    if del_status < 400:
        del_job = delete.json()["job_id"]
        for _ in range(60):
            st = client.get(f"{API}/jobs/{del_job}").json()
            if st["status"] in {"SUCCEEDED", "FAILED"}:
                break
            time.sleep(3)
        log(f"删除 Job={st['status']}")
    detail3 = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox-after-delete.json", detail3)
    log(f"删除后 state={detail3['state']} cleanup={detail3['cleanup_status']}")

    result.update(
        {
            "files_list_status": listing.status_code,
            "file_write_status": write.status_code,
            "file_read_ok": read.status_code == 200,
            "denied_status": denied.status_code,
            "terminal_status": terminal.status_code,
            "snapshot_status": snap.status_code,
            "delete_status": del_status,
            "final_state": detail3["state"],
        }
    )
    save("result.json", result)
    ok = (
        job["status"] == "SUCCEEDED"
        and listing.status_code == 200
        and read.status_code == 200
        and denied.status_code == 403
        and detail3["state"] == "DELETED"
    )
    log(f"P4 端到端结果: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
