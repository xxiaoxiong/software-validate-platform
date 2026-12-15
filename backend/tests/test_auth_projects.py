from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_login_rejects_bad_password(client):
    resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"})
    assert resp.status_code == 401
    body = resp.json()
    assert body["error_code"] == "INVALID_CREDENTIALS"
    assert body["request_id"]


def test_login_and_me(client, auth):
    resp = client.get("/api/v1/me", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"


def test_unauthenticated_request_rejected(client):
    resp = client.get("/api/v1/projects")
    assert resp.status_code == 401


def test_cross_project_access_denied(client, auth, project_id):
    with TestClient(app) as c:
        c.post(
            "/api/v1/users",
            json={"username": "stranger", "password": "StrangerPass-1", "role": "engineer"},
            headers=auth,
        )
        token = c.post(
            "/api/v1/auth/login", json={"username": "stranger", "password": "StrangerPass-1"}
        ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    # 非成员访问项目应返回 404（不泄露资源存在性）
    assert client.get(f"/api/v1/projects/{project_id}", headers=headers).status_code == 404
    assert client.get(f"/api/v1/projects/{project_id}/products", headers=headers).status_code == 404


def test_viewer_cannot_create_product(client, auth, project_id):
    with TestClient(app) as c:
        c.post(
            "/api/v1/users",
            json={"username": "viewer1", "password": "ViewerPass-123", "role": "viewer"},
            headers=auth,
        )
        user_id = None
        for item in c.get("/api/v1/users", headers=auth).json():
            if item["username"] == "viewer1":
                user_id = item["id"]
        assert user_id is not None
        c.post(
            f"/api/v1/projects/{project_id}/members",
            json={"user_id": user_id, "role": "viewer"},
            headers=auth,
        )
        token = c.post(
            "/api/v1/auth/login", json={"username": "viewer1", "password": "ViewerPass-123"}
        ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/api/v1/projects/{project_id}/products", headers=headers).status_code == 200
    resp = client.post(f"/api/v1/projects/{project_id}/products", json={"name": "X"}, headers=headers)
    assert resp.status_code == 403
    assert resp.json()["error_code"] == "FORBIDDEN"
