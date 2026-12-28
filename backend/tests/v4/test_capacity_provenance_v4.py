from __future__ import annotations

import hashlib
import types
import uuid

import pytest
from sqlalchemy import select

from app.compatibility.engine import validate_rules
from app.db import SessionLocal
from app.errors import ApiError
from app.models import (
    Artifact,
    Customer,
    EnvironmentFact,
    EnvironmentProfile,
    EnvironmentSnapshot,
    ExecutionNode,
    OSImage,
    SandboxTemplate,
    utcnow,
)
from app.storage.local import storage
from app.workbench import planning
from app.workbench.planning import (
    check_guest_free_space,
    empty_draft,
    estimate_capacity,
    validate_draft,
    validate_entrypoint,
)


def test_draft_non_web_endpoint_policy_and_entrypoint_extensions():
    draft0 = empty_draft()
    assert draft0["non_web"] is False and draft0["endpoint_policy"] == "required"
    d1 = validate_draft({"non_web": True})
    assert d1["non_web"] is True and d1["endpoint_policy"] == "none"
    d2 = validate_draft({"non_web": True, "endpoint_policy": "optional"})
    assert d2["non_web"] is True and d2["endpoint_policy"] == "optional"
    d3 = validate_draft({"endpoint_policy": "none"})
    assert d3["endpoint_policy"] == "none"
    with pytest.raises(ApiError) as bad:
        validate_draft({"endpoint_policy": "bogus"})
    assert bad.value.error_code == "INVALID_DRAFT" and bad.value.status_code == 422

    ep = validate_entrypoint(
        {"port": 8080, "name": "web", "required": False, "expect_status": [200, 204, 302], "health_path": "/healthz"}, 0
    )
    for key in ("name", "port", "protocol", "path", "guest_host"):
        assert key in ep
    assert ep["port"] == 8080 and ep["required"] is False and ep["expect_status"] == [200, 204, 302] and ep["health_path"] == "/healthz"
    default_ep = validate_entrypoint({"port": 8081}, 1)
    assert default_ep["required"] is True and default_ep["expect_status"] == [] and default_ep["health_path"] == ""
    for bad_raw in (
        {"port": 8080, "expect_status": [99]},
        {"port": 8080, "expect_status": [600]},
        {"port": 8080, "expect_status": [200] * 17},
        {"port": 8080, "health_path": "no-slash"},
        {"port": 8080, "health_path": "/../escape"},
        {"port": 8080, "required": "yes"},
    ):
        with pytest.raises(ApiError) as exc:
            validate_entrypoint(bad_raw, 0)
        assert exc.value.status_code == 422


def test_estimate_capacity_breakdown_and_bounds():
    pairs = [
        (types.SimpleNamespace(kind="docker-archive"), {"size_bytes": 100 * 1024**2}),
        (types.SimpleNamespace(kind="script"), {"size_bytes": 10 * 1024**2}),
    ]
    cap = estimate_capacity(pairs, "docker_compose")
    for key in (
        "bundle_bytes", "image_archive_bytes", "other_bytes", "estimated_expanded_bytes",
        "estimated_guest_need_bytes", "note",
    ):
        assert key in cap
    assert cap["basis_version"] == 2
    expected_breakdown_keys = {
        "host_staging_bytes", "guest_ingress_bytes", "image_layers_expanded_bytes",
        "overlay_writable_and_data_bytes", "snapshot_delta_bytes", "log_reserve_bytes",
        "runtime_and_os_reserve_bytes", "concurrency_headroom_bytes",
    }
    assert set(cap["breakdown"]) == expected_breakdown_keys
    assert all(isinstance(v, int) and v >= 0 for v in cap["breakdown"].values())
    assert cap["lower_bytes"] <= cap["estimated_guest_need_bytes"] == cap["upper_bytes"]
    assert cap["unknown_factors"] and cap["confidence"] in {"low", "medium", "high"}
    assert "host_free_bytes" in cap and cap["required_host_free_bytes"] > 0
    assert isinstance(cap["host_headroom_ok"], bool)


def test_check_guest_free_space_parsing_and_thresholds():
    class Conn:
        def __init__(self, stdout: str):
            self.stdout = stdout

        def exec(self, command, timeout=20):
            return types.SimpleNamespace(exit_code=0, stdout=self.stdout, stderr="")

    plenty = "Filesystem     1B-blocks      Used Available Use% Mounted on\n/dev/sda1   53687091200 1073741824 52612730880   3% /\n"
    ok = check_guest_free_space(Conn(plenty), 1024**3)
    assert ok["ok"] is True and ok["available_bytes"] == 52612730880 and ok["unknown"] is False

    with pytest.raises(ApiError) as low:
        check_guest_free_space(Conn(plenty), 60 * 1024**3)
    assert low.value.error_code == "INSUFFICIENT_GUEST_SPACE" and low.value.status_code == 409
    assert low.value.details["recoverable"] is True and low.value.details["action"] == "free_guest_space_or_resize"
    assert low.value.details["available_bytes"] == 52612730880

    for garbage in ("200", "", "N/A", "active\n"):
        res = check_guest_free_space(Conn(garbage), 10 * 1024**3)
        assert res["available_bytes"] is None and res["unknown"] is True and res["ok"] is None

    class BrokenConn:
        def exec(self, command, timeout=20):
            raise RuntimeError("guest offline")

    broken = check_guest_free_space(BrokenConn(), 10 * 1024**3)
    assert broken["unknown"] is True and broken["available_bytes"] is None


def test_check_guest_free_space_pk_fallback_units_and_missing_dir():
    # 回归：/opt/vvp-app 首次部署尚不存在时回退 df -Pk 输出 1024-blocks，绝不可把 ~38GiB 误读为 38MiB
    pk_out = (
        "Filesystem     1024-blocks     Used Available Capacity Mounted on\n"
        "/dev/vda1       39845888 1048576  38719092       3% /\n"
    )

    class Conn:
        def __init__(self):
            self.last_cmd = ""

        def exec(self, command, timeout=20):
            self.last_cmd = command
            return types.SimpleNamespace(exit_code=0, stdout=pk_out, stderr="")

    conn = Conn()
    res = check_guest_free_space(conn, 512 * 1024**2)
    assert res["ok"] is True and res["available_bytes"] == 38719092 * 1024
    assert 'while [ ! -d "$P" ]' in conn.last_cmd and "df -B1" in conn.last_cmd


@pytest.fixture(autouse=True)
def _cleanup_global_nodes_created_here():
    # ExecutionNode 为全局表：测试后把本测试新增的节点移出候选池，避免影响同会话后续测试的项目无关计划选择
    with SessionLocal() as session:
        before = set(session.scalars(select(ExecutionNode.id)).all())
    yield
    with SessionLocal() as session:
        created = session.scalars(select(ExecutionNode).where(ExecutionNode.id.notin_(before or {0}))).all()
        for node in created:
            node.enabled = False
            node.status = "OFFLINE"
        session.commit()


def _seed_platform(project_id: int) -> dict:
    suffix = uuid.uuid4().hex[:8]
    sha = hashlib.sha256(f"img-{suffix}".encode()).hexdigest()
    with SessionLocal() as session:
        node = ExecutionNode(
            name=f"p03-node-{suffix}", kind="host-agent", endpoint=f"tcp://127.0.0.1:{31000 + int(suffix[:3], 16) % 1000}",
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
            verification={"method": "agent_boot", "actual_sha256": sha,
                          "guest_facts": {"os.id": "ubuntu", "os.version_id": "22.04"}},
        )
        session.add_all([node, image])
        session.flush()
        image.verification = {**image.verification, "node_id": node.id}
        template = SandboxTemplate(
            project_id=project_id, name=f"p03-template-{suffix}", os_image_id=image.id, backend="kvm",
            vcpu=2, memory_mb=2048, disk_gb=20, cpu_features={"arch": "x86_64"}, network={"mode": "isolated"},
        )
        session.add(template)
        session.commit()
        return {"node_id": node.id, "template_id": template.id}


def _seed_customer_snapshot(project_id: int, arch: str = "x86_64") -> int:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as session:
        customer = Customer(project_id=project_id, name=f"p03-cust-{suffix}")
        session.add(customer)
        session.flush()
        profile = EnvironmentProfile(project_id=project_id, customer_id=customer.id, host_alias=f"host-{suffix}")
        session.add(profile)
        session.flush()
        snapshot = EnvironmentSnapshot(
            project_id=project_id, profile_id=profile.id, report_id=f"p03-{suffix}", collected_at=utcnow(),
            source="collector", origin="customer", anonymous_host_alias=f"host-{suffix}",
            raw_sha256=hashlib.sha256(suffix.encode()).hexdigest(), summary={}, warnings=[],
        )
        session.add(snapshot)
        session.flush()
        for key, value, vtype in (
            ("cpu.arch", arch, "string"), ("os.id", "ubuntu", "string"), ("os.version_id", "22.04", "version"),
            ("os.kernel_release", "5.15.0-91-generic", "string"), ("lib.glibc", "2.35", "version"),
            ("container.docker.present", True, "boolean"), ("container.docker.version", "24.0.7", "version"),
            ("container.docker.cgroup_driver", "systemd", "string"), ("os.package_manager", "dpkg/apt", "string"),
            ("os.cgroup_mode", "v2", "string"), ("os.cgroup_driver", "systemd", "string"),
            ("security.selinux", "not-installed", "string"), ("security.apparmor", "enabled", "string"),
            ("security.sudo_available", True, "boolean"), ("param.timezone", "Asia/Shanghai", "string"),
        ):
            session.add(EnvironmentFact(
                project_id=project_id, snapshot_id=snapshot.id, fact_key=key, value=value, value_type=vtype,
                status="COLLECTED", scope="host", subject_id="", source="test", collected_at=utcnow(),
            ))
        session.commit()
        return snapshot.id


def _seed_artifact(project_id: int, name: str, kind: str, analysis: dict, *, content: bytes = b"data", arch: str = "") -> int:
    rel = f"test/p{project_id}/{uuid.uuid4().hex[:8]}-{name}"
    storage.write_bytes(rel, content)
    with SessionLocal() as session:
        art = Artifact(
            project_id=project_id, name=name, kind=kind, arch=arch, state="READY",
            size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), storage_path=rel,
            analysis=analysis,
        )
        session.add(art)
        session.commit()
        return art.id


def _preflight(client, auth, project_id: int, draft: dict) -> dict:
    task = client.post(
        f"/api/v1/projects/{project_id}/validation-tasks", headers=auth,
        json={"title": "p03-preflight", "request_key": f"p03-{uuid.uuid4().hex[:12]}", "draft": draft},
    )
    assert task.status_code == 201, task.text
    resp = client.post(
        f"/api/v1/projects/{project_id}/validation-tasks/{task.json()['id']}/preflight", headers=auth, json={}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _bundle_with_files(client, auth, project_id: int, entries: list[dict]) -> int:
    resp = client.post(
        f"/api/v1/projects/{project_id}/delivery-bundles", headers=auth,
        json={
            "name": "p03-bundle", "product_name": f"P03Prod-{uuid.uuid4().hex[:6]}",
            "version_name": "1.0.0", "files": entries,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_preflight_rule_provenance_and_validate_rules(client, auth, project_id):
    platform = _seed_platform(project_id)
    snap_id = _seed_customer_snapshot(project_id, arch="x86_64")
    compose = b"services:\n  web:\n    image: demo/web:1.0\n    ports:\n      - '8080:8080'\n"
    compose_id = _seed_artifact(project_id, "compose.yaml", "compose", {
        "status": "OK", "details": {"ports": ["web:8080:8080"]}, "warnings": [], "errors": [],
    })
    img_id = _seed_artifact(project_id, "web.tar", "docker-archive", {
        "status": "OK", "architecture": "x86_64", "architectures": ["x86_64"], "os": "linux",
        "details": {"format": "docker-archive"},
        "safety": {"safe_to_deploy": True, "violations": []}, "warnings": [], "errors": [],
    }, content=compose)
    bundle_id = _bundle_with_files(client, auth, project_id, [{"artifact_id": compose_id}, {"artifact_id": img_id}])
    data = _preflight(client, auth, project_id, {
        "snapshot_id": snap_id, "bundle_id": bundle_id, "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    assert data["ready"] is True, data["blockers"]
    rules = data["contract"]["rules"]
    assert validate_rules(rules) == []
    prov = data["rule_provenance"]
    assert len(prov) == len(rules) and prov
    for entry in prov:
        for key in ("rule_id", "source", "scope", "confidence", "required", "collected_at"):
            assert key in entry
        assert isinstance(entry["required"], bool) and 0 <= entry["confidence"] <= 1
    by_id = {p["rule_id"]: p for p in prov}
    assert by_id["candidate-arch"]["scope"] == "delivery_target_compatibility"
    assert by_id["candidate-arch"]["source"] == "artifact_analysis+customer_profile"
    assert by_id["candidate-os"]["scope"] == "reproduction_target_consistency"
    assert "非软件声明" in by_id["candidate-os"]["basis"]
    assert data["endpoint_policy"] == "required"


def test_preflight_non_web_policy_suppresses_checks_missing(client, auth, project_id):
    platform = _seed_platform(project_id)
    snap_id = _seed_customer_snapshot(project_id)
    script_id = _seed_artifact(project_id, "install.sh", "script", {
        "status": "OK", "details": {"looks_text": True}, "warnings": ["脚本"], "errors": [],
    })
    bundle_id = _bundle_with_files(client, auth, project_id, [{"artifact_id": script_id}])
    common = {
        "snapshot_id": snap_id, "bundle_id": bundle_id, "deploy_mode": "script",
        "script_path": "install.sh", "template_id": platform["template_id"],
    }
    web_preflight = _preflight(client, auth, project_id, dict(common))
    assert "checks_missing" in {b["code"] for b in web_preflight["blockers"]}

    non_web_preflight = _preflight(client, auth, project_id, {**common, "non_web": True})
    assert "checks_missing" not in {b["code"] for b in non_web_preflight["blockers"]}, non_web_preflight["blockers"]
    assert non_web_preflight["endpoint_policy"] == "none" and non_web_preflight["endpoints"]["policy"] == "none"
    assert any("非 Web" in item["detail"] for item in non_web_preflight["checks"] if item["key"] == "endpoint")

    policy_only = _preflight(client, auth, project_id, {**common, "endpoint_policy": "none"})
    assert "checks_missing" not in {b["code"] for b in policy_only["blockers"]}


def test_preflight_all_set_artifacts_arch_and_unverified_facts(client, auth, project_id):
    platform = _seed_platform(project_id)
    snap_id = _seed_customer_snapshot(project_id, arch="x86_64")
    compose_id = _seed_artifact(project_id, "compose.yaml", "compose", {
        "status": "OK", "details": {"ports": ["web:8080:8080"]},
    }, content=b"compose")
    main_img = _seed_artifact(project_id, "main-amd64.tar", "docker-archive", {
        "status": "OK", "architecture": "x86_64", "architectures": ["x86_64"], "details": {"format": "docker-archive"},
    }, arch="x86_64", content=b"img-main")
    # 非主制品（tar 不在 ARCH_SPECIFIC_KINDS 中，但分析得到架构）也必须参与架构匹配
    helper_tar = _seed_artifact(project_id, "helper-arm64.tar", "tar", {
        "status": "OK", "architectures": ["aarch64"], "safety": {"safe_to_deploy": True},
    }, content=b"helper")
    bundle_id = _bundle_with_files(client, auth, project_id, [
        {"artifact_id": compose_id, "logical_path": "compose.yaml"},
        {"artifact_id": main_img, "logical_path": "main-amd64.tar"},
        {"artifact_id": helper_tar, "logical_path": "files/helper-arm64.tar"},
    ])
    data = _preflight(client, auth, project_id, {
        "snapshot_id": snap_id, "bundle_id": bundle_id, "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    assert data["ready"] is False
    arch_blockers = [b for b in data["blockers"] if b["code"] in {"arch_mismatch", "bundle_artifact_arch_mismatch"}]
    assert arch_blockers and any("helper-arm64.tar" in b["message"] for b in arch_blockers)

    # 次 docker-archive 架构不匹配也阻断（全集合而非只看主制品）
    arm_img = _seed_artifact(project_id, "extra-arm64.tar", "docker-archive", {
        "status": "OK", "architecture": "aarch64", "architectures": ["aarch64"], "details": {"format": "docker-archive"},
    }, arch="aarch64", content=b"img-extra")
    bundle2 = _bundle_with_files(client, auth, project_id, [
        {"artifact_id": compose_id, "logical_path": "compose.yaml"},
        {"artifact_id": main_img, "logical_path": "main-amd64.tar"},
        {"artifact_id": arm_img, "logical_path": "images/extra-arm64.tar"},
    ])
    data2 = _preflight(client, auth, project_id, {
        "snapshot_id": snap_id, "bundle_id": bundle2, "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    assert data2["ready"] is False
    assert any("images/extra-arm64.tar" in b["message"] for b in data2["blockers"] if b["code"] == "arch_mismatch")


def test_preflight_host_low_space_watermark_blocks(client, auth, project_id, monkeypatch):
    platform = _seed_platform(project_id)
    snap_id = _seed_customer_snapshot(project_id)
    compose_id = _seed_artifact(project_id, "compose.yaml", "compose", {
        "status": "OK", "details": {"ports": ["web:8080:8080"]},
    }, content=b"compose")
    img_id = _seed_artifact(project_id, "web.tar", "docker-archive", {
        "status": "OK", "architecture": "x86_64", "architectures": ["x86_64"], "details": {"format": "docker-archive"},
    }, arch="x86_64", content=b"img")
    bundle_id = _bundle_with_files(client, auth, project_id, [
        {"artifact_id": compose_id}, {"artifact_id": img_id},
    ])
    monkeypatch.setattr(
        planning.shutil, "disk_usage",
        lambda path: types.SimpleNamespace(total=100 * 1024**3, used=99 * 1024**3, free=1024**3),
    )
    data = _preflight(client, auth, project_id, {
        "snapshot_id": snap_id, "bundle_id": bundle_id, "deploy_mode": "docker_compose",
        "compose_file": "compose.yaml", "template_id": platform["template_id"],
    })
    assert data["ready"] is False
    storage_blockers = [b for b in data["blockers"] if b["code"] == "storage_low"]
    assert storage_blockers and storage_blockers[0]["detail"]["free_bytes"] == 1024**3
