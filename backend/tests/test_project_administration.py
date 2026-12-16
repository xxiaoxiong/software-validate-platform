import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.errors import ApiError
from app.models import AuditLog, ExecutionNode, OSImage, Project, ProjectMember, Reservation, Sandbox, SandboxTemplate, User
from app.sandbox.service import _reserve_resources
from app.security import create_access_token, hash_password


def test_quota_admin_write_and_reservation_admission(client, auth):
    endpoint = "/api/v1/projects"
    project = client.post(endpoint, json={"key": "project-quota-test", "name": "Sandbox quota"}, headers=auth).json()["id"]
    quota_url = f"{endpoint}/{project}/sandbox-quota"
    assert client.put(quota_url, json={"count": 1, "disk_gb": 24}, headers=auth).status_code == 200
    assert client.put(quota_url, json={"count": True}, headers=auth).status_code == 422
    assert client.put(quota_url, json={"count": -1}, headers=auth).status_code == 422
    with SessionLocal() as session:
        node = ExecutionNode(name="quota-node", endpoint="unix:///run/vvp/test.sock", status="ONLINE")
        image = OSImage(project_id=project, name="quota test image", arch="x86_64", path="quota-test.qcow2")
        session.add_all([node, image])
        session.flush()
        template = SandboxTemplate(project_id=project, os_image_id=image.id, name="Sandbox quota test")
        session.add(template)
        session.flush()
        for name in ("first", "second"):
            session.add(Sandbox(project_id=project, name=name, template_id=template.id))
        session.flush()
        first, second = list(session.scalars(select(Sandbox).where(Sandbox.project_id == project).order_by(Sandbox.id)))
        _reserve_resources(session, first, node, template)
        _reserve_resources(session, first, node, template)
        with pytest.raises(ApiError) as blocked:
            _reserve_resources(session, second, node, template)
        assert blocked.value.error_code == "PROJECT_QUOTA_EXCEEDED"
        assert blocked.value.details["count"] == {"used": 1, "requested": 1, "limit": 1}
        assert session.scalar(select(func.count(Reservation.id)).where(Reservation.project_id == project)) == 1
        node_id = node.id
        second_id = second.id
        template_id = template.id
        session.commit()

    node_url = f"/api/v1/execution-nodes/{node_id}/admission"
    assert client.patch(node_url, json={"enabled": False}, headers=auth).json()["enabled"] is False
    assert client.put(quota_url, json={}, headers=auth).status_code == 200
    with SessionLocal() as session:
        assert session.get(Project, project).sandbox_quota == {}
        with pytest.raises(ApiError) as offline:
            _reserve_resources(session, session.get(Sandbox, second_id), session.get(ExecutionNode, node_id),
                               session.get(SandboxTemplate, template_id))
        assert offline.value.error_code == "NODE_NOT_ADMITTING"


def test_delivery_cannot_change_quota_or_read_unscoped_audit(client):
    with SessionLocal() as session:
        project = Project(key="project-administration-scope", name="Private scope")
        user = User(username="quota-delivery-user", role="delivery", password_hash=hash_password("local-test-only"))
        session.add_all([project, user])
        session.flush()
        session.add_all([
            ProjectMember(project_id=project.id, user_id=user.id, role="delivery"),
            AuditLog(project_id=project.id, username="admin", action="quota.scope"),
            AuditLog(username="admin", action="quota.scope"),
        ])
        project_id = project.id
        token = create_access_token(user_id=user.id, username=user.username, role=user.role)
        session.commit()
    scope = f"/api/v1/projects/{project_id}"
    headers = {"Authorization": f"Bearer {token}"}
    assert client.put(f"{scope}/sandbox-quota", json={"count": 0}, headers=headers).status_code == 403
    evidence = client.get(f"{scope}/audit-logs?action=quota.scope", headers=headers).json()
    assert evidence["total"] == len(evidence["items"]) == 1
