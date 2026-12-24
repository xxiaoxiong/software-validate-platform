#!/usr/bin/env bash
# 慢启动样例：systemd 立即 active，但应用端口延迟 8 秒才开始监听（E16 健康等待）。
set -euo pipefail
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required on target system" >&2
  exit 2
fi
install -d -m 0755 /opt/vvp-slow-app
cat > /opt/vvp-slow-app/server.py <<'PY'
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

time.sleep(8)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"slow-start-ready\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


HTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
PY
cat > /etc/systemd/system/vvp-slow-demo.service <<'UNIT'
[Unit]
Description=VVP slow start demo
After=network.target

[Service]
User=root
ExecStart=/usr/bin/python3 /opt/vvp-slow-app/server.py
Restart=no

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now vvp-slow-demo.service
echo "slow-start service started (port opens after 8s warmup)"
