"""V3 交付工作台回归：草稿、交付包清单、归档安全、预检、一次确认编排、独立源访问。"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import tarfile
import tempfile
import types
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.audit import record_audit  # noqa: F401 - 确认模块可导入
from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    Artifact,
    Customer,
    DeliveryBundle,
    EnvironmentFact,
    EnvironmentProfile,
    EnvironmentSnapshot,
    ExecutionNode,
    Job,
    OSImage,
    PreviewSession,
    Sandbox,
    SandboxTemplate,
    StageOperation,
    utcnow,
)
from app.product.analysis import analyze_file
from app.storage.local import storage


def _seed_platform(project_id: int) -> dict:
    suffix = uuid.uuid4().hex[:8]
    sha = hashlib.sha256(f"image-{suffix}".encode()).hexdigest()
    with SessionLocal() as session:
        node = ExecutionNode(
            name=f"v3-node-{suffix}", kind="host-agent", endpoint=f"tcp://127.0.0.1:{20000 + len(suffix)}",
            arch="x86_64", status="ONLINE", enabled=True,
            capabilities={
                "arch": "amd64", "kvm": True, "libvirt": True, "tcg_isolated": False, "tcg_arches": [],
                "allowed_images": [f"ubuntu-22.04-{suffix}.img"], "allowed_cpu_baselines": ["x86-64-v3", "x86-64-v2"],
                "allowed_cpu_models": [], "max_domains": 4,
                "limits": {"max_vcpu": 8, "max_memory_mb": 8192, "max_disk_gb": 60},
                "logical_cpus": 8, "mem_available_mib": 8000,
                "capabilities_synced_at": utcnow().isoformat(),
            },
        )
        image = OSImage(
            project_id=project_id, name=f"ubuntu-22.04-{suffix}", arch="x86_64", os_version="22.04",
            source="test", license="test", path=f"ubuntu-22.04-{suffix}.img", format="qcow2", sha256=sha,
            backend="kvm", verified=True,
            verification={"method": "agent_boot", "actual_sha256": sha, "node_id": None,
                          "guest_facts": {"os.id": "ubuntu", "os.version_id": "22.04",
                                          "os.kernel_release": "5.15.0-91-generic"}},
        )
        session.add_all([node, image])
        session.flush()
        image.verification = {**image.verification, "node_id": node.id}
        template = SandboxTemplate(
            project_id=project_id, name=f"v3-template-{suffix}", os_image_id=image.id, backend="kvm",
            vcpu=2, memory_mb=2048, disk_gb=20, cpu_features={"arch": "x86_64"}, network={"mode": "isolated"},
        )
        session.add(template)
        session.commit()
        return {"node_id": node.id, "image_id": image.id, "template_id": template.id}


def _seed_snapshot(project_id: int, arch: str = "x86_64", os_id: str = "ubuntu", version: str = "22.04") -> int:
    suffix = uuid.uuid4().hex[:8]
    facts = [
        ("cpu.arch", arch, "string"), ("os.id", os_id, "string"), ("os.version_id", version, "version"),
        ("os.kernel_release", "5.15.0-91-generic", "string"), ("lib.glibc", "2.35", "version"),
        ("container.docker.present", True, "boolean"), ("container.docker.version", "24.0.7", "version"),
        ("container.docker.cgroup_driver", "systemd", "string"), ("os.package_manager", "dpkg/apt", "string"),
        ("os.cgroup_mode", "v2", "string"), ("os.cgroup_driver", "systemd", "string"),
        ("security.selinux", "not-installed", "string"), ("security.apparmor", "enabled", "string"),
        ("security.sudo_available", True, "boolean"), ("param.timezone", "Asia/Shanghai", "string"),
    ]
    with SessionLocal() as session:
        customer = Customer(project_id=project_id, name=f"客户-{suffix}")
        session.add(customer)
        session.flush()
        profile = EnvironmentProfile(project_id=project_id, customer_id=customer.id, host_alias=f"host-{suffix}")
        session.add(profile)
        session.flush()
        snapshot = EnvironmentSnapshot(
            project_id=project_id, profile_id=profile.id, report_id=f"v3-{suffix}", collected_at=utcnow(),
            source="collector", origin="customer", anonymous_host_alias=f"host-{suffix}",
            raw_sha256=hashlib.sha256(suffix.encode()).hexdigest(), summary={}, warnings=[], facts=[],
        )
        session.add(snapshot)
        session.flush()
        for key, value, kind in facts:
            session.add(EnvironmentFact(
                project_id=project_id, snapshot_id=snapshot.id, fact_key=key, value=value, value_type=kind,
                status="COLLECTED", scope="host", subject_id="", source="test",
            ))
        session.commit()
        return snapshot.id


def _make_artifact(project_id: int, name: str, kind: str, content: bytes, *, deployment_mode: str = "",
                   analysis: dict | None = None) -> int:
    suffix = uuid.uuid4().hex[:8]
    relative = f"test/p{project_id}/{suffix}-{name}"
    storage.write_bytes(relative, content)
    with SessionLocal() as session:
        artifact = Artifact(
            project_id=project_id, name=name, kind=kind, deployment_mode=deployment_mode,
            size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), storage_path=relative,
            state="READY", analysis=analysis or analyze_file(str(storage.object_path(relative)), kind, name),
        )
        session.add(artifact)
        session.commit()
        return artifact.id


def _make_task(client, auth, project_id: int, draft: dict | None = None, **extra) -> dict:
    resp = client.post(f"/api/v1/projects/{project_id}/validation-tasks", headers=auth, json={
        "title": extra.pop("title", ""), "request_key": "v3-" + uuid.uuid4().hex[:16],
        "mode": extra.pop("mode", "standard"), "draft": draft or {}, **extra,
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def _compose_artifact(project_id: int) -> int:
    compose = b"""services:
  web:
    image: demo/web:2.1
    ports:
      - "8080:8080"
  api:
    image: demo/api:2.1
    depends_on: [db]
  db:
    image: demo/db:16
"""
    return _make_artifact(project_id, "compose.yaml", "compose", compose, deployment_mode="docker",
                          analysis=analyze_file_for(project_id, "compose.yaml", "compose", compose))


def analyze_file_for(_project_id: int, name: str, kind: str, content: bytes) -> dict:
    with tempfile.NamedTemporaryFile(suffix=Path(name).suffix, delete=False) as handle:
        handle.write(content)
        path = handle.name
    try:
        return analyze_file(path, kind, name)
    finally:
        Path(path).unlink(missing_ok=True)


def _image_artifact(project_id: int, name: str = "web.tar", arch: str = "x86_64", fmt: str = "docker-archive") -> int:
    analysis = {
        "status": "OK", "architecture": arch, "architectures": [arch], "os": "linux",
        "details": {"format": fmt}, "errors": [], "warnings": [],
        "safety": {"safe_to_deploy": True, "violations": [], "entries": 1, "expanded_bytes": 10},
    }
    return _make_artifact(project_id, name, "docker-archive", f"fake-image-{uuid.uuid4().hex}".encode(),
                          deployment_mode="docker", analysis=analysis)


def _script_artifact(project_id: int) -> int:
    content = b"#!/usr/bin/env bash\nset -e\necho install\n"
    return _make_artifact(project_id, "install.sh", "script", content, deployment_mode="native",
                          analysis=analyze_file_for(project_id, "install.sh", "script", content))


def _create_bundle(client, auth, project_id: int, artifact_ids: list[int], *, product="交付样例", version="2.1",
                   name="delivery", files: list[dict] | None = None) -> dict:
    body = {
        "name": name, "product_name": product, "version_name": version,
        "files": files if files is not None else [{"artifact_id": artifact_id} for artifact_id in artifact_ids],
    }
    resp = client.post(f"/api/v1/projects/{project_id}/delivery-bundles", headers=auth, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_draft_persists_with_optimistic_revision_and_project_scope(client, auth, project_id):
    task = _make_task(client, auth, project_id)
    assert task["title"] == "新建部署验证" and task["draft_revision"] == 0 and task["mode"] == "standard"
    snapshot_id = _seed_snapshot(project_id)
    url = f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/draft"
    saved = client.patch(url, headers=auth, json={"draft_revision": 0, "draft": {"snapshot_id": snapshot_id}, "title": "A客户 · 产品 2.1"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["draft_revision"] == 1 and saved.json()["draft"]["snapshot_id"] == snapshot_id
    stale = client.patch(url, headers=auth, json={"draft_revision": 0, "draft": {"snapshot_id": snapshot_id}})
    assert stale.status_code == 409 and stale.json()["error_code"] == "STALE_DRAFT"
    # 跨项目快照引用被拒绝
    other = client.post("/api/v1/projects", headers=auth, json={"key": "v3-other-" + uuid.uuid4().hex[:6], "name": "V3 隔离项目"})
    assert other.status_code == 201
    other_id = other.json()["id"]
    second = _make_task(client, auth, other_id)
    cross = client.patch(f"/api/v1/projects/{other_id}/validation-tasks/{second['id']}/draft", headers=auth, json={
        "draft_revision": 0, "draft": {"snapshot_id": snapshot_id}})
    assert cross.status_code == 404


def test_bundle_manifest_freeze_and_immutability(client, auth, project_id):
    compose_id = _compose_artifact(project_id)
    image_id = _image_artifact(project_id)
    bundle = _create_bundle(client, auth, project_id, [compose_id, image_id])
    assert bundle["state"] == "draft" and bundle["product_version_id"] and len(bundle["files"]) == 2
    path = [item["logical_path"] for item in bundle["files"]]
    assert path == ["compose.yaml", "web.tar"]
    # 同路径冲突拒绝
    conflict = client.post(f"/api/v1/projects/{project_id}/delivery-bundles", headers=auth, json={
        "product_name": "冲突样例", "version_name": "1", "files": [
            {"artifact_id": compose_id, "logical_path": "dup.yaml"},
            {"artifact_id": image_id, "logical_path": "dup.yaml"},
        ],
    })
    assert conflict.status_code == 409 and conflict.json()["error_code"] == "DUPLICATE_PATH"
    published = client.post(f"/api/v1/projects/{project_id}/delivery-bundles/{bundle['id']}/publish", headers=auth)
    assert published.status_code == 200, published.text
    data = published.json()
    assert data["state"] == "published" and len(data["manifest_sha256"]) == 64
    again = client.post(f"/api/v1/projects/{project_id}/delivery-bundles/{bundle['id']}/publish", headers=auth)
    assert again.json()["manifest_sha256"] == data["manifest_sha256"]
    locked = client.put(f"/api/v1/projects/{project_id}/delivery-bundles/{bundle['id']}", headers=auth, json={
        "expected_revision": data["revision"], "notes": "尝试改写"})
    assert locked.status_code == 409 and locked.json()["error_code"] == "BUNDLE_PUBLISHED"
    revised = client.post(f"/api/v1/projects/{project_id}/delivery-bundles/{bundle['id']}/revise", headers=auth)
    assert revised.status_code == 201 and revised.json()["version"] == data["version"] + 1
    assert revised.json()["state"] == "draft"
    # 跨项目制品引用拒绝
    other = client.post("/api/v1/projects", headers=auth, json={"key": "v3-bundle-" + uuid.uuid4().hex[:6], "name": "跨项目"})
    other_id = other.json()["id"]
    cross = client.post(f"/api/v1/projects/{other_id}/delivery-bundles", headers=auth, json={
        "product_name": "x", "version_name": "1", "files": [{"artifact_id": image_id}]})
    assert cross.status_code == 404


def test_archive_safety_rejects_traversal_symlink_and_special_files():
    good = io.BytesIO()
    with tarfile.open(fileobj=good, mode="w") as tar:
        data = b"hello\n"
        info = tarfile.TarInfo("dir/file.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as handle:
        handle.write(good.getvalue())
        good_path = handle.name
    try:
        result = analyze_file(good_path, "tar", "good.tar")
        assert result["status"] == "OK" and result["safety"]["safe_to_deploy"] is True
    finally:
        Path(good_path).unlink(missing_ok=True)

    bad_cases = {
        "traversal": {"name": "../escape.txt", "data": b"x"},
        "absolute": {"name": "/etc/cron.d/evil", "data": b"x"},
    }
    for label, spec in bad_cases.items():
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            info = tarfile.TarInfo(spec["name"])
            info.size = len(spec["data"])
            tar.addfile(info, io.BytesIO(spec["data"]))
        with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as handle:
            handle.write(buffer.getvalue())
            path = handle.name
        try:
            result = analyze_file(path, "tar", f"{label}.tar")
            assert result["status"] == "UNVERIFIED", label
            assert result["safety"]["safe_to_deploy"] is False and result["safety"]["violations"], label
        finally:
            Path(path).unlink(missing_ok=True)

    symlink_buffer = io.BytesIO()
    with tarfile.open(fileobj=symlink_buffer, mode="w") as tar:
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/shadow"
        tar.addfile(link)
    with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as handle:
        handle.write(symlink_buffer.getvalue())
        path = handle.name
    try:
        result = analyze_file(path, "offline-bundle", "link.tar")
        assert result["status"] == "UNVERIFIED" and result["safety"]["safe_to_deploy"] is False
    finally:
        Path(path).unlink(missing_ok=True)

    unsafe_id = _make_artifact(project_id=1, name=f"unsafe-{uuid.uuid4().hex[:6]}.tar", kind="tar", content=b"bad",
                               analysis={"status": "UNVERIFIED", "errors": ["包含路径穿越成员"],
                                         "safety": {"safe_to_deploy": False, "violations": ["包含路径穿越成员"]}})
    with SessionLocal() as session:
        from app.errors import ApiError
        from app.workbench.bundles import build_file_entries

        artifact = session.get(Artifact, unsafe_id)
        assert artifact is not None
        with pytest.raises(ApiError) as failure:
            build_file_entries(session, artifact.project_id, [{"artifact_id": artifact.id}])
        assert failure.value.error_code == "ARTIFACT_UNSAFE"


def _ready_draft(client, auth, project_id: int, platform: dict, *, mode: str = "docker_compose"):
    snapshot_id = _seed_snapshot(project_id)
    compose_id = _compose_artifact(project_id)
    image_id = _image_artifact(project_id)
    bundle = _create_bundle(client, auth, project_id, [compose_id, image_id])
    draft = {
        "snapshot_id": snapshot_id, "bundle_id": bundle["id"], "deploy_mode": mode,
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    }
    return draft, snapshot_id, bundle


def test_preflight_ready_and_candidate_rules(client, auth, project_id):
    platform = _seed_platform(project_id)
    draft, snapshot_id, bundle = _ready_draft(client, auth, project_id, platform)
    task = _make_task(client, auth, project_id, draft)
    resp = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/preflight", headers=auth, json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ready"] is True, data.get("blockers")
    assert data["deploy"]["mode"] == "docker_compose"
    assert data["contract"]["source"] == "candidate"
    rule_ids = {rule["id"] for rule in data["contract"]["rules"]}
    assert {"candidate-arch", "candidate-os"} <= rule_ids
    assert any(item["key"] == "docker" and item["status"] == "ready" for item in data["checks"])
    assert data["plan"]["route"] in {"L2", "L3"}
    assert data["estimate"]["selected_template_id"] == platform["template_id"]
    endpoints_ports = [ep["port"] for ep in data["endpoints"]["suggested"]]
    assert 8080 in endpoints_ports
    assert any(item["key"] == "bundle" and item["status"] == "needs_review" for item in data["checks"])


def test_preflight_blocks_missing_assets_and_arch_mismatch(client, auth, project_id):
    platform = _seed_platform(project_id)
    empty_task = _make_task(client, auth, project_id, {})
    empty = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{empty_task['id']}/preflight", headers=auth, json={}).json()
    codes = {row["code"] for row in empty["blockers"]}
    assert {"environment_missing", "bundle_missing"} <= codes and empty["ready"] is False

    # 架构不匹配：客户 aarch64，交付镜像 amd64
    snapshot_id = _seed_snapshot(project_id, arch="aarch64", os_id="kylin", version="V10")
    compose_id = _compose_artifact(project_id)
    image_id = _image_artifact(project_id, "arm64-expected.tar", arch="x86_64")
    bundle = _create_bundle(client, auth, project_id, [compose_id, image_id])
    task = _make_task(client, auth, project_id, {
        "snapshot_id": snapshot_id, "bundle_id": bundle["id"], "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    data = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/preflight", headers=auth, json={}).json()
    assert data["ready"] is False
    codes = {row["code"] for row in data["blockers"]}
    assert "arch_mismatch" in codes


def test_orchestrate_requires_ready_and_is_idempotent(client, auth, project_id):
    not_ready = _make_task(client, auth, project_id, {})
    refused = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{not_ready['id']}/orchestrate", headers=auth, json={
        "draft_revision": 0, "request_key": "orch-" + uuid.uuid4().hex[:12]})
    assert refused.status_code == 409 and refused.json()["error_code"] == "NOT_READY"

    platform = _seed_platform(project_id)
    draft, snapshot_id, bundle = _ready_draft(client, auth, project_id, platform)
    task = _make_task(client, auth, project_id, draft)
    request_key = "orch-" + uuid.uuid4().hex[:12]
    body = {"draft_revision": task["draft_revision"], "request_key": request_key}
    first = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/orchestrate", headers=auth, json=body)
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["duplicate"] is False and payload["revision"] == 1
    attempt_id, job_id = payload["attempt_id"], payload["job_id"]
    binding = payload["binding"]
    assert binding["bundle_manifest_sha256"] and binding["deploy_mode"] == "docker_compose"
    assert binding["template_id"] == platform["template_id"]
    # 草稿确认时自动发布交付包/契约/配方/清单
    with SessionLocal() as session:
        bundle_row = session.get(DeliveryBundle, bundle["id"])
        assert bundle_row.state == "published"
        job = session.get(Job, job_id)
        assert job.type == "validation.orchestrate" and job.status == "QUEUED"
        stages = session.query(StageOperation).filter(StageOperation.attempt_id == attempt_id).all()
        assert {row.stage for row in stages} == {"precheck", "plan", "sandbox", "repro", "deploy", "checks", "endpoints"}
        assert all(row.state == "PENDING" for row in stages)
    replay = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/orchestrate", headers=auth, json=body)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    assert replay.json()["attempt_id"] == attempt_id and replay.json()["job_id"] == job_id
    workspace = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/workspace", headers=auth)
    assert workspace.status_code == 200 and len(workspace.json()["stages"]) == 7
    assert workspace.json()["attempt"]["revision"] == 1
    # 旧任务 API 仍返回新增字段
    legacy = client.get(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}", headers=auth).json()
    assert legacy["draft_revision"] == task["draft_revision"] and legacy["mode"] == "standard"


def test_manual_mode_preflight_and_orchestrate_without_recipe(client, auth, project_id):
    platform = _seed_platform(project_id)
    snapshot_id = _seed_snapshot(project_id)
    script_id = _script_artifact(project_id)
    bundle = _create_bundle(client, auth, project_id, [script_id])
    task = _make_task(client, auth, project_id, {
        "snapshot_id": snapshot_id, "bundle_id": bundle["id"], "deploy_mode": "manual",
        "entrypoints": [{"name": "应用", "port": 8080, "protocol": "http", "path": "/"}],
        "template_id": platform["template_id"],
    })
    preflight = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/preflight", headers=auth, json={}).json()
    assert preflight["ready"] is True, preflight.get("blockers")
    result = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/orchestrate", headers=auth, json={
        "draft_revision": task["draft_revision"], "request_key": "manual-" + uuid.uuid4().hex[:12]})
    assert result.status_code == 200, result.text
    assert result.json()["binding"]["deploy_mode"] == "manual" and result.json()["binding"]["recipe_id"] is None


def test_origin_access_authorization_and_revocation(client, auth, project_id, monkeypatch):
    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-access-sandbox", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-access", ssh_port=23001,
            detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    from app.sandbox.agent_client import HostAgentClient

    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    monkeypatch.setenv("VVP_APP_ACCESS_DOMAIN", "verify-apps.localhost")
    monkeypatch.setenv("VVP_APP_ACCESS_PUBLIC_BASE", "http://verify-apps.localhost:8090")
    get_settings.cache_clear()
    try:
        endpoint_resp = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
            "sandbox_id": sandbox_id, "name": "前端", "port": 8080, "path": "/", "protocol": "http"})
        assert endpoint_resp.status_code == 201, endpoint_resp.text
        endpoint_id = endpoint_resp.json()["id"]
        access = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/access", headers=auth, json={})
        assert access.status_code == 200, access.text
        data = access.json()
        assert data["mode"] == "origin" and data["url"].startswith("http://") and data["app_host"].endswith(".verify-apps.localhost:8090")
        host = data["app_host"]
        label = host.split(".", 1)[0]
        # ADR-0002：URL 与 Host 首标签只含非秘密 origin_key（20 hex），绝不包含 bearer token
        assert label == (data.get("origin_key") or label) and len(label) == 20
        assert "token=" not in data["url"] and "ticket=" not in data["url"]
        # 仅有 Host/URL 泄露不足以授权：无会话 Cookie 必须 403
        no_cookie = client.get("/api/v1/preview/authorize", headers={"Host": host})
        assert no_cookie.status_code == 403
        # 通过一次性 launch_url 兑换 host-only HttpOnly Cookie 后才允许访问
        launch_path = data["launch_url"].split(".localhost:8090", 1)[1]
        launch_resp = client.get(launch_path, headers={"Host": host}, follow_redirects=False)
        assert launch_resp.status_code in (302, 303, 307), launch_resp.text
        set_cookie = launch_resp.headers.get("set-cookie", "")
        assert "httponly" in set_cookie.lower() and "domain=" not in set_cookie.lower()
        cookie_val = set_cookie.split("vvp_app_session=", 1)[1].split(";", 1)[0]
        authorized = client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert authorized.status_code == 200 and authorized.headers["X-Preview-Upstream"].count(":") == 1
        wrong_host = client.get("/api/v1/preview/authorize", headers={"Host": "other.verify-apps.localhost:8090", "Cookie": f"vvp_app_session={cookie_val}"})
        assert wrong_host.status_code == 403
        with SessionLocal() as session:
            preview = session.get(PreviewSession, data["preview_id"])
            assert preview.access_mode == "origin" and preview.token_hash and not preview.app_host.startswith("http")
        revoked = client.delete(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/access", headers=auth)
        assert revoked.status_code == 200 and revoked.json()["revoked"] >= 1
        denied = client.get("/api/v1/preview/authorize", headers={"Host": host})
        assert denied.status_code == 403
        denied_with_old_cookie = client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert denied_with_old_cookie.status_code == 403
    finally:
        monkeypatch.delenv("VVP_APP_ACCESS_DOMAIN", raising=False)
        monkeypatch.delenv("VVP_APP_ACCESS_PUBLIC_BASE", raising=False)
        get_settings.cache_clear()


def test_stable_application_access_url_stable_across_reopen_and_revoke(client, auth, project_id, monkeypatch):
    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-stable-access", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-stable-access", ssh_port=23011,
            expires_at=utcnow() + dt.timedelta(hours=8), detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    from app.sandbox.agent_client import HostAgentClient

    added = []
    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: added.append(relays) or {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    monkeypatch.setenv("VVP_APP_ACCESS_DOMAIN", "verify-apps.localhost")
    monkeypatch.setenv("VVP_APP_ACCESS_PUBLIC_BASE", "http://verify-apps.localhost:8090")
    get_settings.cache_clear()
    try:
        ep1 = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
            "sandbox_id": sandbox_id, "name": "前端", "port": 9999, "path": "/", "protocol": "http"}).json()
        ep2 = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
            "sandbox_id": sandbox_id, "name": "重复声明", "port": 9999, "path": "/", "protocol": "http"}).json()
        assert ep1["id"] == ep2["id"]

        first = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth, json={}).json()
        second = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth, json={}).json()
        assert first["url"] == second["url"] and first["preview_id"] == second["preview_id"]
        assert second["reused"] is True

        listed = client.get(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth,
                            params={"sandbox_id": sandbox_id}).json()
        assert len(listed) == 1 and listed[0]["access"]["url"] == first["url"] and listed[0]["access_state"] == "active"
        assert "launch_url" not in listed[0]["access"] and "token=" not in listed[0]["access"]["url"]
        host = first["app_host"]
        # 无 Cookie 泄露 URL 不授权；兑换本人会话后授权
        assert client.get("/api/v1/preview/authorize", headers={"Host": host}).status_code == 403
        lp = first["launch_url"].split(".localhost:8090", 1)[1]
        lr = client.get(lp, headers={"Host": host}, follow_redirects=False)
        old_cookie = lr.headers["set-cookie"].split("vvp_app_session=", 1)[1].split(";", 1)[0]
        assert client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={old_cookie}"}).status_code == 200

        with SessionLocal() as session:
            active_rows = session.scalars(select(PreviewSession).where(
                PreviewSession.endpoint_id == ep1["id"], PreviewSession.state == "ACTIVE")).all()
            assert len(active_rows) == 1
            assert len({row["host_port"] for batch in added for row in batch}) == 1

        client.delete(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth)
        assert client.get("/api/v1/preview/authorize", headers={"Host": host}).status_code == 403
        assert client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={old_cookie}"}).status_code == 403
        listed_after = client.get(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth,
                                  params={"sandbox_id": sandbox_id}).json()
        assert listed_after[0]["access_state"] == "revoked" and not listed_after[0]["access"].get("authorized")
        # ADR-0002：固定非秘密 origin URL 在撤销后重新开启仍保持不变，而旧 Cookie 不会复活
        assert listed_after[0]["access"]["url"] == first["url"]

        fresh = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth, json={}).json()
        assert fresh["url"] == first["url"] and fresh["app_host"] == host
        assert client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={old_cookie}"}).status_code == 403
        lp2 = fresh["launch_url"].split(".localhost:8090", 1)[1]
        lr2 = client.get(lp2, headers={"Host": host}, follow_redirects=False)
        new_cookie = lr2.headers["set-cookie"].split("vvp_app_session=", 1)[1].split(";", 1)[0]
        assert client.get("/api/v1/preview/authorize", headers={"Host": fresh["app_host"], "Cookie": f"vvp_app_session={new_cookie}"}).status_code == 200
    finally:
        monkeypatch.delenv("VVP_APP_ACCESS_DOMAIN", raising=False)
        monkeypatch.delenv("VVP_APP_ACCESS_PUBLIC_BASE", raising=False)
        get_settings.cache_clear()


def test_legacy_preview_create_reuses_url_and_keeps_single_active(client, auth, project_id, monkeypatch):
    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-legacy-preview", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-legacy-preview", ssh_port=23012,
            detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    from app.sandbox.agent_client import HostAgentClient

    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    monkeypatch.setenv("VVP_PREVIEW_PUBLIC_BASE", "http://127.0.0.1:8089")
    get_settings.cache_clear()
    try:
        url = f"/api/v1/projects/{project_id}"
        first = client.post(f"{url}/sandboxes/{sandbox_id}/preview-sessions", headers=auth,
                            json={"port": 8080, "ttl_seconds": 600}).json()
        again = client.post(f"{url}/sandboxes/{sandbox_id}/preview-sessions", headers=auth,
                            json={"port": 8080, "ttl_seconds": 600}).json()
        assert first["id"] == again["id"] and first["url"] == again["url"]
        listed = client.get(f"{url}/preview-sessions", headers=auth, params={"sandbox_id": sandbox_id}).json()
        row = next(item for item in listed if item["id"] == first["id"])
        assert row["url"] == first["url"]

        other = client.post(f"{url}/sandboxes/{sandbox_id}/preview-sessions", headers=auth,
                            json={"port": 8081, "ttl_seconds": 600}).json()
        assert other["id"] != first["id"] and other["url"] != first["url"]
        active_legacy = [item for item in client.get(f"{url}/preview-sessions", headers=auth, params={"sandbox_id": sandbox_id}).json()
                         if item["state"] == "ACTIVE" and item["endpoint_id"] is None]
        assert len(active_legacy) == 1 and active_legacy[0]["url"] == other["url"]
    finally:
        monkeypatch.delenv("VVP_PREVIEW_PUBLIC_BASE", raising=False)
        get_settings.cache_clear()


def test_endpoint_probe_layers_without_mocking_control_plane(client, auth, project_id, monkeypatch):
    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-probe-sandbox", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-probe", ssh_port=23002,
            detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    endpoint_resp = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
        "sandbox_id": sandbox_id, "name": "应用", "port": 8080})
    endpoint_id = endpoint_resp.json()["id"]

    class FakeConnector:
        def __init__(self, listen_output: str, http_code: str, exit_code: int = 0):
            self.listen_output, self.http_code, self.exit_code = listen_output, http_code, exit_code

        def exec(self, command, timeout=30):
            if "ss -lnt" in command:
                return types.SimpleNamespace(exit_code=0, stdout=self.listen_output, stderr="")
            return types.SimpleNamespace(exit_code=self.exit_code, stdout=self.http_code, stderr="")

        def close(self):
            pass

    from app.sandbox import service as sandbox_service

    monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: FakeConnector("127.0.0.1:8080\n", "200"))
    resp = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["probe_status"] == "LISTEN_LOCAL_ONLY"
    layers = {row["layer"]: row["status"] for row in data["probe_detail"]["layers"]}
    assert layers["guest_listen"] == "WARN" and layers["guest_http"] == "PASS"

    monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: FakeConnector("0.0.0.0:8080\n", "200"))
    reachable = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth).json()
    assert reachable["probe_status"] == "REACHABLE"

    monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: FakeConnector("", "000", exit_code=7))
    missing = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth).json()
    assert missing["probe_status"] == "NOT_LISTENING" and missing["probe_detail"]["next_step"]


def test_endpoint_probe_localizes_http_ssh_and_relay_failures(client, auth, project_id, monkeypatch):
    import socket

    from app.errors import ApiError
    from app.sandbox import service as sandbox_service
    from app.sandbox.agent_client import HostAgentClient

    class Conn:
        def __init__(self, http_code: str, exit_code: int = 0):
            self.http_code, self.exit_code = http_code, exit_code

        def exec(self, command, timeout=30):
            if "ss -lnt" in command:
                return types.SimpleNamespace(exit_code=0, stdout="0.0.0.0:8080\n", stderr="")
            return types.SimpleNamespace(exit_code=self.exit_code, stdout=self.http_code, stderr="")

        def close(self):
            pass

    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-probe-errors", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-probe-errors", ssh_port=23008,
            detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    endpoint = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
        "sandbox_id": sandbox_id, "name": "错误分层", "port": 8080}).json()
    endpoint_id = endpoint["id"]

    monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: Conn("000", exit_code=7))
    http_failed = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth).json()
    assert http_failed["probe_status"] == "UNREACHABLE"
    layers = {row["layer"]: row["status"] for row in http_failed["probe_detail"]["layers"]}
    assert layers["guest_listen"] == "PASS" and layers["guest_http"] == "FAIL"
    assert "HTTP 未返回有效状态码" in http_failed["probe_detail"]["next_step"]

    def ssh_down(_session, _sandbox):
        raise ApiError("SSH_CHANNEL_FAILED", "Guest SSH 通道不可达", status_code=502)

    monkeypatch.setattr(sandbox_service, "_ssh_connector", ssh_down)
    ssh_failed = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth).json()
    assert ssh_failed["probe_status"] == "GATEWAY_ERROR"
    assert ssh_failed["probe_detail"]["layers"][0]["layer"] == "ssh"
    assert "SSH" in ssh_failed["probe_detail"]["next_step"]

    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    monkeypatch.setenv("VVP_APP_ACCESS_DOMAIN", "verify-apps.localhost")
    monkeypatch.setenv("VVP_APP_ACCESS_PUBLIC_BASE", "http://verify-apps.localhost:8090")
    get_settings.cache_clear()
    try:
        issued = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/access", headers=auth, json={})
        assert issued.status_code == 200, issued.text
        monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: Conn("200"))
        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("relay closed")))
        relay_failed = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/probe", headers=auth).json()
        assert relay_failed["probe_status"] == "GATEWAY_ERROR"
        relay_layers = {row["layer"]: row["status"] for row in relay_failed["probe_detail"]["layers"]}
        assert relay_layers["guest_listen"] == "PASS" and relay_layers["relay"] == "FAIL"
        assert "中继端口不可达" in relay_failed["probe_detail"]["next_step"]
    finally:
        monkeypatch.delenv("VVP_APP_ACCESS_DOMAIN", raising=False)
        monkeypatch.delenv("VVP_APP_ACCESS_PUBLIC_BASE", raising=False)
        get_settings.cache_clear()


def test_workbench_summary_aggregates_actions(client, auth, project_id):
    platform = _seed_platform(project_id)
    draft, snapshot_id, bundle = _ready_draft(client, auth, project_id, platform)
    draft_task = _make_task(client, auth, project_id, draft)
    resp = client.get(f"/api/v1/projects/{project_id}/workbench", headers=auth)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["platform"]["ready"] is True and data["platform"]["online_nodes"] >= 1
    assert any(item["id"] == draft_task["id"] for item in data["needs_action"])
    assert data["counts"]["needs_action"] >= 1
    # 没有尝试的草稿不进入“从历史任务复验”列表
    assert all(row["id"] != draft_task["id"] for row in data["recent_tasks"])


def test_published_recipe_is_reused_without_creating_new_version(client, auth, project_id):
    from app.models import DeploymentRecipe

    platform = _seed_platform(project_id)
    snapshot_id = _seed_snapshot(project_id)
    script_id = _script_artifact(project_id)
    bundle = _create_bundle(client, auth, project_id, [script_id])
    with SessionLocal() as session:
        version_id = session.get(DeliveryBundle, bundle["id"]).product_version_id
        recipe = DeploymentRecipe(
            project_id=project_id, product_version_id=version_id, name="手工整理重放配方", mode="native", version=1,
            state="published",
            spec={
                "install_strategy": "commands", "offline_only": True, "bundle_layout": True,
                "remote_dir": "/opt/vvp-app", "variables": {}, "steps": [
                    {"name": "运行安装脚本", "command": "echo replay", "timeout_seconds": 60, "run_as": "guest",
                     "expected_exit_code": 0, "required": True}],
                "checks": [{"name": "Guest 磁盘余量", "type": "disk", "min_free_mb": 128, "required": True}],
                "settle_seconds": 5, "observe_seconds": 5,
            },
            created_by=1,
        )
        session.add(recipe)
        session.flush()
        recipe_id = recipe.id
        draft_recipe = DeploymentRecipe(
            project_id=project_id, product_version_id=version_id, name="未发布草稿配方", mode="native", version=2,
            state="draft", spec=recipe.spec, created_by=1,
        )
        session.add(draft_recipe)
        session.flush()
        draft_recipe_id = draft_recipe.id
        session.commit()
    task = _make_task(client, auth, project_id, {
        "snapshot_id": snapshot_id, "bundle_id": bundle["id"], "recipe_id": recipe_id,
        "deploy_mode": "commands", "template_id": platform["template_id"],
    })
    preflight = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/preflight", headers=auth, json={}).json()
    assert preflight["ready"] is True, preflight.get("blockers")
    assert preflight["deploy"]["reuse_recipe"] == recipe_id
    assert preflight["deploy"]["checks_source"] == "recipe"
    with SessionLocal() as session:
        before = session.query(DeploymentRecipe).filter(DeploymentRecipe.project_id == project_id).count()
    result = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/orchestrate", headers=auth, json={
        "draft_revision": task["draft_revision"], "request_key": "recipe-" + uuid.uuid4().hex[:12]})
    assert result.status_code == 200, result.text
    assert result.json()["binding"]["recipe_id"] == recipe_id
    with SessionLocal() as session:
        after = session.query(DeploymentRecipe).filter(DeploymentRecipe.project_id == project_id).count()
    assert after == before
    # 草稿配方不可直接正式重放
    draft_task = _make_task(client, auth, project_id, {
        "snapshot_id": snapshot_id, "bundle_id": bundle["id"], "recipe_id": draft_recipe_id,
        "deploy_mode": "commands", "template_id": platform["template_id"],
    })
    blocked = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{draft_task['id']}/preflight", headers=auth, json={}).json()
    assert blocked["ready"] is False and any(row["code"] == "recipe_invalid" for row in blocked["blockers"])


def test_preflight_blocks_missing_facts_and_missing_os_image(client, auth, project_id):
    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        customer = Customer(project_id=project_id, name="缺事实客户")
        session.add(customer)
        session.flush()
        profile = EnvironmentProfile(project_id=project_id, customer_id=customer.id, host_alias="nofacts")
        session.add(profile)
        session.flush()
        snapshot = EnvironmentSnapshot(
            project_id=project_id, profile_id=profile.id, report_id="nofacts-" + uuid.uuid4().hex[:6], collected_at=utcnow(),
            source="collector", origin="customer", anonymous_host_alias="nofacts",
            raw_sha256=hashlib.sha256(b"nofacts").hexdigest(), summary={}, warnings=[], facts=[],
        )
        session.add(snapshot)
        session.commit()
        missing_facts_snapshot = snapshot.id
    compose_id = _compose_artifact(project_id)
    image_id = _image_artifact(project_id)
    bundle = _create_bundle(client, auth, project_id, [compose_id, image_id])
    task = _make_task(client, auth, project_id, {
        "snapshot_id": missing_facts_snapshot, "bundle_id": bundle["id"], "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    result = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task['id']}/preflight", headers=auth, json={}).json()
    assert result["ready"] is False
    assert any(row["code"] == "environment_missing" and "关键事实" in row["message"] for row in result["blockers"])

    # 客户 OS 无匹配合法镜像时保持 image_missing 阻断
    kylin_snapshot = _seed_snapshot(project_id, arch="x86_64", os_id="kylin", version="V10")
    task2 = _make_task(client, auth, project_id, {
        "snapshot_id": kylin_snapshot, "bundle_id": bundle["id"], "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    blocked = client.post(f"/api/v1/projects/{project_id}/validation-tasks/{task2['id']}/preflight", headers=auth, json={}).json()
    assert blocked["ready"] is False
    codes = {row["code"] for row in blocked["blockers"]}
    assert codes & {"image_missing", "template_missing", "node_unavailable"}, codes


def test_access_denied_after_member_role_removed(client, auth, project_id, monkeypatch):
    from app.models import ProjectMember, User
    from app.security import hash_password

    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-member-sandbox", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-member", ssh_port=23005,
            detail={}, network_config={"mode": "isolated"},
        )
        user = User(username="v3-delivery-" + uuid.uuid4().hex[:6], display_name="V3 交付成员", role="delivery",
                    password_hash=hash_password("DeliveryPass-12345"))
        session.add_all([sandbox, user])
        session.flush()
        session.add(ProjectMember(project_id=project_id, user_id=user.id, role="delivery"))
        session.commit()
        sandbox_id = sandbox.id
        user_id = user.id
        username = user.username
    from app.sandbox.agent_client import HostAgentClient

    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    monkeypatch.setenv("VVP_APP_ACCESS_DOMAIN", "verify-apps.localhost")
    monkeypatch.setenv("VVP_APP_ACCESS_PUBLIC_BASE", "http://verify-apps.localhost:8090")
    get_settings.cache_clear()
    try:
        login = client.post("/api/v1/auth/login", json={"username": username, "password": "DeliveryPass-12345"})
        assert login.status_code == 200, login.text
        member_auth = {"Authorization": "Bearer " + login.json()["access_token"]}
        endpoint = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=member_auth, json={
            "sandbox_id": sandbox_id, "name": "成员入口", "port": 8080}).json()
        access = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint['id']}/access", headers=member_auth, json={}).json()
        host = access["app_host"]
        assert client.get("/api/v1/preview/authorize", headers={"Host": host}).status_code == 403
        lp = access["launch_url"].split(".localhost:8090", 1)[1]
        lr = client.get(lp, headers={"Host": host}, follow_redirects=False)
        member_cookie = lr.headers["set-cookie"].split("vvp_app_session=", 1)[1].split(";", 1)[0]
        assert client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={member_cookie}"}).status_code == 200
        removed = client.delete(f"/api/v1/projects/{project_id}/members/{user_id}", headers=auth)
        assert removed.status_code in {200, 204}, removed.text
        denied = client.get("/api/v1/preview/authorize", headers={"Host": host, "Cookie": f"vvp_app_session={member_cookie}"})
        assert denied.status_code == 403
        assert client.post(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint['id']}/access", headers=member_auth, json={}).status_code in {403, 404}
    finally:
        monkeypatch.delenv("VVP_APP_ACCESS_DOMAIN", raising=False)
        monkeypatch.delenv("VVP_APP_ACCESS_PUBLIC_BASE", raising=False)
        get_settings.cache_clear()


def test_ttl_reaper_protects_active_work_and_explicit_extend(client, auth, project_id):
    from datetime import timedelta

    from app.jobs.queue import enqueue
    from app.models import ValidationAttempt, ValidationTask
    from app.sandbox.service import reap_expired

    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-ttl-sandbox", template_id=platform["template_id"], node_id=platform["node_id"],
            backend="kvm", state="RUNNING", repro_status="VERIFIED", domain_name="vvp-v3-ttl", ssh_port=23006,
            detail={}, network_config={"mode": "isolated"}, expires_at=utcnow() - timedelta(hours=1),
        )
        session.add(sandbox)
        session.flush()
        task = ValidationTask(project_id=project_id, created_by=1, title="TTL 保护任务", request_key="ttl-" + uuid.uuid4().hex[:8],
                              revision=1, mode="standard", draft={}, draft_revision=0)
        session.add(task)
        session.flush()
        job, _ = enqueue(session, project_id=project_id, type="validation.orchestrate",
                         payload={"attempt_id": 0, "project_id": project_id, "user_id": 1}, created_by=1,
                         idempotency_key="ttl-job-" + uuid.uuid4().hex[:8], timeout_seconds=600)
        attempt = ValidationAttempt(task_id=task.id, revision=1, request_key="ttl-attempt-" + uuid.uuid4().hex[:8],
                                    binding={}, sandbox_id=sandbox.id, sandbox_job_id=job.id)
        session.add(attempt)
        session.commit()
        sandbox_id = sandbox.id
    with SessionLocal() as session:
        result = reap_expired(session)
        assert any(row["sandbox_id"] == sandbox_id and row["reason"] == "active_work" for row in result.get("renewed", [])), result
    with SessionLocal() as session:
        refreshed = session.get(Sandbox, sandbox_id)
        assert refreshed.state == "RUNNING" and refreshed.expires_at > utcnow() + timedelta(minutes=50)
        base_expiry = refreshed.expires_at
    extended = client.post(f"/api/v1/projects/{project_id}/sandboxes/{sandbox_id}/extend", headers=auth, json={"ttl_hours": 6})
    assert extended.status_code == 200, extended.text
    new_expiry = extended.json()["expires_at"]
    assert new_expiry and extended.json()["detail"].get("ttl_last_extend", {}).get("hours") == 6
    from datetime import datetime

    delta_hours = (datetime.fromisoformat(new_expiry) - base_expiry).total_seconds() / 3600
    assert 5.9 <= delta_hours <= 6.1, delta_hours


def test_bundle_keeps_same_basename_in_different_directories(client, auth, project_id):
    first = _make_artifact(project_id, "config.ini", "config", b"mode=web\n")
    second = _make_artifact(project_id, "config.ini", "config", b"mode=api\n")
    bundle = _create_bundle(client, auth, project_id, [], files=[
        {"artifact_id": first, "logical_path": "web/config.ini"},
        {"artifact_id": second, "logical_path": "api/config.ini"},
    ])
    by_path = {item["logical_path"]: item for item in bundle["files"]}
    assert set(by_path) == {"web/config.ini", "api/config.ini"}
    assert by_path["web/config.ini"]["sha256"] != by_path["api/config.ini"]["sha256"]
    duplicate = client.post(f"/api/v1/projects/{project_id}/delivery-bundles", headers=auth, json={
        "product_name": "同目录冲突", "version_name": "1", "files": [
            {"artifact_id": first, "logical_path": "web/config.ini"},
            {"artifact_id": second, "logical_path": "web/config.ini"},
        ],
    })
    assert duplicate.status_code == 409 and duplicate.json()["error_code"] == "DUPLICATE_PATH"


def test_run_checks_waits_for_slow_start_and_records_observation():
    from app.execution.checks import run_checks

    class SlowConnector:
        def __init__(self, ready: bool):
            self.ready = ready
            self.calls = 0

        def exec(self, command, timeout=30):
            if "ss -lnt" in command:
                self.calls += 1
                if self.ready and self.calls >= 2:
                    return types.SimpleNamespace(exit_code=0, stdout="0.0.0.0:8081\n", stderr="")
                return types.SimpleNamespace(exit_code=0, stdout="", stderr="")
            if "/dev/tcp" in command:
                output = "OPEN\n" if self.ready and self.calls >= 2 else "CLOSED\n"
                return types.SimpleNamespace(exit_code=0, stdout=output, stderr="")
            return types.SimpleNamespace(exit_code=0, stdout="", stderr="")

    checks = [{"name": "慢启动端口", "type": "port", "port": 8081, "required": True}]
    ok = run_checks(SlowConnector(True), checks, observe_seconds=1, ready_timeout_seconds=2, check_interval_seconds=0.05)
    assert ok[0]["status"] == "PASS"
    assert ok[0]["readiness"]["ready"] is True and ok[0]["readiness"]["attempts"] >= 2
    assert ok[0]["readiness"]["waited_seconds"] > 0 and ok[0]["observed_seconds"] == 1
    failed = run_checks(SlowConnector(False), checks, observe_seconds=0, ready_timeout_seconds=0.2, check_interval_seconds=0.05)
    assert failed[0]["status"] == "FAIL"
    assert failed[0]["readiness"]["ready"] is False and failed[0]["readiness"]["attempts"] >= 2


def test_upload_storage_enospc_maps_to_507():
    import errno

    from app.errors import ApiError
    from app.storage.uploads import upload_storage_write

    with pytest.raises(ApiError) as failure:
        with upload_storage_write():
            raise OSError(errno.ENOSPC, "No space left on device")
    assert failure.value.error_code == "UPLOAD_STORAGE_FULL" and failure.value.status_code == 507


def test_sandbox_revoke_sessions_marks_active_endpoint_revoked(client, auth, project_id):
    from app.models import ApplicationEndpoint
    from app.sandbox.service import _revoke_sessions

    platform = _seed_platform(project_id)
    with SessionLocal() as session:
        sandbox = Sandbox(
            project_id=project_id, name="v3-revoke-endpoint", template_id=platform["template_id"],
            node_id=platform["node_id"], backend="kvm", state="RUNNING", repro_status="VERIFIED",
            domain_name="vvp-v3-revoke-endpoint", ssh_port=23007, detail={}, network_config={"mode": "isolated"},
        )
        session.add(sandbox)
        session.commit()
        sandbox_id = sandbox.id
    endpoint_resp = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
        "sandbox_id": sandbox_id, "name": "前端", "port": 8080, "path": "/", "protocol": "http"})
    assert endpoint_resp.status_code == 201, endpoint_resp.text
    endpoint_id = endpoint_resp.json()["id"]
    with SessionLocal() as session:
        endpoint = session.get(ApplicationEndpoint, endpoint_id)
        endpoint.access_state = "active"
        session.commit()
    with SessionLocal() as session:
        _revoke_sessions(session, sandbox_id)
        session.commit()
    with SessionLocal() as session:
        assert session.get(ApplicationEndpoint, endpoint_id).access_state == "revoked"


def test_guest_file_path_policy_rejects_traversal_and_denied_paths():
    from app.errors import ApiError
    from app.sandbox.guest import check_guest_path

    assert check_guest_path("/opt/vvp-app/install.sh") == "/opt/vvp-app/install.sh"
    assert check_guest_path("/home/vvp") == "/home/vvp"
    for bad in ("relative/path", "/opt/../etc/passwd", "/opt/vvp-app/./a"):
        with pytest.raises(ApiError) as failure:
            check_guest_path(bad)
        assert failure.value.error_code == "INVALID_PATH", bad
    for denied in ("/etc/shadow", "/proc/self/environ", "/dev/sda", "/run/secrets/token", "/boot/vmlinuz"):
        with pytest.raises(ApiError) as failure:
            check_guest_path(denied)
        assert failure.value.error_code == "FORBIDDEN_PATH", denied
