"""P4-05 按复现计划配置环境（文件系统 / 运行库 / 安全策略 / 网络 allowlist）实机证据。

真实路径：
  1) API 创建模板：数据盘 /data=ext4（以及 xfs 对照）、运行库包 jq、AppArmor 安全策略、出站 allowlist；
  2) Worker 经 Host Agent 创建 KVM Guest：空白数据盘 + cloud-init 在 Guest 内格式化/挂载/安装包/配置安全策略；
  3) 平台在 Guest 内实测 findmnt / dpkg-query / aa-status，写入 sandbox.environment_config；
  4) Guest 采集器快照包含 storage.path./data.fs 等实测事实；
  5) 网络 allowlist 真实下发为 iptables egress 规则（此前模板 allowlist 被忽略，全部 isolated）；
  6) 反向用例：未实现文件系统 / 非法包名在请求校验阶段被拒绝；
  7) 删除沙箱后节点无残留数据盘。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p4\\env_config_evidence.py [证据目录]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
CONTAINER = os.environ.get("VVP_NODE_CONTAINER", "vvp-lab-node")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p4-05-env-config")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
CHECKS: dict[str, bool] = {}

# Ubuntu 官方镜像站 IPv4 网段（节点实测解析）；只为运行库安装授权 80/443，其余出站仍拒绝。
MIRROR_ALLOWLIST = [
    {"cidr": "91.189.90.0/24", "ports": [80, 443]},
    {"cidr": "91.189.91.0/24", "ports": [80, 443]},
    {"cidr": "91.189.92.0/24", "ports": [80, 443]},
    {"cidr": "185.125.190.0/24", "ports": [80, 443]},
]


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


def text_of(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def node(cmd: list[str]) -> str:
    proc = subprocess.run(["docker", "exec", CONTAINER, *cmd], capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"节点命令失败: {' '.join(cmd)} -> {proc.stderr[:300]}")
    return proc.stdout


def wait_job(client: httpx.Client, job_id: int, timeout: float = 1800) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def make_template(
    client: httpx.Client,
    name: str,
    image_id: int,
    *,
    init: dict,
    network: dict,
    disk_gb: int = 20,
) -> dict:
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/sandbox-templates",
        json={
            "name": name,
            "os_image_id": image_id,
            "backend": "kvm",
            "vcpu": 2,
            "memory_mb": 2048,
            "disk_gb": disk_gb,
            "cpu_model": "",
            "cpu_features": {"arch": "x86_64", "features": []},
            "network": network,
            "init": init,
            "tags": ["p4-05"],
        },
    )
    if resp.status_code != 201:
        raise RuntimeError(f"创建模板失败 {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def create_sandbox(client: httpx.Client, name: str, template_id: int) -> dict:
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/sandboxes",
        json={"name": name, "template_id": template_id, "ttl_hours": 1},
    )
    if resp.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建沙箱请求失败 {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def sandbox_of(client: httpx.Client, sandbox_id: int) -> dict:
    return client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()


def remove_sandbox(client: httpx.Client, sandbox_id: int) -> dict:
    resp = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    if resp.status_code in {200, 202}:
        wait_job(client, int(resp.json().get("job_id") or 0), timeout=600)
    return sandbox_of(client, sandbox_id)


def env_item(env_config: dict, key: str) -> dict:
    for item in env_config.get("items") or []:
        if item.get("key") == key:
            return item
    return {}


def guest_facts(client: httpx.Client, snapshot_id: int) -> dict[str, dict]:
    if not snapshot_id:
        return {}
    resp = client.get(
        f"{API}/projects/{PROJECT_ID}/environment-snapshots/{snapshot_id}",
        params={"include_facts": "true"},
    )
    if resp.status_code != 200:
        return {}
    return {fact["fact_key"]: fact for fact in resp.json().get("facts") or []}


def wait_env_config(client: httpx.Client, sandbox_id: int, timeout: float = 1500) -> dict:
    """创建 Job 已包含环境实测；若 Job 异常结束则轮询沙箱状态作为兜底。"""
    deadline = time.time() + timeout
    data: dict = {}
    while time.time() < deadline:
        data = sandbox_of(client, sandbox_id)
        if data.get("state") != "CREATING" and (data.get("environment_config") or {}).get("status"):
            return data
        if data.get("state") == "ERROR":
            return data
        time.sleep(5)
    return data


def verify_positive_case(
    client: httpx.Client,
    prefix: str,
    image_id: int,
    *,
    fs_type: str,
    packages: list[str],
    expect_apparmor: bool,
) -> dict:
    """创建模板 → 创建 Guest → 校验 environment_config、Guest 快照事实、iptables allowlist、清理。"""
    tag = f"{prefix}-{fs_type}-{STAMP}"
    template = make_template(
        client,
        tag,
        image_id,
        init={
            "data_disk": {"gib": 5, "fs_type": fs_type, "mount_point": "/data"},
            "security": {"apparmor": "enabled"} if expect_apparmor else {},
            "packages": packages,
        },
        network={"mode": "allowlist", "allowlist": MIRROR_ALLOWLIST},
    )
    request = create_sandbox(client, tag, int(template["id"]))
    sandbox_id = int(request["sandbox"]["id"])
    job = wait_job(client, int(request["job_id"]), timeout=2400)
    save(f"{tag}-job.json", job)
    data = wait_env_config(client, sandbox_id)
    save(f"{tag}-sandbox.json", data)
    check(
        f"{prefix}_job_succeeded",
        job.get("status") == "SUCCEEDED" and data.get("state") == "RUNNING",
        f"job={job.get('status')} state={data.get('state')}",
    )
    env_config = data.get("environment_config") or {}
    save(f"{tag}-environment-config.json", env_config)
    check(
        f"{prefix}_env_config_applied",
        env_config.get("status") == "APPLIED",
        f"status={env_config.get('status')} items={[i.get('key') + ':' + str(i.get('status')) for i in env_config.get('items') or []]}",
    )
    disk = env_item(env_config, "filesystem.data_disk")
    check(
        f"{prefix}_filesystem_measured",
        disk.get("status") == "MATCH"
        and (disk.get("measured") or {}).get("target") == "/data"
        and (disk.get("measured") or {}).get("fs_type") == fs_type,
        f"measured={text_of(disk.get('measured'))[:200]}",
    )
    for pkg in packages:
        item = env_item(env_config, f"runtime.package.{pkg}")
        check(
            f"{prefix}_package_{pkg}_installed",
            item.get("status") == "MATCH",
            f"measured={text_of(item.get('measured'))[:160]}",
        )
    if expect_apparmor:
        aa = env_item(env_config, "security.apparmor")
        check(
            f"{prefix}_apparmor_measured",
            aa.get("status") == "MATCH" and aa.get("measured") == "enabled",
            f"measured={aa.get('measured')}",
        )
    # Guest 采集器实测事实必须包含数据盘挂载与文件系统（不允许用计划配置代替实测）
    snapshot_id = int((data.get("detail") or {}).get("guest_snapshot_id") or 0)
    facts = guest_facts(client, snapshot_id)
    save(f"{tag}-guest-facts.json", {k: v for k, v in facts.items() if k.startswith(("storage.path./data", "security."))})
    data_fs = facts.get("storage.path./data.fs") or {}
    check(
        f"{prefix}_guest_snapshot_fs_fact",
        data_fs.get("status") == "COLLECTED" and data_fs.get("value") == fs_type,
        f"fact={text_of(data_fs.get('value'))} status={data_fs.get('status')}",
    )
    # allowlist 必须真实落到 iptables（此前模板 allowlist 未生效）
    network_name = str((data.get("gateway_config") or {}).get("network") or "")
    bridge = network_name.replace("vvpnet", "vbp") if network_name else ""
    iptables_rules = ""
    if bridge:
        try:
            iptables_rules = node(["iptables", "-S", f"VVP-{bridge}"])
        except Exception as exc:  # 记录真实错误
            iptables_rules = f"ERROR: {exc}"
    save(f"{tag}-iptables.txt", iptables_rules or "NO_RULES")
    check(
        f"{prefix}_allowlist_applied",
        "91.189.90.0/24" in iptables_rules and "80,443" in iptables_rules.replace(" ", ""),
        f"bridge={bridge} rules={iptables_rules.splitlines()[:6]}",
    )
    final = remove_sandbox(client, sandbox_id)
    check(f"{prefix}_cleaned", final.get("state") == "DELETED", f"state={final.get('state')}")
    return {"sandbox_id": sandbox_id, "tag": tag, "env_config": env_config}


def main() -> int:
    log(f"P4-05 环境配置证据开始，目录={EVID}")
    client = httpx.Client(timeout=240)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    sync = client.post(f"{API}/execution-nodes/2/sync")
    check("agent_sync_ok", sync.status_code == 200, f"status={sync.status_code}")

    images = client.get(f"{API}/projects/{PROJECT_ID}/os-images").json()
    image = next(
        (img for img in images if img.get("verified") and "22.04" in (img.get("name") or "") and img.get("arch") in {"x86_64", "amd64"}),
        None,
    )
    if image is None:
        log("FAIL 未找到已验证的 Ubuntu 22.04 amd64 镜像，无法继续")
        save("result.json", {"task": "P4-05", "status": "BLOCKED", "checks": CHECKS})
        return 1
    log(f"使用镜像 {image['name']} (id={image['id']})")

    # 主用例：ext4 数据盘 + 运行库包 jq + AppArmor + allowlist
    verify_positive_case(
        client,
        "ext4",
        int(image["id"]),
        fs_type="ext4",
        packages=["jq"],
        expect_apparmor=True,
    )
    # 对照用例：xfs 数据盘（验证文件系统选择确实生效，而不是固定 ext4）
    verify_positive_case(
        client,
        "xfs",
        int(image["id"]),
        fs_type="xfs",
        packages=[],
        expect_apparmor=False,
    )

    # 反向用例：未实现文件系统在请求层被拒绝
    bad_fs_template = make_template(
        client,
        f"p4-05-badfs-{STAMP}",
        int(image["id"]),
        init={"data_disk": {"gib": 5, "fs_type": "btrfs", "mount_point": "/data"}},
        network={"mode": "isolated"},
        disk_gb=8,
    )
    bad_fs_request = create_sandbox(client, f"p4-05-badfs-{STAMP}", int(bad_fs_template["id"]))
    bad_fs_job = wait_job(client, int(bad_fs_request["job_id"]), timeout=600)
    save("negative-fs-job.json", bad_fs_job)
    check(
        "negative_unimplemented_fs_rejected",
        bad_fs_job.get("status") == "FAILED" and "文件系统" in text_of(bad_fs_job.get("error")),
        f"status={bad_fs_job.get('status')} error={text_of(bad_fs_job.get('error'))[:200]}",
    )
    remove_sandbox(client, int(bad_fs_request["sandbox"]["id"]))

    # 反向用例：非法包名（命令注入）在请求层被拒绝
    bad_pkg_template = make_template(
        client,
        f"p4-05-badpkg-{STAMP}",
        int(image["id"]),
        init={"packages": ["jq; reboot"]},
        network={"mode": "isolated"},
        disk_gb=8,
    )
    bad_pkg_request = create_sandbox(client, f"p4-05-badpkg-{STAMP}", int(bad_pkg_template["id"]))
    bad_pkg_job = wait_job(client, int(bad_pkg_request["job_id"]), timeout=600)
    save("negative-package-job.json", bad_pkg_job)
    check(
        "negative_injected_package_rejected",
        bad_pkg_job.get("status") == "FAILED" and "非法软件包名" in text_of(bad_pkg_job.get("error")),
        f"status={bad_pkg_job.get('status')} error={text_of(bad_pkg_job.get('error'))[:200]}",
    )
    remove_sandbox(client, int(bad_pkg_request["sandbox"]["id"]))

    # 残留检查：节点镜像目录不得留下已删除沙箱的数据盘
    leftovers = node(["bash", "-lc", "ls -1 /var/lib/libvirt/images | grep -E '(p4-05|data\\.qcow2)' || true"]).strip()
    save("node-leftover-disks.txt", leftovers or "(none)")
    check("no_leftover_data_disks", leftovers == "", f"leftovers={leftovers[:200]}")

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P4-05",
        "scope": "按复现计划配置 CPU/vCPU/内存/磁盘/文件系统/网络/运行库/安全策略（KVM 实机）",
        "environment": {
            "node": "vvp-lab-node（WSL2 嵌套虚拟化 KVM，非独立物理机）",
            "image": image["name"],
        },
        "status": "PASS" if passed == total else "FAIL",
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    save("result.json", result)
    log(f"P4-05 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
