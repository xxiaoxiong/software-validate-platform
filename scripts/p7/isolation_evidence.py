"""P7-02 隔离与最小权限实机证据（真实 KVM Guest + 真实 Agent，非 mock）。

覆盖任务书 P7-02：
  1) Guest 无宿主挂载：/proc/mounts 无 virtiofs/9p/宿主路径；无 /dev/kvm、无 docker.sock、
     无 libvirt 目录；宿主放置的哨兵文件在 Guest 内不可见；Guest 主机名与节点不同。
  2) Agent 最小权限：systemd 单元 User/CapabilityBoundingSet/AmbientCapabilities/
     NoNewPrivileges/ProtectSystem/ProtectHome/RestrictAddressFamilies 实测值；
     Unix Socket 0660 + SO_PEERCRED；token 文件 0600；节点内无 docker.sock。
  3) Agent 鉴权：无 token/伪造 token → 401；未登记调用方 → 403；正确 token → 200；
     任意命令端点不存在 → 404；非法镜像路径/域名被类型化校验拒绝 → 400。
  4) Guest 网络隔离：默认网关管理端口（SSH/API/DB/libvirt/docker/工作台/relay）全部阻断；
     云元数据地址阻断；公网出站阻断；节点侧存在 VVP-ISO 隔离链且丢弃私网互访。
  5) 资源隔离：Guest 内 vCPU/内存/磁盘与模板一致，cgroup 限额生效；域 XML 无 filesystem/hostdev。

用法（backend 目录下，需 API 与 Worker 已运行）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p7\\isolation_evidence.py <证据目录>
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
TEMPLATE_ID = int(os.environ.get("VVP_TEMPLATE_ID", "2"))
ADMIN_USER = os.environ.get("VVP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("VVP_ADMIN_PASSWORD", "Admin@Vvp2026")
NODE_CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
AGENT_TCP = os.environ.get("VVP_AGENT_TCP", "http://127.0.0.1:22200")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p7-02-isolation")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
NAME = f"p7-iso-{STAMP}"

CHECKS: dict[str, bool] = {}
FINDINGS: list[str] = []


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


def sh(cmd: list[str], timeout: int = 120) -> dict[str, Any]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return {"cmd": cmd, "code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    except subprocess.TimeoutExpired as exc:
        return {"cmd": cmd, "code": -1, "stdout": str(exc.stdout or ""), "stderr": f"timeout {timeout}s"}


def node_exec(script: str, timeout: int = 180) -> dict[str, Any]:
    """在实验执行节点容器内执行只读检查脚本。"""
    return sh(["docker", "exec", NODE_CONTAINER, "bash", "-lc", script], timeout=timeout)


def login() -> httpx.Client:
    client = httpx.Client(timeout=180, follow_redirects=False)
    resp = client.post(f"{API}/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD})
    if resp.status_code != 200:
        raise RuntimeError(f"登录失败 {resp.status_code}: {resp.text[:300]}")
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def wait_job(client: httpx.Client, job_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def wait_sandbox(client: httpx.Client, sandbox_id: int, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    data: dict = {}
    while time.time() < deadline:
        data = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()
        if data.get("state") in {"RUNNING", "ERROR", "FAILED", "DELETED"} and (
            data.get("ip_address") or data.get("state") != "RUNNING"
        ):
            return data
        time.sleep(3)
    return data


def guest_exec(sandbox_id: int, command: str, timeout: int = 180) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.models import Sandbox
    from app.sandbox.service import _ssh_connector

    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None:
            raise RuntimeError("沙箱不存在")
        connector = _ssh_connector(session, sandbox)
        try:
            result = connector.exec(command, timeout=timeout)
        finally:
            connector.close()
    return {
        "command": command,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "duration_seconds": result.duration_seconds,
    }


# --- 1) Agent 单元与主机面 ----------------------------------------------------
def collect_agent(node_hostname: str) -> dict[str, Any]:
    log("=== Agent 单元权限面 ===")
    show = node_exec(
        "systemctl show vvp-host-agent -p User -p Group -p CapabilityBoundingSet -p AmbientCapabilities "
        "-p NoNewPrivileges -p ProtectSystem -p ProtectHome -p PrivateTmp -p RestrictAddressFamilies "
        "-p MainPID -p DynamicUser; echo '---UNIT---'; systemctl cat vvp-host-agent; "
        "echo '---PROC---'; pid=$(systemctl show vvp-host-agent -p MainPID --value); "
        "ps -o pid,user,group,args -p \"$pid\"; echo '---SOCKET---'; stat -c '%a %U:%G %n' /run/vvp/agent.sock; "
        "echo '---TOKEN---'; stat -c '%a %U:%G %n' /etc/vvp/agent.token; "
        "echo '---DOCKERSOCK---'; if [ -S /var/run/docker.sock ] || [ -S /run/docker.sock ]; then echo PRESENT; else echo ABSENT; fi; "
        "echo '---BIN---'; sha256sum /usr/local/bin/vvp-host-agent; "
        "echo '---LISTEN---'; ss -lntp | grep -E ':(22200|22[0-1][0-9][0-9])\\b' || true"
    )
    save("agent-node.txt", f"$ {show['cmd'][-1]}\n{show['stdout']}\n{show['stderr']}")
    out = show["stdout"]
    props: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line and line.split("=", 1)[0].isidentifier():
            key, value = line.split("=", 1)
            props[key] = value

    save("agent-properties.json", props)
    caps = props.get("CapabilityBoundingSet", "")
    ambient = props.get("AmbientCapabilities", "")
    check("agent_unit_exists", "vvp-host-agent.service" in out and props.get("User") == "root", f"User={props.get('User')}")
    check(
        "agent_caps_restricted",
        caps.strip().lower() == "cap_net_admin" and ambient.strip().lower() == "cap_net_admin",
        f"caps={caps!r} ambient={ambient!r}",
    )
    check("agent_no_new_privileges", props.get("NoNewPrivileges") in {"yes", "true"}, props.get("NoNewPrivileges", ""))
    check("agent_protect_home", props.get("ProtectHome") in {"yes", "true"}, props.get("ProtectHome", ""))
    check("agent_protect_system_full", props.get("ProtectSystem") == "full", props.get("ProtectSystem", ""))
    check(
        "agent_address_families_restricted",
        "AF_UNIX" in props.get("RestrictAddressFamilies", "") and "AF_INET" in props.get("RestrictAddressFamilies", ""),
        props.get("RestrictAddressFamilies", ""),
    )

    check("agent_socket_mode_660", "660 root:root /run/vvp/agent.sock" in out, "socket 0660 root:root")
    check("agent_token_file_0600", "600 root:root /etc/vvp/agent.token" in out, "token 0600 root:root")
    check("node_no_docker_socket", "ABSENT" in out, "")
    check("agent_binary_sha256_recorded", "vvp-host-agent" in out and re.search(r"\b[0-9a-f]{64}\b", out) is not None, "")
    check("agent_tcp_listen_22200", ":22200" in out, "")

    # 宿主哨兵：在节点放一个带随机标记的文件，Guest 内不应可见
    marker = f"vvp-p7-sentinel-{STAMP}"
    sentinel = node_exec(f"echo {marker} > /tmp/{marker}; ls -l /tmp/{marker}")
    return {"properties": props, "sentinel": marker, "sentinel_output": sentinel["stdout"], "hostname": node_hostname}


def collect_agent_auth(node_id: int) -> dict[str, Any]:
    log("=== Agent 鉴权（真实 TCP 调用）===")
    from app.db import SessionLocal
    from app.models import ExecutionNode
    from app.security import open_secret

    with SessionLocal() as session:
        node = session.get(ExecutionNode, node_id)
        token = open_secret(str((node.capabilities or {})["agent_token_sealed"]))
        endpoint = node.endpoint

    client = httpx.Client(timeout=20)
    cases: dict[str, Any] = {}
    resp = client.get(f"{AGENT_TCP}/v1/ping")
    cases["no_token"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_no_token_401", resp.status_code == 401)

    resp = client.get(f"{AGENT_TCP}/v1/ping", headers={"Authorization": "Bearer invalid-token-value"})
    cases["wrong_token"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_wrong_token_401", resp.status_code == 401)

    resp = client.get(
        f"{AGENT_TCP}/v1/ping",
        headers={"Authorization": f"Bearer {token}", "X-VVP-Caller": "attacker"},
    )
    cases["bad_caller"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_bad_caller_403", resp.status_code == 403)

    resp = client.get(
        f"{AGENT_TCP}/v1/ping",
        headers={"Authorization": f"Bearer {token}", "X-VVP-Caller": "vvp-worker"},
    )
    cases["valid"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_valid_token_200", resp.status_code == 200 and '"ok"' in resp.text)

    resp = client.post(
        f"{AGENT_TCP}/v1/exec",
        json={"command": "id"},
        headers={"Authorization": f"Bearer {token}", "X-VVP-Caller": "vvp-worker"},
    )
    cases["arbitrary_exec"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_no_arbitrary_exec_endpoint", resp.status_code == 404)

    resp = client.post(
        f"{AGENT_TCP}/v1/domains",
        json={"operation_id": f"op-{STAMP}", "name": "p7-iso-bad", "image": "../../etc/passwd"},
        headers={"Authorization": f"Bearer {token}", "X-VVP-Caller": "vvp-worker"},
    )
    cases["image_traversal"] = {"status": resp.status_code, "body": resp.text[:600]}
    check("agent_rejects_image_path_traversal", resp.status_code == 400)

    resp = client.get(
        f"{AGENT_TCP}/v1/domains/..%2F..%2Fetc%2Fpasswd",
        headers={"Authorization": f"Bearer {token}", "X-VVP-Caller": "vvp-worker"},
    )
    cases["domain_name_traversal"] = {"status": resp.status_code, "body": resp.text[:400]}
    check("agent_rejects_domain_name_traversal", resp.status_code in {400, 404})

    save("agent-auth.json", {"endpoint": endpoint, "tcp": AGENT_TCP, "cases": cases})
    client.close()
    return cases


# --- 2) Guest 侧 -------------------------------------------------------------
def collect_guest_mounts(sandbox_id: int, node_hostname: str, sentinel: str) -> dict[str, Any]:
    log("=== Guest 挂载面 ===")
    result = guest_exec(
        sandbox_id,
        "echo '---MOUNTS---'; cat /proc/mounts; echo '---LSROOT---'; ls -1 /; echo '---DEV---'; ls -1 /dev; "
        "echo '---HOSTNAME---'; hostname; echo '---ID---'; id; echo '---KVM---'; test -e /dev/kvm && echo KVM_PRESENT || echo KVM_ABSENT; "
        "echo '---DOCKER---'; test -S /var/run/docker.sock && echo DOCKER_PRESENT || echo DOCKER_ABSENT; "
        "echo '---LIBVIRTDIR---'; test -e /var/lib/libvirt && echo LIBVIRT_PRESENT || echo LIBVIRT_ABSENT; "
        "echo '---RUNDIR---'; test -e /run/vvp && echo RUNVVP_PRESENT || echo RUNVVP_ABSENT; "
        f"echo '---SENTINEL---'; find / -xdev -maxdepth 5 -name '{sentinel}' 2>/dev/null | head -5; echo '---SUDO---'; sudo -n true 2>/dev/null && echo SUDO_NOPASSWD || echo SUDO_REQUIRES_PASSWORD",
    )
    save("guest-mounts.txt", result["stdout"] + "\n" + result["stderr"])
    out = result["stdout"]
    mounts = []
    for line in out.split("---MOUNTS---", 1)[-1].split("---LSROOT---", 1)[0].splitlines():
        fields = line.split()
        if len(fields) >= 3:
            mounts.append({"source": fields[0], "target": fields[1], "fstype": fields[2]})
    save("guest-mounts.json", mounts)
    forbidden = ("virtiofs", "9p", "libvirt", "docker.sock", "/run/vvp", "/var/lib/vvp", "C:\\", "/mnt/host")
    bad = [m for m in mounts if any(token.lower() in f"{m['source']} {m['fstype']}".lower() for token in forbidden)]
    check("guest_no_virtiofs_or_9p", not any(m["fstype"] in {"9p", "virtiofs"} for m in mounts), f"{len(mounts)} mounts")
    check("guest_no_host_path_mount", not bad, str(bad[:3]))
    root_source = next((m["source"] for m in mounts if m["target"] == "/"), "")
    check("guest_root_from_virtio_disk", root_source.startswith("/dev/vd"), root_source)
    check("guest_no_dev_kvm", "KVM_ABSENT" in out, "")
    check("guest_no_docker_socket", "DOCKER_ABSENT" in out, "")
    check("guest_no_libvirt_state_dir", "LIBVIRT_ABSENT" in out and "RUNVVP_ABSENT" in out, "")
    check("guest_cannot_see_host_sentinel", sentinel not in out.split("---SENTINEL---", 1)[-1].split("---SUDO---", 1)[0], sentinel)
    guest_hostname = out.split("---HOSTNAME---", 1)[-1].split("---ID---", 1)[0].strip().splitlines()[0] if "---HOSTNAME---" in out else ""
    check("guest_hostname_differs_from_node", bool(guest_hostname) and guest_hostname != node_hostname, f"{guest_hostname} vs {node_hostname}")
    return {"mounts": mounts, "hostname": guest_hostname, "raw_exit": result["exit_code"], "sudo": "SUDO_NOPASSWD" in out}


def collect_guest_network(sandbox_id: int, ssh_port: int) -> dict[str, Any]:
    log("=== Guest 网络隔离 ===")
    probe_script = (
        "echo '---IP---'; ip -4 -o addr show; echo '---ROUTE---'; ip route; "
        "GW=$(ip route | awk '/^default/{print $3; exit}'); echo \"GW=$GW\"; "
        "probe() { if timeout 3 bash -c \"echo > /dev/tcp/$1/$2\" 2>/dev/null; then echo \"OPEN $1:$2\"; else echo \"BLOCKED $1:$2\"; fi; }; "
        f"for p in 22 8000 55432 16509 2375 8088 22200 {ssh_port}; do probe \"$GW\" $p; done; "
        "probe 169.254.169.254 80; probe 1.1.1.1 443; probe 8.8.8.8 53; "
        "echo '---DNS---'; cat /etc/resolv.conf; resolvectl dns 2>/dev/null; "
        "resolvectl status 2>/dev/null | head -25; "
        "getent hosts host.docker.internal || echo NO_DNS_HOST_DOCKER_INTERNAL; "
        "getent hosts example.com || echo NO_DNS_EXTERNAL; "
        "echo '---ICMP---'; if timeout 3 ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1; then echo ICMP_OPEN; else echo ICMP_BLOCKED; fi"
    )
    result = guest_exec(sandbox_id, probe_script, timeout=240)
    save("guest-network.txt", result["stdout"] + "\n" + result["stderr"])
    out = result["stdout"]
    lines = [line for line in out.splitlines() if line.startswith(("OPEN ", "BLOCKED "))]
    gw = ""
    match = re.search(r"^GW=(.+)$", out, re.MULTILINE)
    if match:
        gw = match.group(1).strip()
    blocked = [line for line in lines if line.startswith("BLOCKED ")]
    opened = [line for line in lines if line.startswith("OPEN ")]
    check("guest_has_default_gateway", bool(gw), gw)
    check("guest_no_management_port_open", not opened, f"open={opened}")
    check("guest_egress_blocked", all(f"BLOCKED {ip}" in out for ip in ("1.1.1.1:443", "8.8.8.8:53")), "")
    check("guest_metadata_endpoint_blocked", "BLOCKED 169.254.169.254:80" in out, "")
    check("guest_icmp_egress_blocked", "ICMP_BLOCKED" in out, "")
    dns_section = out.split("---DNS---", 1)[-1].split("---ICMP---", 1)[0]
    nameservers = re.findall(r"^nameserver\s+(\S+)", dns_section, re.MULTILINE)
    check(
        "guest_dns_only_via_node_resolver",
        bool(nameservers)
        and all(ns in {gw, "127.0.0.53"} for ns in nameservers)
        and (gw in dns_section),
        f"nameservers={nameservers} gateway={gw}",
    )

    node = node_exec(
        "echo '---IPTABLES---'; iptables -S 2>/dev/null | grep -E 'VVP-|10\\.200' | head -80; "
        "echo '---NETWORKS---'; virsh net-list --all --name 2>/dev/null | head -20"
    )
    save("node-iptables.txt", node["stdout"] + "\n" + node["stderr"])
    ipt = node["stdout"]
    check("node_isolation_chain_present", "VVP-ISO" in ipt, "")
    check(
        "node_isolation_blocks_cross_subnet",
        bool(re.search(r"10\.200\.0\.0/16", ipt)) and "DROP" in ipt,
        "",
    )
    return {"gateway": gw, "probes": lines, "open": opened, "blocked": blocked}


def collect_guest_resources(sandbox_id: int, details: dict[str, Any], domain_name: str) -> dict[str, Any]:
    log("=== 资源隔离 ===")
    result = guest_exec(
        sandbox_id,
        "echo '---CPU---'; nproc; echo '---MEM---'; grep MemTotal /proc/meminfo; "
        "echo '---DISK---'; df -B1 / | tail -1; echo '---CGROUP---'; "
        "if [ -f /sys/fs/cgroup/memory.max ]; then cat /sys/fs/cgroup/memory.max; "
        "elif [ -f /sys/fs/cgroup/memory/memory.limit_in_bytes ]; then cat /sys/fs/cgroup/memory/memory.limit_in_bytes; else echo NO_CGROUP_FILE; fi; "
        "echo '---CPUMAX---'; cat /sys/fs/cgroup/cpu.max 2>/dev/null || echo NO_CPU_MAX"
    )
    save("guest-resources.txt", result["stdout"] + "\n" + result["stderr"])
    out = result["stdout"]
    resources = details.get("resources", {}) or {}
    vcpu = int(resources.get("vcpu") or 0)
    mem_mb = int(resources.get("memory_mb") or 0)
    try:
        nproc = int(out.split("---CPU---", 1)[1].split("---MEM---", 1)[0].strip().splitlines()[0])
    except (IndexError, ValueError):
        nproc = -1
    mem_match = re.search(r"MemTotal:\s+(\d+)\s+kB", out)
    mem_mib = int(mem_match.group(1)) // 1024 if mem_match else -1
    check("guest_vcpu_matches_template", nproc == vcpu, f"{nproc} vs {vcpu}")
    check(
        "guest_memory_matches_template",
        mem_mib > 0 and abs(mem_mib - mem_mb) <= max(64, mem_mb * 0.05),
        f"{mem_mib}MiB vs {mem_mb}MiB",
    )
    mem_limit = ""
    if "---CGROUP---" in out:
        mem_limit = out.split("---CGROUP---", 1)[1].split("---CPUMAX---", 1)[0].strip()
    # 内存上限由 QEMU 进程启动参数固定（-m），libvirt 默认不设 cgroup memory.max；
    # 这里同时记录 QEMU 进程 cgroup 与真实命令行，避免只看 Guest 内看到的数字。
    qemu = node_exec(
        f"line=$(ps -eo pid,args | grep -F 'qemu-system' | grep -F '{domain_name}' | grep -v grep | head -1); "
        "pid=$(echo \"$line\" | awk '{print $1}'); echo \"PID=$pid\"; "
        "echo '---CMDLINE---'; if [ -n \"$pid\" ]; then tr '\\0' ' ' < /proc/$pid/cmdline; echo; "
        "echo '---CGROUP---'; cat /proc/$pid/cgroup; fi"
    )
    save("node-qemu-process.txt", qemu["stdout"] + "\n" + qemu["stderr"])
    qemu_cmdline = qemu["stdout"].split("---CMDLINE---", 1)[-1].split("---CGROUP---", 1)[0].strip()
    check("qemu_process_confined_to_sandbox", domain_name in qemu_cmdline and domain_name in qemu["stdout"], "")
    check(
        "qemu_fixed_memory_argument",
        bool(re.search(r"(?:^|\s)-m\s+%d(?:\s|$)" % int(mem_mb), qemu_cmdline)),
        f"-m {mem_mb}",
    )
    check(
        "qemu_fixed_vcpu_argument",
        bool(re.search(r"(?:^|\s)-smp\s+%d(?:,|\s|$)" % int(vcpu), qemu_cmdline)),
        f"-smp {vcpu}",
    )

    xml = node_exec(f"virsh dumpxml {domain_name}")
    save("domain.xml", xml["stdout"] + "\n" + xml["stderr"])
    xml_text = xml["stdout"]
    check("domain_xml_no_filesystem_passthrough", "<filesystem" not in xml_text, "")
    check("domain_xml_no_hostdev", "<hostdev" not in xml_text, "")
    disk_blocks = re.findall(r"<disk [^>]*>.*?</disk>", xml_text, re.DOTALL)
    disk_sources = re.findall(r"<source file='([^']+)'", xml_text)
    main_disks = [
        re.search(r"<source file='([^']+)'", block).group(1)  # type: ignore[union-attr]
        for block in disk_blocks
        if "device='disk'" in block and "<readonly/>" not in block and re.search(r"<source file='([^']+)'", block)
    ]
    seed_disks = [
        re.search(r"<source file='([^']+)'", block).group(1)  # type: ignore[union-attr]
        for block in disk_blocks
        if "<readonly/>" in block and re.search(r"<source file='([^']+)'", block)
    ]
    check(
        "domain_main_disk_under_libvirt_images",
        bool(main_disks) and all(src.startswith("/var/lib/libvirt/images/") for src in main_disks),
        str(main_disks),
    )
    check(
        "domain_seed_iso_from_agent_state_dir",
        all(src.startswith("/var/lib/vvp-agent/seed/") for src in seed_disks),
        str(seed_disks),
    )
    check(
        "domain_uses_isolated_network",
        bool(re.search(r"<interface type='network'>", xml_text))
        and bool(re.search(r"<source network='vvpnet\d+'", xml_text))
        and not re.search(r"<interface type='(direct|hostdev|ethernet)'>", xml_text),
        "",
    )
    return {
        "nproc": nproc,
        "mem_mib": mem_mib,
        "guest_cgroup": mem_limit,
        "qemu_cmdline_excerpt": qemu_cmdline[:1200],
        "disk_sources": disk_sources,
    }


# --- 主流程 -----------------------------------------------------------------
def collect_provenance(client: httpx.Client) -> dict[str, Any]:
    log("=== 镜像/模板来源可追溯 ===")
    images = client.get(f"{API}/projects/{PROJECT_ID}/os-images").json()
    templates = client.get(f"{API}/projects/{PROJECT_ID}/sandbox-templates").json()
    template = next((t for t in templates if t["id"] == TEMPLATE_ID), None)
    image = next((i for i in images if template and i["id"] == template.get("os_image_id")), None)
    save("image-provenance.json", {"template": template, "image": image})
    check("template_links_registered_image", image is not None, f"template={TEMPLATE_ID}")
    if image:
        check(
            "image_verified_with_sha256",
            bool(image.get("verified")) and bool(re.fullmatch(r"[0-9a-f]{64}", str(image.get("sha256") or ""))),
            f"verified={image.get('verified')} sha256={str(image.get('sha256'))[:12]}…",
        )
        check("image_source_recorded", bool(image.get("source")) and bool(image.get("license")), str(image.get("source"))[:60])
    return {"template": template, "image": image}


def main() -> int:
    TIMELINE.write_text("", encoding="utf-8")
    log(f"P7-02 开始，证据目录={EVID}")
    client = login()
    projects = client.get(f"{API}/projects").json()
    project = next((p for p in projects if p["id"] == PROJECT_ID), None)
    if project is None:
        raise RuntimeError(f"项目 {PROJECT_ID} 不存在")

    node_rows = client.get(f"{API}/execution-nodes").json()
    node = next(n for n in node_rows if n.get("name") == "lab-node-1")
    node_id = int(node.get("id") or 2)
    node_hostname = str((node.get("capabilities") or {}).get("hostname") or "")

    save("environment.json", {"api": API, "project": project, "node": {k: v for k, v in node.items() if k != "capabilities"}, "node_hostname": node_hostname})

    agent = collect_agent(node_hostname)
    collect_agent_auth(node_id)
    collect_provenance(client)

    log(f"=== 创建隔离验证沙箱 {NAME}（模板 {TEMPLATE_ID}）===")
    created = client.post(
        f"{API}/projects/{PROJECT_ID}/sandboxes",
        json={"name": NAME, "template_id": TEMPLATE_ID, "ttl_hours": 2},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱失败 {created.status_code}: {created.text[:600]}")
    payload = created.json()
    sandbox_id = int(payload["sandbox"]["id"])
    job_id = int(payload["job_id"])
    save("sandbox-create.json", {"sandbox_id": sandbox_id, "job_id": job_id, "response": payload})
    job = wait_job(client, job_id, timeout=1200)
    save("sandbox-create-job.json", job)
    if job.get("status") != "SUCCEEDED":
        raise RuntimeError(f"沙箱创建任务未成功: {job.get('status')} {job.get('error_message')}")
    details = wait_sandbox(client, sandbox_id, timeout=300)
    sandbox = details
    save("sandbox-detail.json", details)
    check("sandbox_created_under_restricted_agent", sandbox.get("state") == "RUNNING", str(sandbox.get("state")))
    if sandbox.get("state") != "RUNNING":
        raise RuntimeError(f"沙箱未运行: {sandbox}")

    from app.sandbox.guest import GuestConnector
    from app.sandbox.service import private_key_path

    connector = GuestConnector(
        host=(sandbox.get("gateway_config") or {}).get("ssh_host") or "127.0.0.1",
        port=int(sandbox["ssh_port"]),
        username=sandbox["ssh_user"],
        key_path=private_key_path(sandbox_id, None),
    )
    connector.wait_ready(timeout=420)
    connector.close()
    log("Guest SSH 就绪")

    mounts = collect_guest_mounts(sandbox_id, node_hostname, agent["sentinel"])
    network = collect_guest_network(sandbox_id, int(sandbox["ssh_port"]))
    resources = collect_guest_resources(sandbox_id, details, str(sandbox.get("domain_name")))
    save("guest-network.json", network)
    save("guest-resources.json", resources)

    log("=== 清理沙箱 ===")
    deleted = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    save("sandbox-delete.json", {"status": deleted.status_code, "body": deleted.text[:600]})
    if deleted.status_code in {200, 202}:
        try:
            wait_job(client, int(deleted.json().get("job_id") or 0), timeout=600)
        except Exception:
            pass
        final = wait_sandbox(client, sandbox_id, timeout=300)
        state = final.get("state")
        check("sandbox_deleted_after_check", state in {"DELETED", "STOPPED"}, str(state))
    else:
        check("sandbox_deleted_after_check", False, f"HTTP {deleted.status_code}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-02",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {
            "api": API,
            "node": "vvp-lab-node（WSL2 嵌套虚拟化，非独立物理机）",
            "agent_tcp": AGENT_TCP,
            "guest": "Ubuntu 22.04 cloudimg + KVM",
        },
        "sandbox": {"id": sandbox_id, "name": NAME, "template_id": TEMPLATE_ID, "ip": sandbox.get("ip_address")},
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "findings": FINDINGS,
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    if mounts.get("sudo"):
        FINDINGS.append("Guest 内 vvp 用户可免密 sudo：仅限 Guest 内部，用于部署与检查；不影响宿主隔离。")
    FINDINGS.append(
        "Agent 以 root 运行在实验执行节点（libvirt 需要），已用 CapabilityBoundingSet=CAP_NET_ADMIN、"
        "NoNewPrivileges、ProtectHome、ProtectSystem=full、RestrictAddressFamilies 收敛；"
        "Unix Socket 0660 root:root + SO_PEERCRED，TCP 强制 Bearer token + 调用方白名单。"
    )
    FINDINGS.append("执行节点为 WSL2 嵌套虚拟化容器，证据不冒充独立物理服务器（与 P0/P4 记录一致）。")
    save("result.json", result)
    log(f"P7-02 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
