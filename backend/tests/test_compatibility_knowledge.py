"""P3-08 组合规则（版本化知识库）测试。

覆盖：Docker/内核、cgroup、存储驱动缺失、overlay2 后端文件系统、外部 API 可达性，
以及“缺失事实不得默认通过”与知识库版本记录。
"""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_X86 = ROOT / "testdata" / "environment" / "customer-a-ubuntu2204.json"


def _docker_archive() -> bytes:
    buf = io.BytesIO()
    config = {"architecture": "amd64", "os": "linux", "created": "2026-12-01T00:00:00Z", "config": {"Entrypoint": ["/app/server"]}}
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


def _setup_artifact(client, auth, project_id) -> dict:
    product = client.post(f"/api/v1/projects/{project_id}/products", json={"name": "知识库规则产品"}, headers=auth).json()
    version = client.post(
        f"/api/v1/projects/{project_id}/products/{product['id']}/versions",
        json={"version": "1.0.0"},
        headers=auth,
    ).json()
    content = _docker_archive()
    session = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": "kb-web-1.0.tar", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        headers=auth,
    ).json()
    resp = client.put(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session['id']}/chunks/0",
        content=content,
        headers={**auth, "Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 200, resp.text
    artifact = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session['id']}/complete",
        json={"kind": "docker-archive", "product_version_id": version["id"], "deployment_mode": "docker"},
        headers=auth,
    )
    assert artifact.status_code == 201, artifact.text
    contract = client.post(
        f"/api/v1/projects/{project_id}/product-versions/{version['id']}/contracts",
        json={"rules": [{"id": "KB-OS", "fact_key": "os.id", "operator": "eq", "expected": "ubuntu", "severity": "warn"}]},
        headers=auth,
    ).json()
    published = client.post(f"/api/v1/projects/{project_id}/contracts/{contract['id']}/publish", headers=auth)
    assert published.status_code == 200, published.text
    return {"version": version, "artifact": artifact.json(), "contract": published.json()}


def _run(client, auth, project_id, bundle: dict, report_path: Path) -> dict:
    artifact = bundle["artifact"]
    version = bundle["version"]
    snap = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": (report_path.name, report_path.read_bytes(), "application/json")},
        data={"host_alias": report_path.stem},
        headers=auth,
    )
    assert snap.status_code in {200, 201}, snap.text
    run = client.post(
        f"/api/v1/projects/{project_id}/compatibility-runs",
        json={
            "snapshot_id": snap.json()["id"],
            "contract_version_id": bundle["contract"]["id"],
            "product_version_id": version["id"],
            "artifact_id": artifact["id"],
        },
        headers=auth,
    )
    assert run.status_code == 201, run.text
    return run.json()


def _facts(report: dict) -> dict[str, dict]:
    return {fact["fact_key"]: fact for fact in report["facts"]}


def test_knowledge_rules_pass_and_versioned(client, auth, project_id, tmp_path):
    bundle = _setup_artifact(client, auth, project_id)
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    _facts(report)["os.kernel_release"]["value"] = "5.15.0-91-generic"
    path = tmp_path / "kb-pass.json"
    report["report_id"] = f"{report['report_id'][:60]}-kbpass"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data = _run(client, auth, project_id, bundle, path)
    results = {item["rule_id"]: item["result"] for item in data["items"]}
    assert data["summary"]["knowledge_version"] == "1.0"
    assert results["KB-DOCKER-KERNEL"] == "PASS"
    assert results["KB-DOCKER-CGROUP"] == "PASS"
    assert results["KB-DOCKER-STORAGE-DRIVER"] == "PASS"
    assert results["KB-DOCKER-BACKING-FS"] == "PASS"
    assert results["KB-EXTERNAL-API"] == "NOT_APPLICABLE"
    assert data["summary"]["conclusion"] == "PASS"
    kb_item = next(item for item in data["items"] if item["rule_id"] == "KB-DOCKER-KERNEL")
    assert kb_item["evidence"]["kb_version"] == "1.0"
    assert kb_item["evidence"]["rule_source"] == "knowledge"


def test_knowledge_kernel_lower_bound_blocks(client, auth, project_id, tmp_path):
    bundle = _setup_artifact(client, auth, project_id)
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    _facts(report)["os.kernel_release"]["value"] = "3.2.0-1-generic"
    report["report_id"] = f"{report['report_id'][:60]}-kbkernel"
    path = tmp_path / "kb-kernel.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data = _run(client, auth, project_id, bundle, path)
    results = {item["rule_id"]: item["result"] for item in data["items"]}
    assert results["KB-DOCKER-KERNEL"] == "FAIL"
    assert data["summary"]["conclusion"] == "BLOCKED"


def test_knowledge_missing_fact_is_unverified(client, auth, project_id, tmp_path):
    bundle = _setup_artifact(client, auth, project_id)
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    report["facts"] = [fact for fact in report["facts"] if fact["fact_key"] != "os.kernel_release"]
    report["report_id"] = f"{report['report_id'][:60]}-kbmissing"
    path = tmp_path / "kb-missing.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data = _run(client, auth, project_id, bundle, path)
    results = {item["rule_id"]: item["result"] for item in data["items"]}
    assert results["KB-DOCKER-KERNEL"] == "UNVERIFIED"
    assert data["summary"]["conclusion"] == "UNVERIFIED"


def test_knowledge_storage_driver_missing_not_applicable(client, auth, project_id, tmp_path):
    bundle = _setup_artifact(client, auth, project_id)
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    report["facts"] = [fact for fact in report["facts"] if fact["fact_key"] != "container.docker.storage_driver"]
    report["report_id"] = f"{report['report_id'][:60]}-kbnodriver"
    path = tmp_path / "kb-no-driver.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data = _run(client, auth, project_id, bundle, path)
    results = {item["rule_id"]: item["result"] for item in data["items"]}
    assert results["KB-DOCKER-STORAGE-DRIVER"] == "NOT_APPLICABLE"
    assert data["summary"]["conclusion"] == "PASS"

    # 事实存在但状态为 NOT_PRESENT（未安装 Docker）时同样不得判通过
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    driver = _facts(report)["container.docker.storage_driver"]
    driver["value"] = None
    driver["status"] = "NOT_PRESENT"
    report["report_id"] = f"{report['report_id'][:60]}-kbnodriver2"
    path2 = tmp_path / "kb-no-driver-2.json"
    path2.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data2 = _run(client, auth, project_id, bundle, path2)
    results2 = {item["rule_id"]: item["result"] for item in data2["items"]}
    assert results2["KB-DOCKER-STORAGE-DRIVER"] == "NOT_APPLICABLE"


def test_knowledge_external_api_unreachable_is_risk(client, auth, project_id, tmp_path):
    bundle = _setup_artifact(client, auth, project_id)
    report = json.loads(FIXTURE_X86.read_text(encoding="utf-8"))
    report["facts"].append(
        {
            "fact_key": "external.partner_api",
            "scope": "external",
            "value": {"url": "https://api.partner.example/v1"},
            "value_type": "object",
            "status": "COLLECTED",
            "source": "declared",
        }
    )
    report["facts"].append(
        {
            "fact_key": "network.connectivity.api.partner.example:443",
            "scope": "host",
            "value": {"reachable": False, "latency_ms": 0},
            "value_type": "object",
            "status": "COLLECTED",
            "source": "probe",
        }
    )
    report["report_id"] = f"{report['report_id'][:60]}-kbexternal"
    path = tmp_path / "kb-external.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    data = _run(client, auth, project_id, bundle, path)
    results = {item["rule_id"]: item["result"] for item in data["items"]}
    assert results["KB-EXTERNAL-API"] == "FAIL"
    assert data["summary"]["conclusion"] == "PASS_WITH_RISK"
