"""测试辅助：通过真实 worker.process_job 执行指定后台 Job（含上传 finalize 与检查复检）。"""
from __future__ import annotations

import contextvars

from sqlalchemy import text

from app import worker as worker_module
from app.db import SessionLocal
from app.jobs.queue import append_event
from app.models import Job, JobAttempt


def _claim_specific_job(job_id: int, worker_id: str = "test-inline-worker") -> Job | None:
    with SessionLocal() as session:
        row = session.execute(
            text(
                """
                UPDATE jobs SET status = 'CLAIMED',
                                lease_owner = :worker,
                                lease_expires_at = now() + make_interval(secs => :lease),
                                heartbeat_at = now(),
                                attempts = attempts + 1,
                                fencing_token = fencing_token + 1,
                                started_at = COALESCE(started_at, now()),
                                updated_at = now()
                WHERE id = :id AND status = 'QUEUED'
                RETURNING id
                """
            ),
            {"worker": worker_id, "lease": 3600, "id": job_id},
        ).first()
        if row is None:
            session.rollback()
            return None
        job = session.get(Job, job_id, populate_existing=True)
        session.add(
            JobAttempt(
                job_id=job.id, attempt_no=job.attempts, worker_id=worker_id,
                fencing_token=job.fencing_token, status="RUNNING",
            )
        )
        append_event(session, job, "claimed", f"测试内联 Worker 领取任务（尝试 {job.attempts}）")
        session.commit()
        return job


def run_job_inline(job_id: int, *, max_rounds: int = 4) -> None:
    """领取指定 QUEUED Job 并调用真实 process_job（隔离 ContextVar 上下文，避免跨测试串扰）。"""
    for _ in range(max_rounds):
        job = _claim_specific_job(job_id)
        if job is None:
            with SessionLocal() as session:
                current = session.get(Job, job_id)
                if current is None or current.status != "QUEUED":
                    return
            continue
        contextvars.Context().run(worker_module.process_job, job)
        with SessionLocal() as session:
            current = session.get(Job, job_id)
            status = current.status if current else ""
        if status != "QUEUED":
            return


def run_finalize_job(job_id: int, *, max_rounds: int = 4) -> None:
    run_job_inline(job_id, max_rounds=max_rounds)


def complete_and_finalize(
    client,
    auth,
    project_id: int,
    session_id: str,
    body: dict | None = None,
    expect_success: bool = True,
) -> dict:
    resp = client.post(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session_id}/complete",
        json={} if body is None else body,
        headers=auth,
    )
    if resp.status_code == 200 and "sha256" in resp.json():
        return resp.json()
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["finalize_job_id"]
    run_finalize_job(job_id)
    status_resp = client.get(
        f"/api/v1/projects/{project_id}/artifacts/upload-sessions/{session_id}", headers=auth
    )
    assert status_resp.status_code == 200, status_resp.text
    status = status_resp.json()
    if expect_success:
        if not (status["state"] == "COMPLETED" and status.get("artifact_id") and status.get("artifact")):
            raise AssertionError(
                f"异步 finalize 未完成：state={status['state']} error={status.get('error')} artifact_id={status.get('artifact_id')}"
            )
        return status["artifact"]
    return status
