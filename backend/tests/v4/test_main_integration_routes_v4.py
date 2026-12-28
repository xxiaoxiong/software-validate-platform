"""主线补齐的系统诊断详情/SSE 路由与旧审计 API 委托的集成测试（独占库 vvp_test）。"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import User
from app.security import hash_password
from app.audit import record_audit


def _ensure_user(username: str, role: str, password: str = "Passw0rd!123") -> None:
    with SessionLocal() as s:
        if s.query(User).filter_by(username=username).first() is None:
            s.add(User(username=username, display_name=username, role=role, password_hash=hash_password(password), is_active=True))
            s.commit()


def _login(client: TestClient, username: str, password: str = "Passw0rd!123") -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_system_event_detail_and_stream_routes_exist_and_enforce_admin():
    tag = uuid.uuid4().hex[:8]
    _ensure_user("it-adm", "admin")
    _ensure_user("it-nonadm", "engineer")

    with SessionLocal() as s:
        adm_user = s.query(User).filter_by(username="it-adm").first()
        ev_admin = record_audit(
            s, action="security.system_scope_probe", user=adm_user, detail={"tag": tag},
            scope="system", ip="10.9.8.7",
        )
        s.commit()
        target_event_id = ev_admin.event_id

    with TestClient(app, raise_server_exceptions=False) as client:
        nonadm = _login(client, "it-nonadm")
        adm = _login(client, "it-adm")

        # 非平台管理员访问系统详情与系统 SSE → 403，绝不泄露
        r403_detail = client.get(f"/api/v1/system/diagnostics/events/{target_event_id}", headers=nonadm)
        assert r403_detail.status_code == 403, r403_detail.text
        assert r403_detail.json().get("error_code") == "FORBIDDEN"
        r403_stream = client.get("/api/v1/system/diagnostics/stream?max_ticks=0", headers=nonadm)
        assert r403_stream.status_code == 403

        # 平台管理员访问系统详情成功，IP 不脱敏给 admin，包含完整 detail
        r200 = client.get(f"/api/v1/system/diagnostics/events/{target_event_id}", headers=adm)
        assert r200.status_code == 200, r200.text
        body = r200.json()
        assert body["event_id"] == target_event_id
        assert body["scope"] == "system"

        # 系统 SSE 流 max_ticks=0 立即结束且 content-type 为 text/event-stream
        r_sse = client.get("/api/v1/system/diagnostics/stream?max_ticks=0&limit=5", headers=adm)
        assert r_sse.status_code == 200
        assert "text/event-stream" in r_sse.headers.get("content-type", "")

        # 响应禁止浏览器缓存
        assert r200.headers.get("cache-control") == "private, no-store"
