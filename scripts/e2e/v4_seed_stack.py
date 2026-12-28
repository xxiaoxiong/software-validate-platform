#!/usr/bin/env python3
"""V4 独立测试/验收栈初始化脚本（幂等，只面向 V4 自建 compose 栈，不触碰 V3 环境）。

前置：V4 compose 栈已启动（postgres/migrate/backend/worker/gateway 健康）。
功能：
1. 通过容器内 `app.cli` / 受控 ORM 幂等确保 admin 账号密码可用；登录获取 JWT。
2. 通过 API 创建多角色测试用户（viewer/delivery/engineer）并加入验收项目，记录角色权限实测身份。
3. 注册并同步 KVM 执行节点（vvp-lab-v4），开启节点准入（enabled=True），核验 `kvm_available=True`。
4. 登记 Ubuntu 22.04 / 24.04 cloud 镜像并通过真实 `image.validate` Job 完成启动/SSH/采集实测验证（不调用人工假 verify）。
5. 创建 KVM 模板并导入客户环境画像报告（含架构不匹配负向画像）。
输出：--out 指定目录下 `bootstrap.json`（不含 token/密码明文）与 `credentials.local.json`（本地测试凭据，gitignored）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]

JAMMY_SHA = "3b788f8261b332ecda073aae2d3eed458b54a824479c045a4902bc4861932143"
NOBLE_SHA = "ce8aacfc51dca2628edf87901336f21d0443bb9961d8523e727f33d76c2c77e2"


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def docker_compose_cmd(env_file: Path, override: Path | None, project_name: str = "") -> list[str]:
    env = read_env_file(env_file)
    proj = project_name or env.get("VVP_COMPOSE_PROJECT") or env.get("COMPOSE_PROJECT_NAME") or "vvpv4"
    if proj == "vvpv3" or not proj.startswith("vvp"):
        raise SystemExit(f"拒绝操作非 V4 专属项目名: {proj!r}（严禁触碰 vvpv3）")
    cmd = ["docker", "compose", "--project-name", proj, "--env-file", str(env_file), "-f", str(ROOT / "docker" / "docker-compose.yml")]
    if override and override.is_file():
        cmd += ["-f", str(override)]
    return cmd


def ensure_admin_via_container(compose_cmd: list[str], username: str, password: str) -> None:
    py = (
        "import sys; from app.db import SessionLocal; from app.models import User; "
        "from app.security import hash_password; from sqlalchemy import select; "
        f"u_name={username!r}; pw=sys.stdin.read().strip(); "
        "s=SessionLocal(); u=s.scalar(select(User).where(User.username==u_name)); "
        "\nif u is None:\n u=User(username=u_name, display_name='V4验收管理员', role='admin', password_hash=hash_password(pw), is_active=True); s.add(u)\nelse:\n u.password_hash=hash_password(pw); u.role='admin'; u.is_active=True\n"
        "s.commit(); print('admin ready id', u.id)"
    )
    proc = subprocess.run(
        compose_cmd + ["exec", "-T", "backend", "python", "-c", py],
        input=password + "\n", capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"容器内创建/更新 admin 失败: {proc.stderr[-500:]}")


def ensure_project_via_container(compose_cmd: list[str], key: str, name: str) -> None:
    proc = subprocess.run(
        compose_cmd + ["exec", "-T", "backend", "python", "-m", "app.cli", "create-project",
                       "--key", key, "--name", name, "--description", "V4.1 独立验收项目（真 KVM 隔离测试）"],
        capture_output=True, text=True, timeout=60,
    )
    # 已存在时 cli 退出码 1 且输出“已存在”，视为幂等成功
    if proc.returncode != 0 and "已存在" not in (proc.stdout + proc.stderr):
        raise RuntimeError(f"创建项目失败: {proc.stdout} {proc.stderr}")


def ensure_user(client: httpx.Client, headers: dict, username: str, password: str, role: str) -> dict:
    users = client.get("/users", headers=headers, params={"q": username, "page_size": 50})
    items = users.json()
    if isinstance(items, dict):
        items = items.get("items", [])
    found = next((u for u in items if u.get("username") == username), None)
    if found:
        return found
    resp = client.post("/users", headers=headers, json={
        "username": username, "password": password, "display_name": f"V4测试-{role}", "role": role,
    })
    if resp.status_code == 409:
        raise RuntimeError(f"用户 {username} 已存在但密码或查询不一致，请检查凭据文件")
    resp.raise_for_status()
    return resp.json()


def wait_job(client: httpx.Client, headers: dict, pid: int, job_id: int, timeout_s: float, label: str) -> dict:
    deadline = time.time() + timeout_s
    last_print = 0.0
    while time.time() < deadline:
        job = None
        for path in (f"/projects/{pid}/jobs/{job_id}", f"/jobs/{job_id}"):
            r = client.get(path, headers=headers)
            if r.status_code == 200:
                job = r.json()
                break
        if job is None:
            raise RuntimeError(f"{label}: 无法读取 job {job_id}")
        if time.time() - last_print > 20:
            print(f"  [{label}] job={job_id} status={job.get('status')} stage={job.get('stage')} progress={job.get('progress')}", flush=True)
            last_print = time.time()
        if job.get("status") in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    raise TimeoutError(f"{label} 超时（{timeout_s}s）")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default="http://127.0.0.1:19288/api/v1")
    ap.add_argument("--env-file", default=str(ROOT / "artifacts/v4/stack.env"))
    ap.add_argument("--override", default=str(ROOT / "artifacts/v4/compose.lab.override.yml"))
    ap.add_argument("--agent-token-file", default=str(ROOT / "artifacts/v4/lab-v4.token"))
    ap.add_argument("--node-endpoint", default="tcp://vvp-lab-v4:22200")
    ap.add_argument("--relay-host", default="vvp-lab-v4")
    ap.add_argument("--node-name", default="vvp-lab-v4")
    ap.add_argument("--project-key", default="v4accept")
    ap.add_argument("--admin-password", default="")
    ap.add_argument("--out", default=str(ROOT / "artifacts/v4"))
    ap.add_argument("--probe-timeout", type=float, default=1200.0)
    ap.add_argument("--skip-probe", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    creds_path = out_dir / "credentials.local.json"
    creds = json.loads(creds_path.read_text(encoding="utf-8")) if creds_path.is_file() else {}
    admin_password = args.admin_password or creds.get("admin_password") or ("V4Admin-" + secrets.token_hex(8) + "!")

    compose_cmd = docker_compose_cmd(Path(args.env_file), Path(args.override) if args.override else None)
    ensure_admin_via_container(compose_cmd, "admin", admin_password)

    client = httpx.Client(base_url=args.base.rstrip("/"), timeout=60.0)
    token = None
    for attempt in range(10):
        r = client.post("/auth/login", json={"username": "admin", "password": admin_password})
        if r.status_code == 200:
            token = r.json()["access_token"]
            break
        time.sleep(2)
    if not token:
        raise RuntimeError("管理员登录失败（后端未就绪或密码不匹配）")
    headers = {"Authorization": f"Bearer {token}"}

    project_key = args.project_key
    ensure_project_via_container(compose_cmd, project_key, "V4.1 独立验收项目")
    projects = client.get("/projects", headers=headers).raise_for_status().json()
    if isinstance(projects, dict):
        projects = projects.get("items", [])
    project = next(p for p in projects if p.get("key") == project_key)
    pid = project["id"]
    print(f"project ready: id={pid} key={project_key}")

    # 多角色测试用户（平台角色与项目成员角色一致，用于跨用户会话/权限实测）
    role_users: dict[str, dict] = {}
    for role in ("viewer", "delivery", "engineer"):
        uname = f"v4_{role}"
        pw = creds.get("user_passwords", {}).get(uname) or f"V4-{role}-" + secrets.token_hex(8) + "!"
        creds.setdefault("user_passwords", {})[uname] = pw
        u = ensure_user(client, headers, uname, pw, role)
        mr = client.post(f"/projects/{pid}/members", headers=headers, json={"user_id": u["id"], "role": role})
        if mr.status_code not in (201, 200, 409):
            mr.raise_for_status()
        role_users[role] = {"id": u["id"], "username": uname, "password": pw}

    creds["admin_password"] = admin_password
    creds["username"] = "admin"
    creds["base"] = args.base
    creds_path.write_text(json.dumps(creds, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 节点注册与准入
    nodes = client.get("/execution-nodes", headers=headers).raise_for_status().json()
    node = next((n for n in nodes if n["name"] == args.node_name), None)
    agent_token = Path(args.agent_token_file).read_text(encoding="utf-8").strip()
    if node is None:
        node = client.post("/execution-nodes", headers=headers, json={
            "name": args.node_name, "endpoint": args.node_endpoint, "kind": "host-agent",
            "relay_host": args.relay_host, "agent_token": agent_token, "notes": "V4 独立 KVM 实验节点",
        }).raise_for_status().json()
    node_id = node["id"]
    sync = client.post(f"/execution-nodes/{node_id}/sync", headers=headers, timeout=90)
    sync.raise_for_status()
    admission = client.patch(f"/execution-nodes/{node_id}/admission", headers=headers, json={"enabled": True})
    if admission.status_code >= 400:
        print("admission warn:", admission.status_code, admission.text[:200])
    node = next(n for n in client.get("/execution-nodes", headers=headers).json() if n["id"] == node_id)
    kvm = bool((node.get("capabilities") or {}).get("kvm"))
    print(f"node id={node_id} status={node['status']} kvm={kvm}")
    if not kvm:
        raise RuntimeError("节点同步后 kvm_available 非 True，拒绝进入真 KVM 流程")

    # 镜像登记 + 真机启动/SSH/采集实测验证
    images = client.get(f"/projects/{pid}/os-images", headers=headers).raise_for_status().json()
    image_specs = [
        ("ubuntu-22.04-amd64-v4", "jammy-server-cloudimg-amd64.img", "22.04", JAMMY_SHA),
        ("ubuntu-24.04-amd64-v4", "noble-server-cloudimg-amd64.img", "24.04", NOBLE_SHA),
    ]
    image_ids: dict[str, int] = {}
    for name, fname, os_ver, sha in image_specs:
        img = next((i for i in images if i["path"] == fname and i["project_id"] == pid), None) or next(
            (i for i in images if i["path"] == fname), None
        )
        if img is None:
            img = client.post(f"/projects/{pid}/os-images", headers=headers, json={
                "name": name, "arch": "x86_64", "os_version": os_ver,
                "source": "Ubuntu Cloud Images 官方镜像（本地既有授权离线镜像，哈希实测核对）",
                "license": "Ubuntu Cloud Image 官方许可（Canonical）", "path": fname,
                "format": "qcow2", "sha256": sha, "backend": "kvm",
            }).raise_for_status().json()
            images.append(img)
        image_ids[os_ver] = img["id"]
        if not img.get("verified") and not args.skip_probe:
            print(f"probing image {fname} on node {node_id}（真实启动+SSH+collector）…", flush=True)
            probe = client.post(f"/projects/{pid}/os-images/{img['id']}/probe", headers=headers, json={"node_id": node_id})
            if probe.status_code != 202:
                raise RuntimeError(f"镜像实测任务创建失败: {probe.status_code} {probe.text[:400]}")
            job = wait_job(client, headers, pid, probe.json()["job_id"], args.probe_timeout, f"image-probe-{fname}")
            fresh = client.get(f"/projects/{pid}/os-images", headers=headers).json()
            img = next(i for i in fresh if i["id"] == img["id"])
            print(f"image {fname} verified={img['verified']} job_status={job['status']} method={(img.get('verification') or {}).get('method')}", flush=True)
            if job["status"] != "SUCCEEDED" or not img.get("verified"):
                raise RuntimeError(f"镜像 {fname} 实测验证未通过: job={job['status']} error={str(job.get('error'))[:400]}")

    # 模板
    templates = client.get(f"/projects/{pid}/sandbox-templates", headers=headers).raise_for_status().json()
    template_ids: dict[str, int] = {}
    tpl_specs = [
        ("ubuntu-22.04-kvm-2c4g", "22.04", 2, 4096, 40),
        ("ubuntu-22.04-kvm-4c8g", "22.04", 4, 8192, 60),
    ]
    for tname, osver, vcpu, mem, disk in tpl_specs:
        tpl = next((t for t in templates if t["name"] == tname), None)
        if tpl is None:
            tpl = client.post(f"/projects/{pid}/sandbox-templates", headers=headers, json={
                "name": tname, "os_image_id": image_ids[osver], "backend": "kvm",
                "vcpu": vcpu, "memory_mb": mem, "disk_gb": disk,
                "cpu_features": {"arch": "x86_64"}, "network": {"mode": "isolated"}, "tags": ["v4", "real-kvm"],
            }).raise_for_status().json()
            templates.append(tpl)
        template_ids[tname] = tpl["id"]
    print("templates:", template_ids)

    # 导入客户画像（含 docker 画像与 arm64 不匹配画像）
    snapshot_ids: dict[str, dict] = {}
    profile_candidates = [
        ("jammy_docker", ROOT / "artifacts/v3/customer-jammy-docker.json"),
        ("jammy_plain", ROOT / "artifacts/v3/customer-jammy.json"),
        ("arm64_mismatch", ROOT / "artifacts/v3/customer-arm64-mismatch.json"),
    ]
    for label, path in profile_candidates:
        if not path.is_file():
            continue
        raw = path.read_bytes()
        resp = client.post(
            f"/projects/{pid}/environment-reports/import",
            headers=headers,
            files={"file": (path.name, raw, "application/json")},
            data={"host_alias": f"v4-customer-{label}"},
        )
        resp.raise_for_status()
        snap = resp.json()
        snapshot_ids[label] = {
            "id": snap["id"], "file": str(path.relative_to(ROOT)).replace("\\", "/"),
            "sha256": hashlib.sha256(raw).hexdigest(), "duplicate": bool(snap.get("duplicate", False)),
        }
        print(f"imported profile {label}: snapshot_id={snap['id']} sha256={hashlib.sha256(raw).hexdigest()[:16]}…")

    bootstrap = {
        "stack": "vvpv4",
        "base_api": args.base,
        "base_web": args.base.removesuffix("/api/v1"),
        "project_id": pid,
        "project_key": project_key,
        "node_id": node_id,
        "kvm": kvm,
        "image_ids": image_ids,
        "template_ids": template_ids,
        "snapshot_ids": snapshot_ids,
        "user_ids": {k: v["id"] for k, v in role_users.items()},
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out_dir / "bootstrap.json").write_text(json.dumps(bootstrap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("bootstrap complete:", json.dumps(bootstrap, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
