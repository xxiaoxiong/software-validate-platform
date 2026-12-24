"""AT-14 干净 Linux Guest 按 README 离线部署平台（真实 KVM Guest）。

步骤：
  1) 新建干净 KVM Guest（镜像由沙箱模板决定，默认 Ubuntu 22.04.5；可用 VVP_TEMPLATE_ID
     与 AT14_EXPECT_OS 切换到其它已登记发行版，20G 盘，无 Docker）；
  2) 上传离线部署包与镜像 tar，安装 Docker 静态包 + compose 插件；
  3) docker load → 校验 compose config → up -d（postgres/migrate/backend/worker/gateway）；
  4) 创建管理员，Guest 内验证 healthz/readyz/version/metrics/登录/网关页面与迁移版本；
  5) 记录证据并删除 Guest。

环境说明：这是虚拟化 KVM Guest，不是物理服务器；结论按“真实 Linux 环境（虚拟化）”记录，
物理机/客户硬件仍需单独复核。

用法（backend 目录下，需把 backend 加入 PYTHONPATH 才能 import app.*）：
  set PYTHONPATH=.
  ..\\.venv\\Scripts\\python.exe ..\\scripts\\p8\\at14_clean_guest_deploy.py [证据目录]
可选环境变量：VVP_TEMPLATE_ID（默认 2）、AT14_EXPECT_OS（默认 Ubuntu 22.04）、
AT14_WEB=1（等待真实浏览器 E2E 结果）、AT14_WEB_PORT、AT14_WEB_TIMEOUT、
AT14_RESTART=0（跳过宿主重启恢复验证，默认执行）、AT14_ALT_PORTS=0（跳过非默认端口部署验证，默认执行）、
AT14_AGENT=1（额外安装 Host Agent 到 systemd 并验证 Socket/TCP/Bearer 与重启自启，默认关闭）。
"""
from __future__ import annotations

import io
import subprocess
import json
import os
import secrets
import select
import shlex
import socket
import sys
import tempfile
import threading
import time
import ipaddress
from pathlib import Path
from typing import Any

import httpx
import paramiko

API = os.environ.get("VVP_API_BASE", "http://127.0.0.1:8000/api/v1")
PROJECT_ID = int(os.environ.get("VVP_PROJECT_ID", "1"))
TEMPLATE_ID = int(os.environ.get("VVP_TEMPLATE_ID", "2"))
# 部署宿主 OS 由沙箱模板镜像决定（22.04 / 24.04 等）：断言值必须与本次所用镜像一致，
# 避免用 22.04 的结论冒充其它发行版。
EXPECTED_OS = os.environ.get("AT14_EXPECT_OS", "Ubuntu 22.04")
EXPECTED_HEAD = os.environ.get("AT14_EXPECT_HEAD", "d4e6f8a1b2c3")
ROOT = Path(__file__).resolve().parents[2]
EVID = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "artifacts/test-evidence/at14-clean-guest")
EVID.mkdir(parents=True, exist_ok=True)
TIMELINE = EVID / "timeline.log"
STAMP = time.strftime("%H%M%S")
OFFLINE_DIR = Path(os.environ.get("VVP_OFFLINE_DIR", str(ROOT / "artifacts/offline")))
IMAGES = OFFLINE_DIR / "platform-images.tar"
BUNDLE = OFFLINE_DIR / "platform-bundle.tar.gz"
CHECKS: dict[str, bool] = {}
GUEST_OS = ""
ADMIN_PASSWORD = "Aa" + secrets.token_urlsafe(18)
STARTED = time.strftime("%Y-%m-%dT%H:%M:%S%z")

# Guest 为离线镜像，不保证存在 curl；统一用 python3 做 HTTP 探测（Ubuntu cloud image 自带 python3）。
HTTP_PROBE_SRC = '''import sys, urllib.request, urllib.error

url = sys.argv[1]
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 4000
data = sys.argv[3].encode("utf-8") if len(sys.argv) > 3 else None
headers = {"Content-Type": "application/json"} if data else {}
req = urllib.request.Request(url, data=data, headers=headers)
try:
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read(limit + 1)
        sys.stdout.write("STATUS=%d\\n" % resp.status)
        sys.stdout.write(body[:limit].decode("utf-8", "replace"))
except urllib.error.HTTPError as exc:
    sys.stdout.write("STATUS=%d\\n" % exc.code)
    sys.stdout.write(exc.read(limit).decode("utf-8", "replace"))
'''

# Host Agent 探针：同时支持 Unix Socket 与 TCP+Bearer，用于验证安装脚本的鉴权边界。
AGENT_PROBE_SRC = '''import socket, sys

mode = sys.argv[1]
target = sys.argv[2]
token = sys.argv[3] if len(sys.argv) > 3 else ""


def http_get(sock: socket.socket, host: str, extra: str) -> tuple[int, str]:
    req = "GET /v1/ping HTTP/1.1\\r\\nHost: %s\\r\\nConnection: close\\r\\n%s\\r\\n" % (host, extra)
    sock.sendall(req.encode())
    data = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, body = data.partition(b"\\r\\n\\r\\n")
    parts = head.split(b" ")
    status = int(parts[1]) if len(parts) > 1 else 0
    return status, body.decode("utf-8", "replace")


try:
    if mode == "unix":
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(target)
        code, body = http_get(sock, "localhost", "")
    else:
        host, port = target.rsplit(":", 1)
        sock = socket.create_connection((host, int(port)), timeout=10)
        extra = ("Authorization: Bearer %s\\r\\n" % token) if token else ""
        code, body = http_get(sock, host + ":" + port, extra)
    print("STATUS=%d" % code)
    print(body[:400])
except Exception as exc:
    print("ERROR=%s" % exc)
'''



def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    with TIMELINE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def save(name: str, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    (EVID / name).write_text(text, encoding="utf-8")


def check(name: str, ok: bool, note: str = "") -> bool:
    CHECKS[name] = bool(ok)
    log(f"{'PASS' if ok else 'FAIL'} {name} {note}")
    return bool(ok)


class Guest:
    def __init__(self, sandbox: dict, *, files: bool = True) -> None:
        from app.sandbox.guest import pin_host_key, private_key_path

        sid = int(sandbox["id"])
        port = int(sandbox["ssh_port"])
        self.client = paramiko.SSHClient()
        host = os.environ.get("AT14_SSH_HOST", "127.0.0.1")
        pin_host_key(self.client, host, port, sandbox["detail"]["agent_create"]["ssh_host_key"])
        backend = os.getenv("VVP_BACKEND_CONTAINER")
        if backend:
            raw = subprocess.check_output(["docker", "exec", backend, "cat",
                f"/var/lib/vvp/storage/keys/sandbox-{sid}/id_ed25519"])
            key = paramiko.Ed25519Key.from_private_key(io.StringIO(raw.decode("ascii")))
        else:
            key = paramiko.Ed25519Key.from_private_key_file(str(private_key_path(sid, None)))
        self.process = None
        sock = None
        node = os.getenv("VVP_NODE_CONTAINER")
        if node:
            # Local Docker Desktop lab has no published relay ports.
            ip = ipaddress.ip_address(sandbox["ip_address"])
            if not ip.is_private or ip.is_loopback:
                raise ValueError("Unexpected guest address")
            sock, peer = socket.socketpair()
            proc = self.process = subprocess.Popen(["docker", "exec", "-i", node, "nc", str(ip), "22"],
                                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

            def to_guest():
                try:
                    with proc.stdin:
                        while data := peer.recv(65536):
                            view = memoryview(data)
                            while view:
                                view = view[proc.stdin.write(view):]
                except (ValueError, OSError):
                    pass

            def from_guest():
                try:
                    with proc.stdout, peer:
                        while data := proc.stdout.read(65536):
                            peer.sendall(data)
                except OSError:
                    pass

            for forward in (to_guest, from_guest):
                threading.Thread(target=forward, daemon=True).start()
        try:
            self.client.connect(host, port=port, username="vvp", sock=sock, pkey=key,
                                timeout=20, banner_timeout=15, auth_timeout=20, allow_agent=False, look_for_keys=False)
            if files:
                self.sftp = self.client.open_sftp()
        except Exception:
            self.close()
            raise

    def run(self, cmd: str, timeout: int = 300) -> str:
        # 通过 stdin 传脚本给 bash：避免经 sshd 外层 shell 提前展开 $(...)、$VAR、引号
        stdin, out, err = self.client.exec_command("sudo -n bash -s", timeout=timeout)
        stdin.write(cmd + "\n")
        stdin.channel.shutdown_write()
        text = out.read().decode(errors="replace") + err.read().decode(errors="replace")
        code = out.channel.recv_exit_status()
        if code != 0:
            raise RuntimeError(f"命令失败({code}): {text[-500:]}".replace(ADMIN_PASSWORD, "[redacted]"))
        return text.strip()

    def try_run(self, cmd: str, timeout: int = 300) -> tuple[int, str]:
        stdin, out, err = self.client.exec_command("bash -s", timeout=timeout)
        stdin.write(cmd + "\n")
        stdin.channel.shutdown_write()
        text = out.read().decode(errors="replace") + err.read().decode(errors="replace")
        return out.channel.recv_exit_status(), text.strip()

    def upload(self, remote_dir: str, local: Path, remote_name: str | None = None) -> float:
        started = time.time()
        self.sftp.put(str(local), f"{remote_dir}/{remote_name or local.name}")
        return time.time() - started

    def close(self) -> None:
        try:
            if hasattr(self, "sftp"):
                self.sftp.close()
        finally:
            self.client.close()
            if self.process and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(5)


def wait_job(client: httpx.Client, job_id: int, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{API}/jobs/{job_id}").json()
        if job["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            return job
        time.sleep(3)
    return job


def start_tunnel(transport: Any, local_port: int, remote_host: str, remote_port: int) -> socket.socket:
    """把本地端口转发到 Guest 的 gateway 端口（SSH direct-tcpip），供真实浏览器 E2E 使用。"""

    class Handler(threading.Thread):
        def __init__(self, client: socket.socket) -> None:
            super().__init__(daemon=True)
            self.client = client

        def run(self) -> None:
            try:
                chan = transport.open_channel(
                    "direct-tcpip", (remote_host, remote_port), self.client.getpeername()
                )
            except (EOFError, OSError, paramiko.SSHException) as failure:
                log(f"浏览器 SSH 转发无法打开通道（{type(failure).__name__}）")
                self.client.close()
                return
            if chan is None:
                self.client.close()
                return
            try:
                peers = {self.client: chan, chan: self.client}
                while peers and transport.is_active():
                    readable, _, _ = select.select(tuple(peers), [], [], 1)
                    for source in readable:
                        target = peers[source]
                        data = source.recv(65536)
                        if data:
                            target.sendall(data)
                            continue
                        del peers[source]
                        if source is self.client:
                            chan.shutdown_write()
                        else:
                            self.client.shutdown(socket.SHUT_WR)
            except (EOFError, OSError, paramiko.SSHException):
                # A browser may close an idle connection or cancel a request during navigation.
                pass
            finally:
                try:
                    chan.close()
                except (EOFError, OSError, paramiko.SSHException):
                    pass
                finally:
                    self.client.close()

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", local_port))
    server.listen(20)

    def serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            Handler(client).start()

    threading.Thread(target=serve, daemon=True).start()
    return server


def main() -> int:
    log(f"AT-14 开始，证据目录={EVID}")
    if not IMAGES.is_file() or not BUNDLE.is_file():
        raise RuntimeError(f"缺少离线资产: {IMAGES} / {BUNDLE}")
    client = httpx.Client(timeout=180)
    login = client.post(f"{API}/auth/login", json={"username": "admin", "password": os.environ["VVP_ADMIN_PASSWORD"]})
    login.raise_for_status()
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    created = client.post(
        f"{API}/projects/{PROJECT_ID}/sandboxes",
        json={"name": f"at14-clean-{STAMP}", "template_id": TEMPLATE_ID, "ttl_hours": 1},
    )
    if created.status_code not in {200, 201, 202}:
        raise RuntimeError(f"创建 Guest 失败 {created.status_code}: {created.text[:300]}")
    sandbox_id = int(created.json()["sandbox"]["id"])
    job = wait_job(client, int(created.json()["job_id"]))
    sandbox = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()
    save("guest.json", sandbox)
    check(
        "clean_guest_created",
        job.get("status") == "SUCCEEDED" and sandbox.get("state") == "RUNNING" and sandbox.get("backend") == "kvm",
        f"id={sandbox_id} state={sandbox.get('state')} ip={sandbox.get('ip_address')}",
    )

    guest = None
    try:
        guest = Guest(sandbox)
        base = guest.run(
            "uname -r; grep '^PRETTY_NAME=' /etc/os-release || true; command -v docker || echo NO_DOCKER"
        )
        save("guest-base.txt", base)
        for line in base.splitlines():
            if line.startswith("PRETTY_NAME="):
                GUEST_OS = line.split("=", 1)[1].strip().strip('"')
        check(
            "guest_is_clean_linux",
            EXPECTED_OS in base and "NO_DOCKER" in base,
            f"expected={EXPECTED_OS} / " + base.replace("\n", " / "),
        )

        code, run_dir = guest.try_run("mktemp -d /tmp/at14.XXXXXX")
        if code != 0 or not run_dir.startswith("/tmp/"):
            raise RuntimeError(f"创建远端目录失败: {run_dir}")
        log(f"远端目录 {run_dir}")
        probe_local = Path(tempfile.gettempdir()) / f"at14-http-probe-{STAMP}.py"
        probe_local.write_text(HTTP_PROBE_SRC, encoding="utf-8")
        try:
            guest.upload(run_dir, probe_local, "http_probe.py")
        finally:
            probe_local.unlink(missing_ok=True)
        probe_path = f"{run_dir}/http_probe.py"
        code, pyver = guest.try_run("python3 -V")
        if code != 0:
            raise RuntimeError(f"Guest 缺少 python3，无法做 HTTP 探测: {pyver[-200:]}")
        log(f"Guest python: {pyver}")

        def fetch(url: str, limit: int = 4000, payload: dict | None = None) -> tuple[int | None, str]:
            cmd = f"python3 {probe_path} {url} {limit}"
            if payload is not None:
                cmd += " '" + json.dumps(payload) + "'"
            _, text = guest.try_run(cmd)
            if text.startswith("STATUS="):
                first, _, body = text.partition("\n")
                return int(first.split("=", 1)[1]), body
            return None, text

        t_images = guest.upload(run_dir, IMAGES)
        t_bundle = guest.upload(run_dir, BUNDLE)
        for asset in ("offline-deploy.sh", "SHA256SUMS"):
            guest.upload(run_dir, BUNDLE.parent / asset)
        verified = guest.run(f"cd {run_dir} && sha256sum --strict -c SHA256SUMS")
        save("offline-sha256.txt", verified)
        check("offline_sha256", verified.count(": OK") == 3)
        save(
            "upload.json",
            {
                "images_mb": round(IMAGES.stat().st_size / 1048576, 1),
                "bundle_mb": round(BUNDLE.stat().st_size / 1048576, 1),
                "images_seconds": round(t_images, 1),
                "bundle_seconds": round(t_bundle, 1),
            },
        )
        log(f"上传完成 images={t_images:.1f}s bundle={t_bundle:.1f}s")

        guest.run(f"mkdir -p /opt/vvp-deploy && tar -xzf {run_dir}/platform-bundle.tar.gz -C /opt/vvp-deploy", timeout=300)
        guest.run(
            "mkdir -p /usr/local/lib/docker/cli-plugins && "
            "tar -xzf /opt/vvp-deploy/artifacts/bin/docker-27.5.1.tgz --strip-components=1 -C /usr/local/bin && "
            "install -m0755 /opt/vvp-deploy/artifacts/bin/docker-compose-linux-x86_64 "
            "/usr/local/lib/docker/cli-plugins/docker-compose",
            timeout=300,
        )
        # Docker 必须由 systemd 托管并 enable：Linux 服务器重启后平台要能自动恢复（容器 restart 策略生效）。
        guest.run(
            "printf '%s\\n' 'net.ipv4.ip_forward=1' 'net.bridge.bridge-nf-call-iptables=1' "
            "> /etc/sysctl.d/99-vvp-docker.conf && sysctl --system >/dev/null 2>&1 || true"
        )
        guest.run("modprobe overlay || true; modprobe br_netfilter || true")
        guest.run(
            "cat > /etc/systemd/system/docker.service <<'UNIT'\n"
            "[Unit]\n"
            "Description=Docker Engine (static, vvp platform)\n"
            "After=network-online.target\n"
            "Wants=network-online.target\n"
            "\n"
            "[Service]\n"
            "Type=notify\n"
            "ExecStart=/usr/local/bin/dockerd --host=unix:///var/run/docker.sock\n"
            "ExecReload=/bin/kill -s HUP $MAINPID\n"
            "LimitNOFILE=infinity\n"
            "TasksMax=infinity\n"
            "Delegate=yes\n"
            "KillMode=process\n"
            "Restart=always\n"
            "RestartSec=2\n"
            "\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
            "UNIT\n"
            "systemctl daemon-reload && systemctl enable --now docker"
        )
        info = ""
        for _ in range(60):
            try:
                info = guest.run("docker info --format '{{.ServerVersion}}'", timeout=15)
                break
            except RuntimeError:
                time.sleep(1)
        if not info:
            tail = guest.try_run("journalctl -u docker -n 50 --no-pager")[1]
            raise RuntimeError(f"Docker 未就绪: {tail[-800:]}")
        install = guest.run("docker version --format '{{.Server.Version}}'; docker compose version --short")
        save("docker-install.txt", install)
        check("docker_engine_installed", "27.5.1" in install and len(install.splitlines()) >= 2, install.replace("\n", " / "))
        service_state = guest.run("systemctl is-enabled docker; systemctl is-active docker")
        save("docker-service.txt", service_state)
        check(
            "docker_service_enabled",
            "enabled" in service_state.split() and "active" in service_state.split(),
            service_state.replace("\n", " / "),
        )

        load = guest.run(f"docker load -i {run_dir}/platform-images.tar", timeout=900)
        save("docker-load.txt", load[-3000:])
        images = guest.run("docker images --format '{{.Repository}}:{{.Tag}}'")
        save("docker-images.txt", images)
        check(
            "offline_images_loaded",
            all(name in images for name in ("vvp/platform-backend:1.0.0", "postgres:16-alpine", "nginx:1.27-alpine")),
            images.replace("\n", ", "),
        )

        # 预览上游由 nginx 以变量 + Docker DNS 解析；Linux 宿主不认识 extra_hosts 的
        # host.docker.internal。compose 网络使用固定网段，网关 IP 可预测（默认 172.28.0.1）。
        net_subnet = os.environ.get("VVP_NET_SUBNET", "172.28.0.0/16")
        preview_host = str(next(ipaddress.ip_network(net_subnet).hosts()))
        save("preview-host.txt", f"{preview_host} (subnet {net_subnet})")

        env_lines = [
            f"VVP_JWT_SECRET={secrets.token_urlsafe(48)}",
            "POSTGRES_USER=vvp",
            f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
            "POSTGRES_DB=vvp",
            "VVP_PG_PORT=55432",
            "VVP_API_BIND=127.0.0.1",
            "VVP_GATEWAY_PORT=8088",
            "VVP_SANDBOX_SSH_HOST=host.docker.internal",
            f"VVP_PREVIEW_BACKEND_HOST={preview_host}",
            f"VVP_NET_SUBNET={net_subnet}",
        ]

        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".env", encoding="utf-8") as handle:
            handle.write("\n".join(env_lines) + "\n")
            local_env = Path(handle.name)
        try:
            guest.upload(run_dir, local_env, "platform.env")
        finally:
            local_env.unlink(missing_ok=True)
        guest.run(f"install -m600 {run_dir}/platform.env /opt/vvp-deploy/backend/.env")
        env_stat = guest.run(
            "wc -l < /opt/vvp-deploy/backend/.env; stat -c '%a %U' /opt/vvp-deploy/backend/.env"
        )
        save("env-file.txt", env_stat)
        env_stat_lines = [line for line in env_stat.splitlines() if line.strip()]
        env_line_count = int(env_stat_lines[0]) if env_stat_lines else 0
        env_mode = env_stat_lines[-1].split()[0] if env_stat_lines else ""
        check(
            "env_secret_file",
            env_line_count >= 9 and env_mode == "600",
            f"lines={env_line_count} mode={env_mode}",
        )
        config = guest.run(
            "cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml config --quiet && echo CONFIG_OK"
        )
        check("compose_config_ok", "CONFIG_OK" in config, config[-120:])

        up = guest.run(
            "cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml up -d --no-build --remove-orphans",
            timeout=900,
        )
        save("compose-up.txt", up[-3000:])
        health_status, health_body = None, ""
        for _ in range(60):
            health_status, health_body = fetch("http://127.0.0.1:8000/healthz", 200)
            if health_status == 200 and "ok" in health_body:
                break
            time.sleep(3)
        check("backend_healthz", health_status == 200 and "ok" in health_body, f"http={health_status} {health_body[:60]}")
        ready_status, ready_body = fetch("http://127.0.0.1:8000/readyz", 200)
        check("backend_readyz", ready_status == 200 and "ready" in ready_body, f"http={ready_status} {ready_body[:60]}")

        # 平台 FastAPI 将 OpenAPI 挂在 /api/openapi.json（见 backend/app/main.py）
        openapi_status, openapi = fetch("http://127.0.0.1:8000/api/openapi.json", 400)
        save("openapi.json", openapi)
        check(
            "api_openapi",
            openapi_status == 200 and '"openapi"' in openapi and "/api/v1/auth/login" in openapi,
            openapi[:160],
        )

        admin = guest.run(
            "cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml exec -T backend "
            f"python -m app.cli create-admin --username admin --password-stdin <<< {shlex.quote(ADMIN_PASSWORD)}"
        )
        save("admin-create.txt", admin)
        check("admin_created", "已创建" in admin, admin[-120:])

        login_status, login_body = fetch(
            "http://127.0.0.1:8000/api/v1/auth/login",
            4000,
            {"username": "admin", "password": ADMIN_PASSWORD},
        )
        token_len = 0
        token_type = ""
        if login_status == 200:
            try:
                token_data = json.loads(login_body)
                token_len = len(token_data.get("access_token") or "")
                token_type = token_data.get("token_type") or ""
            except json.JSONDecodeError:
                token_type = "PARSE_ERROR"
        save("login.txt", f"http={login_status} token_len={token_len} token_type={token_type}")
        check("admin_login", token_len > 100 and token_type == "bearer", f"http={login_status} len={token_len} type={token_type}")

        # 网关必须能把 /api/ 转发到 backend（Linux 上 nginx 变量+resolver 才认服务名：
        # 静态 proxy_pass 会把启动时 IP 缓存住，backend 重建换 IP 后一直 502）
        gw_status, gw_body = fetch(
            "http://127.0.0.1:8088/api/v1/auth/login",
            4000,
            {"username": "admin", "password": ADMIN_PASSWORD},
        )
        gw_token_len = 0
        if gw_status == 200:
            try:
                gw_token_len = len(json.loads(gw_body).get("access_token") or "")
            except json.JSONDecodeError:
                gw_token_len = 0
        save("gateway-api-login.json", {"http": gw_status, "token_length": gw_token_len})
        check(
            "gateway_api_proxy",
            gw_status == 200 and gw_token_len > 100,
            f"http={gw_status} token_len={gw_token_len}",
        )

        ui_status, ui = fetch("http://127.0.0.1:8088/", 800)
        save("gateway-index.html", ui)
        check("gateway_ui", ui_status == 200 and ("<title>" in ui or '<div id="app"' in ui), f"http={ui_status} {ui[:100]}")

        metrics_status, metrics = fetch("http://127.0.0.1:8000/metrics", 2000)
        save("metrics.txt", metrics)
        check(
            "metrics_endpoint",
            metrics_status == 200 and "vvp_" in metrics,
            metrics.splitlines()[0] if metrics else "",
        )

        ps = guest.run("cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml ps --format json")
        save("compose-ps.json", ps)
        ps_rows = [json.loads(line) for line in ps.splitlines() if line.strip()]
        states = {row.get("Service"): row.get("State") for row in ps_rows}
        check(
            "stack_running",
            {"postgres", "backend", "worker", "gateway"}.issubset(states)
            and all(states.get(name) == "running" for name in ("postgres", "backend", "worker", "gateway")),
            json.dumps(states, ensure_ascii=False),
        )
        restarts = guest.run(
            "docker ps -q | xargs -r docker inspect --format '{{.Name}}={{.RestartCount}}'"
        )
        save("restart-counts.txt", restarts)
        check("no_restart_loops", all(part.endswith("=0") for part in restarts.splitlines() if part), restarts.replace("\n", ", "))

        head = guest.run(
            "cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml exec -T backend alembic current 2>/dev/null | tail -1"
        )
        save("alembic-current.txt", head)
        check("migration_head", EXPECTED_HEAD in head, head[-100:])

        # 部署镜像必须含全部运行时依赖（历史缺陷：手写 pip 清单漏掉 jsonschema/PyYAML）
        deps = guest.run(
            "cd /opt/vvp-deploy && docker compose --env-file backend/.env -f docker/docker-compose.yml exec -T backend "
            "python -c \"import jsonschema, yaml; print('DEPS_OK')\""
        )
        save("runtime-deps.txt", deps)
        check("image_runtime_deps", "DEPS_OK" in deps, deps[-120:])

        # 附加：用交付给运维的 deploy/host/offline-deploy.sh 在同一 Guest 上重跑（幂等性 + 脚本自身可用）
        try:
            script_out = guest.run(
                f"VVP_ADMIN_PASSWORD={ADMIN_PASSWORD} bash {run_dir}/offline-deploy.sh {run_dir}",
                timeout=900,
            )
            script_ok = "部署完成" in script_out
        except RuntimeError as exc:
            script_out = str(exc)
            script_ok = False
        save("offline-deploy-script.txt", script_out[-8000:])
        script_health_status, _ = fetch("http://127.0.0.1:8000/healthz", 200)
        script_gateway_status, _ = fetch("http://127.0.0.1:8088/", 400)
        script_ok = script_ok and script_health_status == 200 and script_gateway_status == 200
        log(
            f"{'PASS' if script_ok else 'FAIL'} offline_deploy_script "
            f"healthz={script_health_status} gateway={script_gateway_status}"
        )
        offline_script = {
            "ok": script_ok,
            "healthz_status": script_health_status,
            "gateway_status": script_gateway_status,
            "output_file": "offline-deploy-script.txt",
        }

        # Host Agent 原生安装（目标 Linux 服务器的执行节点）：systemd 托管、token/Socket 权限、TCP Bearer 鉴权
        agent_info: dict[str, Any] = {}
        agent_token = ""
        agent_kvm = False
        if os.environ.get("AT14_AGENT") == "1":
            agent_token = secrets.token_urlsafe(32)
            # run_dir 归 vvp 用户，勿用 sudo 建子目录；单元文件用 --unit 显式传入
            guest.run("cp /opt/vvp-deploy/deploy/host/install-agent.sh "
                      "/opt/vvp-deploy/deploy/systemd/vvp-host-agent.service "
                      f"/opt/vvp-deploy/artifacts/bin/vvp-host-agent-linux-amd64 {run_dir}/")
            guest.run(f"chmod 0755 {run_dir}/install-agent.sh {run_dir}/vvp-host-agent-linux-amd64")
            probe_local = Path(tempfile.gettempdir()) / f"at14-agent-probe-{STAMP}.py"
            probe_local.write_text(AGENT_PROBE_SRC, encoding="utf-8")
            try:
                guest.upload(run_dir, probe_local, "agent_probe.py")
            finally:
                probe_local.unlink(missing_ok=True)
            agent_kvm = guest.try_run("test -e /dev/kvm && echo YES || echo NO")[1].strip() == "YES"
            try:
                install_out = guest.run(
                    f"VVP_AGENT_TOKEN={agent_token} bash {run_dir}/install-agent.sh "
                    f"--binary {run_dir}/vvp-host-agent-linux-amd64 "
                    f"--unit {run_dir}/vvp-host-agent.service --tcp 0.0.0.0:22200",
                    timeout=300,
                )
            except RuntimeError as exc:
                install_out = str(exc)
            save("agent-install.txt", install_out)
            agent_state = guest.run(
                "systemctl is-enabled vvp-host-agent; systemctl is-active vvp-host-agent; "
                "grep -h '^ExecStart' /etc/systemd/system/vvp-host-agent.service"
            )
            agent_perm = guest.run("stat -c '%a %U:%G %n' /etc/vvp /etc/vvp/agent.token")
            agent_hashes = guest.run("sha256sum /opt/vvp-deploy/artifacts/bin/vvp-host-agent-linux-amd64 "
                                     "/usr/local/bin/vvp-host-agent").splitlines()
            assert len(agent_hashes) == 2 and agent_hashes[0].split()[0] == agent_hashes[1].split()[0]
            save("agent-state.txt", agent_state + "\n" + agent_perm)
            agent_info = {
                "packaged_binary_sha256": agent_hashes[0].split()[0],
                "kvm": agent_kvm,
                "state": agent_state.replace("\n", " / "),
                "perm": agent_perm.replace("\n", " / "),
            }
            installed = (
                "/usr/local/bin/vvp-host-agent" in agent_state
                and "enabled" in agent_state.split()
                and "700 root:root /etc/vvp" in agent_perm
                and "600 root:root /etc/vvp/agent.token" in agent_perm
            )
            if agent_kvm:
                unix_ping = guest.try_run(
                    f"python3 {run_dir}/agent_probe.py unix /run/vvp/agent.sock"
                )[1]
                tcp_ping = guest.try_run(
                    f"python3 {run_dir}/agent_probe.py tcp 127.0.0.1:22200 {agent_token}"
                )[1]
                tcp_anon = guest.try_run(
                    f"python3 {run_dir}/agent_probe.py tcp 127.0.0.1:22200"
                )[1]
                save("agent-ping.txt", f"unix:\n{unix_ping}\ntcp:\n{tcp_ping}\nanon:\n{tcp_anon}")
                agent_info.update(
                    {
                        "unix_ping": unix_ping.splitlines()[0] if unix_ping else "",
                        "tcp_ping": tcp_ping.splitlines()[0] if tcp_ping else "",
                        "tcp_anon": tcp_anon.splitlines()[0] if tcp_anon else "",
                    }
                )
                check(
                    "agent_install",
                    "安装完成" in install_out
                    and installed
                    and "active" in agent_state.split()
                    and "STATUS=200" in unix_ping
                    and "STATUS=200" in tcp_ping
                    and "STATUS=401" in tcp_anon,
                    json.dumps(agent_info, ensure_ascii=False)[:400],
                )
            else:
                # 该 Guest 无 /dev/kvm：单元按设计 ConditionPathExists 跳过启动。这里只验证
                # “安装脚本落地 + enable + 明确报出缺 KVM 原因”，运行期能力见 p7-02-isolation。
                blocked = (
                    "Guest 无 /dev/kvm：systemd 单元 ConditionPathExists 未满足，服务按设计不启动；"
                    "Agent 运行期能力见 p7-02-isolation（真实 KVM，94 项检查）"
                )
                agent_info["blocked_reason"] = blocked
                save("agent-blocked.txt", blocked + "\n\n" + install_out)
                check(
                    "agent_install",
                    installed
                    and "已启用 TCP" in install_out
                    and "/dev/kvm" in install_out
                    and "ConditionPathExists" in install_out,
                    json.dumps(agent_info, ensure_ascii=False)[:400],
                )

        # 备份与恢复（AT-14 证据要求）：真实 pg_dump + 制品存储 tar + SHA256SUMS + pg_restore
        compose = "docker compose --env-file backend/.env -f docker/docker-compose.yml"
        guest.run(
            f"cd /opt/vvp-deploy && {compose} exec -T backend "
            "python -m app.cli create-project --key at14-before-backup --name '备份前项目'"
        )
        backup_out = guest.run("cd /opt/vvp-deploy && bash deploy/host/backup.sh", timeout=600)
        save("backup.txt", backup_out[-6000:])
        backup_dir = ""
        for line in backup_out.splitlines():
            if "备份目录:" in line:
                backup_dir = line.split("备份目录:", 1)[1].strip()
        guest.run(
            f"cd /opt/vvp-deploy && {compose} exec -T backend "
            "python -m app.cli create-project --key at14-after-backup --name '备份后项目'"
        )
        guest.run(f"cd /opt/vvp-deploy && {compose} stop backend worker", timeout=180)
        restore_out = guest.run(
            f"cd /opt/vvp-deploy && bash deploy/host/restore.sh {backup_dir} --stop-services",
            timeout=900,
        )
        save("restore.txt", restore_out[-8000:])
        guest.run(f"cd /opt/vvp-deploy && {compose} up -d --no-build", timeout=600)
        restore_health = None
        for _ in range(40):
            restore_health, _ = fetch("http://127.0.0.1:8000/healthz", 200)
            if restore_health == 200:
                break
            time.sleep(3)
        rows = guest.run(
            f"cd /opt/vvp-deploy && {compose} exec -T postgres psql -U vvp -d vvp -Atc "
            "\"select 'users='||(select count(*) from users)||' projects='"
            "||coalesce(string_agg(key, ',' order by key),'') from projects\""
        )
        save("restore-verify.txt", rows)
        after_head = guest.run(
            f"cd /opt/vvp-deploy && {compose} exec -T backend alembic current 2>/dev/null | tail -1"
        )
        check(
            "backup_restore",
            bool(backup_dir)
            and "备份完成" in backup_out
            and "恢复流程结束" in restore_out
            and "at14-before-backup" in rows
            and "at14-after-backup" not in rows
            and restore_health == 200
            and EXPECTED_HEAD in after_head,
            f"dir={backup_dir} rows={rows.strip()} health={restore_health}",
        )

        # 容器日志轮转：服务器长期运行时 json-file 不限制会写满磁盘（compose 已配 50m×5，这里实测生效）
        log_cfg = guest.run(
            "docker inspect $(docker ps -q) --format '{{.Name}} {{.HostConfig.LogConfig.Config}}'"
        )
        save("container-log-config.txt", log_cfg)
        log_lines = [line for line in log_cfg.splitlines() if line.strip()]
        check(
            "container_log_rotation",
            len(log_lines) >= 4
            and all("50m" in line and "max-file:5" in line for line in log_lines),
            f"{len(log_lines)} 容器: {log_cfg.replace(chr(10), ' | ')[:300]}",
        )

        # 端口可配置：目标服务器上 8000/8088/55432 常被占用，需证明改端口后平台仍完整可用
        alt_ports: dict[str, Any] = {}
        if os.environ.get("AT14_ALT_PORTS", "1") == "1":
            guest.run(f"cd /opt/vvp-deploy && {compose} down", timeout=300)
            guest.run(
                f"cd /opt/vvp-deploy && VVP_API_PORT=18000 VVP_GATEWAY_PORT=9088 VVP_PG_PORT=55433 "
                f"{compose} up -d --no-build",
                timeout=600,
            )
            alt_health = alt_ready = alt_gw = alt_login = None
            for _ in range(40):
                alt_health, _ = fetch("http://127.0.0.1:18000/healthz", 200)
                if alt_health == 200:
                    break
                time.sleep(3)
            alt_ready, _ = fetch("http://127.0.0.1:18000/readyz", 200)
            alt_gw, _ = fetch("http://127.0.0.1:9088/", 400)
            alt_login, _ = fetch(
                "http://127.0.0.1:9088/api/v1/auth/login",
                400,
                {"username": "admin", "password": ADMIN_PASSWORD},
            )
            alt_pg = guest.run(f"cd /opt/vvp-deploy && {compose} port postgres 5432")
            save(
                "alt-ports.txt",
                f"healthz={alt_health} readyz={alt_ready} gateway={alt_gw} "
                f"gateway_login={alt_login} postgres={alt_pg.strip()}",
            )
            alt_ports = {
                "healthz": alt_health,
                "readyz": alt_ready,
                "gateway": alt_gw,
                "gateway_login": alt_login,
                "postgres": alt_pg.strip(),
            }
            check(
                "alternate_ports",
                alt_health == 200
                and alt_ready == 200
                and alt_gw == 200
                and alt_login == 200
                and alt_pg.strip().endswith(":55433"),
                f"18000/9088/55433 => {json.dumps(alt_ports, ensure_ascii=False)[:300]}",
            )
            # 还原 README 默认端口，后续重启恢复与浏览器 E2E 按默认值验证
            guest.run(f"cd /opt/vvp-deploy && {compose} down", timeout=300)
            guest.run(f"cd /opt/vvp-deploy && {compose} up -d --no-build", timeout=600)
            for _ in range(40):
                back_health, _ = fetch("http://127.0.0.1:8000/healthz", 200)
                if back_health == 200:
                    break
                time.sleep(3)

        # 重启恢复（Linux 服务器上线后必然重启）：docker.service 必须 enabled，容器按 restart 策略恢复，
        # 数据（命名卷）保留。只有真重启才能证明“能部署到服务器”，而不是一次性演示。
        reboot_info: dict[str, Any] = {}
        if os.environ.get("AT14_RESTART", "1") == "1":
            guest.run(
                f"cd /opt/vvp-deploy && {compose} exec -T backend "
                "python -m app.cli create-project --key at14-before-reboot --name '重启前项目'"
            )
            pre_rows = guest.run(
                f"cd /opt/vvp-deploy && {compose} exec -T postgres psql -U vvp -d vvp -Atc "
                "\"select 'projects='||count(*)||' keys='||coalesce(string_agg(key, ',' order by key),'') from projects\""
            )
            save("reboot-before.txt", pre_rows)
            old_boot = guest.run("cat /proc/sys/kernel/random/boot_id")
            log("重启 Guest（systemctl reboot）")
            try:
                guest.try_run("sudo -n systemctl reboot; sleep 1", timeout=30)
            except Exception:
                # reboot 会直接断开 SSH 通道，命令不会正常返回，这里按预期吞掉
                pass
            guest.close()
            guest = None
            deadline = time.time() + 420
            ssh_back = False
            while time.time() < deadline:
                try:
                    time.sleep(5)
                    guest = Guest(sandbox)
                    new_boot = guest.run("cat /proc/sys/kernel/random/boot_id")
                    if new_boot and old_boot != new_boot:
                        ssh_back = True
                        break
                    guest.close()
                except (OSError, EOFError, RuntimeError, paramiko.SSHException):
                    continue
            if not ssh_back:
                raise RuntimeError("重启后 420s 内未确认 SSH 恢复及 boot_id 变化")
            save("reboot-ids.json", {"before": old_boot, "after": new_boot})
            check("boot_id_changed", new_boot != old_boot)
            code, run_dir = guest.try_run("mktemp -d /tmp/at14b.XXXXXX")
            if code != 0 or not run_dir.startswith("/tmp/"):
                raise RuntimeError(f"重启后创建远端目录失败: {run_dir}")
            probe_local = Path(tempfile.gettempdir()) / f"at14-http-probe-{STAMP}-b.py"
            probe_local.write_text(HTTP_PROBE_SRC, encoding="utf-8")
            try:
                guest.upload(run_dir, probe_local, "http_probe.py")
            finally:
                probe_local.unlink(missing_ok=True)
            probe_path = f"{run_dir}/http_probe.py"

            uptime = guest.run("uptime -p; systemctl is-enabled docker; systemctl is-active docker")
            save("reboot-docker-service.txt", uptime)

            # Host Agent 也必须开机自启（仅在具备 KVM 的宿主上验证运行态）
            if agent_kvm:
                probe_local = Path(tempfile.gettempdir()) / f"at14-agent-probe-{STAMP}-b.py"
                probe_local.write_text(AGENT_PROBE_SRC, encoding="utf-8")
                try:
                    guest.upload(run_dir, probe_local, "agent_probe.py")
                finally:
                    probe_local.unlink(missing_ok=True)
                agent_after_state = guest.run("systemctl is-active vvp-host-agent")
                agent_after_ping = guest.try_run(
                    f"python3 {run_dir}/agent_probe.py tcp 127.0.0.1:22200 {agent_token}"
                )[1]
                save("agent-after-reboot.txt", agent_after_state + "\n" + agent_after_ping)
                agent_info["after_reboot"] = agent_after_state.strip()
                check(
                    "agent_after_reboot",
                    agent_after_state.strip() == "active" and "STATUS=200" in agent_after_ping,
                    f"{agent_after_state.strip()} / "
                    f"{agent_after_ping.splitlines()[0] if agent_after_ping else ''}",
                )
            reboot_health = None
            for _ in range(60):
                reboot_health, _ = fetch("http://127.0.0.1:8000/healthz", 200)
                if reboot_health == 200:
                    break
                time.sleep(3)
            post_ps = guest.run(f"cd /opt/vvp-deploy && {compose} ps --format json")
            save("reboot-compose-ps.json", post_ps)
            post_rows = [json.loads(line) for line in post_ps.splitlines() if line.strip()]
            post_states = {row.get("Service"): row.get("State") for row in post_rows}
            post_data = guest.run(
                f"cd /opt/vvp-deploy && {compose} exec -T postgres psql -U vvp -d vvp -Atc "
                "\"select 'projects='||count(*)||' keys='||coalesce(string_agg(key, ',' order by key),'') from projects\""
            )
            save("reboot-after.txt", post_data)
            post_head = guest.run(
                f"cd /opt/vvp-deploy && {compose} exec -T backend alembic current 2>/dev/null | tail -1"
            )
            post_gateway, _ = fetch("http://127.0.0.1:8088/", 400)
            reboot_info = {
                "docker": uptime.replace("\n", " / "),
                "services": post_states,
                "healthz": reboot_health,
                "gateway": post_gateway,
                "projects_before": pre_rows.strip(),
                "projects_after": post_data.strip(),
                "alembic": post_head.strip(),
            }
            check(
                "host_reboot_recovery",
                "enabled" in uptime.split()
                and "active" in uptime.split()
                and all(post_states.get(name) == "running" for name in ("postgres", "backend", "worker", "gateway"))
                and reboot_health == 200
                and post_gateway == 200
                and "at14-before-reboot" in post_data
                and EXPECTED_HEAD in post_head,
                json.dumps(reboot_info, ensure_ascii=False)[:400],
            )

        # Web E2E（AT-14 证据要求）：SSH 隧道把 Guest 网关映射到本机，由真实浏览器登录工作台
        web_result: dict[str, Any] = {}
        if os.environ.get("AT14_WEB", "1") == "1":
            tunnel_port = int(os.environ.get("AT14_WEB_PORT", "18088"))
            browser_script = os.environ.get("AT14_BROWSER_SCRIPT", str(ROOT / "scripts/p6/browser_acceptance.py"))
            browser_guest = Guest(sandbox, files=False)
            try:
                tunnel = start_tunnel(browser_guest.client.get_transport(), tunnel_port, "127.0.0.1", 8088)
                try:
                    with (EVID / "web-e2e-run.log").open("w", encoding="utf-8") as browser_log:
                        completed = subprocess.run(
                            [os.environ.get("VVP_BROWSER_PYTHON", sys.executable), browser_script, str(EVID), "web-e2e"],
                            env={**os.environ, "VVP_TEST_PAGE": f"http://127.0.0.1:{tunnel_port}/", "VVP_ADMIN_PASSWORD": ADMIN_PASSWORD},
                            stdout=browser_log, stderr=subprocess.STDOUT, timeout=180, check=False,
                        )
                finally:
                    tunnel.close()
            except subprocess.TimeoutExpired:
                web_result = {"status": "FAIL", "detail": "Browser exceeded 180 seconds. See web-e2e-run.log"}
            else:
                if completed.returncode == 0:
                    web_result = json.loads((EVID / "web-e2e-result.json").read_text(encoding="utf-8"))
                else:
                    web_result = {"status": "FAIL", "detail": f"Browser exited with status {completed.returncode}. See web-e2e-run.log"}
            finally:
                browser_guest.close()
            check("web_e2e", web_result.get("status") == "PASS", str(web_result.get("detail"))[:200])
    finally:
        if guest is not None:
            try:
                guest.close()
            except Exception:
                pass

        deleted = client.delete(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}")
        if deleted.status_code in {200, 202}:
            wait_job(client, int(deleted.json().get("job_id") or 0), timeout=300)
        final = client.get(f"{API}/projects/{PROJECT_ID}/sandboxes/{sandbox_id}").json()
        save("cleanup.json", {"state": final.get("state"), "cleanup": final.get("cleanup_status")})
        check("guest_removed", final.get("state") == "DELETED", f"state={final.get('state')}")

    check("mandatory_scenarios", all(CHECKS.get(k) for k in ("host_reboot_recovery", "web_e2e", "boot_id_changed"))
          and bool(alt_ports) and offline_script["ok"])
    passed = sum(1 for value in CHECKS.values() if value)
    total = len(CHECKS)
    result = {
        "task": "AT-14",
        "scope": f"干净 KVM Guest（{GUEST_OS or EXPECTED_OS}）按 README 离线部署平台",
        "environment": "KVM Guest（宿主为 WSL2 嵌套虚拟化的 lab-node 容器），非物理服务器",
        "status": "PASS" if passed == total else "FAIL",
        "started_at": STARTED,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sandbox_id": sandbox_id,
        "checks": CHECKS,
        "summary": {"total": total, "passed": passed, "failed": total - passed},
        "offline_deploy_script": offline_script,
        "backup_restore": {
            "backup_dir": backup_dir,
            "rows": rows.strip(),
            "healthz_after_restore": restore_health,
            "alembic_after_restore": after_head.strip(),
        },
        "web_e2e": web_result,
        "reboot_recovery": reboot_info,
        "alternate_ports": alt_ports,
        "agent_install": agent_info,
        "limitations": [
            "仅验证虚拟化 KVM Guest，未验证物理 Linux 服务器与客户硬件。",
            "Guest 为隔离网络，部署使用离线镜像；未验证在线拉取。",
            "已做一次宿主重启恢复验证；长期运行稳定性（持续负载、老化）仍需在目标环境观察。",
        ],
        "artifacts": sorted(p.name for p in EVID.iterdir() if p.is_file()),
    }
    save("result.json", result)
    log(f"AT-14 完成：{passed}/{total} 通过，状态 {result['status']}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
