"""Cross-project regression for the dashboard read model."""
from app.db import SessionLocal
from app.models import Job, Project, ProjectMember, Reservation, User
from app.security import create_access_token, hash_password


def test_dashboard_filters_jobs_and_reservations(client):
    with SessionLocal() as session:
        visible = Project(name="Visible dashboard project", key="dashboard-visible")
        hidden = Project(name="Hidden dashboard project", key="dashboard-hidden")
        user = User(username="dashboard-viewer", role="viewer", password_hash=hash_password("local-test-only"))
        session.add_all([visible, hidden, user])
        session.flush()
        session.add_all([
            ProjectMember(project_id=visible.id, user_id=user.id, role="viewer"),
            Job(project_id=visible.id, type="sandbox.create", status="QUEUED"),
            Job(project_id=hidden.id, type="sandbox.create", status="RUNNING"),
            Job(project_id=hidden.id, type="sandbox.create", status="FAILED", error={"message": "other project"}),
            Reservation(project_id=visible.id, vcpu=2, memory_mb=2048, disk_gb=20),
            Reservation(project_id=hidden.id, vcpu=9, memory_mb=4096, disk_gb=40),
        ])
        visible_id = visible.id
        hidden_id = hidden.id
        auth = {"Authorization": f"Bearer {create_access_token(user_id=user.id, username=user.username, role=user.role)}"}
        session.commit()

    for query in ("", f"?project_id={visible_id}"):
        response = client.get(f"/api/v1/dashboard{query}", headers=auth)
        assert response.status_code == 200
        result = response.json()
        assert result["queue_depth"] == 1
        assert result["job_counts"] == {"QUEUED": 1}
        assert result["validation_counts"] == {"pending_acceptance": 0, "blocked": 0}
        assert result["recent_failures"] == []
        assert result["reservations"] == {"vcpu": 2, "memory_mb": 2048, "disk_gb": 20}
        assert result["reserved_sandboxes"] == 1
    assert client.get(f"/api/v1/dashboard?project_id={hidden_id}", headers=auth).status_code == 404
