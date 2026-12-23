"""Docker 多服务交付样例后端：真实 PostgreSQL 会话/记录 API（仅 JS 静态前端与同源 /api）。"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import psycopg

DB_DSN = os.environ.get("DATABASE_URL", "postgresql://demo:demo-pass-local@db:5432/demo")
CONFIG_PATH = os.environ.get("APP_CONFIG", "/srv/config/app.yaml")
DATASET_DIR = os.environ.get("DATASET_DIR", "/srv/app/data")
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "/var/lib/vvp-uploads")
USER = "demo"
PASSWORD = "Demo@12345"
SALT = "demo-sample-salt"
_DATASET_LOCK = threading.Lock()
_DATASET_CACHE: dict | None = None
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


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


def dataset_stats() -> dict:
    """真实读取并校验交付的离线资料库文件（不是空壳占位）。"""
    global _DATASET_CACHE
    if _DATASET_CACHE is not None:
        return _DATASET_CACHE
    with _DATASET_LOCK:
        if _DATASET_CACHE is not None:
            return _DATASET_CACHE
        files = sorted(glob.glob(os.path.join(DATASET_DIR, "**", "*.bin"), recursive=True))
        digest = hashlib.sha256()
        total = 0
        for path in files:
            with open(path, "rb") as handle:
                for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                    digest.update(block)
                    total += len(block)
        _DATASET_CACHE = {"files": len(files), "total_bytes": total, "sha256": digest.hexdigest(), "dir": DATASET_DIR}
        return _DATASET_CACHE


def init_db() -> None:
    last = None
    for _ in range(90):
        try:
            with connect() as conn:
                conn.execute("create table if not exists users (username text primary key, digest text not null)")
                conn.execute("create table if not exists sessions (token text primary key, username text not null, created_at timestamptz default now())")
                conn.execute("create table if not exists records (id serial primary key, title text not null, created_by text not null, created_at timestamptz default now())")
                conn.execute("create table if not exists attachments (id serial primary key, name text not null, size_bytes bigint not null, sha256 text not null, path text not null, created_by text not null, created_at timestamptz default now())")
                conn.execute("insert into users values (%s, %s) on conflict (username) do nothing", (USER, digest(PASSWORD)))
            os.makedirs(UPLOAD_DIR, exist_ok=True)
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

    def _ws_send(self, text: str) -> None:
        payload = text.encode()
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header += length.to_bytes(2, "big")
        else:
            header.append(127)
            header += length.to_bytes(8, "big")
        self.wfile.write(bytes(header) + payload)
        self.wfile.flush()

    def _ws_read(self):
        head = self.rfile.read(2)
        if len(head) < 2:
            return None
        first, second = head
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = int.from_bytes(self.rfile.read(2), "big")
        elif length == 127:
            length = int.from_bytes(self.rfile.read(8), "big")
        mask = self.rfile.read(4) if masked else b""
        data = self.rfile.read(length)
        if masked:
            data = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        return opcode, data

    def _websocket(self, user: str) -> None:
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self._send(400, {"error": "bad_websocket"})
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self._ws_send(json.dumps({"type": "hello", "user": user, "app": TITLE}, ensure_ascii=False))
        while True:
            frame = self._ws_read()
            if frame is None:
                break
            opcode, data = frame
            if opcode == 0x8:
                break
            if opcode == 0x1:
                self._ws_send("echo:" + data.decode("utf-8", errors="replace"))
        self.close_connection = True

    def _sse(self, user: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        for seq in range(3):
            chunk = f"id: {seq}\ndata: {json.dumps({'seq': seq, 'user': user, 'app': TITLE}, ensure_ascii=False)}\n\n".encode()
            self.wfile.write(chunk)
            self.wfile.flush()
            time.sleep(0.15)
        self.close_connection = True

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/health":
            with connect() as conn:
                conn.execute("select 1").fetchone()
            self._send(200, {"status": "ok", "db": "up", "app": TITLE})
            return
        user = self._session()
        if path == "/api/ws":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            self._websocket(user)
            return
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
        if path == "/api/dataset":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            self._send(200, dataset_stats())
            return
        if path == "/api/events":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            self._sse(user)
            return
        if path.startswith("/api/attachments/"):
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            tail = path[len("/api/attachments/"):]
            parts = tail.split("/")
            if len(parts) == 1 and parts[0].isdigit():
                with connect() as conn:
                    row = conn.execute("select id, name, size_bytes, sha256, created_at from attachments where id = %s", (int(parts[0]),)).fetchone()
                if not row:
                    self._send(404, {"error": "not_found"})
                else:
                    self._send(200, {"id": row[0], "name": row[1], "size_bytes": row[2], "sha256": row[3], "created_at": str(row[4])})
                return
            if len(parts) == 2 and parts[0].isdigit() and parts[1] == "download":
                with connect() as conn:
                    row = conn.execute("select name, size_bytes, path from attachments where id = %s", (int(parts[0]),)).fetchone()
                if not row or not os.path.exists(row[2]):
                    self._send(404, {"error": "not_found"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{row[0]}"')
                self.send_header("Content-Length", str(row[1]))
                self.end_headers()
                with open(row[2], "rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        self.wfile.write(block)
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
        if path == "/api/attachments":
            if not user:
                self._send(401, {"error": "unauthenticated"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 256 * 1024 * 1024:
                self._send(413, {"error": "attachment_size_invalid"})
                return
            name = unquote(self.headers.get("X-Filename") or "upload.bin").strip()[:160] or "upload.bin"
            target = os.path.join(UPLOAD_DIR, uuid.uuid4().hex + ".bin")
            hasher = hashlib.sha256()
            remaining = length
            with open(target, "wb") as handle:
                while remaining > 0:
                    block = self.rfile.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    handle.write(block)
                    hasher.update(block)
                    remaining -= len(block)
            if remaining != 0:
                os.unlink(target)
                self._send(400, {"error": "attachment_incomplete"})
                return
            sha = hasher.hexdigest()
            with connect() as conn:
                row = conn.execute(
                    "insert into attachments(name, size_bytes, sha256, path, created_by) values (%s, %s, %s, %s, %s) returning id",
                    (name, length, sha, target, user)).fetchone()
            self._send(201, {"id": row[0], "name": name, "size_bytes": length, "sha256": sha})
            return
        self._send(404, {"error": "not_found"})


if __name__ == "__main__":
    init_db()
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
