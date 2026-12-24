"""vvp native demo app. Persist real writes within the Guest."""
import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = b"""<!doctype html><meta charset=utf-8><title>Delivery check</title>
<style>body{font:18px system-ui;margin:10vh auto;max-width:38rem;color:#153452}
button{font:inherit;background:#14604d;color:white;border:0;border-radius:5px;padding:10px 24px}</style>
<h1>Delivery check</h1><p>Stored requests: <output></output></p>
<button>Record a request</button>
<script>async function show(method){const r=await fetch('requests',{method});
document.querySelector('output').textContent=(await r.json()).count}
document.querySelector('button').onclick=()=>show('POST');show('GET')</script>"""


class Handler(BaseHTTPRequestHandler):
    def respond(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.respond(PAGE, "text/html")
        elif self.path == "/requests":
            self.requests(False)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/requests":
            self.requests(True)
        else:
            self.send_error(404)

    def requests(self, insert):
        with sqlite3.connect("/opt/vvp-app/visits.db") as db:
            db.execute("create table if not exists visits (at text default current_timestamp)")
            if insert:
                db.execute("insert into visits default values")
            count = db.execute("select count(*) from visits").fetchone()[0]
        self.respond(json.dumps({"count": count}).encode(), "application/json")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
