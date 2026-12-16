from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from app.db import SessionLocal
from app.jobs.queue import claim_next, enqueue, finish, recover_expired_leases
from app.models import Job, JobAttempt, JobEvent


def test_enqueue_is_idempotent(project_id):
    with SessionLocal() as session:
        job1, created1 = enqueue(
            session,
            project_id=project_id,
            type="sandbox.reap",
            payload={},
            idempotency_key="test-idem-key-1",
        )
        session.commit()
        job2, created2 = enqueue(
            session,
            project_id=project_id,
            type="sandbox.reap",
            payload={},
            idempotency_key="test-idem-key-1",
        )
        session.commit()
        assert created1 is True
        assert created2 is False
        assert job1.id == job2.id


def test_claim_exclusive_and_lease_recovery(project_id):
    with SessionLocal() as session:
        # 清理此前用例遗留的排队任务，保证本用例只观察目标任务
        for stale in session.scalars(select(Job).where(Job.status == "QUEUED")):
            stale.status = "CANCELLED"
        session.commit()
        job, _ = enqueue(session, project_id=project_id, type="sandbox.reap", idempotency_key="lease-key-1")
        session.commit()
        job_id = job.id

    with SessionLocal() as session:
        claimed = claim_next(session, "worker-A")
        assert claimed is not None
        assert claimed.id == job_id
        assert claimed.status == "CLAIMED"
        assert claimed.lease_expires_at is not None
        assert claimed.fencing_token == 1

    with SessionLocal() as session:
        # 另一个 Worker 不应领取已被占用的任务（本用例中只有该任务处于 CLAIMED）
        assert claim_next(session, "worker-B") is None

    # 模拟 Worker 崩溃：租约过期且无心跳
    with SessionLocal() as session:
        job = session.get(Job, job_id)
        job.status = "RUNNING"
        job.lease_expires_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
        session.commit()

    with SessionLocal() as session:
        recovered = recover_expired_leases(session)
        assert recovered >= 1
        job = session.get(Job, job_id)
        assert job.status == "QUEUED"
        events = session.scalars(select(JobEvent).where(JobEvent.job_id == job_id)).all()
        assert any(e.type == "lease_recovered" for e in events)


def test_cancel_queued_job(client, auth, project_id):
    with SessionLocal() as session:
        job, _ = enqueue(session, project_id=project_id, type="sandbox.reap", idempotency_key="cancel-key-1")
        session.commit()
        job_id = job.id
    resp = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["status"] == "CANCELLED"


def test_job_events_are_ordered(project_id):
    with SessionLocal() as session:
        job, _ = enqueue(session, project_id=project_id, type="sandbox.reap", idempotency_key="events-key-1")
        session.commit()
        job_id = job.id
    with SessionLocal() as session:
        events = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.seq)
        ).all()
        assert [e.seq for e in events] == sorted(e.seq for e in events)
        assert events[0].type == "queued"


def test_cancelled_deployment_can_record_manual_recovery_with_live_lease(project_id):
    with SessionLocal() as session:
        job = Job(project_id=project_id, type="deployment.execute", status="CANCEL_REQUESTED",
                  cancel_requested=True, fencing_token=7, lease_expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60))
        session.add(job)
        session.flush()
        attempt = JobAttempt(job_id=job.id, attempt_no=1, fencing_token=7, status="RUNNING")
        session.add(attempt)
        session.commit()
        error = {"error_code": "DEPLOYMENT_RECOVERY_REQUIRED", "details": {"unit_stopped": True}}
        assert not finish(session, job, status="SUCCEEDED", fencing_token=7)
        assert not finish(session, job, status="NEEDS_MANUAL_RECOVERY", fencing_token=6, error=error)
        assert finish(session, job, status="NEEDS_MANUAL_RECOVERY", fencing_token=7, error=error)
        session.refresh(job)
        session.refresh(attempt)
        assert job.status == "NEEDS_MANUAL_RECOVERY" and job.error == error
        assert attempt.status == job.status and attempt.error == error


def test_once_worker_deregisters_heartbeat(monkeypatch):
    """一次性 Worker 退出后必须注销心跳，避免 /metrics 永久显示已退出 Worker 为掉线。"""
    from app import worker as worker_module
    from app.models import WorkerHeartbeat

    worker_id = "once-verify-worker"
    worker_module.touch_worker(worker_id)
    with SessionLocal() as session:
        assert session.get(WorkerHeartbeat, worker_id) is not None

    monkeypatch.setattr(worker_module, "run_reaper_once", lambda _wid: [])
    monkeypatch.setattr(worker_module, "recover_expired_leases", lambda _session: 0)
    monkeypatch.setattr(worker_module, "claim_next", lambda _session, _wid: None)
    worker_module.run_worker(worker_id, once=True)

    with SessionLocal() as session:
        assert session.get(WorkerHeartbeat, worker_id) is None
