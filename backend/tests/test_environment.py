from __future__ import annotations

import json
from pathlib import Path

from app.config import get_settings

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "testdata" / "environment" / "customer-a-ubuntu2204.json"
FIXTURE_ARM = ROOT / "testdata" / "environment" / "customer-b-kylin-arm64.json"


def _import(client, auth, project_id, path: Path, host_alias: str | None = None):
    files = {"file": (path.name, path.read_bytes(), "application/json")}
    data = {"host_alias": host_alias} if host_alias else {}
    return client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files=files,
        data=data,
        headers=auth,
    )


def _fixture_with_id(report_id: str, *, base: Path = FIXTURE) -> bytes:
    report = json.loads(base.read_text(encoding="utf-8"))
    report["report_id"] = report_id
    return json.dumps(report).encode()


def _import_bytes(client, auth, project_id, content: bytes, name: str, alias: str | None = None):
    data = {"host_alias": alias} if alias else {}
    return client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": (name, content, "application/json")},
        data=data,
        headers=auth,
    )


def test_import_fixture_and_duplicate(client, auth, project_id):
    content = _fixture_with_id("rpt-env-basic-0001")
    resp = _import_bytes(client, auth, project_id, content, "basic.json")
    assert resp.status_code == 201, resp.text
    snapshot = resp.json()
    assert snapshot["duplicate"] is False
    assert snapshot["summary"]["fact_count"] > 40

    detail = client.get(
        f"/api/v1/projects/{project_id}/environment-snapshots/{snapshot['id']}", headers=auth
    ).json()
    keys = {f["fact_key"] for f in detail["facts"]}
    # 九类信息域都必须有事实
    for domain in ("cpu", "os", "lib", "container", "storage", "network", "security", "param", "external"):
        assert any(key.startswith(domain + ".") for key in keys), domain

    dup = _import_bytes(client, auth, project_id, content, "basic.json")
    assert dup.status_code in (200, 201)
    assert dup.json()["duplicate"] is True
    assert dup.json()["id"] == snapshot["id"]


def test_import_rejects_invalid_json(client, auth, project_id):
    resp = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": ("bad.json", b"{not-json", "application/json")},
        headers=auth,
    )
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "INVALID_JSON"


def test_import_rejects_sensitive_content(client, auth, project_id):
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["report_id"] = "rpt-sensitive-0001"
    report["facts"].append(
        {
            "fact_key": "external.leaked",
            "value": "-----BEGIN RSA PRIVATE KEY-----MIIE",
            "value_type": "string",
            "status": "COLLECTED",
        }
    )
    resp = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": ("sensitive.json", json.dumps(report).encode(), "application/json")},
        headers=auth,
    )
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "SENSITIVE_CONTENT"


def test_import_missing_archetype_fact_marks_unverified(client, auth, project_id):
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["report_id"] = "rpt-missing-arch-0001"
    report["facts"] = [f for f in report["facts"] if f["fact_key"] != "cpu.arch"]
    resp = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": ("missing.json", json.dumps(report).encode(), "application/json")},
        headers=auth,
    )
    assert resp.status_code == 201
    warnings = resp.json()["warnings"]
    assert any("cpu.arch" in w for w in warnings)


def test_snapshot_diff_reports_changes_and_unknowns(client, auth, project_id):
    base = _import_bytes(
        client, auth, project_id, _fixture_with_id("rpt-env-diff-base"), "diff-base.json", "diff-host"
    ).json()
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["report_id"] = "rpt-env-diff-target"
    report["collected_at"] = "2026-12-15T02:10:00Z"
    for fact in report["facts"]:
        if fact["fact_key"] == "lib.glibc":
            fact["value"] = "2.39"
        if fact["fact_key"] == "os.package_manager":
            fact["status"] = "NO_PERMISSION"
            fact["value"] = None
    target = client.post(
        f"/api/v1/projects/{project_id}/environment-reports/import",
        files={"file": ("new.json", json.dumps(report).encode(), "application/json")},
        data={"host_alias": "customer-a-web01"},
        headers=auth,
    ).json()

    diff = client.post(
        f"/api/v1/projects/{project_id}/environment-diffs",
        json={"base_snapshot_id": base["id"], "target_snapshot_id": target["id"]},
        headers=auth,
    )
    assert diff.status_code == 200
    data = diff.json()
    changed_keys = {c["fact_key"] for c in data["changed"]}
    assert "lib.glibc" in changed_keys
    assert data["summary"]["changed"] >= 1
    # 无权限不等于相同：必须进入 unknown
    assert any(u["fact_key"] == "os.package_manager" for u in data["unknown"])
    java = next(row for row in data["unknown"] if row["fact_key"] == "lib.runtime.java")
    assert java["base_status"] == java["target_status"] == "NOT_PRESENT"
    assert java["base_value"] is None and java["value"] is None
    assert java["base_evidence"]["status"] == "NOT_PRESENT"
    architecture = next(row for row in data["unchanged_critical"] if row["fact_key"] == "cpu.arch")
    assert architecture["critical"] and architecture["base_value"] == architecture["value"] == "x86_64"


def test_snapshot_facts_domain_filter_and_permission_status(client, auth, project_id):
    snapshot = client.get(f"/api/v1/projects/{project_id}/environment-snapshots", headers=auth).json()["items"][0]
    resp = client.get(
        f"/api/v1/projects/{project_id}/environment-snapshots/{snapshot['id']}",
        params={"domain": "container"},
        headers=auth,
    )
    facts = resp.json()["facts"]
    assert facts and all(f["fact_key"].startswith("container.") for f in facts)
    java = client.get(
        f"/api/v1/projects/{project_id}/environment-snapshots/{snapshot['id']}",
        params={"domain": "lib", "status": "NOT_PRESENT"},
        headers=auth,
    ).json()["facts"]
    assert any(f["fact_key"] == "lib.runtime.java" for f in java)


def test_unbuilt_collectors_have_no_download(client, auth, project_id, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "runtime_assets_dir", str(tmp_path))
    path = f"/api/v1/projects/{project_id}/collectors"
    response = client.get(path, headers=auth)
    assert response.status_code == 200
    assert [(row["architecture"], row["available"]) for row in response.json()] == [("amd64", False), ("arm64", False)]
    for row in response.json():
        download = client.get(f"{path}/{row['architecture']}/download", params={"sha256": "0" * 64}, headers=auth)
        assert download.status_code == 404 and download.json()["error_code"] == "COLLECTOR_UNAVAILABLE"
