#!/usr/bin/env bash
# 原生交付样例安装脚本：使用相对目录、创建 systemd 服务、数据目录持久化。
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/vvp-native-app"
DATA_DIR="/var/lib/vvp-native-demo"
SERVICE="vvp-native-demo.service"
echo "install.sh args: $* ; BASE_DIR=${BASE_DIR}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required on target system" >&2
  exit 2
fi

install -d -m 0755 "$APP_DIR" "$DATA_DIR"
install -m 0644 "$BASE_DIR/app/app.py" "$APP_DIR/app.py"
install -m 0644 "$BASE_DIR/config/app.yaml" "$APP_DIR/app.yaml"

if ! id vvpapp >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin vvpapp
fi
chown -R vvpapp:vvpapp "$DATA_DIR"

cat > "/etc/systemd/system/${SERVICE}" <<UNIT
[Unit]
Description=VVP native demo delivery application
After=network.target

[Service]
User=vvpapp
WorkingDirectory=${APP_DIR}
ExecStart=/usr/bin/python3 ${APP_DIR}/app.py --port 8081 --data ${DATA_DIR}/data.db --config ${APP_DIR}/app.yaml --dataset ${BASE_DIR}/data
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now "${SERVICE}"

python3 - "${SERVICE}" <<'PROBE'
import sys, time, urllib.request
service = sys.argv[1]
for _ in range(30):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8081/api/health", timeout=2) as response:
            if response.status == 200:
                print("native demo is healthy")
                raise SystemExit(0)
    except Exception:
        time.sleep(1)
print("native demo service did not become healthy", file=sys.stderr)
raise SystemExit(1)
PROBE
