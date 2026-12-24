"""Small offline browser app that stores an upload and announces its digest."""
import base64
import hashlib
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


DATA = Path(__file__).with_suffix(".upload")
PAGE = b"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Guest upload receipt</title>
<link rel="stylesheet" href="receipt.css"><main><h1>Guest upload receipt</h1>
<form><label>Evidence file <input type="file" required></label><button>Store file</button></form>
<p>Saved SHA-256 <output id="file-digest"></output></p>
<p>WebSocket receipt <output id="socket-digest"></output></p></main><script src="receipt.js" defer></script></html>"""
STYLE = b"body { background: #eef2ff; color: #1e293b; font: 18px system-ui; padding: 40px; }"
SCRIPT = b"""const saved = document.querySelector('#file-digest');
fetch('receipt').then(response => response.json()).then(value => { saved.value = value.sha256; });
document.querySelector('form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = document.querySelector('input').files[0];
  const response = await fetch('receipt', { method: 'POST', body: file });
  if (!response.ok) throw new Error('Guest could not store selected file');
  saved.value = (await response.json()).sha256;
  const url = new URL('live', location.href);
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const connection = new WebSocket(url);
  connection.addEventListener('message', event => {
    document.querySelector('#socket-digest').value = event.data;
    connection.close();
  });
});"""


class ReceiptHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def respond(self, status, content_type, body=b"", **headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def receipt(self):
        data = DATA.read_bytes() if DATA.is_file() else b""
        return {"sha256": hashlib.sha256(data).hexdigest() if data else "", "bytes": len(data),
                "cookie_received": "Cookie" in self.headers}

    def do_GET(self):
        match urlsplit(self.path).path:
            case "/":
                self.respond(302, "text/plain", Location="/receipts/index.html")
            case "/receipts/index.html":
                self.respond(200, "text/html; charset=utf-8", PAGE, Set_Cookie="guest_receipt=sample; Path=/; HttpOnly")
            case "/receipts/receipt.css":
                self.respond(200, "text/css", STYLE)
            case "/receipts/receipt.js":
                self.respond(200, "application/javascript", SCRIPT)
            case "/receipts/receipt":
                self.respond(200, "application/json", json.dumps(self.receipt()).encode())
            case "/receipts/live":
                self.notify_digest()
            case _:
                self.respond(404, "text/plain")

    def do_POST(self):
        if urlsplit(self.path).path != "/receipts/receipt":
            self.respond(404, "text/plain")
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 1 <= length <= 1024 * 1024:
            self.close_connection = True
            self.respond(413, "text/plain", Connection="close")
            return
        upload = DATA.with_suffix(".part")
        upload.write_bytes(self.rfile.read(length))
        upload.replace(DATA)
        self.respond(201, "application/json", json.dumps(self.receipt()).encode())

    def notify_digest(self):
        key = self.headers.get("Sec-WebSocket-Key")
        digest = self.receipt()["sha256"].encode("ascii")
        if not key or self.headers.get("Upgrade", "").lower() != "websocket" or not digest:
            self.respond(400, "text/plain")
            return
        # This endpoint sends one receipt notification in a single unmasked server frame.
        accepted = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(accepted).decode("ascii"))
        self.end_headers()
        self.wfile.write(bytes((0x81, len(digest))) + digest + b"\x88\x02\x03\xe8")
        self.close_connection = True


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), ReceiptHandler).serve_forever()
