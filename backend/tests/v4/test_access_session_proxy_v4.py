"""P0-2（A06/A07/A08/B12/D15-D17）稳定源会话、分享、票据兑换、代理凭据隔离、TLS 校验与撤销实时断流 L1 测试。"""
from __future__ import annotations

import datetime as dt
import http.server
import ssl
import threading
import time
import types
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.db import SessionLocal
from app.main import app
from app.models import (
    AccessSession,
    AccessTicket,
    ApplicationEndpoint,
    AuditLog,
    PreviewSession,
    ProjectMember,
    Sandbox,
    User,
    utcnow,
)
from app.security import hash_password, token_hash


class _LocalHttpServer:
    def __init__(self, handler_cls):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.requests_seen: list[dict] = []

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _make_handler(sink: list[dict], *, body_text: bytes = b'{"ok":true}', extra_headers: list[tuple[str, str]] | None = None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _handle(self):
            length = int(self.headers.get("Content-Length") or 0)
            req_body = self.rfile.read(length) if length else b""
            record = {
                "path": self.path,
                "method": self.command,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "cookie": self.headers.get("Cookie", ""),
                "body": req_body.decode("utf-8", errors="replace"),
            }
            sink.append(record)
            if self.path.startswith("/redirect-internal"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/landing")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body_text)))
            for k, v in (extra_headers or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body_text)

        def do_GET(self):
            self._handle()

        def do_POST(self):
            self._handle()

        def log_message(self, *args):
            pass

    return Handler


@pytest.fixture()
def origin_env(monkeypatch):
    monkeypatch.setenv("VVP_APP_ACCESS_DOMAIN", "verify-p02.localhost")
    monkeypatch.setenv("VVP_APP_ACCESS_PUBLIC_BASE", "http://verify-p02.localhost:18090")
    monkeypatch.setenv("VVP_PREVIEW_BACKEND_HOST", "127.0.0.1")
    monkeypatch.delenv("VVP_APP_UPSTREAM_CA_BUNDLE", raising=False)
    get_settings.cache_clear()
    from app.sandbox.agent_client import HostAgentClient

    monkeypatch.setattr(HostAgentClient, "add_relays", lambda self, name, relays: {"ok": True})
    monkeypatch.setattr(HostAgentClient, "remove_relays", lambda self, name, ports, **kw: {"ok": True})
    yield
    get_settings.cache_clear()


_P02_NODE_IDS: list[int] = []


@pytest.fixture(scope="session", autouse=True)
def _disable_p02_nodes_at_session_end():
    yield
    if _P02_NODE_IDS:
        with SessionLocal() as session:
            from app.models import ExecutionNode

            for n in session.scalars(select(ExecutionNode).where(ExecutionNode.id.in_(_P02_NODE_IDS))):
                n.enabled = False
                n.status = "OFFLINE"
            session.commit()


def _sandbox(project_id: int) -> int:
    from app.models import ExecutionNode

    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as session:
        node = ExecutionNode(
            name=f"p02-node-{suffix}", kind="host-agent", endpoint="tcp://127.0.0.1:22999",
            arch="x86_64", status="ONLINE", enabled=True,
            capabilities={"arch": "amd64", "kvm": True, "libvirt": True, "max_domains": 4},
        )
        session.add(node)
        session.flush()
        _P02_NODE_IDS.append(node.id)
        sbx = Sandbox(
            project_id=project_id, name=f"p02-sbx-{suffix}", backend="kvm", state="RUNNING",
            repro_status="VERIFIED", domain_name=f"vvp-p02-{suffix}", node_id=node.id,
            ssh_port=31000 + (uuid.uuid4().int % 20000),
            detail={}, network_config={"mode": "isolated"}, gateway_config={"preview_host": "127.0.0.1"},
            expires_at=utcnow() + dt.timedelta(hours=6),
        )
        session.add(sbx)
        session.commit()
        return sbx.id


def _bind_local_relay(endpoint_id: int, target_port: int) -> None:
    with SessionLocal() as db:
        for pv in db.scalars(select(PreviewSession).where(
            PreviewSession.endpoint_id == endpoint_id, PreviewSession.state == "ACTIVE"
        )):
            pv.relay_port = int(target_port)
        db.commit()


def _declare(client, auth, project_id: int, sandbox_id: int, port: int, **extra) -> dict:
    r = client.post(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, json={
        "name": extra.pop("name", f"入口-{port}"), "port": port, "protocol": extra.pop("protocol", "http"),
        "path": extra.pop("path", "/"), "sandbox_id": sandbox_id, **extra,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _extract_cookie_from_set_cookie(set_cookie: str) -> str:
    assert "vvp_app_session=" in set_cookie
    return set_cookie.split("vvp_app_session=", 1)[1].split(";", 1)[0]


def _redeem_cookie(client, launch_url: str) -> tuple[str, object]:
    parsed = urlsplit(launch_url)
    path_q = parsed.path + ("?" + parsed.query if parsed.query else "")
    host = parsed.netloc
    resp = client.get(path_q, headers={"Host": host}, follow_redirects=False)
    assert resp.status_code in (302, 303, 307), (resp.status_code, resp.text)
    sc = resp.headers.get("set-cookie", "")
    cookie_val = _extract_cookie_from_set_cookie(sc)
    return cookie_val, resp


def _member(project_id: int, role: str) -> tuple[int, dict, str]:
    from app.security import create_access_token

    username = f"p02-{role}-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as session:
        u = User(username=username, display_name=username, role=role, password_hash=hash_password("MemberPass-12345"))
        session.add(u)
        session.flush()
        session.add(ProjectMember(project_id=project_id, user_id=u.id, role=role))
        session.commit()
        uid = u.id
    token = create_access_token(user_id=uid, username=username, role=role)
    return uid, {"Authorization": f"Bearer {token}"}, username


def test_stable_origin_url_ticket_cookie_and_single_use(client, auth, project_id, origin_env):
    sbx = _sandbox(project_id)
    ep = _declare(client, auth, project_id, sbx, 18081, path="/app")
    eid = ep["id"]
    t1 = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{eid}/session-ticket", headers=auth, json={})
    t2 = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{eid}/session-ticket", headers=auth, json={})
    assert t1.status_code == 200, t1.text
    d1, d2 = t1.json(), t2.json()
    assert d1["url"] == d2["url"] and d1["url"].endswith("/app")
    assert d1["launch_url"] != d2["launch_url"]
    assert "ticket=" not in d1["url"] and "token=" not in d1["url"]
    host = urlsplit(d1["url"]).netloc
    first_label = host.split(".", 1)[0]
    assert len(first_label) == 20 and all(c in "0123456789abcdef" for c in first_label)
    assert host.endswith("verify-p02.localhost:18090")

    # 库中只存 hash，不存明文 ticket
    plain_ticket = urlsplit(d1["launch_url"]).query.split("ticket=", 1)[1]
    with SessionLocal() as session:
        row = session.scalar(select(AccessTicket).where(AccessTicket.token_hash == token_hash(plain_ticket)))
        assert row is not None and row.kind == "bootstrap" and row.max_uses == 1
        assert plain_ticket not in (row.token_hash or "")

    cookie_val, resp = _redeem_cookie(client, d1["launch_url"])
    sc_header = resp.headers.get("set-cookie", "").lower()
    assert "httponly" in sc_header and "samesite=lax" in sc_header and "path=/" in sc_header
    assert "domain=" not in sc_header, f"必须是 host-only Cookie，不得带 Domain: {sc_header}"
    loc = resp.headers.get("location", "")
    assert "ticket" not in loc and loc == "/app"

    # 一次性票据不可重放
    parsed = urlsplit(d1["launch_url"])
    replay = client.get(parsed.path + "?" + parsed.query, headers={"Host": host}, follow_redirects=False)
    assert replay.status_code in (401, 403, 410), replay.status_code

    # Host 不匹配拒绝
    t3 = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{eid}/session-ticket", headers=auth, json={}).json()
    p3 = urlsplit(t3["launch_url"])
    wrong_host = client.get(p3.path + "?" + p3.query, headers={"Host": "deadbeef001122334455.verify-p02.localhost:18090"}, follow_redirects=False)
    assert wrong_host.status_code in (401, 403, 404)

    # 列表/详情绝不泄露一次性 launch_url 或 token
    listed = client.get(f"/api/v1/projects/{project_id}/application-endpoints", headers=auth, params={"sandbox_id": sbx})
    assert listed.status_code == 200
    text = listed.text
    assert "launch_url" not in text and plain_ticket not in text and cookie_val not in text
    listed_ep = next(x for x in listed.json() if x["id"] == eid)
    assert listed_ep["access"]["url"] == d1["url"]


def test_proxy_credential_isolation_multi_origin_and_preview_authorize(client, auth, project_id, origin_env):
    sink1, sink2 = [], []
    with _LocalHttpServer(_make_handler(sink1)) as s1, _LocalHttpServer(_make_handler(sink2)) as s2:
        sbx = _sandbox(project_id)
        ep1 = _declare(client, auth, project_id, sbx, s1.port)
        ep2 = _declare(client, auth, project_id, sbx, s2.port)
        tk1 = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/session-ticket", headers=auth, json={}).json()
        tk2 = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep2['id']}/session-ticket", headers=auth, json={}).json()
        _bind_local_relay(ep1['id'], s1.port)
        _bind_local_relay(ep2['id'], s2.port)
        ck1, _ = _redeem_cookie(client, tk1["launch_url"])
        ck2, _ = _redeem_cookie(client, tk2["launch_url"])
        host1 = urlsplit(tk1["url"]).netloc
        host2 = urlsplit(tk2["url"]).netloc

        # 平台 JWT 与 vvp_app_session Cookie 绝不转发给 Guest；业务 Cookie 和自定义头保留
        resp = client.post(
            "/api/echo", params={"q": "1"},
            headers={"Host": host1, "Cookie": f"vvp_app_session={ck1}; sid=guest-business-cookie",
                     "Authorization": auth["Authorization"], "X-Custom-App": "keep-value"},
            content=b"hello-body",
        )
        assert resp.status_code == 200, resp.text
        seen = sink1[-1]
        assert "vvp_app_session" not in seen["cookie"] and "vvp_app_session=" not in str(seen["headers"].get("cookie", ""))
        assert "sid=guest-business-cookie" in seen["cookie"]
        auth_fwd = seen["headers"].get("authorization", "")
        assert auth_fwd != auth["Authorization"].split(" ", 1)[1] and not auth_fwd.startswith("Bearer eyJ")
        assert seen["headers"].get("x-custom-app") == "keep-value"
        assert seen["body"] == "hello-body"
        assert host1.split(".", 1)[0] in seen["headers"].get("host", "")
        assert seen["path"].startswith("/api/echo") and "ticket=" not in seen["path"]

        # 会话 Cookie 严格绑定单个端点：ck1 不能用于 ep2 的 origin
        cross = client.get("/api/cross", headers={"Host": host2, "Cookie": f"vvp_app_session={ck1}"})
        assert cross.status_code in (401, 403) and len(sink2) == 0
        ok2 = client.get("/api/own", headers={"Host": host2, "Cookie": f"vvp_app_session={ck2}"})
        assert ok2.status_code == 200

        # 无会话 API 请求 401；无会话 HTML 页面导航 302 到控制面 /app-auth（用全新无 Cookie 客户端验证）
        with TestClient(app) as clean_client:
            no_auth_api = clean_client.get("/api/me", headers={"Host": host1, "Accept": "application/json"})
            assert no_auth_api.status_code in (401, 403)
            no_auth_html = clean_client.get("/", headers={"Host": host1, "Accept": "text/html"}, follow_redirects=False)
            assert no_auth_html.status_code == 302 and "/app-auth" in no_auth_html.headers.get("location", "")
            pa0 = clean_client.get("/api/v1/preview/authorize", headers={"Host": host1})
            assert pa0.status_code == 403
        pa0 = client.get("/api/v1/preview/authorize", headers={"Host": host1, "Cookie": "vvp_app_session=invalid.invalidvalue123456"})
        assert pa0.status_code == 403
        pa1 = client.get("/api/v1/preview/authorize", headers={"Host": host1, "Cookie": f"vvp_app_session={ck1}"})
        assert pa1.status_code == 200 and pa1.headers.get("X-Preview-Upstream", "").endswith(f":{s1.port}")
        pa2 = client.get("/api/v1/preview/authorize", headers={"Host": "other." + host1.split(".", 1)[1], "Cookie": f"vvp_app_session={ck1}"})
        assert pa2.status_code == 403

        # 内部上游绝对跳转 Location 重写回应用稳定 origin
        redir = client.get("/redirect-internal", headers={"Host": host1, "Cookie": f"vvp_app_session={ck1}"}, follow_redirects=False)
        assert redir.status_code in (301, 302, 303, 307, 308)
        loc = redir.headers.get("location", "")
        assert loc.startswith(f"http://{host1}") and "127.0.0.1" not in loc

        # 撤销访问：已建立 Cookie 立即拒绝，preview_authorize 也 403；再次签发 URL 不变
        stable_before = tk1["url"]
        client.delete(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth)
        after_revoke = client.get("/api/me", headers={"Host": host1, "Cookie": f"vvp_app_session={ck1}"})
        assert after_revoke.status_code in (401, 403)
        pa_after = client.get("/api/v1/preview/authorize", headers={"Host": host1, "Cookie": f"vvp_app_session={ck1}"})
        assert pa_after.status_code == 403
        again = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep1['id']}/access", headers=auth, json={})
        assert again.status_code == 200 and again.json()["url"] == stable_before and again.json().get("launch_url")


def test_share_lifecycle_and_bootstrap_session_independence(client, auth, project_id, origin_env):
    sink = []
    with _LocalHttpServer(_make_handler(sink)) as s1:
        sbx = _sandbox(project_id)
        ep = _declare(client, auth, project_id, sbx, s1.port)
        eid = ep["id"]
        base = f"/api/v1/projects/{project_id}/application-endpoints/{eid}"

        # viewer 有 endpoint.access 可为本人签发会话，但不能创建分享或改入口配置
        _vid, vh, _vu = _member(project_id, "viewer")
        vt = client.post(f"{base}/session-ticket", headers=vh, json={})
        assert vt.status_code == 200, vt.text
        assert client.post(f"{base}/shares", headers=vh, json={"ttl_seconds": 300}).status_code == 403
        assert client.patch(base, headers=vh, json={"name": "viewer改名"}).status_code == 403

        # delivery 创建分享
        _did, dh, _du = _member(project_id, "delivery")
        sh = client.post(f"{base}/shares", headers=dh, json={"ttl_seconds": 600, "label": "给客户的演示", "max_uses": 5})
        assert sh.status_code in (200, 201), sh.text
        share_data = sh.json()
        share_url = share_data["url"]
        share_id = share_data.get("share_id") or share_data.get("id")
        assert share_id and "ticket=" in share_url
        sp = urlsplit(share_url)
        share_token = sp.query.split("ticket=", 1)[1]

        lst = client.get(f"{base}/shares", headers=dh)
        assert lst.status_code == 200 and share_token not in lst.text and "token_hash" not in lst.text

        # 匿名访客打开分享 URL -> 获得仅限该端口的 share 会话
        with TestClient(app) as anon:
            anon_resp = anon.get(sp.path + "?" + sp.query, headers={"Host": sp.netloc}, follow_redirects=False)
            assert anon_resp.status_code in (302, 303, 307), anon_resp.text
            share_cookie = _extract_cookie_from_set_cookie(anon_resp.headers.get("set-cookie", ""))
            _bind_local_relay(eid, s1.port)
            ok_share = anon.get("/api/share-check", headers={"Host": sp.netloc, "Cookie": f"vvp_app_session={share_cookie}"})
            assert ok_share.status_code == 200

            # 同时建立一个本人 user 会话
            utk = client.post(f"{base}/session-ticket", headers=auth, json={}).json()
            user_cookie, uresp = _redeem_cookie(client, utk["launch_url"])
            # 伪造 bootstrap ticket 在兑换后立即过期：user 会话仍应有效（不受 120s 票据寿命影响）
            bootstrap_ticket_hash = token_hash(urlsplit(utk["launch_url"]).query.split("ticket=", 1)[1])
            with SessionLocal() as session:
                bt = session.scalar(select(AccessTicket).where(AccessTicket.token_hash == bootstrap_ticket_hash))
                bt.expires_at = utcnow() - dt.timedelta(seconds=10)
                session.commit()
            still_ok = client.get("/api/user-check", headers={"Host": sp.netloc, "Cookie": f"vvp_app_session={user_cookie}"})
            assert still_ok.status_code == 200

            # 撤销分享 -> 只连带失效 share 会话，不影响本人 user 会话
            rev = client.delete(f"{base}/shares/{share_id}", headers=dh)
            assert rev.status_code in (200, 204), rev.text
            share_after = anon.get("/api/share-check", headers={"Host": sp.netloc, "Cookie": f"vvp_app_session={share_cookie}"})
            assert share_after.status_code in (401, 403)
            user_still_ok = client.get("/api/user-check", headers={"Host": sp.netloc, "Cookie": f"vvp_app_session={user_cookie}"})
            assert user_still_ok.status_code == 200

        # 平台登出撤销本人 AccessSession：viewer 会话在 logout 后失效
        _vid2, vh2, _vu2 = _member(project_id, "viewer")
        vt2 = client.post(f"{base}/session-ticket", headers=vh2, json={}).json()
        vcookie, _ = _redeem_cookie(client, vt2["launch_url"])
        assert client.get("/api/me", headers={"Host": urlsplit(vt2["url"]).netloc, "Cookie": f"vvp_app_session={vcookie}"}).status_code == 200
        lout = client.post("/api/v1/auth/logout", headers=vh2)
        assert lout.status_code == 200
        after_logout = client.get("/api/me", headers={"Host": urlsplit(vt2["url"]).netloc, "Cookie": f"vvp_app_session={vcookie}"})
        assert after_logout.status_code in (401, 403)


def test_sandbox_stop_revokes_access_sessions_and_marks_endpoint_revoked(client, auth, project_id, origin_env):
    from app.sandbox.service import _revoke_sessions

    with _LocalHttpServer(_make_handler([])) as s1:
        sbx = _sandbox(project_id)
        ep = _declare(client, auth, project_id, sbx, s1.port)
        eid = ep["id"]
        tk = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{eid}/session-ticket", headers=auth, json={}).json()
        _bind_local_relay(eid, s1.port)
        cookie_val, _ = _redeem_cookie(client, tk["launch_url"])
        host = urlsplit(tk["url"]).netloc
        assert client.get("/api/ok", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"}).status_code == 200
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sbx)
            sandbox.state = "STOPPED"
            _revoke_sessions(session, sbx)
            session.commit()
        denied = client.get("/api/ok", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert denied.status_code in (401, 403)
        with SessionLocal() as session:
            sessions = session.scalars(select(AccessSession).where(AccessSession.endpoint_id == eid)).all()
            assert sessions and all(s.revoked_at is not None for s in sessions)
            assert session.get(ApplicationEndpoint, eid).access_state == "revoked"


def test_cross_project_nonmember_cannot_get_ticket_and_removal_invalidates_cookie(client, auth, project_id, origin_env):
    with _LocalHttpServer(_make_handler([])):
        sbx = _sandbox(project_id)
        ep = _declare(client, auth, project_id, sbx, 18099)
        uid, mh, _un = _member(project_id, "engineer")
        tk_resp = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep['id']}/session-ticket", headers=mh, json={})
        assert tk_resp.status_code == 200, tk_resp.text
        tk = tk_resp.json()
        cookie_val, _ = _redeem_cookie(client, tk["launch_url"])
        host = urlsplit(tk["url"]).netloc

        # 移除项目成员后旧 Cookie 立即失效且 session-ticket 返回 404
        with SessionLocal() as session:
            pm = session.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == uid))
            session.delete(pm)
            session.commit()
        denied = client.get("/api/me", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert denied.status_code in (401, 403)
        assert client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep['id']}/session-ticket", headers=mh, json={}).status_code == 404


def _gen_selfsigned_ca(tmp_path: Path) -> tuple[Path, ssl.SSLContext]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    import ipaddress

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VVP Test Only CA")])
    now = dt.datetime.now(dt.timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name).issuer_name(ca_name).public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(hours=2))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_pem = tmp_path / "ca.pem"
    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    key_pem = tmp_path / "key.pem"
    cert_pem = tmp_path / "srv.pem"
    key_pem.write_bytes(srv_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    cert_pem.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_pem), str(key_pem))
    return ca_pem, ctx


def test_https_upstream_requires_trusted_ca(client, auth, project_id, origin_env, monkeypatch, tmp_path):
    ca_pem, srv_ctx = _gen_selfsigned_ca(tmp_path)
    sink = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(sink, body_text=b'{"tls":"verified"}'))
    srv.socket = srv_ctx.wrap_socket(srv.socket, server_side=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        sbx = _sandbox(project_id)
        ep = _declare(client, auth, project_id, sbx, port, protocol="https", tls_server_name="127.0.0.1")
        # tls_server_name 通过 PATCH 写入（declare 若不支持该字段则用 with-policy/PATCH）
        patch_r = client.patch(f"/api/v1/projects/{project_id}/application-endpoints/{ep['id']}", headers=auth,
                               json={"protocol": "https", "tls_server_name": "127.0.0.1"})
        assert patch_r.status_code == 200, patch_r.text
        tk = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{ep['id']}/session-ticket", headers=auth, json={}).json()
        _bind_local_relay(ep['id'], port)
        cookie_val, _ = _redeem_cookie(client, tk["launch_url"])
        host = urlsplit(tk["url"]).netloc

        # 1) 未配置信任 CA：自签证书必须被拒绝并返回 502 UPSTREAM_TLS_UNTRUSTED，绝不静默放行
        r_untrusted = client.get("/api/secure", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert r_untrusted.status_code == 502, (r_untrusted.status_code, r_untrusted.text[:400])
        assert r_untrusted.json().get("error_code") == "UPSTREAM_TLS_UNTRUSTED", r_untrusted.text

        # 2) 配置自定义 CA bundle：证书链与 SAN 校验通过后正常访问
        monkeypatch.setenv("VVP_APP_UPSTREAM_CA_BUNDLE", str(ca_pem))
        get_settings.cache_clear()
        r_trusted = client.get("/api/secure", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"})
        assert r_trusted.status_code == 200, r_trusted.text
        assert r_trusted.json().get("tls") == "verified"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


def test_websocket_proxy_echo_and_revocation_live_disconnect(client, auth, project_id, origin_env):
    from websockets.sync.server import serve

    def ws_handler(ws):
        try:
            ws.send("hello")
            for msg in ws:
                ws.send(f"echo:{msg}")
        except Exception:
            pass

    server = serve(ws_handler, "127.0.0.1", 0)
    ws_port = server.socket.getsockname()[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        sbx = _sandbox(project_id)
        ep = _declare(client, auth, project_id, sbx, ws_port)
        eid = ep["id"]
        tk = client.post(f"/api/v1/projects/{project_id}/application-endpoints/{eid}/session-ticket", headers=auth, json={}).json()
        _bind_local_relay(eid, ws_port)
        cookie_val, _ = _redeem_cookie(client, tk["launch_url"])
        host = urlsplit(tk["url"]).netloc

        # 无 Cookie 直接连 WS 必须拒绝
        with pytest.raises(WebSocketDisconnect):
            with TestClient(app).websocket_connect("/api/ws", headers={"Host": host}):
                pass

        def do_revoke():
            with SessionLocal() as db:
                from sqlalchemy import update

                db.execute(update(AccessSession).where(AccessSession.endpoint_id == eid).values(revoked_at=utcnow()))
                db.commit()

        with TestClient(app).websocket_connect(
            "/api/ws", headers={"Host": host, "Cookie": f"vvp_app_session={cookie_val}"}
        ) as ws:
            assert ws.receive_text() == "hello"
            ws.send_text("v4-ping")
            assert ws.receive_text() == "echo:v4-ping"
            timer = threading.Timer(0.3, do_revoke)
            timer.start()
            t0 = time.monotonic()
            with pytest.raises(WebSocketDisconnect) as exc_info:
                while True:
                    ws.receive_text()
            elapsed = time.monotonic() - t0
            timer.cancel()
            assert elapsed < 4.5, f"撤销后 WebSocket 未及时断开: {elapsed:.2f}s"
            assert exc_info.value.code == 1008, f"撤销断流关闭码应为 1008: {exc_info.value.code}"
    finally:
        server.shutdown()
        t.join(timeout=5)


def test_probe_health_layers_and_tls_no_insecure_flag(client, auth, project_id, origin_env, monkeypatch):
    from app.sandbox import service as sandbox_service
    from app.workbench.endpoints import probe_endpoint

    sbx = _sandbox(project_id)
    ep = _declare(client, auth, project_id, sbx, 8080)
    eid = ep["id"]
    commands_seen: list[str] = []

    def fake_connector_factory(http_code: str, exit_code: int = 0, listen: str = "0.0.0.0:8080\n"):
        class Conn:
            def exec(self, command, timeout=30):
                commands_seen.append(command)
                if "ss -lnt" in command:
                    return types.SimpleNamespace(exit_code=0, stdout=listen, stderr="")
                return types.SimpleNamespace(exit_code=exit_code, stdout=http_code, stderr="ssl verify error" if exit_code == 60 else "")

            def close(self):
                pass

        return lambda session, sandbox: Conn()

    monkeypatch.setattr(sandbox_service, "_ssh_connector", fake_connector_factory("500"))
    with SessionLocal() as session:
        detail = probe_endpoint(session, session.get(ApplicationEndpoint, eid))
        ep_row = session.get(ApplicationEndpoint, eid)
        assert ep_row.probe_status == "HTTP_UNHEALTHY"
        layer_names = {x["layer"] for x in detail["layers"]}
        assert {"sandbox", "guest_listen", "guest_http", "health", "relay", "gateway"} <= layer_names
        assert ep_row.probe_detail.get("http_status") == 500
        session.commit()

    monkeypatch.setattr(sandbox_service, "_ssh_connector", fake_connector_factory("302"))
    with SessionLocal() as session:
        probe_endpoint(session, session.get(ApplicationEndpoint, eid))
        assert session.get(ApplicationEndpoint, eid).probe_status == "AUTH_OR_REDIRECT"
        session.commit()

    # 显式 expect_status 声明 302 为正常入口协议 -> REACHABLE，但仍不误报业务 PASS
    r_patch = client.patch(f"/api/v1/projects/{project_id}/application-endpoints/{eid}", headers=auth, json={"expect_status": [302]})
    assert r_patch.status_code == 200, r_patch.text
    with SessionLocal() as session:
        probe_endpoint(session, session.get(ApplicationEndpoint, eid))
        assert session.get(ApplicationEndpoint, eid).probe_status == "REACHABLE"
        session.commit()

    # HTTPS 探测禁止 curl -k；curl exit 60 归类 UPSTREAM_TLS_UNTRUSTED
    commands_seen.clear()
    monkeypatch.setattr(sandbox_service, "_ssh_connector", fake_connector_factory("000", exit_code=60))
    client.patch(f"/api/v1/projects/{project_id}/application-endpoints/{eid}", headers=auth, json={"protocol": "https", "expect_status": []})
    with SessionLocal() as session:
        probe_endpoint(session, session.get(ApplicationEndpoint, eid))
        row = session.get(ApplicationEndpoint, eid)
        assert row.probe_status != "REACHABLE"
        assert row.probe_detail.get("error_code") == "UPSTREAM_TLS_UNTRUSTED", row.probe_detail
        session.commit()
    curl_cmds = [c for c in commands_seen if "curl" in c]
    assert curl_cmds and all(" -k" not in c and " --insecure" not in c for c in curl_cmds), curl_cmds

    # 回归（recovery 实测抓到）：沙箱刚重启 SSH TCP 拒绝时 probe 不得冒泡 500，必须返回 GATEWAY_ERROR 分层
    import paramiko

    class RefusedConn:
        def exec(self, command, timeout=30):
            raise paramiko.ssh_exception.NoValidConnectionsError({("127.0.0.1", 22): "Connection refused"})

        def close(self):
            pass

    monkeypatch.setattr(sandbox_service, "_ssh_connector", lambda session, sandbox: RefusedConn())
    with SessionLocal() as session:
        detail_ref = probe_endpoint(session, session.get(ApplicationEndpoint, eid))
        row_ref = session.get(ApplicationEndpoint, eid)
        assert row_ref.probe_status == "GATEWAY_ERROR"
        assert detail_ref["layers"][0]["layer"] == "ssh" and "SSH" in detail_ref["next_step"]
        session.commit()


def test_entry_config_change_invalidates_signed_run_and_static_with_policy_route(client, auth, project_id, origin_env):
    with SessionLocal() as session:
        from app.models import Artifact, DeploymentRecipe, DeploymentRun, Product, ProductVersion, ValidationAttempt, ValidationTask

        sbx = Sandbox(project_id=project_id, name=f"cfg-{uuid.uuid4().hex[:6]}", state="RUNNING", backend="kvm", repro_status="VERIFIED")
        session.add(sbx)
        session.flush()
        prod = Product(project_id=project_id, name=f"cfg-p-{uuid.uuid4().hex[:5]}")
        session.add(prod)
        session.flush()
        ver = ProductVersion(product_id=prod.id, version="1.0")
        session.add(ver)
        session.flush()
        art = Artifact(project_id=project_id, product_version_id=ver.id, name="a.sh", kind="script", size_bytes=10, sha256="b" * 64, state="READY")
        session.add(art)
        session.flush()
        rec = DeploymentRecipe(project_id=project_id, product_version_id=ver.id, name="r", mode="native", version=1, state="published", spec={})
        session.add(rec)
        session.flush()
        task = ValidationTask(project_id=project_id, created_by=1, title="cfg", request_key=f"cfg-{uuid.uuid4().hex[:10]}", revision=1)
        session.add(task)
        session.flush()
        run = DeploymentRun(
            project_id=project_id, sandbox_id=sbx.id, product_version_id=ver.id, artifact_id=art.id, recipe_id=rec.id,
            mode="native", state="SUCCEEDED", check_generation=1, signed_check_generation=1, signoff_state="SIGNED",
            acceptance_signed_at=utcnow(), entry_config_revision=3, created_by=1,
        )
        session.add(run)
        session.flush()
        att = ValidationAttempt(task_id=task.id, revision=1, request_key=f"ca-{uuid.uuid4().hex[:10]}", binding={},
                                sandbox_id=sbx.id, deployment_run_id=run.id)
        session.add(att)
        session.commit()
        run_id, sbx_id = run.id, sbx.id

    # 静态 with-policy 路由不能被 /{endpoint_id} 捕获成 422
    wp = client.post(f"/api/v1/projects/{project_id}/application-endpoints/with-policy", headers=auth, json={
        "name": "策略入口", "port": 8091, "protocol": "http", "path": "/", "sandbox_id": sbx_id,
        "required": False, "entry_kind": "web", "expect_status": [200, 302], "health_path": "/healthz",
    })
    assert wp.status_code == 201, wp.text
    ep_id = wp.json()["id"]
    with SessionLocal() as session:
        # 将新入口绑定到已签 run 验证新增入口也使当前签验需复核
        ep_row = session.get(ApplicationEndpoint, ep_id)
        ep_row.deployment_run_id = run_id
        run_row = session.get(DeploymentRun, run_id)
        run_row.signoff_state = "SIGNED"
        run_row.signed_check_generation = run_row.check_generation
        run_row.acceptance_signed_at = utcnow()
        session.commit()

    r = client.patch(f"/api/v1/projects/{project_id}/application-endpoints/{ep_id}", headers=auth,
                     json={"expect_status": [200, 201], "path": "/v2", "name": "新名称"})
    assert r.status_code == 200, r.text
    with SessionLocal() as session:
        run_row = session.get(DeploymentRun, run_id)
        ep_row = session.get(ApplicationEndpoint, ep_id)
        assert run_row.signoff_state == "NEEDS_REVIEW", run_row.signoff_state
        assert run_row.entry_config_revision == 4, run_row.entry_config_revision
        assert ep_row.entry_revision >= 2
        assert ep_row.path == "/v2" and ep_row.expect_status == [200, 201]
        assert run_row.acceptance_signed_at is None

    # 审计 action 存在且无秘密
    with SessionLocal() as session:
        aud = session.scalar(select(AuditLog).where(AuditLog.action == "endpoint.update").limit(1))
        assert aud is not None
