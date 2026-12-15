"""P4-03 镜像导入与 backing chain/符号链接校验实机证据。

真实路径：
  1) API 导入阶段拒绝目录穿越/绝对路径/URL；
  2) 节点上创建带外部 backing 的 qcow2 与符号链接镜像，注册并尝试创建沙箱；
  3) Host Agent 用 qemu-img 元数据拒绝（job FAILED，错误信息可见）；
  4) 升级后的 Agent 仍能正常创建/删除干净 Guest（排除“全部拒绝”的假象）。

用法（backend 目录下）：
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p4\\image_backing_evidence.py [证据目录]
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
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/p4-03-image")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
CHECKS: dict[str, bool] = {}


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


def wait_job(client: httpx.Client, job_id: int, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def register_image(client: httpx.Client, name: str, path: str) -> dict:
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/os-images",
        json={
            "name": name,
            "arch": "x86_64",
            "os_version": "ubuntu-22.04",
            "source": "p4-03-evidence",
            "license": "test",
            "path": path,
            "format": "qcow2",
            "sha256": "",
            "boot_mode": "uefi",
            "machine": "q35",
            "firmware": "",
            "init_method": "cloud-init",
            "backend": "kvm",
        },
    )
    if resp.status_code != 201:
        raise RuntimeError(f"注册镜像失败 {resp.status_code}: {resp.text[:300]}")
    image = resp.json()
    client.post(f"{API}/projects/{PROJECT_ID}/os-images/{image['id']}/verify").raise_for_status()
    return image


def make_template(client: httpx.Client, name: str, image_id: int) -> dict:
    resp = client.post(
        f"{API}/projects/{PROJECT_ID}/sandbox-templates",
        json={
            "name": name,
            "os_image_id": image_id,
            "backend": "kvm",
            "vcpu": 2,
            "memory_mb": 2048,
            "disk_gb": 20,
            "cpu_model": "",
            "cpu_features": {"arch": "x86_64", "features": []},
            "network": {"mode": "isolated"},
            "init": {"packages": []},
            "tags": ["p4-03"],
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


def main() -> int:
    log(f"P4-03 开始，证据目录={EVID}")
    client = httpx.Client(timeout=180)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    # 1) 导入阶段路径校验（真实 API）
    bad = client.post(
        f"{API}/projects/{PROJECT_ID}/os-images",
        json={
            "name": f"p4-03-bad-{STAMP}",
            "arch": "x86_64",
            "os_version": "ubuntu-22.04",
            "source": "evidence",
            "license": "test",
            "path": "../../etc/shadow",
            "format": "qcow2",
            "sha256": "",
            "boot_mode": "uefi",
            "machine": "q35",
            "firmware": "",
            "init_method": "cloud-init",
            "backend": "kvm",
        },
    )
    save("import-reject.json", {"status": bad.status_code, "body": bad.text[:600]})
    check(
        "import_rejects_illegal_path",
        bad.status_code == 400 and bad.json().get("error_code") == "INVALID_IMAGE_PATH",
        f"status={bad.status_code}",
    )

    # 2) 节点准备恶意镜像（只读元数据，不启动）
    node(
        [
            "bash",
            "-lc",
            "qemu-img create -f raw /tmp/p4-03-outside.img 64M >/dev/null && "
            "qemu-img create -f qcow2 -b /tmp/p4-03-outside.img -F raw /var/lib/libvirt/images/p4-03-external.qcow2 >/dev/null && "
            "ln -sfn ubuntu-22.04-server-cloudimg-amd64.img /var/lib/libvirt/images/p4-03-symlink.img",
        ]
    )
    meta = node(["qemu-img", "info", "--output=json", "/var/lib/libvirt/images/p4-03-external.qcow2"])
    save("external-backing-info.json", meta)
    check("external_backing_created", "/tmp/p4-03-outside.img" in meta, meta[:200])

    external = register_image(client, f"p4-03-external-{STAMP}", "p4-03-external.qcow2")
    symlink = register_image(client, f"p4-03-symlink-{STAMP}", "p4-03-symlink.img")
    template_external = make_template(client, f"p4-03-ext-{STAMP}", int(external["id"]))
    template_symlink = make_template(client, f"p4-03-link-{STAMP}", int(symlink["id"]))

    # 3) 外部 backing 拒绝
    request = create_sandbox(client, f"p4-03-ext-{STAMP}", int(template_external["id"]))
    job = wait_job(client, int(request["job_id"]))
    save("external-job.json", job)
    check(
        "external_backing_rejected",
        job.get("status") == "FAILED" and "外部 backing chain" in text_of(job.get("error")),
        f"status={job.get('status')} error={text_of(job.get('error'))[:160]}",
    )

    # 4) 符号链接拒绝
    request = create_sandbox(client, f"p4-03-link-{STAMP}", int(template_symlink["id"]))
    job = wait_job(client, int(request["job_id"]))
    save("symlink-job.json", job)
    check(
        "symlink_rejected",
        job.get("status") == "FAILED" and "符号链接" in text_of(job.get("error")),
        f"status={job.get('status')} error={text_of(job.get('error'))[:160]}",
    )

    # 5) 升级后的 Agent 仍可正常创建/删除 Guest
    sync = client.post(f"{API}/execution-nodes/2/sync")
    check("agent_sync_ok", sync.status_code == 200, f"status={sync.status_code}")
    normal = next(t for t in client.get(f"{API}/projects/{PROJECT_ID}/sandbox-templates").json() if t["name"] == "ubuntu2204-2c2g")
    created = create_sandbox(client, f"p4-03-ok-{STAMP}", int(normal["id"]))
    create_job = wait_job(client, int(created["job_id"]), timeout=600)
    sandbox_id = int(created["sandbox"]["id"])
    detail = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()
    check(
        "normal_guest_still_works",
        create_job.get("status") == "SUCCEEDED" and detail.get("state") == "RUNNING",
        f"job={create_job.get('status')} state={detail.get('state')}",
    )
    deleted = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
    if deleted.status_code in {200, 202}:
        wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)
    final = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()
    check("normal_guest_cleaned", final.get("state") == "DELETED", f"state={final.get('state')}")
    save("normal-guest.json", {"id": sandbox_id, "state": final.get("state"), "cleanup": final.get("cleanup_status")})

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P4-03",
        "scope": "镜像导入路径校验 + 外部 backing chain/符号链接拒绝",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "agent_sha256": os.environ.get("VVP_AGENT_SHA256", ""),
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"P4-03 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
