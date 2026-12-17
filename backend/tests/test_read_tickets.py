"""PostgreSQL regressions for one-shot, resource-bound reads."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select

from app.access_tickets import purge_expired_read_tickets
from app.db import SessionLocal
from app.models import Artifact, Job, JobEvent, ProjectMember, ReadTicket, Sandbox, User, utcnow
from app.security import create_access_token, hash_password, token_hash
from app.storage.local import storage


def test_ticket_scope_ownership_expiry_and_atomic_consumption(client, auth, project_id):
    content = b"Ticket-scoped artifact transfer"
    relative = "tickets/example.bin"
    _, sha = storage.write_bytes(relative, content)
    with SessionLocal() as session:
        anchor = Artifact(project_id=project_id, name="example.bin", kind="binary", storage_path=relative,
                          size_bytes=len(content), sha256=sha)
        alternate = Artifact(project_id=project_id, name="second.bin", kind="binary", storage_path=relative,
                             size_bytes=len(content), sha256=sha)
        reader = User(username="ticket-reader", role="viewer", password_hash=hash_password("test-reader-pass"))
        session.add_all([anchor, alternate, reader])
        session.flush()
        session.add(ProjectMember(project_id=project_id, user_id=reader.id, role="viewer"))
        other_auth = {"Authorization": "Bearer " + create_access_token(user_id=reader.id, username=reader.username, role=reader.role)}
        session.commit()
        first_id, other_id = anchor.id, alternate.id
    path = f"/api/v1/projects/{project_id}"
    target = f"{path}/artifacts/{first_id}/download"

    def issue():
        response = client.post(f"{path}/read-tickets", headers=auth, json={"purpose": "artifact.download", "object_id": first_id})
        assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
        grant = response.json()
        return grant, {**auth, "X-VVP-Read-Ticket": grant["ticket"]}

    initial, headers = issue()
    with SessionLocal() as session:
        saved = session.get(ReadTicket, initial["id"])
        assert saved.token_hash == token_hash(initial["ticket"])
        assert 0 < (saved.expires_at - utcnow()).total_seconds() <= 60
    assert client.get(f"{path}/artifacts/{other_id}/download", headers=headers).status_code == 401
    assert client.get(target, headers=other_auth).status_code == 200
    assert client.get(target, headers={**other_auth, "X-VVP-Read-Ticket": initial["ticket"]}).status_code == 401

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.get(target, headers=headers), range(2)))
    assert sorted(response.status_code for response in results) == [200, 401]
    assert next(response for response in results if response.status_code == 200).content == content

    expired, headers = issue()
    with SessionLocal() as session:
        session.get(ReadTicket, expired["id"]).expires_at = utcnow() - timedelta(minutes=15)
        session.commit()
    assert client.get(target, headers=headers).status_code == 401
    purge_expired_read_tickets()
    with SessionLocal() as session:
        assert session.scalar(select(ReadTicket.id).where(ReadTicket.id == expired["id"])) is None

    revoked, headers = issue()
    assert client.delete(f"{path}/read-tickets/{revoked['id']}", headers=other_auth).status_code == 404
    assert client.delete(f"{path}/read-tickets/{revoked['id']}", headers=auth).status_code == 204
    assert client.get(target, headers=headers).status_code == 401


def test_event_cursor_and_guest_path_binding(client, auth, project_id):
    with SessionLocal() as session:
        job = Job(project_id=project_id, type="sandbox.collect", status="SUCCEEDED", event_seq=2)
        sandbox = Sandbox(project_id=project_id, name="ticket-path-sandbox")
        session.add_all([job, sandbox])
        session.flush()
        session.add_all([JobEvent(job_id=job.id, seq=1, type="queued", message="Created"),
                         JobEvent(job_id=job.id, seq=2, type="finished", message="Collected")])
        session.commit()
        job_id, sandbox_id = job.id, sandbox.id
    path = f"/api/v1/projects/{project_id}"

    def issue(purpose, object_id, **extra):
        return client.post(f"{path}/read-tickets", headers=auth, json={"purpose": purpose, "object_id": object_id, **extra})

    grant = issue("job.stream", job_id).json()
    headers = {**auth, "X-VVP-Read-Ticket": grant["ticket"]}
    streamed = client.get(f"/api/v1/jobs/{job_id}/stream?last_seq=1", headers=headers)
    assert streamed.status_code == 200 and "id: 2" in streamed.text and "id: 1" not in streamed.text
    assert "event: end" in streamed.text and client.get(f"/api/v1/jobs/{job_id}/stream", headers=headers).status_code == 401
    assert issue("guest.download", sandbox_id, path="/etc").status_code == 403
    guest = issue("guest.download", sandbox_id, path="/home/vvp/document.txt")
    assert guest.status_code == 201
    wrong_path = client.get(f"{path}/sandboxes/{sandbox_id}/files/download", params={"path": "/home/vvp/other.txt"},
                            headers={**auth, "X-VVP-Read-Ticket": guest.json()["ticket"]})
    assert wrong_path.status_code == 401 and wrong_path.json()["error_code"] == "READ_TICKET_INVALID"
