"""执行后端抽象（P4-01）。

实现：
- LibvirtBackend：通过受限 Host Agent 操作 libvirt（kvm / tcg 两种加速策略）。
- 不提供“假装成功”的后端；能力不足时抛错，由上层标记 BLOCKED。

协议说明：Agent 只接受类型化参数（镜像名、CPU 基线名、端口池内端口），
因此本层负责把平台内部的 SandboxSpec 翻译成 Agent 请求，绝不传递路径、XML 或命令。
"""
from __future__ import annotations

import abc
import re
from dataclasses import dataclass, field
from typing import Any

from app.errors import ApiError
from app.models import ExecutionNode
from app.sandbox.agent_client import AgentError, HostAgentClient, new_operation_id

_ARCH_TO_AGENT = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def agent_arch(arch: str) -> str:
    mapped = _ARCH_TO_AGENT.get((arch or "").lower())
    if not mapped:
        raise ApiError("UNSUPPORTED_ARCH", f"不支持的架构: {arch}", status_code=400)
    return mapped


@dataclass
class BackendCapabilities:
    backend: str
    arch: str
    accel: str
    kvm: bool
    tcg_arches: list[str] = field(default_factory=list)
    libvirt_version: str = ""
    qemu_version: str = ""
    machine_types: list[str] = field(default_factory=list)
    cpu_models: list[str] = field(default_factory=list)
    cpu_baselines: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    allowed_images: list[str] | None = None
    allowed_virt: list[str] | None = None
    max_vcpu: int = 0
    max_memory_mib: int = 0
    max_disk_gib: int = 0


@dataclass
class SandboxSpec:
    """平台内部的沙箱规格；由 service 层构造，翻译为 Agent 请求。"""

    sandbox_id: str
    domain_name: str
    arch: str  # x86_64 | aarch64
    virt: str  # kvm | tcg
    vcpu: int
    memory_mib: int
    disk_gib: int
    base_image: str  # 登记镜像文件名（不含路径）
    hostname: str
    ssh_user: str
    ssh_public_key: str
    cpu_mode: str = "baseline"  # baseline | model
    cpu_baseline: str = "x86-64-v3"
    cpu_model: str = ""
    cpu_features: list[dict[str, str]] = field(default_factory=list)
    network_mode: str = "isolated"  # isolated | allowlist
    egress: list[dict[str, Any]] = field(default_factory=list)
    relays: list[dict[str, int]] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    # P4-05：按复现计划配置的数据盘文件系统、安全策略与运行库包。
    data_disk: dict[str, Any] | None = None
    security: dict[str, str] | None = None
    packages: list[str] = field(default_factory=list)


class ExecutionBackend(abc.ABC):
    name: str = "abstract"

    @abc.abstractmethod
    def capabilities(self) -> BackendCapabilities: ...

    @abc.abstractmethod
    def create(self, spec: SandboxSpec) -> dict[str, Any]: ...

    @abc.abstractmethod
    def start(self, domain_name: str) -> dict[str, Any]: ...

    @abc.abstractmethod
    def stop(self, domain_name: str, *, force: bool = False) -> dict[str, Any]: ...

    @abc.abstractmethod
    def inspect(self, domain_name: str) -> dict[str, Any]: ...

    @abc.abstractmethod
    def reset(self, domain_name: str) -> dict[str, Any]: ...

    @abc.abstractmethod
    def snapshot(self, domain_name: str, snapshot_name: str) -> dict[str, Any]: ...

    @abc.abstractmethod
    def delete(self, domain_name: str) -> dict[str, Any]: ...


class LibvirtBackend(ExecutionBackend):
    """libvirt + QEMU 后端；加速方式由 spec.virt 决定（kvm/tcg）。"""

    def __init__(self, node: ExecutionNode, *, accel: str = "kvm") -> None:
        self.node = node
        self.accel = accel
        self.client = HostAgentClient(node)
        self.name = f"libvirt-{accel}"

    def capabilities(self) -> BackendCapabilities:
        info = self.client.node_info()
        arch = agent_arch(str(info.get("arch", "amd64")))
        tcg_arches: list[str] = []
        allowed = self.client.capabilities()
        if (allowed.get("tcg_isolated") is True and "tcg" in allowed.get("allowed_virt", [])
                and "arm64" in allowed.get("allowed_arch", []) and info.get("arm64_emulator_available")):
            tcg_arches.append("arm64")
        baselines = [name for name, ok in (info.get("cpu_baselines_supported") or {}).items() if ok]
        notes: list[str] = []
        if info.get("nested_kvm"):
            notes.append(f"嵌套虚拟化: {info.get('kvm_module')} {info.get('nested_kvm')}")
        if not info.get("kvm_available"):
            notes.append("未检测到可用 KVM")
        return BackendCapabilities(
            backend=self.name,
            arch=arch,
            accel=self.accel,
            kvm=bool(info.get("kvm_available")),
            tcg_arches=tcg_arches,
            libvirt_version=str(info.get("libvirt", "")),
            qemu_version=str(info.get("qemu", "")),
            machine_types=list(info.get("domain_types", [])),
            cpu_models=list(info.get("cpu_named_models_supported", info.get("cpu_named_models_sample", []))),
            cpu_baselines=baselines,
            notes=notes,
            allowed_images=allowed.get("allowed_images"),
            allowed_virt=allowed.get("allowed_virt"),
            max_vcpu=int(allowed.get("max_vcpu") or 0),
            max_memory_mib=int(allowed.get("max_memory_mib") or 0),
            max_disk_gib=int(allowed.get("max_disk_gib") or 0),
        )

    def build_request(self, spec: SandboxSpec) -> dict[str, Any]:
        arch = agent_arch(spec.arch)
        cpu: dict[str, Any] = {"mode": spec.cpu_mode}
        if arch == "arm64":
            # ARM64 没有 x86 基线概念：Agent 只接受具名 model（空则由 Agent 取默认 cortex-a72）。
            cpu = {"mode": "model"}
            if spec.cpu_model:
                cpu["model"] = spec.cpu_model
        elif spec.cpu_mode == "model":
            cpu["model"] = spec.cpu_model
        else:
            cpu["baseline"] = spec.cpu_baseline
        if spec.cpu_features:
            cpu["extra_features"] = spec.cpu_features
        if spec.data_disk:
            fs_type = str(spec.data_disk.get("fs_type", "ext4"))
            mount_point = str(spec.data_disk.get("mount_point", "/data"))
            if fs_type not in {"ext4", "xfs"}:
                raise ApiError("INVALID_FS_TYPE", f"未实现的数据盘文件系统: {fs_type}", status_code=400)
            if not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9._-]{0,40}", mount_point):
                raise ApiError("INVALID_MOUNT_POINT", f"非法挂载点: {mount_point}", status_code=400)
        if spec.security:
            selinux_mode = str(spec.security.get("selinux_mode") or "")
            apparmor = str(spec.security.get("apparmor") or "")
            if selinux_mode not in {"", "enforcing", "permissive", "disabled"}:
                raise ApiError("INVALID_SELINUX", f"未知 SELinux 模式: {selinux_mode}", status_code=400)
            if apparmor not in {"", "enabled", "disabled"}:
                raise ApiError("INVALID_APPARMOR", f"未知 AppArmor 状态: {apparmor}", status_code=400)
        network: dict[str, Any] = {"mode": spec.network_mode}
        if spec.network_mode == "allowlist" and spec.egress:
            network["egress"] = spec.egress
        payload: dict[str, Any] = {
            "operation_id": new_operation_id(),
            "sandbox_id": spec.sandbox_id,
            "name": spec.domain_name,
            "arch": arch,
            "virt": spec.virt,
            "vcpu": spec.vcpu,
            "memory_mib": spec.memory_mib,
            "disk_gib": spec.disk_gib,
            "base_image": spec.base_image,
            "cpu": cpu,
            "cloud_init": {
                "hostname": spec.hostname,
                "user": spec.ssh_user,
                "ssh_authorized_key": spec.ssh_public_key,
                "packages": spec.packages,
            },
            "network": network,
            "relays": spec.relays,
            "metadata": spec.metadata,
        }
        if spec.data_disk:
            payload["data_disk"] = {
                "gib": int(spec.data_disk.get("gib", 5)),
                "fs_type": str(spec.data_disk.get("fs_type", "ext4")),
                "mount_point": str(spec.data_disk.get("mount_point", "/data")),
            }
        if spec.security:
            payload["security"] = {
                "selinux_mode": str(spec.security.get("selinux_mode") or ""),
                "apparmor": str(spec.security.get("apparmor") or ""),
            }
        return payload

    def create(self, spec: SandboxSpec) -> dict[str, Any]:
        payload = self.build_request(spec)
        try:
            return self.client.create_domain(payload, timeout=self.client.settings.agent_create_timeout_seconds)
        except AgentError as exc:
            details = exc.details or {}
            body = details.get("body") or {}
            if details.get("status") == 409 and body.get("code") == "DOMAIN_EXISTS":
                # 上一次请求可能因客户端超时被中断而 Agent 已建域：以真实状态为准接管，不重复创建。
                return self.client.inspect_domain(spec.domain_name)
            raise

    def start(self, domain_name: str) -> dict[str, Any]:
        return self.client.start_domain(domain_name, timeout=self.client.settings.agent_create_timeout_seconds)

    def stop(self, domain_name: str, *, force: bool = False) -> dict[str, Any]:
        return self.client.stop_domain(domain_name, force=force)

    def inspect(self, domain_name: str) -> dict[str, Any]:
        return self.client.inspect_domain(domain_name)

    def reset(self, domain_name: str) -> dict[str, Any]:
        return self.client.reset_domain(domain_name, timeout=self.client.settings.agent_create_timeout_seconds)

    def snapshot(self, domain_name: str, snapshot_name: str) -> dict[str, Any]:
        return self.client.snapshot_domain(domain_name, snapshot_name)

    def revert(self, domain_name: str, snapshot_name: str) -> dict[str, Any]:
        return self.client.restore_domain(domain_name, snapshot_name)

    def delete(self, domain_name: str) -> dict[str, Any]:
        return self.client.delete_domain(domain_name)

    def guest_ip(self, domain_name: str) -> str:
        result = self.client.wait_ip(domain_name, timeout=120)
        ip = result.get("ip") or ""
        if not ip:
            raise ApiError("GUEST_NO_IP", "Guest 尚未获得 IP", status_code=409)
        return ip


def backend_for(node: ExecutionNode, accel: str) -> ExecutionBackend:
    if node.kind != "host-agent":
        raise ApiError("INVALID_NODE", f"不支持的执行节点类型: {node.kind}", status_code=400)
    if accel not in {"kvm", "tcg"}:
        raise ApiError("INVALID_BACKEND", f"未知加速方式: {accel}", status_code=400)
    return LibvirtBackend(node, accel=accel)
