"""V3 交付工作台回归：草稿、交付包清单、归档安全、预检、一次确认编排、独立源访问。"""
from __future__ import annotations

import hashlib
import io
import tarfile
import tempfile
import types
import uuid
from pathlib import Path

import pytest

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
        authorized = client.get("/api/v1/preview/authorize", headers={"Host": host})
        assert authorized.status_code == 200 and authorized.headers["X-Preview-Upstream"].count(":") == 1
        wrong_host = client.get("/api/v1/preview/authorize", headers={"Host": "other.verify-apps.localhost:8090"})
        assert wrong_host.status_code == 403
        # 路径令牌不能用于独立源授权，反之亦然
        with SessionLocal() as session:
            preview = session.get(PreviewSession, data["preview_id"])
            assert preview.access_mode == "origin" and preview.token_hash and not preview.app_host.startswith("http")
        revoked = client.delete(f"/api/v1/projects/{project_id}/application-endpoints/{endpoint_id}/access", headers=auth)
        assert revoked.status_code == 200 and revoked.json()["revoked"] >= 1
        denied = client.get("/api/v1/preview/authorize", headers={"Host": host})
        assert denied.status_code == 403
    finally:
        monkeypatch.delenv("VVP_APP_ACCESS_DOMAIN", raising=False)
        monkeypatch.delenv("VVP_APP_ACCESS_PUBLIC_BASE", raising=False)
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
