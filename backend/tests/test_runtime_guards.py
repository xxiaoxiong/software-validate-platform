"""Regression tests for cross-environment deployment safeguards."""
import datetime as dt

import paramiko
import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal
from app.errors import ApiError
from app.jobs.queue import claim_next, enqueue, finish, recover_expired_leases, start_running
from app.models import Job, JobAttempt, Sandbox
from app.sandbox.guest import generate_keypair, pin_host_key
from app.storage.local import storage


def test_production_requires_distinct_credentials():
    with pytest.raises(RuntimeError, match="32"):
        Settings(env="prod", jwt_secret="short").validated_secret()
    with pytest.raises(RuntimeError, match="数据库"):
        Settings(env="prod", jwt_secret="z"*40, database_url="postgresql+psycopg://vvp:vvp@localhost/vvp").validated_secret()


def test_tcg_digest_requires_explicit_permission():
    import hashlib
    approved = hashlib.sha256(b"approved").hexdigest()
    with pytest.raises(ApiError):
        Settings(tcg_trusted_sha256="").require_tcg_trust(approved)
    config = Settings(tcg_trusted_sha256=approved)
    config.require_tcg_trust(approved)
    with pytest.raises(ApiError):
        config.require_tcg_trust(approved[:32])


def test_instance_host_key_required_and_pinned():
    with paramiko.SSHClient() as ssh:
        with pytest.raises(ApiError):
            pin_host_key(ssh, "node", 22001, "")
        rel, public = generate_keypair(900001)
        try:
            pin_host_key(ssh, "node", 22001, public)
            keys = ssh.get_host_keys()
            assert keys.lookup("[node]:22001")["ssh-ed25519"].get_base64() == public.split()[1]
            assert keys.lookup("[other]:22001") is None
        finally:
            storage.object_path(rel).unlink()


def test_unverified_image_needs_verification_evidence(client, auth, project_id):
    path = f"/api/v1/projects/{project_id}/os-images"
    row = client.post(path, headers=auth, json={
        "name": "missing-proof", "arch": "x86_64", "source": "local", "license": "test",
        "path": "not-deployed.img", "sha256": "d"*64,
    }).json()
    verify = f"{path}/{row['id']}/verify"
    for proof in ({}, {"evidence_ref": "incomplete", "checks": {"boot": True, "collector": True}}):
        assert client.post(verify, json=proof, headers=auth).status_code == 422
    assert not next(x for x in client.get(path, headers=auth).json() if x["id"] == row["id"])["verified"]


@pytest.mark.parametrize("sandbox_state", [None, "CREATING", "RUNNING", "DELETED"])
def test_expired_mutating_lease_never_replayed(project_id, sandbox_state):
    with SessionLocal() as db:
        for existing in db.scalars(select(Job).where(Job.status == "QUEUED")):
            existing.status = "CANCELLED"
        sandbox = None
        if sandbox_state:
            sandbox = Sandbox(project_id=project_id, name="interrupted-creation", state=sandbox_state,
                              cleanup_status="DONE" if sandbox_state == "DELETED" else "NONE")
            db.add(sandbox)
            db.flush()
        job, _ = enqueue(db, project_id=project_id, type="sandbox.create",
                         payload={"sandbox_id": sandbox.id} if sandbox else {},
                         idempotency_key=f"test-lease-fencing-{sandbox_state}")
        db.commit()
        active = claim_next(db, "worker-before")
        assert active.id == job.id
        token = active.fencing_token
        assert start_running(db, active, token)
        active.lease_expires_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
        db.commit()
        assert recover_expired_leases(db) > 0
        assert not finish(db, active, fencing_token=token, status="SUCCEEDED")
        db.refresh(active)
        assert active.fencing_token > token
        assert active.status == "NEEDS_MANUAL_RECOVERY"
        assert db.scalar(select(JobAttempt).where(JobAttempt.job_id == active.id)).status == "LEASE_EXPIRED"
        assert claim_next(db, "worker-after") is None
        if sandbox:
            db.refresh(sandbox)
            if sandbox_state == "DELETED":
                assert (sandbox.state, sandbox.cleanup_status) == ("DELETED", "DONE")
                assert "creation_recovery_job_id" not in sandbox.detail
            else:
                assert (sandbox.state, sandbox.cleanup_status, sandbox.repro_status) == ("ERROR", "NONE", "UNVERIFIED")
                assert sandbox.detail["creation_recovery_job_id"] == active.id



def test_cancel_unclaimed_sandbox_creation(client, auth, project_id):
    with SessionLocal() as db:
        sandbox = Sandbox(project_id=project_id, name="cancel-before-claim")
        db.add(sandbox)
        db.flush()
        sid = sandbox.id
        job, _ = enqueue(db, project_id=project_id, type="sandbox.create", payload={"sandbox_id": sid})
        path = f"/api/v1/jobs/{job.id}/cancel"
        db.commit()
    result = client.post(path, headers=auth)
    assert result.status_code == 200 and result.json()["status"] == "CANCELLED"
    assert client.post(path, headers=auth).status_code == 409
    with SessionLocal() as db:
        saved = db.get(Sandbox, sid)
        assert (saved.state, saved.cleanup_status) == ("DELETED", "DONE")
        assert not saved.domain_name and saved.node_id is None


def test_lifecycle_coalesces_active_request_but_allows_another_start(client, auth, project_id):
    with SessionLocal() as db:
        sandbox = Sandbox(project_id=project_id, name="repeated-start", state="STOPPED")
        db.add(sandbox)
        db.commit()
        path = f"/api/v1/projects/{project_id}/sandboxes/{sandbox.id}"

    first = client.post(f"{path}/start", headers=auth)
    assert first.status_code == 202
    first_id = first.json()["job_id"]
    retry = client.post(f"{path}/start", headers=auth)
    assert retry.status_code == 202 and retry.json() == {"job_id": first_id, "duplicate": True}
    conflict = client.post(f"{path}/reset", headers=auth)
    assert conflict.status_code == 409 and conflict.json()["details"] == {"job_id": first_id}

    with SessionLocal() as db:
        db.get(Job, first_id).status = "SUCCEEDED"
        db.commit()

    second = client.post(f"{path}/start", headers=auth)
    assert second.status_code == 202
    assert second.json()["job_id"] != first_id
    assert not second.json()["duplicate"]
