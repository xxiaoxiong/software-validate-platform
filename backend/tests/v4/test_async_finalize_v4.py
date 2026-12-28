from __future__ import annotations

import datetime as dt
import hashlib
import time

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.models import Artifact, AuditLog, Job, UploadSession, User, utcnow
from app.product.finalize import finalize_upload, handle_artifact_finalize, recover_stalled_finalizations
from app.storage.local import storage
from tests.upload_finalize_helper import complete_and_finalize, run_finalize_job


def _create_session_with_chunks(client, auth, project_id: int, filename: str, content: bytes, sha256: str | None = None) -> dict:
    digest = sha256 if sha256 is not None else hashlib.sha256(content).hexdigest()
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": filename, "size_bytes": len(content), "sha256": digest},
        headers=auth,
    )
    assert resp.status_code == 201, resp.text
    sess = resp.json()
    chunk = sess["chunk_size"]
    for index, offset in enumerate(range(0, len(content), chunk)):
        part = client.put(
            f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sess['id']}/chunks/{index}",
            content=content[offset:offset + chunk],
            headers={**auth, "Content-Type": "application/octet-stream"},
        )
        assert part.status_code == 200, part.text
    return sess


def _audit_count(action: str, *, object_id=None, upload_id: str | None = None) -> int:
    with SessionLocal() as session:
        stmt = select(func.count(AuditLog.id)).where(AuditLog.action == action)
        if object_id is not None:
            stmt = stmt.where(AuditLog.object_id == str(object_id))
        if upload_id is not None:
            stmt = stmt.where(AuditLog.detail["upload_id"].as_string() == upload_id)
        return int(session.scalar(stmt) or 0)


def _admin_id() -> int:
    with SessionLocal() as session:
        return session.scalar(select(User.id).where(User.username == "admin"))


def test_complete_returns_202_without_hash_or_analyze_and_idempotent(client, auth, project_id, monkeypatch):
    content = b"#!/bin/sh\necho vvp-v4-async-finalize\n" * 2048
    sess = _create_session_with_chunks(client, auth, project_id, f"async-agent-{int(time.time()*1000)}.sh", content)
    sid = sess["id"]
    expected_sha = hashlib.sha256(content).hexdigest()
    url = f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}"

    def _forbid(*args, **kwargs):
        raise AssertionError("complete 请求内禁止同步执行 hash/analyze")

    with monkeypatch.context() as m:
        m.setattr("app.product.finalize.analyze_file", _forbid)
        m.setattr("app.api.products.analyze_file", _forbid)
        m.setattr(storage, "hash_file", _forbid)
        t0 = time.perf_counter()
        r1 = client.post(f"{url}/complete", json={"kind": "script"}, headers=auth)
        elapsed = time.perf_counter() - t0
        assert r1.status_code == 202, r1.text
        assert elapsed < 0.2, f"complete 耗时过长: {elapsed:.3f}s"
        body1 = r1.json()
        assert body1["state"] == "FINALIZING" and body1["finalize_job_id"] and body1["upload_id"] == sid
        job_id = body1["finalize_job_id"]
        for key in ("upload", "hash", "verify", "analysis"):
            assert key in body1["phases"]

        r2 = client.post(f"{url}/complete", json={}, headers=auth)
        assert r2.status_code == 202, r2.text
        assert r2.json()["finalize_job_id"] == job_id and r2.json()["duplicate"] is True

    with SessionLocal() as session:
        upload = session.get(UploadSession, sid)
        assert upload.state == "FINALIZING"
        assert session.scalar(select(func.count(Artifact.id)).where(Artifact.sha256 == expected_sha)) == 0
        assert session.scalar(
            select(func.count(Job.id)).where(Job.payload["upload_id"].as_string() == sid, Job.type == "artifact.finalize")
        ) == 1
    assert _audit_count("artifact.upload_finalizing", object_id=sid) == 1
    assert _audit_count("artifact.upload_complete", upload_id=sid) == 0

    run_finalize_job(job_id)
    with SessionLocal() as session:
        assert session.get(Job, job_id).status == "SUCCEEDED"
    status = client.get(url, headers=auth).json()
    assert status["state"] == "COMPLETED" and status["artifact_id"] and status["artifact"]
    assert status["error"] == {} and status["sha256_actual"] == expected_sha
    assert status["artifact"]["sha256"] == expected_sha and status["artifact"]["state"] == "READY"
    assert status["artifact"]["kind"] == "script"
    for key in ("hash", "verify", "analysis"):
        assert status["phases"][key]["status"] == "SUCCEEDED", status["phases"]
    artifact_id = status["artifact"]["id"]
    with SessionLocal() as session:
        upload = session.get(UploadSession, sid)
        art_row = session.get(Artifact, artifact_id)
        final_path = storage.object_path(art_row.storage_path)
        assert final_path.is_file() and final_path.read_bytes() == content
        assert upload.temp_path == ""
        assert not storage.object_path(f"uploads/{sid}.part").exists()
        assert session.scalar(select(func.count(Artifact.id)).where(Artifact.sha256 == expected_sha)) == 1
    assert _audit_count("artifact.upload_complete", upload_id=sid) == 1

    again = client.post(f"{url}/complete", json={}, headers=auth)
    assert again.status_code == 200, again.text
    assert again.json()["state"] == "READY" and again.json()["upload_state"] == "COMPLETED"
    assert again.json()["artifact_id"] == artifact_id and again.json()["id"] == artifact_id
    third = client.post(f"{url}/complete", json={}, headers=auth)
    assert third.status_code == 200
    assert _audit_count("artifact.upload_complete", upload_id=sid) == 1
    with SessionLocal() as session:
        assert session.scalar(select(func.count(Artifact.id)).where(Artifact.sha256 == expected_sha)) == 1


def test_checksum_mismatch_aborts_cleans_and_stale_generation_skips(client, auth, project_id):
    content = b"payload-with-checksum-mismatch" * 100
    sess = _create_session_with_chunks(client, auth, project_id, "bad-hash.bin", content, sha256="0" * 64)
    sid = sess["id"]
    actual_sha = hashlib.sha256(content).hexdigest()
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}/complete",
        json={"kind": "binary"}, headers=auth,
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["finalize_job_id"]
    generation = resp.json()["generation"]

    run_finalize_job(job_id)
    with SessionLocal() as session:
        job = session.get(Job, job_id)
        assert job.status == "FAILED" and job.error.get("error_code") == "CHECKSUM_MISMATCH"

    status = client.get(f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}", headers=auth).json()
    assert status["state"] == "ABORTED"
    assert status["error"]["error_code"] == "CHECKSUM_MISMATCH"
    assert status["artifact"] is None and status["artifact_id"] is None
    assert status["sha256_actual"] == actual_sha
    assert status["phases"]["hash"]["status"] == "SUCCEEDED" and status["phases"]["verify"]["status"] == "FAILED"

    with SessionLocal() as session:
        upload = session.get(UploadSession, sid)
        assert upload.temp_path == ""
        assert upload.state == "ABORTED"
        assert not storage.object_path(f"uploads/{sid}.part").exists()
        assert session.scalar(select(func.count(Artifact.id)).where(Artifact.sha256 == actual_sha)) == 0
    assert _audit_count("artifact.upload_complete", upload_id=sid) == 0
    with SessionLocal() as session:
        failed_audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "artifact.finalize_failed", AuditLog.object_id == sid)
        ).all()
        assert failed_audits and any(a.detail.get("error_code") == "CHECKSUM_MISMATCH" for a in failed_audits)
        assert all("content" not in a.detail for a in failed_audits)

    stale = finalize_upload(sid, generation + 10, None)
    assert stale["skipped"] is True and stale["reason"] == "stale_generation"
    with pytest.raises(ApiError) as exc_info:
        handle_artifact_finalize({"upload_id": sid, "generation": generation}, None)
    assert exc_info.value.error_code == "CHECKSUM_MISMATCH" and exc_info.value.status_code == 422
    with SessionLocal() as session:
        assert session.get(UploadSession, sid).state == "ABORTED"


def test_transient_failure_retries_without_reupload(client, auth, project_id, monkeypatch):
    from app.product.analysis import analyze_file as real_analyze

    content = b"#!/bin/sh\necho retry-ok\n" * 512
    sess = _create_session_with_chunks(client, auth, project_id, "retry-script.sh", content)
    sid = sess["id"]
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}/complete",
        json={"kind": "script"}, headers=auth,
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["finalize_job_id"]
    calls = {"n": 0}

    def flaky(path, kind, filename):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated transient analyzer failure")
        return real_analyze(path, kind, filename)

    monkeypatch.setattr("app.product.finalize.analyze_file", flaky)
    run_finalize_job(job_id)
    assert calls["n"] >= 2
    with SessionLocal() as session:
        assert session.get(Job, job_id).status == "SUCCEEDED"
        upload = session.get(UploadSession, sid)
        assert upload.received_chunks
    status = client.get(f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}", headers=auth).json()
    assert status["state"] == "COMPLETED" and status["artifact"]["sha256"] == hashlib.sha256(content).hexdigest()
    assert status["received_chunks"]


def test_failed_state_can_retry_via_complete(client, auth, project_id):
    content = b"retry-from-failed-state" * 64
    sess = _create_session_with_chunks(client, auth, project_id, "retry-failed.bin", content)
    sid = sess["id"]
    with SessionLocal() as session:
        upload = session.get(UploadSession, sid)
        upload.state = "FAILED"
        upload.finalize_error = {"error_code": "UPLOAD_DATA_LOST", "message": "transient io"}
        upload.phases = {"request": {"kind": "binary", "name": upload.filename}}
        session.commit()
    artifact = complete_and_finalize(client, auth, project_id, sid, {"kind": "binary"})
    assert artifact["sha256"] == hashlib.sha256(content).hexdigest()
    assert artifact["state"] == "READY"


def test_stalled_recovery_and_active_lease_protection(client, auth, project_id, monkeypatch):
    monkeypatch.setattr(get_settings(), "chunk_size", 65536)
    content = b"A" * 65536 + b"B" * 2048
    sess = _create_session_with_chunks(client, auth, project_id, "recover.bin", content)
    sid = sess["id"]
    assert sess["size_bytes"] > 65536
    url = f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}"
    r1 = client.post(f"{url}/complete", json={"kind": "binary"}, headers=auth)
    assert r1.status_code == 202, r1.text
    first_job_id = r1.json()["finalize_job_id"]

    with SessionLocal() as session:
        job = session.get(Job, first_job_id)
        job.status = "FAILED"
        job.lease_expires_at = None
        job.error = {"error_code": "LEASE_LOST", "message": "worker crashed before finish"}
        upload = session.get(UploadSession, sid)
        upload.updated_at = utcnow() - dt.timedelta(minutes=5)
        session.commit()

    status = client.get(url, headers=auth).json()
    assert status["state"] == "FAILED" and status["error"].get("error_code") == "LEASE_LOST"

    with SessionLocal() as session:
        recovered = recover_stalled_finalizations(session)
        assert recovered >= 1
        upload = session.get(UploadSession, sid)
        new_job_id = upload.finalize_job_id
        assert new_job_id != first_job_id and upload.finalization_generation == 2
        assert upload.state == "FINALIZING" and upload.received_chunks == [0, 1]
        assert storage.object_path(upload.temp_path).is_file()
        assert session.get(Job, new_job_id).status == "QUEUED"

    run_finalize_job(new_job_id)
    completed = client.get(url, headers=auth).json()
    assert completed["state"] == "COMPLETED" and completed["received_chunks"] == [0, 1]
    assert completed["artifact"]["sha256"] == hashlib.sha256(content).hexdigest()

    # 有未过期活动租约的 Job 绝不重复入队
    sess2 = _create_session_with_chunks(client, auth, project_id, "lease-held.bin", b"lease-held-data")
    sid2 = sess2["id"]
    r2 = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid2}/complete", json={}, headers=auth
    )
    job2_id = r2.json()["finalize_job_id"]
    with SessionLocal() as session:
        job2 = session.get(Job, job2_id)
        job2.status = "RUNNING"
        job2.lease_expires_at = utcnow() + dt.timedelta(minutes=10)
        u2 = session.get(UploadSession, sid2)
        u2.updated_at = utcnow() - dt.timedelta(hours=1)
        session.commit()
        recover_stalled_finalizations(session, force=True)
        u2_after = session.get(UploadSession, sid2)
        assert u2_after.finalize_job_id == job2_id and u2_after.finalization_generation == 1
        session.get(Job, job2_id).status = "CANCELLED"
        u2_after.state = "ABORTED"
        session.commit()


def test_abort_finalizing_cancels_job_and_invalidates_further_complete(client, auth, project_id):
    sess = _create_session_with_chunks(client, auth, project_id, "abort-fin.bin", b"abort-me")
    sid = sess["id"]
    url = f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sid}"
    r = client.post(f"{url}/complete", json={}, headers=auth)
    assert r.status_code == 202
    job_id = r.json()["finalize_job_id"]
    d = client.delete(url, headers=auth)
    assert d.status_code == 204
    with SessionLocal() as session:
        assert session.get(UploadSession, sid).state == "ABORTED"
        assert session.get(Job, job_id).status in {"CANCELLED", "CANCEL_REQUESTED"}
        assert not storage.object_path(f"uploads/{sid}.part").exists()
    again = client.post(f"{url}/complete", json={}, headers=auth)
    assert again.status_code == 409 and again.json()["error_code"] == "INVALID_STATE"


def test_incomplete_and_cross_project_version_rejected_before_enqueue(client, auth, project_id, monkeypatch):
    monkeypatch.setattr(get_settings(), "chunk_size", 16)
    content = b"0123456789abcdef" * 3
    # 手动创建 48 字节会话并仅上传第 0 分片
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions",
        json={"filename": "partial.bin", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()},
        headers=auth,
    ).json()
    client.put(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{resp['id']}/chunks/0",
        content=content[:16], headers={**auth, "Content-Type": "application/octet-stream"},
    )
    url = f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{resp['id']}"
    incomplete = client.post(f"{url}/complete", json={}, headers=auth)
    assert incomplete.status_code == 409 and incomplete.json()["error_code"] == "INCOMPLETE_UPLOAD"
    with SessionLocal() as session:
        u = session.get(UploadSession, resp["id"])
        assert u.state == "UPLOADING" and u.finalize_job_id is None

    bad_kind = client.post(f"{url}/complete", json={"kind": "not-a-kind"}, headers=auth)
    assert bad_kind.status_code == 400

    other_project = client.post(
        "/api/v1/projects", json={"key": f"p03-other-{int(time.time()*1000000)}", "name": "P0-3 跨项目隔离"}, headers=auth
    ).json()
    prod = client.post(f"/api/v1/projects/{other_project['id']}/products", json={"name": "跨项目产品"}, headers=auth).json()
    ver = client.post(
        f"/api/v1/projects/{other_project['id']}/products/{prod['id']}/versions", json={"version": "1.0"}, headers=auth
    ).json()
    cross = client.post(f"{url}/complete", json={"product_version_id": ver["id"]}, headers=auth)
    assert cross.status_code == 404
    with SessionLocal() as session:
        assert session.get(UploadSession, resp["id"]).finalize_job_id is None


def test_completed_artifact_can_be_deleted_without_fk_error(client, auth, project_id):
    content = b"delete-after-async" * 32
    sess = _create_session_with_chunks(client, auth, project_id, "deletable.bin", content)
    art = complete_and_finalize(client, auth, project_id, sess["id"], {"kind": "binary"})
    deleted = client.delete(f"/api/v1/projects/{project_id}/artifacts/{art['id']}", headers=auth)
    assert deleted.status_code == 200, deleted.text
    status = client.get(f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{sess['id']}", headers=auth).json()
    assert status["state"] == "COMPLETED" and status["artifact"] is None
