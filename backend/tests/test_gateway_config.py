"""部署编排不变量：网关转发方式、固定网段、镜像依赖来源（回归锁定 Linux 上暴露过的问题）。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_gateway_proxies_api_by_service_name_with_resolver() -> None:
    conf = _text("docker/nginx/workbench.conf")
    assert "resolver 127.0.0.11" in conf
    # 变量转发 + 服务名：Docker DNS 能跟随容器重建后的新 IP
    assert 'set $api_backend "backend:8000";' in conf
    assert "proxy_pass http://$api_backend;" in conf
    # host.docker.internal 只在 /etc/hosts，变量转发时 Docker DNS 解析不到
    for line in conf.splitlines():
        if "proxy_pass" in line:
            assert "host.docker.internal" not in line, line


def test_compose_uses_requirements_and_predictable_network() -> None:
    compose = _text("docker/docker-compose.yml")
    assert "pip install --require-hashes --only-binary=:all: -r /tmp/requirements-container.lock -r /tmp/requirements.txt" in compose
    assert "pip check" in compose and "pip uninstall --yes pip" in compose
    assert "COPY backend/requirements.txt" in compose
    # 预览上游需要字面量 IP，固定网段让网关地址可预测
    assert "172.28.0.0/16" in compose
    # 网关必须接入自定义网络（DNS 127.0.0.11 在默认 bridge 不可用）
    gateway = compose.split("gateway:", 1)[1].split("\nvolumes:\n", 1)[0]
    assert "vvp-net" in gateway


def test_backup_and_restore_scripts_autodetect_container() -> None:
    for name in ("deploy/host/backup.sh", "deploy/host/restore.sh"):
        script = _text(name)
        assert "vvp-postgres(-1)" in script, name
        assert 'Destination "/var/lib/vvp/storage"' in script, name


def test_install_agent_validates_binary_by_flag_usage() -> None:
    """Go flag 的 --help 不打印环境变量名：不能再用 VVP_AGENT_SOCKET 作唯一判据（曾导致真实主机安装必失败）。"""
    script = _text("deploy/host/install-agent.sh")
    assert "grep -q -- '-token-file'" in script
    assert "grep -q -- '-socket'" in script
    # 单元带 ConditionPathExists=/dev/kvm，无 KVM 主机要给出明确原因而不是只报 inactive
    assert "/dev/kvm" in script
    assert "ConditionPathExists" in script


def test_docker_autostart_after_reboot() -> None:
    """部署到 Linux 服务器后宿主重启必须能自动恢复：docker 由 systemd 托管并 enable，sysctl 落盘。"""
    deploy = _text("deploy/host/offline-deploy.sh")
    assert "systemctl enable --now docker" in deploy
    assert "WantedBy=multi-user.target" in deploy
    assert "/etc/sysctl.d/99-vvp-docker.conf" in deploy
    # 容器自身要用重启策略，否则 dockerd 起来后服务仍是停的
    compose = _text("docker/docker-compose.yml")
    assert compose.count("restart: unless-stopped") >= 4
    # AT-14 用同一套方式安装 docker，并真重启验证
    at14 = _text("scripts/p8/at14_clean_guest_deploy.py")
    assert "systemctl enable --now docker" in at14
    assert "host_reboot_recovery" in at14
