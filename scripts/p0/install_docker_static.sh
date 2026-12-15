#!/usr/bin/env bash
# 在 Guest 内离线安装 Docker Engine（官方静态二进制包）并运行一个真实容器。
# 这条路径与平台设计一致：制品由外部传输进沙箱，Guest 无需访问公网仓库。
# 用法: install_docker_static.sh <docker-tgz> <image-tar> <evidence-dir>
set -uo pipefail

TGZ=${1:?缺少 docker 静态包}
IMAGE_TAR=${2:?缺少镜像 tar}
EVID=${3:?缺少证据目录}
mkdir -p "$EVID"

echo "=== 安装静态二进制 ===" | tee "$EVID/docker-static-install.log"
sudo tar -xzf "$TGZ" -C /usr/local/bin --strip-components=1 2>&1 | tee -a "$EVID/docker-static-install.log"
sudo chmod +x /usr/local/bin/docker /usr/local/bin/dockerd /usr/local/bin/containerd /usr/local/bin/runc /usr/local/bin/ctr 2>/dev/null || true
/usr/local/bin/docker --version | tee -a "$EVID/docker-static-install.log"

echo "=== 写 systemd 单元 ===" | tee -a "$EVID/docker-static-install.log"
sudo tee /etc/systemd/system/docker.service >/dev/null <<'UNIT'
[Unit]
Description=Docker Engine (static, vvp sandbox)
After=network-online.target

[Service]
Type=notify
ExecStart=/usr/local/bin/dockerd --host=unix:///var/run/docker.sock
ExecReload=/bin/kill -s HUP $MAINPID
LimitNOFILE=infinity
TasksMax=infinity
Delegate=yes
KillMode=process
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now docker 2>&1 | tee -a "$EVID/docker-static-install.log"
sleep 6
systemctl is-active docker | tee -a "$EVID/docker-static-install.log"
/usr/local/bin/docker info --format '{{.ServerVersion}} {{.Driver}} {{.CgroupVersion}} {{.OperatingSystem}}' 2>&1 | tee -a "$EVID/docker-static-install.log"

echo "=== 载入镜像（离线） ===" | tee -a "$EVID/docker-load.log"
/usr/local/bin/docker load -i "$IMAGE_TAR" 2>&1 | tee -a "$EVID/docker-load.log"
/usr/local/bin/docker images 2>&1 | tee -a "$EVID/docker-load.log"

echo "=== 运行容器 ===" | tee -a "$EVID/docker-run.log"
mkdir -p /home/vvp/site
printf '%s\n' '<html><body><h1>vvp docker deploy ok</h1></body></html>' >/home/vvp/site/index.html
/usr/local/bin/docker rm -f vvp-web >/dev/null 2>&1 || true
/usr/local/bin/docker run -d --name vvp-web -p 8080:80 -v /home/vvp/site:/usr/share/nginx/html:ro nginx:1.27-alpine 2>&1 | tee -a "$EVID/docker-run.log"
sleep 6
/usr/local/bin/docker ps --format '{{.Names}} {{.Image}} {{.Status}} {{.Ports}}' 2>&1 | tee -a "$EVID/docker-ps.txt"
curl -sS -m 10 http://127.0.0.1:8080/ >"$EVID/docker-curl-inside.txt" 2>&1
curl -sS -m 10 -o /dev/null -w 'http_code=%{http_code}\n' http://127.0.0.1:8080/ >>"$EVID/docker-curl-inside.txt" 2>&1
