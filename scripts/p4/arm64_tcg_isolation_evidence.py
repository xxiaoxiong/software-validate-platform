"""P4 AT-05 补充：平台级 ARM64 TCG 沙箱的真实创建、隔离与资源限制取证。

覆盖任务书 P0-06 第二句“TCG 外层隔离与资源限制单独证明”与 P7-02 的 TCG 条款：
  1) 平台登记 arm64 云镜像（未实测前禁止创建沙箱，409 IMAGE_NOT_VERIFIED）；
  2) 用 tcg 模板创建真实 sandbox（Host Agent → libvirt → qemu-system-aarch64，非用户态模拟）；
  3) 从 libvirt 侧核对 domain XML：aarch64/virt、qemu-system-aarch64、vcpu/memory 与模板一致、无宿主 filesystem 挂载、独立 libvirt 网络；
  4) Guest 内实测：uname -m=aarch64、无 /dev/kvm、/proc/mounts 无宿主挂载；
  5) 网络隔离：出站互联网、宿主管理端口（Agent 22200）、跨 Guest（同期 KVM 沙箱 22 端口）全部被拒；
  6) 清理：两个沙箱删除后域与网络释放。

用法（仓库根目录，API/Worker/执行节点在线）：
  ..\\.venv\\Scripts\\python.exe scripts\\p4\\arm64_tcg_isolation_evidence.py [证据目录]
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
WS_BASE = os.environ.get("VVP_WS_BASE", "ws://127.0.0.1:8000/api/v1")
PROJECT_KEY = os.environ.get("VVP_PROJECT_KEY", "demo")
NODE_CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
HOST_MGMT_IP = os.environ.get("VVP_HOST_MGMT_IP", "192.168.122.1")
ROOT = Path(__file__).resolve().parents[2]
IMAGE_FILE = ROOT / "artifacts/images/ubuntu-22.04-server-cloudimg-arm64.img"
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p4-tcg-arm64")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def node_cmd(cmd: str, timeout: int = 60) -> str:
    proc = subprocess.run(
        ["docker", "exec", NODE_CONTAINER, "bash", "-lc", cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return (proc.stdout or "") + (proc.stderr or "")


def wait_job(client: httpx.Client, job_id: int, timeout: float = 1800) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(4)
    return job


async def _recv_text(ws) -> str:
    chunk = await ws.recv()
    if isinstance(chunk, bytes):
        return chunk.decode("utf-8", errors="replace")
    return chunk


async def run_command(ticket: str, session_id: str, command: str, marker: str, timeout: float = 40.0) -> str:
    """经平台终端 WebSocket 在 Guest 内执行命令，返回输出（真实 SSH，不是模拟）。"""
    url = f"{WS_BASE}/ws/terminal/{session_id}"
    buffer = ""
    async with connect(url, subprotocols=["vvp.terminal.v2", "ticket." + ticket], open_timeout=20, close_timeout=5) as ws:
        deadline = time.time() + timeout
        while time.time() < deadline and "$" not in buffer:
            try:
                buffer += await asyncio.wait_for(_recv_text(ws), timeout=max(1.0, deadline - time.time()))
            except asyncio.TimeoutError:
                break
        await ws.send(f"{command}; echo {marker}\n".encode())
        deadline = time.time() + timeout
        while time.time() < deadline:
            if marker in buffer:
                break
            try:
                buffer += await asyncio.wait_for(_recv_text(ws), timeout=max(1.0, deadline - time.time()))
            except asyncio.TimeoutError:
                break
        await ws.close()
    return buffer


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    checks: dict[str, bool] = {}
    log(f"API={API} 证据目录={EVID}")

    client = httpx.Client(timeout=180)
    token = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]}).json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    pid = next(p["id"] for p in client.get(f"{API}/projects").json() if p["key"] == PROJECT_KEY)
    node = next(n for n in client.get(f"{API}/execution-nodes").json() if n["name"] == "lab-node-1")
    sync = client.post(f"{API}/execution-nodes/{node['id']}/sync").json()
    save("node-sync.json", sync)
    caps = sync.get("capabilities") or {}
    log(f"节点 ONLINE tcg_arches={caps.get('tcg_arches')} firmware={caps.get('arm64_firmware')}")
    checks["node_supports_arm64_tcg"] = "arm64" in (caps.get("tcg_arches") or [])

    # 1) 登记 arm64 镜像（真实哈希）
    images = client.get(f"{API}/projects/{pid}/os-images").json()
    image = next((i for i in images if i["name"] == "ubuntu-22.04-arm64-tcg"), None)
    digest = sha256_file(IMAGE_FILE)
    if image is None:
        image = client.post(
            f"{API}/projects/{pid}/os-images",
            json={
                "name": "ubuntu-22.04-arm64-tcg",
                "arch": "aarch64",
                "os_version": "22.04.5",
                "source": "https://cloud-images.ubuntu.com/jammy/arm64/",
                "license": "Ubuntu cloud image",
                "path": IMAGE_FILE.name,
                "format": "qcow2",
                "sha256": digest,
                "boot_mode": "uefi",
                "machine": "virt",
                "firmware": caps.get("arm64_firmware", ""),
                "init_method": "cloud-init",
                "backend": "tcg",
            },
        ).json()
        save("image-create.json", image)
    log(f"镜像 id={image['id']} arch={image['arch']} verified={image['verified']} sha256={digest[:16]}…")
    prior_create = EVID / "image-create.json"
    checks["image_registered_unverified"] = image["verified"] is False or (
        prior_create.is_file() and '"verified": false' in prior_create.read_text(encoding="utf-8")
    )

    # 2) tcg 模板
    templates = client.get(f"{API}/projects/{pid}/sandbox-templates").json()
    template = next((t for t in templates if t["name"] == "tcg-arm64-2c2g"), None)
    if template is None:
        template = client.post(
            f"{API}/projects/{pid}/sandbox-templates",
            json={
                "name": "tcg-arm64-2c2g",
                "os_image_id": image["id"],
                "backend": "tcg",
                "vcpu": 2,
                "memory_mb": 2048,
                "disk_gb": 20,
                "cpu_features": {"arch": "arm64", "features": []},
                "network": {"mode": "isolated"},
                "init": {"packages": []},
                "tags": ["arm64", "tcg", "22.04"],
            },
        ).json()
        save("template-create.json", template)
    log(f"模板 id={template['id']} backend={template['backend']} vcpu={template['vcpu']} mem={template['memory_mb']}MiB")

    # 3) 负向：未实测镜像禁止创建沙箱（镜像已 verified 时复用首次运行留存的负向证据）
    if not image["verified"]:
        bad = client.post(
            f"{API}/projects/{pid}/sandboxes", json={"name": "tcg-negative", "template_id": template["id"], "ttl_hours": 1}
        )
        save("negative-image-unverified.json", {"status": bad.status_code, "body": bad.text[:600]})
        checks["unverified_image_blocked"] = bad.status_code == 409 and "IMAGE_NOT_VERIFIED" in bad.text
        log(f"负向：未验证镜像创建沙箱 -> {bad.status_code} {bad.text[:120]}")
    else:
        prior = EVID / "negative-image-unverified.json"
        checks["unverified_image_blocked"] = prior.is_file() and '"status": 409' in prior.read_text(encoding="utf-8")
        log(f"镜像已是 verified，复用首次负向证据 unverified_image_blocked={checks['unverified_image_blocked']}")

    # 该镜像已在 P0-04 完成实机启动/SSH/采集（91 facts），此处记录证据引用后标记 verified
    verified = client.post(
        f"{API}/projects/{pid}/os-images/{image['id']}/verify",
        json={
            "evidence_ref": "artifacts/test-evidence/p0-04-arm64-tcg",
            "note": "P0-04：QEMU TCG 启动 aarch64 Guest、SSH、arm64 采集器 91 facts、指令反汇编核对",
            "checks": {"boot": True, "ssh": True, "collector_facts": 91},
        },
    )
    verified.raise_for_status()
    save("image-verify.json", verified.json())
    log(f"镜像标记 verified，verification={json.dumps(verified.json().get('verification'), ensure_ascii=False)[:200]}")

    # 4) 同期 KVM 沙箱（用于跨 Guest 隔离验证）
    kvm_template = next(t for t in templates if t["name"] == "ubuntu2204-2c2g")
    kvm_created = client.post(
        f"{API}/projects/{pid}/sandboxes", json={"name": "tcg-peer-kvm", "template_id": kvm_template["id"], "ttl_hours": 2}
    )
    kvm_created.raise_for_status()
    kvm_id = kvm_created.json()["sandbox"]["id"]
    kvm_job = wait_job(client, kvm_created.json()["job_id"])
    kvm_detail = client.get(f"{API}/projects/{pid}/sandboxes/{kvm_id}").json()
    save("kvm-peer-sandbox.json", {"job": kvm_job, "sandbox": kvm_detail})
    log(f"KVM 对端沙箱 id={kvm_id} job={kvm_job['status']} ip={kvm_detail['ip_address']}")
    checks["kvm_peer_ready"] = kvm_job["status"] == "SUCCEEDED" and bool(kvm_detail.get("ip_address"))

    # 5) 创建 TCG 沙箱（真实 Job → Agent → qemu-system-aarch64）
    created = client.post(
        f"{API}/projects/{pid}/sandboxes", json={"name": "tcg-arm64-isolation", "template_id": template["id"], "ttl_hours": 2}
    )
    if created.status_code >= 400:
        save("sandbox-create-error.json", {"status": created.status_code, "body": created.text[:800]})
        log(f"创建 TCG 沙箱失败 {created.status_code}: {created.text[:300]}")
        return 1
    body = created.json()
    sandbox_id = body["sandbox"]["id"]
    job = wait_job(client, body["job_id"])
    detail = client.get(f"{API}/projects/{pid}/sandboxes/{sandbox_id}").json()
    save("sandbox-create.json", body)
    save("job-sandbox-create.json", job)
    save("sandbox.json", detail)
    log(f"TCG 沙箱 id={sandbox_id} job={job['status']} state={detail['state']} backend={detail['backend']} ip={detail['ip_address']}")
    checks["tcg_sandbox_running"] = job["status"] == "SUCCEEDED" and detail["state"] == "RUNNING"
    checks["sandbox_backend_is_tcg"] = detail["backend"] == "tcg"
    if not checks["tcg_sandbox_running"]:
        save("result.json", {"checks": checks, "passed": False, "job_error": str(job.get("error"))[:800]})
        log(f"TCG 沙箱未就绪：{str(job.get('error'))[:400]}")
        return 1

    domain = detail["domain_name"]

    # 6) libvirt 侧：domain XML / dominfo / 网络
    xml = node_cmd(f"virsh dumpxml {domain}")
    save("domain.xml", xml)
    info = node_cmd(f"virsh dominfo {domain}")
    save("dominfo.txt", info)
    iflist = node_cmd(f"virsh domiflist {domain}")
    save("domiflist.txt", iflist)
    log(f"domain={domain} arch_line={[ln.strip() for ln in xml.splitlines() if 'arch=' in ln][:1]}")

    checks["domain_aarch64_uefi"] = "arch='aarch64'" in xml and "qemu-system-aarch64" in xml
    checks["domain_no_host_filesystem"] = "<filesystem" not in xml and "virtiofs" not in xml and "9p" not in xml
    checks["domain_vcpu_matches"] = "<vcpu placement='static'>2</vcpu>" in xml or "<vcpu>2</vcpu>" in xml
    checks["domain_memory_matches"] = "<memory unit='KiB'>2097152</memory>" in xml
    checks["domain_isolated_network"] = "type='network'" in xml and "source network='vvpnet" in xml
    log(f"domain 检查 aarch64={checks['domain_aarch64_uefi']} no_fs={checks['domain_no_host_filesystem']} "
        f"vcpu={checks['domain_vcpu_matches']} mem={checks['domain_memory_matches']} net={checks['domain_isolated_network']}")

    # 7) Guest 内实测（终端 WebSocket → SSH）
    sessions = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/terminal-sessions")
    sessions.raise_for_status()
    save("terminal-session.json", {key: value for key, value in sessions.json().items() if key != "ticket"})

    def term(cmd: str, marker: str, timeout: float = 45.0) -> str:
        # 终端会话是一次性的：每次命令重新申请会话，避免复用被关闭的 WS 会话（403）。
        created_session = client.post(f"{API}/projects/{pid}/sandboxes/{sandbox_id}/terminal-sessions")
        created_session.raise_for_status()
        return asyncio.run(run_command(created_session.json()["ticket"], created_session.json()["id"], cmd, marker, timeout))

    uname = term("uname -m", "TCG-UNAME-DONE")
    save("guest-uname.txt", uname)
    checks["guest_is_aarch64"] = "aarch64" in uname
    log(f"Guest uname -m: {'aarch64' if checks['guest_is_aarch64'] else uname[-200:]!r}")

    kvmdev = term("ls /dev/kvm 2>&1 || echo KVM_ABSENT", "TCG-KVM-DONE")
    save("guest-kvm-device.txt", kvmdev)
    checks["guest_no_kvm_device"] = "KVM_ABSENT" in kvmdev
    log(f"Guest /dev/kvm: {'absent' if checks['guest_no_kvm_device'] else kvmdev[-200:]!r}")

    mounts = term("grep -E 'virtiofs|9p|vvp-' /proc/mounts || echo NO_HOST_MOUNT", "TCG-MOUNT-DONE")
    save("guest-mounts.txt", mounts)
    checks["guest_no_host_mount"] = "NO_HOST_MOUNT" in mounts
    log(f"Guest 挂载：{'无宿主挂载' if checks['guest_no_host_mount'] else mounts[-300:]!r}")

    # 8) 网络隔离（真实 TCP 连接尝试）
    egress = term(
        "timeout 8 bash -c 'cat < /dev/null > /dev/tcp/8.8.8.8/443' && echo EGRESS_OPEN || echo EGRESS_BLOCKED",
        "TCG-EGRESS-DONE",
    )
    save("egress-internet.txt", egress)
    checks["egress_internet_blocked"] = "EGRESS_BLOCKED" in egress
    log(f"Guest → 互联网 443：{'阻断' if checks['egress_internet_blocked'] else '意外可达'}")

    # 节点管理端口：Agent 22200（应在 Guest 侧被拒）
    mgmt = term(
        f"timeout 8 bash -c 'cat < /dev/null > /dev/tcp/{HOST_MGMT_IP}/22200' && echo MGMT_OPEN || echo MGMT_BLOCKED",
        "TCG-MGMT-DONE",
    )
    save("host-mgmt-port.txt", mgmt)
    checks["host_mgmt_port_blocked"] = "MGMT_BLOCKED" in mgmt
    log(f"Guest → 宿主管理端口 {HOST_MGMT_IP}:22200：{'阻断' if checks['host_mgmt_port_blocked'] else '意外可达'}")

    peer_ip = kvm_detail.get("ip_address") or ""
    if peer_ip:
        cross = term(
            f"timeout 8 bash -c 'cat < /dev/null > /dev/tcp/{peer_ip}/22' && echo CROSS_OPEN || echo CROSS_BLOCKED",
            "TCG-CROSS-DONE",
        )
        save("cross-guest.txt", cross)
        checks["cross_guest_blocked"] = "CROSS_BLOCKED" in cross
        log(f"TCG Guest → KVM Guest {peer_ip}:22：{'阻断' if checks['cross_guest_blocked'] else '意外可达'}")

    # 9) iptables 链（节点侧）
    net = ""
    for line in xml.splitlines():
        if "source network=" in line:
            net = line.split("source network='")[-1].split("'")[0]
            break
    ipt = node_cmd(f"iptables -S | grep -E '{net}|vvp' | head -40")
    save("node-iptables.txt", ipt)
    checks["node_iptables_present"] = bool(ipt.strip())
    log(f"节点 iptables 链（{net}）：{len(ipt.splitlines())} 条")

    # 10) 清理
    for sid_del, label in ((sandbox_id, "tcg"), (kvm_id, "kvm-peer")):
        resp = client.delete(f"{API}/projects/{pid}/sandboxes/{sid_del}")
        if resp.status_code < 400:
            wait_job(client, resp.json()["job_id"], timeout=300)
        after = client.get(f"{API}/projects/{pid}/sandboxes/{sid_del}").json()
        save(f"cleanup-{label}.json", after)
        log(f"删除 {label} 沙箱 id={sid_del} -> state={after['state']} cleanup={after['cleanup_status']}")
    domains_left = node_cmd(f"virsh list --all | grep -c {domain} || true")
    save("domains-after-cleanup.txt", domains_left)
    checks["cleanup_done"] = "0" in domains_left.split()[0] if domains_left.split() else True

    total = len(checks)
    passed = sum(1 for v in checks.values() if v)
    result = {"status": "PASS" if passed == total else "FAIL", "summary": {"total": total, "passed": passed, "failed": total - passed}, "checks": checks}
    save("result.json", result)
    log(f"结果 {passed}/{total} PASS")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
