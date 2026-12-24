"""P7-07 升级/回滚演练：独立 Compose 栈上的 pause → migrate → 镜像 tag 切换 → 备份恢复回滚。

背景：DEPLOY.md 部署验收清单最后一项“升级与回滚各演练一次（镜像 tag 切换）”此前未执行；
P7-07 只覆盖了 `pg_dump/pg_restore` 与 alembic downgrade/upgrade 往返，没有验证升级编排本身
（暂停 Worker、替换镜像、迁移前置、回滚后数据一致）。本脚本在**独立 project/端口/卷**上跑一遍，
不影响本机开发栈，结束后 `down -v` 清理。

默认从基线创建临时镜像标签，验证升级编排与回滚机制。提供 VVP_DRILL_EXPECTED_HEAD 时，
使用已构建的新镜像并要求镜像摘要与迁移版本均发生变化。

用法（仓库根目录）：
  ..\\.venv\\Scripts\\python.exe scripts\\p7\\upgrade_rollback_evidence.py
可选环境变量：VVP_DRILL_PROJECT（默认 vvpup）、VVP_DRILL_API（默认 http://127.0.0.1:18000）、
VVP_DRILL_OLD_IMAGE / VVP_DRILL_NEW_IMAGE、VVP_DRILL_EVID（证据目录）。
前置：本机 Docker 可用，已存在 `vvp/platform-backend:1.0.0`、`postgres:16-alpine`、`nginx:1.27-alpine`。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
EVID = Path(
    os.environ.get("VVP_DRILL_EVID", str(ROOT / "artifacts/test-evidence/p7-07-upgrade-rollback"))
)
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"

PROJECT = os.environ.get("VVP_DRILL_PROJECT", "vvpup")
API_BASE = os.environ.get("VVP_DRILL_API", "http://127.0.0.1:18000")
API = API_BASE + "/api/v1"
OLD_IMAGE = os.environ.get("VVP_DRILL_OLD_IMAGE", "vvp/platform-backend:1.0.0")
NEW_IMAGE = os.environ.get("VVP_DRILL_NEW_IMAGE", "vvp/platform-backend:1.0.1")
ADMIN_USER = "admin"
ADMIN_PASS = secrets.token_urlsafe(24)
EXPECTED_HEAD = os.environ.get("VVP_DRILL_EXPECTED_HEAD")
VERIFY_UPLOAD = os.environ.get("VVP_DRILL_VERIFY_UPLOAD") == "1"

CHECKS: dict[str, bool] = {}
NOTES: dict[str, str] = {}
TIMINGS: dict[str, float] = {}
STARTED_AT = time.strftime("%Y-%m-%dT%H:%M:%S%z")

ENV_FILE = ""
BASE_ENV: dict[str, str] = {}


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    with TIMELINE.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    NOTES[name] = note
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


def save(name: str, data: object) -> None:
    (EVID / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def compose(*args: str, input_bytes: bytes | None = None, timeout: int = 900,
            extra_env: dict[str, str] | None = None, required: bool = True) -> subprocess.CompletedProcess:
    env = dict(BASE_ENV)
    if extra_env:
        env.update(extra_env)
    cmd = [
        "docker", "compose", "-p", PROJECT, "--env-file", ENV_FILE, "-f", str(ROOT / "docker/docker-compose.yml"), *args,
    ]
    started = time.time()
    result = subprocess.run(
        cmd, cwd=ROOT, env=env, input=input_bytes,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    elapsed = time.time() - started
    log(f"compose {' '.join(args)} rc={result.returncode} {elapsed:.1f}s")
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", "replace")[-2000:]
        log("stderr: " + stderr.replace("\n", " | "))
        if required:
            raise RuntimeError(f"docker compose {' '.join(args)} 失败 rc={result.returncode}: {stderr[-500:]}")
    return result


def write_env_file() -> None:
    global ENV_FILE, BASE_ENV
    subnet = os.environ.get("VVP_DRILL_SUBNET", "172.30.0.0/16")
    content = "\n".join(
        [
            "# 升级/回滚演练临时配置（脚本删除，不进证据目录）",
            f"VVP_JWT_SECRET={secrets.token_urlsafe(48)}",
            "POSTGRES_USER=vvp",
            f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
            "POSTGRES_DB=vvp",
            "VVP_PG_PORT=55434",
            "VVP_API_PORT=18000",
            "VVP_GATEWAY_PORT=18088",
            "VVP_PREVIEW_PORT=18089",
            "VVP_API_BIND=127.0.0.1",
            f"VVP_COMPOSE_PROJECT={PROJECT}",
            f"VVP_PG_VOLUME={PROJECT}-pgdata",
            f"VVP_STORAGE_VOLUME={PROJECT}-storage",
            f"VVP_NETWORK_NAME={PROJECT}-net",
            f"VVP_NET_SUBNET={subnet}",
            "VVP_PREVIEW_BACKEND_HOST=172.30.0.1",
            "VVP_PREVIEW_PUBLIC_BASE=http://127.0.0.1:18088",
            "VVP_SANDBOX_SSH_HOST=127.0.0.1",
            f"VVP_ARTIFACTS_DIR={(ROOT / 'artifacts/bin').as_posix()}",
            f"VVP_BACKEND_IMAGE={OLD_IMAGE}",
            "",
        ]
    )
    work = ROOT / "artifacts/work/tmp"
    work.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="vvp-upgrade-", suffix=".env", dir=work)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    ENV_FILE = path
    BASE_ENV = {key: value for key, value in os.environ.items() if not key.startswith(("VVP_", "POSTGRES_"))}


def wait_health(timeout: int = 240) -> tuple[bool, str]:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            response = httpx.get(API_BASE + "/healthz", timeout=5)
            if response.status_code == 200:
                return True, response.text[:200]
            last = f"{response.status_code} {response.text[:120]}"
        except Exception as exc:  # 启动期连接失败属正常，继续轮询
            last = repr(exc)
        time.sleep(2)
    return False, last


def login() -> str:
    response = httpx.post(
        API + "/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASS}, timeout=30
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def project_keys(token: str) -> set[str]:
    response = httpx.get(API + "/projects", headers=auth_headers(token), timeout=30)
    response.raise_for_status()
    return {item["key"] for item in response.json()}


def create_project(token: str, key: str, name: str) -> int:
    response = httpx.post(
        API + "/projects", headers=auth_headers(token), json={"key": key, "name": name}, timeout=30
    )
    response.raise_for_status()
    return response.json()["id"]


def upload_marker(token: str, project_id: int) -> tuple[int, str]:
    fixture = ROOT / "testdata/smoke/app.py"
    data = fixture.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    headers = auth_headers(token)
    root = f"{API}/projects/{project_id}/artifacts/upload-sessions"
    staged = httpx.post(root, headers=headers, json={"filename": fixture.name, "size_bytes": len(data), "sha256": digest},
                        timeout=30).raise_for_status().json()
    session = f"{root}/{staged['id']}"
    httpx.put(session + "/chunks/0", headers={**headers, "Content-Type": "application/octet-stream"}, content=data,
              timeout=30).raise_for_status()
    artifact = httpx.post(session + "/complete", headers=headers, json={"kind": "script"}, timeout=30).raise_for_status().json()
    assert artifact["sha256"] == digest
    return artifact["id"], digest


def marker_digest(token: str, project_id: int, artifact_id: int) -> str:
    headers = auth_headers(token)
    root = f"{API}/projects/{project_id}"
    ticket = httpx.post(root + "/read-tickets", headers=headers, json={"purpose": "artifact.download", "object_id": artifact_id},
                        timeout=30).raise_for_status().json()
    response = httpx.get(f"{root}/artifacts/{artifact_id}/download", headers={**headers, "X-VVP-Read-Ticket": ticket["ticket"]},
                         timeout=30).raise_for_status()
    return hashlib.sha256(response.content).hexdigest()


def alembic_current() -> str:
    result = compose("exec", "-T", "backend", "alembic", "current")
    return result.stdout.decode("utf-8", "replace").strip()


def backend_image() -> str:
    cid = compose("ps", "-q", "backend").stdout.decode("utf-8", "replace").strip()
    if not cid:
        return ""
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{.Config.Image}}", cid],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    return result.stdout.decode("utf-8", "replace").strip()


def worker_running() -> bool:
    result = compose("ps", "--status", "running", "-q", "worker")
    return bool(result.stdout.decode("utf-8", "replace").strip())


def image_id(name: str) -> str:
    result = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", name], check=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, text=True)
    return result.stdout.strip()


def ensure_unused_project():
    project_selector = f"label=com.docker.compose.project={PROJECT}"
    for category in ("container", "volume", "network"):
        result = subprocess.run(["docker", category, "ls", "-aq" if category == "container" else "-q", "--filter",
                                 project_selector], check=True, stdout=subprocess.PIPE, timeout=30)
        if result.stdout.strip():
            raise RuntimeError(f"演练项目 {PROJECT} 已存在 {category} 资源")


def main() -> int:
    ensure_unused_project()
    write_env_file()
    log(f"升级/回滚演练开始 project={PROJECT} api={API_BASE} evidence={EVID}")
    dump = b""
    temporary_tag = False
    try:
        compose("config", "--quiet")
        for image in (OLD_IMAGE, "postgres:16-alpine", "nginx:1.27-alpine"):
            probe = subprocess.run(
                ["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, timeout=60,
            )
            if probe.returncode != 0:
                raise RuntimeError(f"缺少本地镜像: {image}")

        log("启动基线栈")
        compose("up", "-d", "--no-build", "--remove-orphans")
        healthy, detail = wait_health()
        check("baseline_stack_healthy", healthy, detail)
        if not healthy:
            raise RuntimeError("基线栈未通过 healthz")

        compose("exec", "-T", "backend", "python", "-m", "app.cli", "create-admin",
                "--username", ADMIN_USER, "--password-stdin", input_bytes=(ADMIN_PASS + "\n").encode())
        token = login()
        before_key = f"upgrade-before-{time.strftime('%H%M%S')}"
        before_project = create_project(token, before_key, "升级前项目")
        before_artifact = upload_marker(token, before_project) if VERIFY_UPLOAD else None
        base_alembic = alembic_current()
        base_image = backend_image()
        save("baseline.json", {
            "project": PROJECT, "api": API_BASE, "image": base_image,
            "alembic": base_alembic, "marker_project": before_key,
        })
        check(
            "baseline_marker_created",
            before_key in project_keys(token) and OLD_IMAGE in base_image,
            f"image={base_image} alembic={base_alembic}",
        )

        log("升级前备份")
        started = time.time()
        result = compose("exec", "-T", "postgres", "pg_dump", "-U", "vvp", "-Fc", "vvp")
        dump = result.stdout
        TIMINGS["backup_seconds"] = round(time.time() - started, 1)
        listing = compose("exec", "-T", "postgres", "pg_restore", "--list", input_bytes=dump)
        entries = len([
            line for line in listing.stdout.decode("utf-8", "replace").splitlines()
            if line.strip() and not line.strip().startswith(";")
        ])
        backup_meta = {
            "bytes": len(dump), "sha256": hashlib.sha256(dump).hexdigest(), "entries": entries,
        }
        save("backup.json", backup_meta)
        check("pre_upgrade_backup_valid", len(dump) > 1024 and entries > 50,
              f"{backup_meta['bytes']}B entries={entries} sha256={backup_meta['sha256'][:16]}")

        log("暂停 Worker（升级前置）")
        compose("stop", "worker")
        paused = not worker_running()
        running_jobs = compose(
            "exec", "-T", "postgres", "psql", "-U", "vvp", "-d", "vvp", "-tAc",
            "select count(*) from jobs where status in ('RUNNING','CLAIMED')",
        ).stdout.decode("utf-8", "replace").strip()
        check("worker_paused_before_upgrade", paused and running_jobs == "0",
              f"worker_running={not paused} running_jobs={running_jobs}")

        log(f"切换镜像 tag: {OLD_IMAGE} → {NEW_IMAGE}")
        if not EXPECTED_HEAD:
            if OLD_IMAGE == NEW_IMAGE:
                raise ValueError("演练镜像标签必须不同")
            try:
                image_id(NEW_IMAGE)
            except subprocess.CalledProcessError:
                subprocess.run(["docker", "tag", OLD_IMAGE, NEW_IMAGE], check=True, timeout=60)
                temporary_tag = True
            else:
                raise ValueError("默认演练使用的临时镜像标签已存在")
        changed_image = image_id(OLD_IMAGE) != image_id(NEW_IMAGE)
        if not check("new_image_tag_available", changed_image == bool(EXPECTED_HEAD),
                     "different image digest" if changed_image else "same image digest"):
            raise RuntimeError("新镜像摘要与升级场景不符")

        log("执行升级（migrate + 替换 backend/worker）")
        started = time.time()
        compose("up", "-d", "--no-build", extra_env={"VVP_BACKEND_IMAGE": NEW_IMAGE})
        healthy, detail = wait_health()
        TIMINGS["upgrade_seconds"] = round(time.time() - started, 1)
        upgraded_image = backend_image()
        upgraded_alembic = alembic_current()
        token = login()
        upgraded_keys = project_keys(token)
        check(
            "upgrade_health_and_image",
            healthy and NEW_IMAGE in upgraded_image,
            f"health={healthy} image={upgraded_image} {detail[:80]}",
        )
        head_ok = (EXPECTED_HEAD in upgraded_alembic and EXPECTED_HEAD not in base_alembic) if EXPECTED_HEAD else upgraded_alembic == base_alembic
        check(
            "upgrade_keeps_data_and_head",
            before_key in upgraded_keys and head_ok,
            f"marker={before_key in upgraded_keys} alembic={upgraded_alembic}",
        )
        if before_artifact:
            artifact_id, digest = before_artifact
            check("upgrade_preserves_uploaded_artifact", marker_digest(token, before_project, artifact_id) == digest,
                  f"artifact={artifact_id} sha256={digest}")
        after_key = f"upgrade-after-{time.strftime('%H%M%S')}"
        create_project(token, after_key, "升级后项目")
        check("post_upgrade_write_ok", after_key in project_keys(token), after_key)
        upgraded_worker = worker_running()
        check("worker_resumed_after_upgrade", upgraded_worker, f"worker_running={upgraded_worker}")

        log("回滚：停服务 → 恢复升级前备份 → 回退镜像")
        started = time.time()
        compose("stop", "backend", "worker", "migrate")
        compose(
            "exec", "-T", "postgres", "psql", "-U", "vvp", "-d", "vvp", "-v", "ON_ERROR_STOP=1",
            "-c", "DROP SCHEMA public CASCADE; CREATE SCHEMA public;",
        )
        compose(
            "exec", "-T", "postgres", "pg_restore", "-U", "vvp", "-d", "vvp",
            "--no-owner", "--no-privileges", "--clean", "--if-exists",
            input_bytes=dump,
        )
        compose("up", "-d", "--no-build", extra_env={"VVP_BACKEND_IMAGE": OLD_IMAGE})
        healthy, detail = wait_health()
        TIMINGS["rollback_seconds"] = round(time.time() - started, 1)
        rolled_image = backend_image()
        rolled_alembic = alembic_current()
        token = login()
        rolled_keys = project_keys(token)
        check(
            "rollback_health_and_image",
            healthy and OLD_IMAGE in rolled_image,
            f"health={healthy} image={rolled_image}",
        )
        check(
            "rollback_restores_pre_upgrade_data",
            before_key in rolled_keys and after_key not in rolled_keys,
            f"before={before_key in rolled_keys} after={after_key in rolled_keys}",
        )
        check(
            "rollback_alembic_matches_pre_upgrade",
            rolled_alembic == base_alembic,
            f"{rolled_alembic} vs {base_alembic}",
        )
        if before_artifact:
            artifact_id, digest = before_artifact
            check("rollback_preserves_uploaded_artifact", marker_digest(token, before_project, artifact_id) == digest,
                  f"artifact={artifact_id} sha256={digest}")
        check("worker_running_after_rollback", worker_running(), "")

        save("post_upgrade.json", {
            "image": upgraded_image, "alembic": upgraded_alembic,
            "marker_project": after_key, "projects": sorted(upgraded_keys),
        })
        save("rollback.json", {
            "image": rolled_image, "alembic": rolled_alembic, "projects": sorted(rolled_keys),
        })

    finally:
        try:
            log("清理演练栈（down -v）")
            removed = compose("down", "-v", "--remove-orphans", required=False)
            ensure_unused_project()
            check("drill_stack_removed", removed.returncode == 0)
        finally:
            if temporary_tag:
                subprocess.run(["docker", "rmi", NEW_IMAGE], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60)
            Path(ENV_FILE).unlink(missing_ok=True)

    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "P7-07 升级/回滚演练（镜像 tag 切换 + 备份恢复）",
        "status": "PASS" if passed == total and total >= 10 else "FAIL",
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "checks": CHECKS,
        "notes": NOTES,
        "timings_seconds": TIMINGS,
        "started_at": STARTED_AT,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {
            "engine": "Docker Desktop / WSL2 Linux containers（开发机）",
            "project": PROJECT,
            "ports": {"api": 18000, "gateway": 18088, "preview": 18089, "postgres": 55434},
            "images": {"old": OLD_IMAGE, "new": NEW_IMAGE},
            "scope": "不同镜像摘要与数据库迁移头" if EXPECTED_HEAD else "同一镜像摘要与数据库迁移头",
        },
    }
    save("result.json", result)
    log(f"演练结束：{passed}/{total}，status={result['status']}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
