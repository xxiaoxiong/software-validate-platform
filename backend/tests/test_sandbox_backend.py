"""TCG/ARM64 请求构造回归：CPU 能力模式必须符合 Agent 的类型化约束。

背景：Agent 对 arm64 只接受 `cpu.mode=model`（无 x86 基线概念）。此前后端把默认
`mode=baseline` 直接发给 Agent，导致平台级 ARM64 TCG 沙箱在 `/v1/domains` 被拒：
`Agent 操作失败: cpu.mode: ARM64 只支持 model 模式`（真实发生）。
"""
from __future__ import annotations

from app.models import ExecutionNode
from app.sandbox.agent_client import AgentError
from app.sandbox.backend import LibvirtBackend, SandboxSpec


def _backend(accel: str) -> LibvirtBackend:
    node = ExecutionNode(name=f"unit-{accel}", endpoint="unix:///tmp/nonexistent-agent.sock", kind="host-agent")
    return LibvirtBackend(node, accel=accel)


def _spec(**overrides) -> SandboxSpec:
    base = dict(
        sandbox_id="sbx-1",
        domain_name="vvp-1-abcdef",
        arch="aarch64",
        virt="tcg",
        vcpu=2,
        memory_mib=2048,
        disk_gib=20,
        base_image="ubuntu-22.04-server-cloudimg-arm64.img",
        hostname="sbx-1",
        ssh_user="vvp",
        ssh_public_key="ssh-ed25519 AAAA test",
    )
    base.update(overrides)
    return SandboxSpec(**base)


def test_arm64_tcg_uses_model_cpu_mode() -> None:
    payload = _backend("tcg").build_request(_spec(cpu_mode="baseline", cpu_baseline="x86-64-v3"))
    assert payload["arch"] == "arm64"
    assert payload["virt"] == "tcg"
    assert payload["cpu"] == {"mode": "model"}, "ARM64 不能发送 x86 基线，且空 model 由 Agent 取默认 cortex-a72"


def test_arm64_tcg_keeps_requested_model() -> None:
    payload = _backend("tcg").build_request(_spec(cpu_mode="model", cpu_model="cortex-a72"))
    assert payload["cpu"] == {"mode": "model", "model": "cortex-a72"}


def test_x86_kvm_baseline_is_preserved() -> None:
    payload = _backend("kvm").build_request(
        _spec(arch="x86_64", virt="kvm", base_image="ubuntu-22.04-server-cloudimg-amd64.img", cpu_mode="baseline", cpu_baseline="x86-64-v3")
    )
    assert payload["arch"] == "amd64"
    assert payload["cpu"] == {"mode": "baseline", "baseline": "x86-64-v3"}


def test_create_uses_long_agent_timeout(monkeypatch) -> None:
    """TCG 建域要等 Guest DHCP（约 90–150s），不能用 30s 默认超时（真实缺陷：超时后重试撞 DOMAIN_EXISTS）。"""
    backend = _backend("tcg")
    captured: dict = {}

    def fake_create(params: dict, *, timeout: float | None = None) -> dict:
        captured["timeout"] = timeout
        return {"name": params["name"], "ip": "10.200.1.9"}

    monkeypatch.setattr(backend.client, "create_domain", fake_create)
    result = backend.create(_spec())
    assert result["ip"] == "10.200.1.9"
    assert (captured["timeout"] or 0) >= 600


def test_start_and_reset_use_long_agent_timeout(monkeypatch) -> None:
    """start/reset 同样会等待 Guest 拿 IP（TCG 约 150–300s），不能用 30s 默认超时。"""
    backend = _backend("tcg")
    seen: dict = {}

    def fake_start(name: str, *, timeout: float | None = None) -> dict:
        seen["start"] = timeout
        return {"name": name, "state": "RUNNING"}

    def fake_reset(name: str, *, timeout: float | None = None) -> dict:
        seen["reset"] = timeout
        return {"name": name, "state": "RUNNING"}

    monkeypatch.setattr(backend.client, "start_domain", fake_start)
    monkeypatch.setattr(backend.client, "reset_domain", fake_reset)
    backend.start("vvp-1")
    backend.reset("vvp-1")
    assert (seen["start"] or 0) >= 600
    assert (seen["reset"] or 0) >= 600


def test_create_adopts_existing_domain(monkeypatch) -> None:
    """客户端超时但 Agent 已建域时，重试必须按真实状态接管而不是报错。"""
    backend = _backend("tcg")

    def fake_create(params: dict, *, timeout: float | None = None) -> dict:
        raise AgentError(
            "Agent 操作失败: 同名沙箱已存在: vvp-1",
            details={"status": 409, "body": {"code": "DOMAIN_EXISTS", "message": "同名沙箱已存在"}},
        )

    monkeypatch.setattr(backend.client, "create_domain", fake_create)
    monkeypatch.setattr(backend.client, "inspect_domain", lambda name: {"name": name, "ip": "10.200.1.10", "virt": "tcg"})
    result = backend.create(_spec())
    assert result["ip"] == "10.200.1.10"
