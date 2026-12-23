"""Docker 多服务交付样例后端：真实 PostgreSQL 会话/记录 API（仅 JS 静态前端与同源 /api）。"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import psycopg

DB_DSN = os.environ.get("DATABASE_URL", "postgresql://demo:demo-pass-local@db:5432/demo")
CONFIG_PATH = os.environ.get("APP_CONFIG", "/srv/config/app.yaml")
USER = "demo"
PASSWORD = "Demo@12345"
SALT = "demo-sample-salt"


def load_title() -> str:
    title = os.environ.get("APP_NAME", "").strip()
    try:
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            for line in handle:
                if line.strip().startswith("app_name:"):
                    configured = line.split(":", 1)[1].strip().strip('"\'')
                    if configured:
                        return configured
    except OSError:
        pass
    return title or "交付示例资产登记"


TITLE = load_title()


def digest(password: str) -> str:
    return hashlib.sha256((SALT + password).encode()).hexdigest()


def connect() -> psycopg.Connection:
    return psycopg.connect(DB_DSN, autocommit=True, connect_timeout=3)


def init_db() -> None:
    last = None
    for _ in range(90):
        try:
            with connect() as conn:
                conn.execute("create table if not exists users (username text primary key, digest text not null)")
                conn.execute("create table if not exists sessions (token text primary key, username text not null, created_at timestamptz default now())")
                conn.execute("create table if not exists records (id serial primary key, title text not null, created_by text not null, created_at timestamptz default now())")
                conn.execute("insert into users values (%s, %s) on conflict (username) do nothing", (USER, digest(PASSWORD)))
            return
        except Exception as exc:  # 等待数据库容器就绪
            last = exc
            time.sleep(1)
    raise SystemExit(f"db unavailable: {last}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "vvp-demo-api/2.1"

    def log_message(self, fmt, *args):  # 不输出访问日志到控制面
        pass

    def _send(self, status: int, body: dict, extra_headers: list[tuple[str, str]] | None = None) -> None:
        payload = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, value in extra_headers or []:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 65536:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except Exception:
            return {}

    def _session(self) -> str | None:
        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        morsel = cookie.get("sid")
        if not morsel or not morsel.value:
            return None
        with connect() as conn:
            row = conn.execute("select username from sessions where token = %s", (morsel.value,)).fetchone()
        return row[0] if row else None

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/health":
            with connect() as conn:
                conn.execute("select 1").fetchone()
            self._send(200, {"status": "ok", "db": "up", "app": TITLE})
            return
        user = self._session()
        if path == "/api/me":
            if not user:
                self._send(401, {"error": "unauthenticated"})
            else:
                self._send(200, {"user": user, "app": TITLE})
            return
        if path == "/api/records":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            with connect() as conn:
                rows = conn.execute("select id, title, created_by, to_char(created_at, 'YYYY-MM-DD HH24:MI:SS') from records order by id desc limit 50").fetchall()
            self._send(200, {"records": [{"id": r[0], "title": r[1], "created_by": r[2], "created_at": r[3]} for r in rows]})
            return
        self._send(404, {"error": "not_found"})

    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        body = self._json()
        if path == "/api/login":
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
            with connect() as conn:
                row = conn.execute("select digest from users where username = %s", (username,)).fetchone()
                if not row or row[0] != digest(password):
                    self._send(401, {"error": "invalid_credentials"})
                    return
                token = secrets.token_urlsafe(24)
                conn.execute("insert into sessions(token, username) values (%s, %s)", (token, username))
            self._send(200, {"user": username, "app": TITLE}, [("Set-Cookie", f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600")])
            return
        if path == "/api/logout":
            cookie = SimpleCookie(self.headers.get("Cookie") or "")
            morsel = cookie.get("sid")
            if morsel and morsel.value:
                with connect() as conn:
                    conn.execute("delete from sessions where token = %s", (morsel.value,))
            self._send(200, {"ok": True}, [("Set-Cookie", "sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")])
            return
        user = self._session()
        if path == "/api/records":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            title = str(body.get("title") or "").strip()
            if not title or len(title) > 160:
                self._send(422, {"error": "title_required"})
                return
            with connect() as conn:
                row = conn.execute("insert into records(title, created_by) values (%s, %s) returning id, title, created_by", (title, user)).fetchone()
            self._send(201, {"record": {"id": row[0], "title": row[1], "created_by": row[2]}})
            return
        self._send(404, {"error": "not_found"})


if __name__ == "__main__":
    init_db()
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
