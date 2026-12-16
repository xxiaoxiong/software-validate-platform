from app.db import SessionLocal
from app.models import Job, JobEvent


def test_sse_requires_authorization_header_and_replays_from_cursor(client, auth, project_id):
    with SessionLocal() as session:
        job = Job(project_id=project_id, type="sandbox.create", status="SUCCEEDED", event_seq=2)
        session.add(job)
        session.flush()
        session.add_all([
            JobEvent(job_id=job.id, seq=1, type="queued", message="first event"),
            JobEvent(job_id=job.id, seq=2, type="finished", message="second event"),
        ])
        path = f"/api/v1/jobs/{job.id}/stream"
        session.commit()

    query_only = client.get(path, params={"token": auth["Authorization"].removeprefix("Bearer ")})
    assert query_only.status_code == 401
    response = client.get(path, params={"last_seq": 1}, headers=auth)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "first event" not in response.text
    assert "id: 2\nevent: job-event" in response.text
    assert "second event" in response.text and "event: end" in response.text
