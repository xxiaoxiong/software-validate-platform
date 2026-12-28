from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

from tests.upload_finalize_helper import complete_and_finalize, run_finalize_job

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_X86 = ROOT / "testdata" / "environment" / "customer-a-ubuntu2204.json"
FIXTURE_ARM = ROOT / "testdata" / "environment" / "customer-b-kylin-arm64.json"


def _docker_archive() -> bytes:
    buf = io.BytesIO()
    config = {
        "architecture": "amd64",
        "os": "linux",
        "created": "2026-12-01T00:00:00Z",
        "config": {
            "Env": ["PATH=/usr/local/bin:/usr/bin", "APP_SECRET=should-not-be-exported"],
            "Entrypoint": ["/app/server"],
            "ExposedPorts": {"8080/tcp": {}},
            "User": "app",
        },
    }
    manifest = [{"Config": "config.json", "RepoTags": ["demo/web:1.0"], "Layers": ["layer.tar"]}]
    files = {
        "manifest.json": json.dumps(manifest).encode(),
        "config.json": json.dumps(config).encode(),
        "layer.tar": b"",
    }
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _import_report(client, auth, project_id, path: Path, alias: str):
    return client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": (path.name, path.read_bytes(), "application/json")},
        data={"host_alias": alias},
        headers=auth,
    ).json()


def _setup_product(client, auth, project_id) -> dict:
    product = client.post(
        f"/api/v1/projects/{project_id}/products",
        json={"name": "演示 Web 产品", "description": "自动化测试"},
        headers=auth,
    ).json()
    version = client.post(
        f"/api/v1/projects/{project_id}/products/{product['id']}/versions",
        json={"version": "1.0.0"},
        headers=auth,
    ).json()
    return {"product": product, "version": version}


def _upload(client, auth, project_id, version_id: int, content: bytes, name: str, kind: str) -> dict:
    session = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": name, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        headers=auth,
    ).json()
    session_id = session["id"]
    chunk = session["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        resp = client.put(
            f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session_id}/chunks/{index}",
            content=content[offset : offset + chunk],
            headers={**auth, "Content-Type": "application/octet-stream"},
        )
        assert resp.status_code == 200, resp.text
    return complete_and_finalize(
        client, auth, project_id, session_id,
        {"kind": kind, "product_version_id": version_id, "deployment_mode": "docker"},
    )


def test_chunk_upload_checksum_and_download(client, auth, project_id):
    versions = _setup_product(client, auth, project_id)
    content = _docker_archive()
    artifact = _upload(
        client, auth, project_id, versions["version"]["id"], content, "demo-web-1.0.tar", "docker-archive"
    )
    assert artifact["sha256"] == hashlib.sha256(content).hexdigest()
    assert artifact["analysis"]["architecture"] == "x86_64"
    # 环境变量只保留键名，敏感值不得出现在分析结果里
    env_keys = artifact["analysis"]["details"]["image_config"]["env_keys"]
    assert "APP_SECRET" in env_keys
    assert "should-not-be-exported" not in json.dumps(artifact["analysis"])

    download = client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact['id']}/download", headers=auth
    )
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == artifact["sha256"]


def test_binary_with_nul_is_published_without_text_preview(client, auth, project_id):
    versions = _setup_product(client, auth, project_id)
    content = b"unrecognized binary\x00\x01\x02"
    artifact = _upload(client, auth, project_id, versions["version"]["id"], content, "opaque.bin", "binary")
    assert artifact["analysis"]["details"] == {"looks_text": False}
    download = client.get(f"/api/v1/projects/{project_id}/artifacts/{artifact['id']}/download", headers=auth)
    assert download.status_code == 200 and download.content == content


def test_checksum_mismatch_rejected(client, auth, project_id):
    content = b"hello artifact"
    session = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": "x.bin", "size_bytes": len(content), "sha256": "0" * 64},
        headers=auth,
    ).json()
    client.put(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session['id']}/chunks/0",
        content=content,
        headers={**auth, "Content-Type": "application/octet-stream"},
    )
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "binary"},
        headers=auth,
    )
    assert resp.status_code == 202, resp.text
    run_finalize_job(resp.json()["finalize_job_id"])
    status = client.get(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session['id']}", headers=auth
    ).json()
    assert status["state"] == "ABORTED"
    assert status["error"]["error_code"] == "CHECKSUM_MISMATCH"
    assert status["artifact"] is None and status["artifact_id"] is None


def _create_contract(client, auth, project_id, version_id, rules):
    resp = client.post(
        f"/api/v1/projects/{project_id}/product-versions/{version_id}/contracts",
        json={"rules": rules},
        headers=auth,
    )
    assert resp.status_code == 201, resp.text
    contract = resp.json()
    published = client.post(
        f"/api/v1/projects/{project_id}/contracts/{contract['id']}/publish", headers=auth
    )
    assert published.status_code == 200
    assert published.json()["state"] == "published"
    return published.json()


RULES = [
    {
        "id": "R-GLIBC",
        "title": "glibc 最低版本",
        "fact_key": "lib.glibc",
        "operator": "version_gte",
        "expected": "2.31",
        "scheme": "deb",
        "severity": "blocker",
        "fidelity": "EXACT",
        "remediation": "升级目标系统或提供兼容构建",
    },
    {
        "id": "R-AVX2",
        "title": "CPU 需具备 AVX2",
        "fact_key": "cpu.flags",
        "operator": "contains_all",
        "expected": ["avx2", "fma"],
        "severity": "warn",
        "fidelity": "EXACT",
    },
    {
        "id": "R-CGROUP",
        "title": "cgroup v2",
        "fact_key": "os.cgroup_mode",
        "operator": "eq",
        "expected": "v2",
        "severity": "warn",
        "fidelity": "EXACT",
    },
]


def test_compatibility_pass_and_arm64_block(client, auth, project_id):
    versions = _setup_product(client, auth, project_id)
    artifact = _upload(
        client, auth, project_id, versions["version"]["id"], _docker_archive(), "demo-web-1.0.tar", "docker-archive"
    )
    contract = _create_contract(client, auth, project_id, versions["version"]["id"], RULES)

    snap_x86 = _import_report(client, auth, project_id, FIXTURE_X86, "compat-x86")
    run = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap_x86["id"],
            "contract_version_id": contract["id"],
            "product_version_id": versions["version"]["id"],
            "artifact_id": artifact["id"],
        },
        headers=auth,
    )
    assert run.status_code == 201, run.text
    data = run.json()
    assert data["summary"]["conclusion"] == "PASS", data["summary"]
    results = {i["rule_id"]: i["result"] for i in data["items"]}
    assert results["R-GLIBC"] == "PASS"
    assert results["BUILTIN-ARCH"] == "PASS"

    snap_arm = _import_report(client, auth, project_id, FIXTURE_ARM, "compat-arm")
    blocked_run = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap_arm["id"],
            "contract_version_id": contract["id"],
            "product_version_id": versions["version"]["id"],
            "artifact_id": artifact["id"],
        },
        headers=auth,
    ).json()
    assert blocked_run["summary"]["conclusion"] == "BLOCKED"
    results = {i["rule_id"]: i["result"] for i in blocked_run["items"]}
    assert results["BUILTIN-ARCH"] == "FAIL"
    assert results["R-GLIBC"] == "FAIL"

    # 硬性阻断时不得生成复现计划
    plan = client.post(
        f"/api/v1/projects/{project_id}/reproduction-plans",
        json={"run_id": blocked_run["id"]},
        headers=auth,
    )
    assert plan.status_code == 409
    assert plan.json()["error_code"] == "BLOCKED_BY_PRECHECK"

    # 相同输入与规则版本必须产出可重复结果
    rerun = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap_x86["id"],
            "contract_version_id": contract["id"],
            "product_version_id": versions["version"]["id"],
            "artifact_id": artifact["id"],
        },
        headers=auth,
    ).json()
    assert rerun["summary"]["counts"] == data["summary"]["counts"]

    # 已发布契约不可原位修改
    update = client.put(
        f"/api/v1/projects/{project_id}/contracts/{contract['id']}",
        json={"rules": RULES},
        headers=auth,
    )
    assert update.status_code == 409


def test_plan_uses_real_node_capabilities(client, auth, project_id):
    """复现计划必须依据节点 /v1/capabilities 的真实允许清单，而不是静态假设。"""
    from app.db import SessionLocal
    from app.models import ExecutionNode, OSImage

    versions = _setup_product(client, auth, project_id)
    artifact = _upload(
        client, auth, project_id, versions["version"]["id"], _docker_archive(), "demo-web-1.0.tar", "docker-archive"
    )
    contract = _create_contract(client, auth, project_id, versions["version"]["id"], RULES)
    snap = _import_report(client, auth, project_id, FIXTURE_X86, "plan-caps")
    run = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap["id"],
            "contract_version_id": contract["id"],
            "product_version_id": versions["version"]["id"],
            "artifact_id": artifact["id"],
        },
        headers=auth,
    ).json()
    assert run["summary"]["conclusion"] == "PASS", run["summary"]

    image_name = "ubuntu-22.04-server-cloudimg-amd64.img"
    with SessionLocal() as session:
        node = ExecutionNode(
            name="test-node-plan",
            kind="host-agent",
            endpoint="unix:///run/vvp/agent.sock",
            arch="amd64",
            status="ONLINE",
            enabled=True,
            capabilities={
                "arch": "amd64",
                "kvm": True,
                "libvirt": True,
                "tcg_arches": ["amd64", "arm64"],
                "allowed_cpu_baselines": ["x86-64-v2", "x86-64-v3"],
                "allowed_cpu_models": ["qemu64", "Skylake-Server"],
                "allowed_images": [image_name],
                "max_domains": 6,
                "capabilities_synced_at": "2026-12-14T00:00:00+00:00",
            },
        )
        session.add(node)
        image = OSImage(
            project_id=project_id,
            name="Ubuntu 22.04 amd64",
            arch="x86_64",
            os_version="22.04",
            path=f"/var/lib/libvirt/images/{image_name}",
            verified=True,
        )
        session.add(image)
        session.commit()
        node_id = node.id

    def create_plan():
        resp = client.post(
            f"/api/v1/projects/{project_id}/reproduction-plans",
            json={"run_id": run["id"]},
            headers=auth,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    # 1) 节点支持 v3 且镜像已登记：精确复现，无阻断
    plan = create_plan()
    assert plan["plan"]["cpu"]["baseline_required"] == "x86-64-v3"
    assert plan["plan"]["cpu"]["baseline_selected"] == "x86-64-v3"
    assert plan["plan"]["cpu"]["baseline_exact"] is True
    assert plan["plan"]["image"]["registered_on_node"] is True
    assert plan["plan"]["blocking_reasons"] == []
    assert plan["state"] == "DRAFT"
    assert plan["plan"]["capacity"]["max_domains"] == 6

    # 2) 节点只允许 v2：降级复现并显式阻断精确结论
    with SessionLocal() as session:
        node = session.get(ExecutionNode, node_id)
        caps = dict(node.capabilities or {})
        caps["allowed_cpu_baselines"] = ["x86-64-v2"]
        node.capabilities = caps
        session.commit()
    plan = create_plan()
    assert plan["plan"]["cpu"]["baseline_selected"] == "x86-64-v2"
    assert plan["plan"]["cpu"]["baseline_exact"] is False
    assert "CPU_BASELINE_NOT_REPRODUCIBLE:x86-64-v3" in plan["plan"]["blocking_reasons"]
    assert plan["state"] == "DRAFT_MANUAL_REVIEW"
    assert any(d["id"] == "CPU_BASELINE" and d["severity"] == "blocker" for d in plan["plan"]["deviations"])

    # 3) 镜像不在节点允许清单：阻断执行，不得声称可复现
    with SessionLocal() as session:
        node = session.get(ExecutionNode, node_id)
        caps = dict(node.capabilities or {})
        caps["allowed_cpu_baselines"] = ["x86-64-v2", "x86-64-v3"]
        caps["allowed_images"] = ["other-image.img"]
        node.capabilities = caps
        session.commit()
    plan = create_plan()
    assert plan["plan"]["image"]["registered_on_node"] is False
    assert "IMAGE_NOT_REGISTERED_ON_NODE" in plan["plan"]["blocking_reasons"]

    # 清理节点，避免影响其他用例
    with SessionLocal() as session:
        node = session.get(ExecutionNode, node_id)
        if node is not None:
            session.delete(node)
            session.commit()


def test_contract_requires_published_version(client, auth, project_id):
    versions = _setup_product(client, auth, project_id)
    draft = client.post(
        f"/api/v1/projects/{project_id}/product-versions/{versions['version']['id']}/contracts",
        json={"rules": RULES},
        headers=auth,
    ).json()
    snap = _import_report(client, auth, project_id, FIXTURE_X86, "draft-test")
    resp = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap["id"],
            "contract_version_id": draft["id"],
            "product_version_id": versions["version"]["id"],
        },
        headers=auth,
    )
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "CONTRACT_NOT_PUBLISHED"
