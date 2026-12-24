"""原生安装 B/S 样例：登录/会话/业务记录（SQLite 持久化），由 systemd 托管运行。"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import secrets
import sqlite3
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

USER = "demo"
PASSWORD = "Demo@12345"
SALT = "native-demo-salt"
TITLE = "原生安装样例系统"
DATA_PATH = "/var/lib/vvp-native-demo/data.db"
_DATASET_LOCK = threading.Lock()
_DATASET_CACHE: dict | None = None


def dataset_stats(dataset_dir: str) -> dict:
    """真实读取并校验交付的离线资料库文件（不是空壳占位）。"""
    global _DATASET_CACHE
    if _DATASET_CACHE is not None:
        return _DATASET_CACHE
    with _DATASET_LOCK:
        if _DATASET_CACHE is not None:
            return _DATASET_CACHE
        files = sorted(glob.glob(os.path.join(dataset_dir, "**", "*.bin"), recursive=True))
        digest = hashlib.sha256()
        total = 0
        for path in files:
            with open(path, "rb") as handle:
                for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                    digest.update(block)
                    total += len(block)
        _DATASET_CACHE = {"files": len(files), "total_bytes": total, "sha256": digest.hexdigest(), "dir": dataset_dir}
        return _DATASET_CACHE

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>原生安装样例系统</title>
<style>
body{font-family:"Segoe UI","Microsoft YaHei",sans-serif;background:#f2f6fb;color:#182335;margin:0}
main{max-width:640px;margin:6vh auto;background:#fff;border-radius:10px;padding:24px 28px;box-shadow:0 8px 30px #1020401a}
header{display:flex;justify-content:space-between;align-items:center}
h1{font-size:22px;margin:0}form{display:grid;gap:12px;margin:14px 0}
label{display:grid;gap:4px;font-size:14px}
input{padding:8px 10px;border:1px solid #9baac0;border-radius:6px;font:inherit}
button{background:#17654c;color:#fff;border:0;border-radius:6px;padding:8px 16px;font:inherit;cursor:pointer}
#logout{background:#64748b}ul{list-style:none;padding:0;margin:14px 0;display:grid;gap:8px}
li{padding:10px 12px;background:#f2faf6;border-radius:6px;border:1px solid #cfe6da}
.error{color:#9d293b;margin:0;min-height:1.2em}.muted{color:#5c6c83;font-size:13px}[hidden]{display:none!important}
</style></head>
<body><main>
<header><h1 id="app-title">__TITLE__</h1><button id="logout" type="button" hidden data-testid="logout">注销</button></header>
<section id="login-panel"><h2>登录</h2>
<form id="login-form" data-testid="login-form">
<label>用户名 <input id="username" autocomplete="username" value="demo" required></label>
<label>密码 <input id="password" type="password" autocomplete="current-password" required></label>
<button type="submit" data-testid="login-submit">登录</button><p id="login-error" class="error" role="alert"></p></form>
<p class="muted">测试账号：demo / Demo@12345</p></section>
<section id="app-panel" hidden>
<form id="record-form" data-testid="record-form"><label>资产名称 <input id="record-title" maxlength="160" required placeholder="例如：原生交付测试资产" /></label>
<button type="submit" data-testid="record-submit">登记记录</button></form>
<ul id="records" data-testid="records"></ul>
<p class="muted">共 <output id="record-count" data-testid="record-count">0</output> 条记录（SQLite 持久化）</p>
<p class="muted" id="dataset-info" data-testid="dataset-info">正在读取交付资料库…</p></section>
</main><script>
const q=s=>document.querySelector(s);const api=async(p,o={})=>{const r=await fetch(p,{credentials:'same-origin',headers:o.body?{'Content-Type':'application/json'}:undefined,...o});const d=await r.json().catch(()=>({}));if(!r.ok){const e=new Error(d.error||('HTTP '+r.status));e.status=r.status;throw e}return d};
const showLogin=()=>{q('#login-panel').hidden=false;q('#app-panel').hidden=true;q('#logout').hidden=true};
async function loadRecords(){const d=await api('/api/records');q('#records').replaceChildren(...(d.records||[]).map(x=>{const li=document.createElement('li');li.dataset.id=x.id;li.textContent=x.title+' · '+x.created_by+' · '+x.created_at;return li}));q('#record-count').textContent=String((d.records||[]).length)}
async function loadDataset(){try{const d=await api('/api/dataset');q('#dataset-info').textContent='离线资料库：'+d.files+' 个文件 · '+(d.total_bytes/1073741824).toFixed(3)+' GiB · SHA-256 '+d.sha256.slice(0,16)+'…'}catch(f){q('#dataset-info').textContent='资料库读取失败：'+f.message}}
const showApp=async me=>{q('#login-panel').hidden=true;q('#app-panel').hidden=false;q('#logout').hidden=false;if(me.app)q('#app-title').textContent=me.app;await Promise.all([loadRecords(),loadDataset()])};
q('#login-form').addEventListener('submit',async e=>{e.preventDefault();q('#login-error').textContent='';try{await api('/api/login',{method:'POST',body:JSON.stringify({username:q('#username').value.trim(),password:q('#password').value})});await showApp(await api('/api/me'))}catch(f){q('#login-error').textContent=f.status===401?'用户名或密码错误':'登录失败：'+f.message}});
q('#record-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/api/records',{method:'POST',body:JSON.stringify({title:q('#record-title').value.trim()})});q('#record-title').value='';await loadRecords()}catch(f){if(f.status===401)showLogin();else alert('登记失败：'+f.message)}});
q('#logout').addEventListener('click',async()=>{await api('/api/logout',{method:'POST'});showLogin()});
(async()=>{try{await showApp(await api('/api/me'))}catch{showLogin()}})();
</script></body></html>"""


def digest(password: str) -> str:
    return hashlib.sha256((SALT + password).encode()).hexdigest()


def load_title(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.strip().startswith("app_name:"):
                    value = line.split(":", 1)[1].strip().strip('"\'')
                    if value:
                        return value
    except OSError:
        pass
    return TITLE


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DATA_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    directory = os.path.dirname(DATA_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with db() as conn:
        conn.execute("create table if not exists users (username text primary key, digest text not null)")
        conn.execute("create table if not exists sessions (token text primary key, username text not null, created_at text default current_timestamp)")
        conn.execute("create table if not exists records (id integer primary key autoincrement, title text not null, created_by text not null, created_at text default current_timestamp)")
        conn.execute("insert or ignore into users values (?, ?)", (USER, digest(PASSWORD)))


def make_handler(title: str, dataset_dir: str = "/opt/vvp-native-app/data"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "vvp-native-demo/1.0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, body, extra=None, content_type="application/json; charset=utf-8"):
            payload = body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            for key, value in extra or []:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def _json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 65536:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode())
            except Exception:
                return {}

        def _session(self):
            cookie = SimpleCookie(self.headers.get("Cookie") or "")
            morsel = cookie.get("sid")
            if not morsel or not morsel.value:
                return None
            with db() as conn:
                row = conn.execute("select username from sessions where token = ?", (morsel.value,)).fetchone()
            return row["username"] if row else None

        def do_GET(self):  # noqa: N802
            path = urlsplit(self.path).path
            if path in {"/", "/index.html"}:
                self._send(200, PAGE.replace("__TITLE__", title), content_type="text/html; charset=utf-8")
                return
            if path == "/api/health":
                with db() as conn:
                    conn.execute("select 1").fetchone()
                self._send(200, {"status": "ok", "db": "up", "app": title})
                return
            if path == "/api/me":
                user = self._session()
                if not user:
                    self._send(401, {"error": "unauthenticated"})
                else:
                    self._send(200, {"user": user, "app": title})
                return
            if path == "/api/records":
                if not self._session():
                    self._send(401, {"error": "unauthenticated"})
                    return
                with db() as conn:
                    rows = conn.execute("select id, title, created_by, created_at from records order by id desc limit 50").fetchall()
                self._send(200, {"records": [dict(row) for row in rows]})
                return
            if path == "/api/dataset":
                if not self._session():
                    self._send(401, {"error": "unauthenticated"})
                    return
                self._send(200, dataset_stats(dataset_dir))
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self):  # noqa: N802
            path = urlsplit(self.path).path
            body = self._json()
            if path == "/api/login":
                username = str(body.get("username") or "")
                password = str(body.get("password") or "")
                with db() as conn:
                    row = conn.execute("select digest from users where username = ?", (username,)).fetchone()
                    if not row or row["digest"] != digest(password):
                        self._send(401, {"error": "invalid_credentials"})
                        return
                    token = secrets.token_urlsafe(24)
                    conn.execute("insert into sessions(token, username) values (?, ?)", (token, username))
                self._send(200, {"user": username, "app": title}, [("Set-Cookie", f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600")])
                return
            if path == "/api/logout":
                cookie = SimpleCookie(self.headers.get("Cookie") or "")
                morsel = cookie.get("sid")
                if morsel and morsel.value:
                    with db() as conn:
                        conn.execute("delete from sessions where token = ?", (morsel.value,))
                self._send(200, {"ok": True}, [("Set-Cookie", "sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")])
                return
            if path == "/api/records":
                user = self._session()
                if not user:
                    self._send(401, {"error": "unauthenticated"})
                    return
                record_title = str(body.get("title") or "").strip()
                if not record_title or len(record_title) > 160:
                    self._send(422, {"error": "title_required"})
                    return
                with db() as conn:
                    cursor = conn.execute("insert into records(title, created_by) values (?, ?)", (record_title, user))
                    record_id = cursor.lastrowid
                self._send(201, {"record": {"id": record_id, "title": record_title, "created_by": user}})
                return
            self._send(404, {"error": "not_found"})

    return Handler


def main() -> None:
    global DATA_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--data", default=DATA_PATH)
    parser.add_argument("--config", default="/opt/vvp-native-app/app.yaml")
    parser.add_argument("--dataset", default="/opt/vvp-native-app/data")
    args = parser.parse_args()
    DATA_PATH = args.data
    init_db()
    title = load_title(args.config)
    ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(title, args.dataset)).serve_forever()


if __name__ == "__main__":
    threading.current_thread().name = "vvp-native-demo"
    main()
