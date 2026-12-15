"""P4-05 环境配置回归：数据盘文件系统、安全策略、运行库包与网络 allowlist。

背景（真实缺口）：
1. `create_sandbox` 从 `cpu_config` 读取 network_mode/egress，模板 allowlist 永远不生效；
2. 复现计划只覆盖 CPU/内存/磁盘/网络，文件系统、运行库与安全策略没有落到 Agent 与 Guest；
3. Guest 环境配置没有实测校验，存在“计划里配了”被当成“环境已复现”的风险。
"""
from __future__ import annotations

import pytest

from app.compatibility.plan import build_environment_spec
from app.errors import ApiError
from app.models import EnvironmentFact, ExecutionNode, ReproductionPlan, SandboxTemplate
from app.sandbox.backend import LibvirtBackend, SandboxSpec
from app.sandbox.service import _network_from_config, _requested_environment


def _backend(accel: str = "kvm") -> LibvirtBackend:
    node = ExecutionNode(name=f"unit-env-{accel}", endpoint="unix:///tmp/nonexistent-agent.sock", kind="host-agent")
    return LibvirtBackend(node, accel=accel)


def _spec(**overrides) -> SandboxSpec:
    base = dict(
        sandbox_id="sbx-1",
        domain_name="vvp-1-abcdef",
        arch="x86_64",
        virt="kvm",
        vcpu=2,
        memory_mib=2048,
        disk_gib=20,
        base_image="ubuntu-22.04-server-cloudimg-amd64.img",
        hostname="sbx-1",
        ssh_user="vvp",
        ssh_public_key="ssh-ed25519 AAAA test",
    )
    base.update(overrides)
    return SandboxSpec(**base)


def _template(init: dict) -> SandboxTemplate:
    return SandboxTemplate(project_id=1, name="t", os_image_id=1, init=init)


def _plan(payload: dict) -> ReproductionPlan:
    return ReproductionPlan(project_id=1, run_id=1, snapshot_id=1, product_version_id=1, plan=payload)


def test_build_request_carries_environment_config() -> None:
    payload = _backend().build_request(
        _spec(
            data_disk={"gib": 5, "fs_type": "xfs", "mount_point": "/data"},
            security={"selinux_mode": "permissive", "apparmor": "enabled"},
            packages=["curl", "jq"],
        )
    )
    assert payload["data_disk"] == {"gib": 5, "fs_type": "xfs", "mount_point": "/data"}
    assert payload["security"] == {"selinux_mode": "permissive", "apparmor": "enabled"}
    assert payload["cloud_init"]["packages"] == ["curl", "jq"]


@pytest.mark.parametrize(
    "data_disk",
    [
        {"gib": 5, "fs_type": "btrfs", "mount_point": "/data"},
        {"gib": 5, "fs_type": "ext4", "mount_point": "data"},
        {"gib": 5, "fs_type": "ext4", "mount_point": "/data; rm -rf /"},
    ],
)
def test_build_request_rejects_unregistered_filesystem(data_disk: dict) -> None:
    with pytest.raises(ApiError):
        _backend().build_request(_spec(data_disk=data_disk))


def test_build_request_rejects_unknown_security_policy() -> None:
    with pytest.raises(ApiError):
        _backend().build_request(_spec(security={"selinux_mode": "permissive-ish"}))


def test_network_config_enables_allowlist() -> None:
    """模板 allowlist 必须真正下发为 Agent egress 规则（此前被 cpu_config 覆盖成 isolated）。"""
    mode, egress = _network_from_config({"mode": "isolated", "allowlist": ["91.189.91.0/24"]})
    assert mode == "allowlist"
    assert egress == [{"cidr": "91.189.91.0/24", "ports": []}]
    mode, egress = _network_from_config(
        {"mode": "allowlist", "allowlist": [{"cidr": "10.10.0.0/16", "ports": [80, 443]}]}
    )
    assert mode == "allowlist"
    assert egress == [{"cidr": "10.10.0.0/16", "ports": [80, 443]}]


def test_network_config_defaults_to_isolated() -> None:
    assert _network_from_config({}) == ("isolated", [])
    assert _network_from_config({"mode": "isolated", "allowlist": []}) == ("isolated", [])


def test_requested_environment_prefers_template_over_plan() -> None:
    template = _template(
        {
            "data_disk": {"gib": 8, "fs_type": "xfs", "mount_point": "/data"},
            "security": {"apparmor": "enabled"},
            "packages": ["jq"],
        }
    )
    plan = _plan(
        {
            "environment_spec": {
                "filesystem": {"fs_type": "ext4", "mount_point": "/data", "gib": 5},
                "security": {"selinux_mode": "enforcing", "apparmor": ""},
                "kernel": {"release": "5.15.0-91-generic"},
            }
        }
    )
    request = _requested_environment(template, plan)
    assert request["data_disk"]["fs_type"] == "xfs"
    assert request["security"]["apparmor"] == "enabled"
    assert request["packages"] == ["jq"]
    assert request["kernel_release"] == "5.15.0-91-generic"
    assert request["source"] == "template"


def test_requested_environment_falls_back_to_plan() -> None:
    template = _template({"packages": []})
    plan = _plan(
        {
            "environment_spec": {
                "filesystem": {"fs_type": "ext4", "mount_point": "/data", "gib": 5},
                "security": {"selinux_mode": "", "apparmor": "enabled"},
            }
        }
    )
    request = _requested_environment(template, plan)
    assert request["data_disk"]["fs_type"] == "ext4"
    assert request["security"]["apparmor"] == "enabled"
    assert request["source"] == "plan"


def test_requested_environment_rejects_injected_package() -> None:
    with pytest.raises(ApiError):
        _requested_environment(_template({"packages": ["curl; rm -rf /"]}), None)


def test_build_environment_spec_from_customer_facts() -> None:
    facts = [
        EnvironmentFact(scope="host", fact_key="storage.path./.fs", value="ext4", status="COLLECTED"),
        EnvironmentFact(scope="host", fact_key="storage.path./data.fs", value="xfs", status="COLLECTED"),
        EnvironmentFact(scope="host", fact_key="security.selinux", value="not-installed", status="COLLECTED"),
        EnvironmentFact(scope="host", fact_key="security.apparmor", value="enabled", status="COLLECTED"),
        EnvironmentFact(scope="host", fact_key="os.kernel_release", value="5.15.0-91-generic", status="COLLECTED"),
        EnvironmentFact(scope="host", fact_key="lib.glibc", value="2.35", status="COLLECTED"),
    ]
    spec = build_environment_spec(facts)
    assert spec["filesystem"]["fs_type"] == "xfs"
    assert spec["filesystem"]["mount_point"] == "/data"
    assert spec["filesystem"]["source_fact"] == "storage.path./data.fs"
    assert spec["security"]["selinux_mode"] == ""
    assert spec["security"]["apparmor"] == "enabled"
    assert spec["kernel"]["release"] == "5.15.0-91-generic"
    assert spec["runtime"]["targets"]["lib.glibc"] == "2.35"


def test_build_environment_spec_without_evidence_does_not_invent_config() -> None:
    spec = build_environment_spec([EnvironmentFact(scope="host", fact_key="cpu.arch", value="x86_64", status="COLLECTED")])
    assert spec["filesystem"] is None
    assert spec["security"]["selinux_mode"] == ""
    assert spec["security"]["apparmor"] == ""
    assert spec["runtime"]["packages"] == []
