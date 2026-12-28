"""API 响应默认 Cache-Control: no-store 防缓存泄露测试（D20/D39，独占一次性测试库）。"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import User
from app.security import hash_password


def _login(client: TestClient, username: str, password: str = "Passw0rd!123") -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_api_responses_default_no_store_and_preserve_explicit_headers():
    with SessionLocal() as s:
        if s.query(User).filter_by(username="cc-admin").first() is None:
            s.add(User(username="cc-admin", display_name="cc-admin", role="admin", password_hash=hash_password("Passw0rd!123"), is_active=True))
            s.commit()

    with TestClient(app, raise_server_exceptions=False) as client:
        adm = _login(client, "cc-admin")
        proj = client.post("/api/v1/projects", json={"key": f"cc-{uuid.uuid4().hex[:8]}", "name": "缓存测试项目"}, headers=adm)
        assert proj.status_code in (200, 201), proj.text
        pid = proj.json()["id"]

        # 普通业务列表成功响应与跨项目/不存在项目 404 拒绝响应均默认带 no-store（防浏览器/代理缓存敏感数据或越权判定）
        r200 = client.get(f"/api/v1/projects/{pid}/validation-tasks", headers=adm)
        assert r200.status_code == 200, r200.text
        assert "no-store" in r200.headers.get("cache-control", ""), r200.headers

        r404 = client.get(f"/api/v1/projects/{pid + 999999}/validation-tasks", headers=adm)
        assert r404.status_code == 404, r404.text
        assert "no-store" in r404.headers.get("cache-control", ""), r404.headers

        # 路由显式声明的 Cache-Control（如 private, no-store）不被默认值覆盖
        r_audit = client.get(f"/api/v1/projects/{pid}/audit-logs", headers=adm)
        assert r_audit.status_code == 200, r_audit.text
        assert r_audit.headers.get("cache-control") == "private, no-store"
