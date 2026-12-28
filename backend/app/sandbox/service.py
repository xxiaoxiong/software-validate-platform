"""沙箱编排（P4-04/P4-05/P4-07/P4-10）。"""
from __future__ import annotations

import datetime as dt
import os
import logging
import re
import secrets
import shlex
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.access_tickets import purge_expired_read_tickets
from app.config import get_settings
from app.compatibility.cpu import normalize_arch
from app.db import SessionLocal
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint,
    DeploymentRecipe,
    DeploymentRun,
    EnvironmentFact,
    EnvironmentProfile,
    EnvironmentSnapshot,
    ExecutionNode,
    Job,
    OSImage,
    PreviewSession,
    Project,
    Reservation,
    ReproductionPlan,
    Sandbox,
    SandboxOperation,
    SandboxTemplate,
    TerminalSession,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.sandbox.agent_client import HostAgentClient
from app.sandbox.backend import SandboxSpec, backend_for
from app.sandbox.guest import GuestConnector, generate_keypair, private_key_path
from app.sandbox.offline_packages import (
    OfflinePackageProfile, apply_offline_packages, bind_offline_packages, measure_offline_packages,
)
from app.sandbox.provisioning import SystemProfile, apply_system_profile, measure_system_profile, profile_targets
from app.storage.local import storage

RELAY_PORT_MIN = 22000
RELAY_PORT_MAX = 22199
REAP_LOCK_KEY = 873_202_501
# Agent 自身维护的内部域（例如预览/中继用 VM），不对应平台沙箱，不能算作孤儿域。
INTERNAL_DOMAIN_SANDBOX_IDS = {"relay"}
logger = logging.getLogger("app.sandbox")


def _settings():
    return get_settings()


def allocate_relay_port(session: Session, *, exclude_sandbox_id: int | None = None) -> int:
    session.execute(select(func.pg_advisory_xact_lock(2200022199)))
    used = set(
        session.scalars(
            select(Sandbox.ssh_port).where(Sandbox.state.notin_(("DELETED",)))
        ).all()
    )
    used.update(session.scalars(select(PreviewSession.relay_port).where(PreviewSession.state.in_(("ACTIVE", "REVOKING")))))
    if exclude_sandbox_id is not None:
        used.discard(
            session.scalar(select(Sandbox.ssh_port).where(Sandbox.id == exclude_sandbox_id)) or 0
        )
    for port in range(RELAY_PORT_MIN, RELAY_PORT_MAX + 1):
        if port not in used:
            return port
    raise ApiError("NO_FREE_PORT", "SSH relay 端口耗尽", status_code=409)


def allocate_preview_relay_port(session: Session, *, exclude_preview_id: str | None = None) -> int:
    """预览中继端口分配：必须避开同名宿主机端口上已占用的 SSH relay 与其它预览，否则网关会转发到错误的服务。"""
    session.execute(select(func.pg_advisory_xact_lock(2200022199)))
    used = set(
        session.scalars(select(Sandbox.ssh_port).where(Sandbox.state.notin_(("DELETED",)))).all()
    )
    used |= set(
        session.scalars(
            select(PreviewSession.relay_port).where(
                PreviewSession.state.in_(("ACTIVE", "REVOKING")), PreviewSession.relay_port > 0
            )
        ).all()
    )
    if exclude_preview_id is not None:
        used.discard(
            session.scalar(select(PreviewSession.relay_port).where(PreviewSession.id == exclude_preview_id)) or 0
        )
    for port in range(RELAY_PORT_MIN, RELAY_PORT_MAX + 1):
        if port not in used:
            return port
    raise ApiError("NO_FREE_PORT", "预览中继端口耗尽", status_code=409)


def _record_operation(
    session: Session, sandbox_id: int, op_type: str, params: dict[str, Any], *, state: str = "RUNNING"
) -> SandboxOperation:
    op = SandboxOperation(
        sandbox_id=sandbox_id,
        op_type=op_type,
        state=state,
        params=params,
        started_at=utcnow() if state == "RUNNING" else None,
    )
    session.add(op)
    session.flush()
    return op


def _finish_operation(session: Session, op: SandboxOperation, result: dict | None = None, error: str = "") -> None:
    op.state = "FAILED" if error else "SUCCEEDED"
    op.result = result or {}
    op.error = error
    op.finished_at = utcnow()


def build_cloud_init(
    *,
    sandbox: Sandbox,
    public_key: str,
    template: SandboxTemplate,
    static_ip: str | None = None,
) -> tuple[str, str]:
    hostname = sandbox.domain_name.replace("_", "-")[:48]
    packages = list((template.init or {}).get("packages", []))
    extra = (template.init or {}).get("extra_user_data", "")
    user_data = f"""#cloud-config
hostname: {hostname}
preserve_hostname: false
manage_etc_hosts: true
users:
  - name: {sandbox.ssh_user}
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - {public_key}
ssh_pwauth: false
disable_root: true
package_update: false
packages:
{os.linesep.join('  - ' + p for p in packages) if packages else '  []'}
write_files:
  - path: /etc/ssh/sshd_config.d/99-vvp.conf
    permissions: '0644'
    content: |
      PasswordAuthentication no
      PermitRootLogin no
      AllowUsers {sandbox.ssh_user}
runcmd:
  - systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
{extra}
"""
    meta_data = f"""instance-id: {sandbox.domain_uuid}
local-hostname: {hostname}
"""
    return user_data, meta_data


PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,60}$")
MOUNT_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")


def _requested_environment(template: SandboxTemplate, plan: ReproductionPlan | None) -> dict[str, Any]:
    """合并模板显式配置与复现计划的环境目标（P4-05）。

    模板里的显式配置优先（运维已确认的目标），计划补充模板未配置项；
    两者都没有时返回空配置，不凭空造环境。
    """
    init_cfg = dict(template.init or {})
    plan_spec = dict((plan.plan or {}).get("environment_spec") or {}) if plan is not None else {}
    data_disk = init_cfg.get("data_disk") or plan_spec.get("filesystem") or None
    security = init_cfg.get("security") or plan_spec.get("security") or None
    packages = list(init_cfg.get("packages") or [])
    for pkg in packages:
        if not PACKAGE_RE.fullmatch(str(pkg)):
            raise ApiError("INVALID_PACKAGE", f"非法软件包名: {pkg}", status_code=400)
    if data_disk:
        mount_point = str(data_disk.get("mount_point") or "/data")
        if not MOUNT_RE.fullmatch(mount_point):
            raise ApiError("INVALID_MOUNT_POINT", f"非法挂载点: {mount_point}", status_code=400)
    if security:
        selinux_mode = str(security.get("selinux_mode") or "")
        apparmor = str(security.get("apparmor") or "")
        if selinux_mode not in {"", "enforcing", "permissive", "disabled"}:
            raise ApiError("INVALID_SELINUX", f"未知 SELinux 模式: {selinux_mode}", status_code=400)
        if apparmor not in {"", "enabled", "disabled"}:
            raise ApiError("INVALID_APPARMOR", f"未知 AppArmor 状态: {apparmor}", status_code=400)
    try:
        system_profile = SystemProfile.model_validate(init_cfg.get("system_profile") or plan_spec.get("system_profile") or {})
        adjustments = (plan.plan or {}).get("controlled_adjustments") if plan is not None else None
        if adjustments:
            system_profile = SystemProfile.model_validate({**system_profile.model_dump(exclude_none=True), **adjustments})
    except ValidationError as exc:
        raise ApiError("INVALID_SYSTEM_PROFILE", "时区或 vm.swappiness 不属于受支持配置", status_code=422) from exc
    return {
        "data_disk": data_disk,
        "security": security,
        "packages": packages,
        "kernel_release": str((plan_spec.get("kernel") or {}).get("release") or ""),
        "system_profile": system_profile.model_dump(exclude_none=True) if profile_targets(system_profile) else {},
        "offline_packages": init_cfg.get("offline_packages"),
        "source": "template" if any(init_cfg.get(key) for key in ("data_disk", "security", "system_profile", "offline_packages"))
        else ("plan" if plan_spec else "none"),
    }


def _network_from_config(cfg: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """把沙箱模板 / 沙箱记录的 allowlist 转换为 Agent 的出站规则。

    此前实现把 network 从 cpu_config 读取，导致模板 allowlist 永远不生效（实际全部 isolated）。
    """
    allowlist = cfg.get("allowlist") or []
    mode = str(cfg.get("mode") or "isolated")
    if mode != "allowlist" and not allowlist:
        return "isolated", []
    egress: list[dict[str, Any]] = []
    for entry in allowlist:
        if isinstance(entry, str):
            egress.append({"cidr": entry, "ports": []})
        elif isinstance(entry, dict) and entry.get("cidr"):
            egress.append(
                {
                    "cidr": str(entry["cidr"]),
                    "ports": [int(p) for p in (entry.get("ports") or [])],
                }
            )
    return "allowlist", egress


def _merge_detail(sandbox_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    """按 key 合并 sandbox.detail，避免各阶段互相覆盖（agent_create / environment_config 等）。"""
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None:
            return {}
        detail = dict(sandbox.detail or {})
        detail.update(patch)
        sandbox.detail = detail
        session.commit()
        return detail


def create_sandbox(sandbox_id: int, *, job_id: int | None = None, image_probe_node_id: int | None = None,
                   report_stage: Callable[[str, str, int], None] | None = None) -> dict[str, Any]:
    """完整创建流水线：预留 → 创建域 → 启动 → 等待 SSH → Guest 采集 → 门禁判定。"""
    if report_stage:
        report_stage("sandbox_reserving", "选择执行节点与预留资源", 10)
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        require_sandbox_open(sandbox)
        if sandbox.state not in {"CREATING", "ERROR"}:
            raise ApiError("INVALID_STATE", f"沙箱状态 {sandbox.state} 不允许创建", status_code=409)
        template = session.get(SandboxTemplate, sandbox.template_id) if sandbox.template_id else None
        if template is None:
            raise ApiError("NO_TEMPLATE", "沙箱缺少模板", status_code=409)
        image = session.get(OSImage, template.os_image_id)
        if image is None:
            raise ApiError("NO_IMAGE", "沙箱模板未关联系统镜像", status_code=409)
        if not image.verified and image_probe_node_id is None:
            raise ApiError(
                "IMAGE_NOT_VERIFIED",
                "系统镜像尚未在本平台实测验证，禁止标记为已支持；请先在节点上完成镜像验证",
                status_code=409,
            )
        plan = session.get(ReproductionPlan, sandbox.plan_id) if sandbox.plan_id else None
        env_request = _requested_environment(template, plan)
        offline = env_request["offline_packages"]
        if offline:
            if template.backend != "kvm":
                raise ApiError("OFFLINE_BACKEND_UNSUPPORTED", "该离线依赖配置需要 KVM", status_code=409)
            bind_offline_packages(session, sandbox.project_id, image, OfflinePackageProfile.model_validate(offline))
        if plan is not None:
            planned_image = (plan.plan or {}).get("image") or {}
            if (planned_image.get("match") or {}).get("grade") == "MISMATCH":
                raise ApiError("PLAN_IMAGE_OS_MISMATCH", "镜像实测操作系统与目标不匹配，请重新规划", status_code=409)
            planned_sha = str(planned_image.get("sha256") or "")
            if planned_sha and planned_sha != image.sha256:
                raise ApiError("PLAN_IMAGE_CHANGED", "镜像摘要已变化，需要重新生成并确认复现计划", status_code=409)
            target_arch = normalize_arch(str((plan.plan or {}).get("target_arch") or ""))
            if target_arch and normalize_arch(image.arch) != target_arch:
                raise ApiError(
                    "ARCH_MISMATCH",
                    f"复现计划目标架构 {target_arch} 与镜像架构 {image.arch} 不一致，禁止用其他架构镜像冒充目标环境",
                    status_code=409,
                    details={"target_arch": target_arch, "image_arch": image.arch},
                )
        nodes = session.scalars(
            select(ExecutionNode).where(ExecutionNode.enabled.is_(True), ExecutionNode.status == "ONLINE").order_by(ExecutionNode.id)
        ).all()
        node_ids = (plan.plan or {}).get("compatible_node_ids") if plan else None
        if node_ids:
            nodes = [node for node in nodes if node.id in node_ids]
        saved_proof = (sandbox.detail or {}).get("image_probe") or {}
        if saved_proof:
            if saved_proof.get("actual_sha256") != image.sha256:
                raise ApiError("IMAGE_PROBE_STALE", "启动前镜像摘要变更，须重新运行验证", status_code=409)
            nodes = [node for node in nodes if node.id == saved_proof.get("node_id")]
        if image_probe_node_id is not None:
            nodes = [node for node in nodes if node.id == image_probe_node_id]
        if offline:
            nodes = [node for node in nodes if node.id == (image.verification or {}).get("node_id")]
        if not nodes:
            raise ApiError("NO_NODE", "没有 ONLINE 的执行节点", status_code=409)
        accel = "kvm" if template.backend == "kvm" else "tcg"
        network_mode, egress = _network_from_config(dict(sandbox.network_config or {}))
        if accel == "tcg" and network_mode != "isolated":
            raise ApiError("TCG_NETWORK_UNSUPPORTED", "跨架构诊断沙箱必须使用隔离网络", status_code=409)
        rejected: list[str] = []
        data_disk_gib = int(env_request["data_disk"].get("gib", 5)) if env_request["data_disk"] else 0
        for node in nodes:
            recorded = node.capabilities or {}
            if os.path.basename(image.path) not in (recorded.get("allowed_images") or []):
                continue
            if accel == "kvm" and normalize_arch(node.arch) != normalize_arch(image.arch):
                continue
            if accel == "tcg" and recorded.get("tcg_isolated") is not True:
                continue
            try:
                caps = backend_for(node, accel).capabilities()
                if caps.allowed_virt is not None and accel not in caps.allowed_virt:
                    continue
                if caps.allowed_images is not None and os.path.basename(image.path) not in caps.allowed_images:
                    continue
                if any(limit and requested > limit for limit, requested in (
                    (caps.max_vcpu, template.vcpu), (caps.max_memory_mib, template.memory_mb),
                    (caps.max_disk_gib, template.disk_gb + data_disk_gib),
                )):
                    raise ApiError("CAPACITY_EXCEEDED", "申请资源超过执行节点当前的单实例限制", status_code=409,
                                   details={"node_id": node.id})
                if accel == "kvm" and (not caps.kvm or normalize_arch(caps.arch) != normalize_arch(image.arch)):
                    continue
                if accel == "tcg" and normalize_arch(image.arch) not in {normalize_arch(a) for a in caps.tcg_arches}:
                    continue
                config = sandbox.cpu_config or {}
                if accel == "kvm" and config.get("mode", "baseline") == "baseline":
                    if not caps.cpu_baselines or (config.get("baseline") and config["baseline"] not in caps.cpu_baselines):
                        continue
                if accel == "kvm" and config.get("mode") == "model" and config.get("model") not in caps.cpu_models:
                    continue
                _reserve_resources(session, sandbox, node, template, data_disk_gib=data_disk_gib)
                break
            except ApiError as exc:
                if len(nodes) == 1 or exc.error_code == "PROJECT_QUOTA_EXCEEDED":
                    raise
                rejected.append(f"{node.id}: {exc}")
        else:
            raise ApiError("NO_COMPATIBLE_NODE", "无同一节点可满足后端、架构、镜像和资源要求",
                           status_code=409, details={"rejected": rejected})
        if accel == "kvm" and not caps.kvm:
            raise ApiError("KVM_UNAVAILABLE", "执行节点无可用 KVM，同架构验证被阻断", status_code=409)
        if accel == "tcg" and normalize_arch(image.arch) not in {normalize_arch(a) for a in caps.tcg_arches}:
            raise ApiError(
                "TCG_UNSUPPORTED_ARCH",
                f"执行节点未声明 TCG 支持 {image.arch}",
                status_code=409,
                details={"tcg_arches": caps.tcg_arches},
            )
        # CPU 配置必须落在节点真实允许清单内；不允许把平台静态假设发送给 Agent 后失败。
        requested_cpu = sandbox.cpu_config or {}
        cpu_mode = str(requested_cpu.get("mode", "baseline"))
        requested_baseline = str(requested_cpu.get("baseline", ""))
        if accel == "kvm" and cpu_mode == "baseline":
            if requested_baseline and caps.cpu_baselines and requested_baseline not in caps.cpu_baselines:
                raise ApiError(
                    "CPU_BASELINE_UNAVAILABLE",
                    f"执行节点不支持要求的 CPU 基线 {requested_baseline}",
                    status_code=409,
                    details={"allowed_cpu_baselines": caps.cpu_baselines},
                )
            if not requested_baseline:
                # 计划未解析出基线（如目标基线不可识别）：用节点已上报的最高可用基线，并记录来源。
                requested_baseline = sorted(caps.cpu_baselines)[-1]
                requested_cpu = {**requested_cpu, "baseline": requested_baseline, "baseline_source": "node_default"}
                sandbox.cpu_config = requested_cpu
        if accel == "kvm" and cpu_mode == "model":
            requested_model = str(requested_cpu.get("model", ""))
            if requested_model and caps.cpu_models and requested_model not in caps.cpu_models:
                raise ApiError(
                    "CPU_MODEL_UNAVAILABLE",
                    f"执行节点不支持要求的 CPU 型号 {requested_model}",
                    status_code=409,
                    details={"cpu_models": caps.cpu_models[:20]},
                )

        ssh_port = sandbox.ssh_port or allocate_relay_port(session, exclude_sandbox_id=sandbox.id)
        sandbox.ssh_port = ssh_port
        sandbox.node_id = node.id
        sandbox.backend = accel
        key_rel, public_key = generate_keypair(sandbox.id)
        sandbox.ssh_credential_ref = key_rel
        sandbox.domain_name = sandbox.domain_name or f"vvp-{sandbox.id}-{secrets.token_hex(3)}"
        sandbox.domain_uuid = sandbox.domain_uuid or str(uuid.uuid4())
        # cloud-init 由 Host Agent 依据类型化参数渲染（不接受平台侧注入的任意脚本）。
        _record_operation(session, sandbox.id, "create", {"node_id": node.id, "backend": accel})
        session.commit()
        sandbox_id_local = sandbox.id
        domain_name = sandbox.domain_name
        image_name = os.path.basename(image.path)
        image_arch = image.arch
        cpu_cfg = sandbox.cpu_config or {}
        ssh_user = sandbox.ssh_user or "vvp"
        hostname = f"sbx-{sandbox.id}"

    try:
        if report_stage:
            report_stage("sandbox_booting", "执行节点创建覆盖盘与虚拟机", 25)
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sandbox_id_local)
            node = session.get(ExecutionNode, sandbox.node_id)  # type: ignore[arg-type]
            assert node is not None
            backend = backend_for(node, accel)
            spec = SandboxSpec(
                sandbox_id=f"sbx-{sandbox_id_local}",
                domain_name=domain_name,
                arch=image_arch,
                virt=accel,
                vcpu=int((sandbox.resources or {}).get("vcpu", 2)),
                memory_mib=int((sandbox.resources or {}).get("memory_mb", 2048)),
                disk_gib=int((sandbox.resources or {}).get("disk_gb", 20)),
                base_image=image_name,
                hostname=hostname,
                ssh_user=ssh_user,
                ssh_public_key=public_key,
                cpu_mode=str(cpu_cfg.get("mode", "baseline")),
                cpu_baseline=str(cpu_cfg.get("baseline", "x86-64-v3")),
                cpu_model=str(cpu_cfg.get("model", "")),
                cpu_features=list(cpu_cfg.get("features", [])),
                network_mode=network_mode,
                egress=egress,
                data_disk=env_request["data_disk"],
                security=env_request["security"],
                packages=env_request["packages"],
                relays=[{"guest_port": 22, "host_port": ssh_port}],
                metadata={"sandbox_id": str(sandbox.id), "project_id": str(sandbox.project_id),
                          "base_sha256": image.sha256},
            )
            result = backend.create(spec)
        _update_sandbox(
            sandbox_id_local,
            state="RUNNING",
            cleanup_status="NONE",
            ip_address=str(result.get("ip") or ""),
            gateway_config={
                "ssh_host": recorded.get("relay_host") or _settings().sandbox_ssh_host,
                "preview_host": recorded.get("relay_host") or _settings().preview_backend_host,
                "ssh_host_key": result.get("ssh_host_key", ""),
                "network": result.get("network", ""),
            },
        )
        _merge_detail(
            sandbox_id_local,
            {
                "agent_create": result,
                "environment_request": env_request,
                "network": {"mode": network_mode, "egress": egress},
            },
        )
    except Exception as exc:
        if getattr(exc, "error_code", "") not in {"FENCED", "CANCELLED"}:
            _fail_sandbox(sandbox_id_local, f"创建失败: {exc}")
        raise

    # 等待 SSH 就绪
    try:
        if report_stage:
            report_stage("sandbox_ssh", "核对 Guest SSH 就绪", 50)
        _wait_ssh(sandbox_id_local, timeout=420)
    except Exception as exc:
        if getattr(exc, "error_code", "") not in {"FENCED", "CANCELLED"}:
            _fail_sandbox(sandbox_id_local, f"SSH 不可用: {exc}")
        raise
    # 等待 cloud-init 初始化完成，再执行声明的离线配置和采集实际状态。
    if report_stage:
        report_stage("sandbox_configuring", "等待初始化并应用 Guest 配置", 65)
    try:
        _wait_cloud_init(sandbox_id_local)
    except Exception as exc:
        _merge_detail(sandbox_id_local, {"cloud_init_wait_error": str(exc)[:1000]})

    _apply_system_profile(sandbox_id_local, env_request["system_profile"])
    _apply_guest_offline_packages(sandbox_id_local, env_request["offline_packages"])
    _refresh_environment_evidence(sandbox_id_local, report_stage=report_stage)
    return {"sandbox_id": sandbox_id_local, "state": "RUNNING"}


def _apply_system_profile(sandbox_id: int, profile_data: dict[str, Any]) -> None:
    if not profile_data:
        return
    try:
        profile = SystemProfile.model_validate(profile_data)
        with SessionLocal() as session:
            connector = _ssh_connector(session, session.get(Sandbox, sandbox_id))
        try:
            items = apply_system_profile(connector, profile)
        finally:
            connector.close()
        successful = all(item["applied"] and item["measured"] == item["requested"] for item in items)
        _merge_detail(sandbox_id, {"system_profile_application": {"status": "APPLIED" if successful else "FAILED", "items": items}})
    except Exception as exc:
        _merge_detail(sandbox_id, {"system_profile_application": {"status": "FAILED", "error": str(exc)[:700]}})


def _repair_system_profile_on_start(sandbox_id: int, profile_data: dict[str, Any]) -> None:
    limit = profile_data.get("startup_repairs")
    if not limit:
        return
    repairs = select(SandboxOperation).where(SandboxOperation.sandbox_id == sandbox_id,
                                             SandboxOperation.op_type == "profile_repair")
    connector = None
    op_id = None
    items = []
    error = ""
    try:
        with SessionLocal() as session:
            if session.scalar(select(func.count()).select_from(repairs.subquery())) >= limit:
                return
            profile = SystemProfile.model_validate(profile_data)
            connector = _ssh_connector(session, session.get(Sandbox, sandbox_id))
        measured = measure_system_profile(connector, profile)
        drift = {item["key"]: item for item in measured if item["status"] == "MISMATCH" and item["exit_code"] == 0}
        # Only retry a known, measured difference for the fields approved in this template.
        if not drift:
            return
        approved = SystemProfile(timezone=profile.timezone if "param.timezone" in drift else None,
                                 vm_swappiness=profile.vm_swappiness if "param.sysctl.vm.swappiness" in drift else None)
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
            require_sandbox_open(sandbox)
            used = session.scalar(select(func.count()).select_from(repairs.subquery()))
            if used >= limit:
                return
            op = _record_operation(session, sandbox_id, "profile_repair", {
                "source": "startup_drift", "attempt": used + 1, "limit": limit, "before": list(drift.values()),
            })
            session.commit()
            op_id = op.id
        items = apply_system_profile(connector, approved)
        if any(not item["applied"] or item["measured"] != item["requested"] for item in items):
            error = "校正后未通过 Guest 实测"
    except Exception as exc:
        error = str(exc)[:700]
        logger.warning("sandbox.profile_repair_failed", extra={"sandbox_id": sandbox_id}, exc_info=True)
    finally:
        if connector is not None:
            connector.close()
        if op_id is not None:
            with SessionLocal() as session:
                op = session.get(SandboxOperation, op_id)
                _finish_operation(session, op, result={"items": items}, error=error)
                session.commit()


def _refresh_environment_evidence(sandbox_id: int, *, report_stage: Callable[[str, str, int], None] | None = None) -> None:
    if report_stage:
        report_stage("sandbox_collecting", "在 Guest 内运行采集器", 80)
    try:
        collect_guest_facts(sandbox_id)
    except Exception as exc:
        _update_sandbox(sandbox_id, repro_status="UNVERIFIED")
        _merge_detail(sandbox_id, {"guest_collect_error": str(exc)})
    if report_stage:
        report_stage("sandbox_verifying", "实测校验配置与复现门禁", 90)
    try:
        verify_environment_config(sandbox_id)
    except Exception as exc:
        _update_sandbox(sandbox_id, repro_status="UNVERIFIED")
        _merge_detail(sandbox_id, {"environment_config": {"status": "ERROR", "error": str(exc)[:1000]}})


def _apply_guest_offline_packages(sandbox_id: int, config: dict | None) -> None:
    if not config:
        return
    try:
        profile = OfflinePackageProfile.model_validate(config)
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sandbox_id)
            template = session.get(SandboxTemplate, sandbox.template_id)
            image = session.get(OSImage, template.os_image_id)
            packages = bind_offline_packages(session, sandbox.project_id, image, profile)
            disk = ((sandbox.detail or {}).get("environment_request") or {}).get("data_disk") or {}
            connector = _ssh_connector(session, sandbox)
        try:
            outcome = apply_offline_packages(connector, profile, packages)
            if outcome["status"] == "APPLIED" and disk.get("fs_type") == "xfs" and any(package.package == "xfsprogs" for package in packages):
                command = "sudo -n unshare --net -- /bin/bash /usr/local/sbin/vvp-provision.sh"
                result = connector.exec(command, timeout=180)
                outcome["data_disk_provision"] = {"command": command, "exit_code": result.exit_code,
                                                  "stderr": result.stderr[-1200:]}
                if result.exit_code != 0:
                    outcome["status"] = "FAILED"
        finally:
            connector.close()
    except Exception as exc:
        outcome = {"status": "FAILED", "error": str(exc)[:700]}
    _merge_detail(sandbox_id, {"offline_package_application": outcome})


def _reproduction_status(comparison: str, configuration: str) -> str:
    if comparison == "BLOCKED" or configuration == "FAILED":
        return "BLOCKED"
    if configuration == "ERROR":
        return "UNVERIFIED"
    return comparison


def verify_environment_config(sandbox_id: int) -> dict[str, Any]:
    """在 Guest 内实测 P4-05 目标配置是否真正生效（数据盘文件系统 / 运行库包 / 安全策略 / 内核）。

    只记录实测值；要求的配置未命中时结论为 FAILED，并把复现门禁降为 BLOCKED，
    避免用“计划里的配置”冒充 Guest 实际环境。
    """
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        template = session.get(SandboxTemplate, sandbox.template_id) if sandbox.template_id else None
        plan = session.get(ReproductionPlan, sandbox.plan_id) if sandbox.plan_id else None
        if template is None:
            raise ApiError("NO_TEMPLATE", "沙箱缺少模板", status_code=409)
        request = _requested_environment(template, plan)
        application = (sandbox.detail or {}).get("system_profile_application") or {}
        offline_application = (sandbox.detail or {}).get("offline_package_application") or {}
        repairs = session.scalars(select(SandboxOperation).where(SandboxOperation.sandbox_id == sandbox_id,
                                  SandboxOperation.op_type == "profile_repair").order_by(SandboxOperation.id)).all()
        repair_history = [{"id": row.id, "state": row.state, "attempt": row.params["attempt"], "before": row.params["before"],
                           "items": row.result.get("items", []), "error": row.error,
                           "started_at": row.started_at.isoformat() if row.started_at else None} for row in repairs]
        packages = []
        if request["offline_packages"]:
            profile = OfflinePackageProfile.model_validate(request["offline_packages"])
            image = session.get(OSImage, template.os_image_id)
            packages = bind_offline_packages(session, sandbox.project_id, image, profile)
        connector = _ssh_connector(session, sandbox)
        op = _record_operation(
            session,
            sandbox.id,
            "environment_config",
            {
                "data_disk": request["data_disk"],
                "security": request["security"],
                "packages": request["packages"],
                "kernel_release": request["kernel_release"],
                "system_profile": request["system_profile"],
                "offline_packages": request["offline_packages"],
            },
        )
        session.commit()
        op_id = op.id

    items: list[dict[str, Any]] = []
    error = ""
    try:
        connector.wait_ready(timeout=120)
        if request["system_profile"]:
            items.extend(measure_system_profile(connector, SystemProfile.model_validate(request["system_profile"])))
        if packages:
            items.extend(measure_offline_packages(connector, packages))
        # 等待 cloud-init 完成数据盘初始化及获授权的在线配置。
        if request["data_disk"] or request["security"] or request["packages"]:
            connector.exec(
                "if command -v cloud-init >/dev/null 2>&1; then cloud-init status --wait >/dev/null 2>&1 || true; fi",
                timeout=900,
            )
        if request["data_disk"]:
            mount_point = str(request["data_disk"].get("mount_point") or "/data")
            fs_required = str(request["data_disk"].get("fs_type") or "ext4")
            size_required = int(request["data_disk"].get("gib", 5))
            mount_arg = shlex.quote(mount_point)
            command = (f"findmnt -rn -o TARGET,FSTYPE,SOURCE --mountpoint {mount_arg}; "
                       f"source=$(findmnt -rn -o SOURCE --mountpoint {mount_arg}) && lsblk -bnd -o SIZE -- \"$source\"")
            result = connector.exec(
                command,
                timeout=60,
            )
            mount_line, _, size = result.stdout.strip().partition("\n")
            fields = mount_line.strip().split()
            target = fields[0] if len(fields) > 0 else ""
            fs_measured = fields[1] if len(fields) > 1 else ""
            source = fields[2] if len(fields) > 2 else ""
            size_bytes = int(size.strip()) if size.strip().isdecimal() else None
            matched = (result.exit_code == 0 and target == mount_point and fs_measured == fs_required
                       and size_bytes == size_required * 1024**3)
            items.append(
                {
                    "key": "filesystem.data_disk",
                    "enforced": True,
                    "requested": {"mount_point": mount_point, "fs_type": fs_required, "gib": size_required},
                    "measured": {"target": target, "fs_type": fs_measured, "source": source, "size_bytes": size_bytes},
                    "status": "MATCH" if matched else "MISMATCH",
                    "command": command,
                    "exit_code": result.exit_code,
                }
            )
        for pkg in request["packages"]:
            if not PACKAGE_RE.fullmatch(str(pkg)):
                raise ApiError("INVALID_PACKAGE", f"非法软件包名: {pkg}", status_code=400)
            result = connector.exec(
                "if command -v dpkg-query >/dev/null 2>&1; then "
                f"dpkg-query -W -f='${{Status}} ${{Version}}' {pkg} 2>/dev/null | grep '^install ok installed '; "
                "elif command -v rpm >/dev/null 2>&1; then "
                f"rpm -q {pkg} 2>/dev/null; else echo NO_PACKAGE_MANAGER; fi",
                timeout=60,
            )
            out = result.stdout.strip()
            installed = result.exit_code == 0 and bool(out) and out != "NO_PACKAGE_MANAGER"
            items.append(
                {
                    "key": f"runtime.package.{pkg}",
                    "enforced": True,
                    "requested": {"package": pkg, "state": "installed"},
                    "measured": {"raw": out, "installed": installed},
                    "status": "MATCH" if installed else "MISMATCH",
                    "command": f"dpkg-query -W {pkg} / rpm -q {pkg}",
                    "exit_code": result.exit_code,
                }
            )
        if request["security"]:
            selinux_required = str(request["security"].get("selinux_mode") or "")
            apparmor_required = str(request["security"].get("apparmor") or "")
            if selinux_required:
                result = connector.exec(
                    "if [ -e /sys/fs/selinux/enforce ]; then cat /sys/fs/selinux/enforce; "
                    "elif command -v getenforce >/dev/null 2>&1; then getenforce; else echo not-installed; fi",
                    timeout=60,
                )
                raw = result.stdout.strip()
                mapping = {"1": "enforcing", "0": "permissive", "Enforcing": "enforcing", "Permissive": "permissive", "Disabled": "disabled"}
                measured = mapping.get(raw, raw or "unknown")
                items.append(
                    {
                        "key": "security.selinux_mode",
                        "enforced": True,
                        "requested": selinux_required,
                        "measured": measured,
                        "status": "MATCH" if measured == selinux_required else "MISMATCH",
                        "command": "cat /sys/fs/selinux/enforce | getenforce",
                        "exit_code": result.exit_code,
                    }
                )
            if apparmor_required:
                result = connector.exec(
                    "cat /sys/module/apparmor/parameters/enabled 2>/dev/null || echo not-installed",
                    timeout=60,
                )
                raw = result.stdout.strip()
                measured = "enabled" if raw == "Y" else ("disabled" if raw == "N" else raw or "unknown")
                items.append(
                    {
                        "key": "security.apparmor",
                        "enforced": True,
                        "requested": apparmor_required,
                        "measured": measured,
                        "status": "MATCH" if measured == apparmor_required else "MISMATCH",
                        "command": "cat /sys/module/apparmor/parameters/enabled",
                        "exit_code": result.exit_code,
                    }
                )
        if request["kernel_release"]:
            result = connector.exec("uname -r", timeout=60)
            measured = result.stdout.strip()
            items.append(
                {
                    "key": "os.kernel_release",
                    "enforced": False,
                    "requested": request["kernel_release"],
                    "measured": measured,
                    "status": "MATCH" if measured == request["kernel_release"] else "DIFFERENT",
                    "command": "uname -r",
                    "exit_code": result.exit_code,
                    "note": "内核由镜像决定，差异交由复现门禁记录，不在沙箱内擅自替换内核",
                }
            )
    except Exception as exc:  # 记录真实错误，不伪造成功
        error = str(exc)
    finally:
        connector.close()

    applied = [i for i in items if i.get("enforced")]
    if ((request["system_profile"] and application.get("status") == "FAILED")
            or (request["offline_packages"] and offline_application.get("status") != "APPLIED")):
        status = "FAILED"
    elif error:
        status = "ERROR"
    elif not applied and not request["kernel_release"]:
        status = "NOT_REQUESTED"
    elif any(i["status"] != "MATCH" for i in applied):
        status = "FAILED"
    elif not applied:
        status = "OBSERVED"
    else:
        status = "APPLIED"
    report = {
        "status": status,
        "source": request["source"],
        "requested": {
            "data_disk": request["data_disk"],
            "security": request["security"],
            "packages": request["packages"],
            "kernel_release": request["kernel_release"],
            "system_profile": request["system_profile"],
            "offline_packages": request["offline_packages"],
        },
        "items": items,
        "system_profile_application": application,
        "system_profile_repairs": repair_history,
        "offline_package_application": offline_application,
        "measured_at": utcnow().isoformat(),
        "error": error[:1000],
        "note": "配置结论来自 Guest 实测命令输出；FAILED 时复现门禁降为 BLOCKED",
    }
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is not None and not sandbox_is_closed(sandbox):
            detail = dict(sandbox.detail or {})
            detail["environment_config"] = report
            sandbox.detail = detail
            comparison = (detail.get("reproduction") or {}).get("status", sandbox.repro_status)
            sandbox.repro_status = _reproduction_status(comparison, status)
            op_obj = session.get(SandboxOperation, op_id)
            if op_obj is not None:
                _finish_operation(
                    session,
                    op_obj,
                    result=report,
                    error=("目标环境配置未在 Guest 内生效" if status == "FAILED" else error),
                )
            session.commit()
    return report


def _reserve_resources(session: Session, sandbox: Sandbox, node: ExecutionNode, template: SandboxTemplate,
                       *, data_disk_gib: int = 0) -> None:
    # Keep a single lock order across workers and quota changes.
    project = session.get(Project, sandbox.project_id, with_for_update=True, populate_existing=True)
    node = session.get(ExecutionNode, node.id, with_for_update=True, populate_existing=True)
    if project is None or project.archived:
        raise ApiError("NOT_FOUND", "项目不存在", status_code=404)
    if node is None or not node.enabled or node.status != "ONLINE":
        raise ApiError("NODE_NOT_ADMITTING", "节点已停止接收新沙箱", status_code=409)
    if session.scalar(
        select(Reservation.id).where(Reservation.sandbox_id == sandbox.id, Reservation.state == "RESERVED")
    ):
        return
    vcpu = template.vcpu
    memory = template.memory_mb
    disk = template.disk_gb + data_disk_gib
    quota = project.sandbox_quota or {}
    if quota:
        project_usage = session.execute(
            select(func.count(Reservation.id), func.coalesce(func.sum(Reservation.vcpu), 0),
                   func.coalesce(func.sum(Reservation.memory_mb), 0), func.coalesce(func.sum(Reservation.disk_gb), 0))
            .where(Reservation.project_id == project.id, Reservation.state == "RESERVED")
        ).one()
        requested = {"count": 1, "vcpu": vcpu, "memory_mb": memory, "disk_gb": disk}
        exceeded = {key: {"used": used, "requested": amount, "limit": quota[key]}
                    for (key, amount), used in zip(requested.items(), project_usage)
                    if key in quota and used + amount > quota[key]}
        if exceeded:
            raise ApiError("PROJECT_QUOTA_EXCEEDED", "本次沙箱申请超过项目配额", status_code=409, details=exceeded)
    node_caps = node.capabilities or {}
    limits = node_caps.get("limits", {})
    max_vcpu = int(limits.get("max_vcpu", os.cpu_count() or 4))
    max_mem = int(limits.get("max_memory_mb", 16384))
    used = session.execute(
        select(
            func.coalesce(func.sum(Reservation.vcpu), 0),
            func.coalesce(func.sum(Reservation.memory_mb), 0),
            func.coalesce(func.sum(Reservation.disk_gb), 0),
            func.count(Reservation.id),
        ).where(Reservation.state == "RESERVED", Reservation.node_id == node.id)
    ).one()
    disk_limit = int(limits.get("max_disk_gb") or node_caps.get("disk_free_gib") or 0)
    per_guest_limit = int(node_caps.get("max_disk_gib") or 0)
    if per_guest_limit and disk > per_guest_limit:
        raise ApiError("CAPACITY_EXCEEDED", f"磁盘申请 {disk}GiB 超过单实例上限 {per_guest_limit}GiB", status_code=409)
    if disk_limit and used[2] + disk > disk_limit:
        raise ApiError("CAPACITY_EXCEEDED", f"磁盘预留超限（已用 {used[2]}GiB，上限 {disk_limit}GiB）", status_code=409)
    if used[3] >= int(limits.get("max_domains", 6)):
        raise ApiError("CAPACITY_EXCEEDED", "沙箱数量达到节点上限", status_code=409)
    if used[0] + vcpu > max_vcpu:
        raise ApiError(
            "CAPACITY_EXCEEDED",
            f"节点 vCPU 预留超限（已用 {used[0]}，上限 {max_vcpu}）",
            status_code=409,
        )
    if used[1] + memory > max_mem:
        raise ApiError(
            "CAPACITY_EXCEEDED",
            f"节点内存预留超限（已用 {used[1]}MiB，上限 {max_mem}MiB）",
            status_code=409,
        )
    session.add(
        Reservation(
            project_id=sandbox.project_id,
            node_id=node.id,
            sandbox_id=sandbox.id,
            vcpu=vcpu,
            memory_mb=memory,
            disk_gb=disk,
            backend=template.backend,
            arch=(template.cpu_features or {}).get("arch", ""),
            state="RESERVED",
        )
    )
    session.flush()


def _update_sandbox(sandbox_id: int, **fields: Any) -> None:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            return
        require_sandbox_open(sandbox)
        for key, value in fields.items():
            setattr(sandbox, key, value)
        session.commit()


def _fail_sandbox(sandbox_id: int, message: str) -> None:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None or sandbox_is_closed(sandbox) or (sandbox.detail or {}).get("creation_recovery_job_id"):
            return
        sandbox.state = "ERROR"
        # 创建失败可能已预留资源：标记待清理，由 Reaper/对账统一回收（域可能已创建或半创建）。
        sandbox.cleanup_status = "PENDING"
        detail = dict(sandbox.detail or {})
        detail["last_error"] = message[:1000]
        sandbox.detail = detail
        for op in session.scalars(
            select(SandboxOperation).where(
                SandboxOperation.sandbox_id == sandbox_id, SandboxOperation.state == "RUNNING"
            )
        ):
            _finish_operation(session, op, error=message[:1000])
        session.commit()


def _ssh_connector(session: Session, sandbox: Sandbox) -> GuestConnector:
    host = (sandbox.gateway_config or {}).get("ssh_host") or "127.0.0.1"
    return GuestConnector(
        host=host,
        port=sandbox.ssh_port,
        username=sandbox.ssh_user,
        host_public_key=str((sandbox.gateway_config or {}).get("ssh_host_key", "")),
        key_path=private_key_path(sandbox.id, sandbox.ssh_credential_ref),
    )


def _wait_ssh(sandbox_id: int, *, timeout: float = 420) -> None:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        assert sandbox is not None
        connector = _ssh_connector(session, sandbox)
    try:
        connector.wait_ready(timeout=timeout)
    finally:
        connector.close()


def _wait_cloud_init(sandbox_id: int) -> None:
    """等待 Guest 内 cloud-init（含数据盘初始化、运行库安装、安全策略）执行完毕。"""
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        template = session.get(SandboxTemplate, sandbox.template_id) if sandbox and sandbox.template_id else None
        if sandbox is None or template is None:
            return
        plan = session.get(ReproductionPlan, sandbox.plan_id) if sandbox.plan_id else None
        request = _requested_environment(template, plan)
        if not (request["data_disk"] or request["security"] or request["packages"]):
            return
        connector = _ssh_connector(session, sandbox)
    try:
        connector.wait_ready(timeout=180)
        connector.exec(
            "if command -v cloud-init >/dev/null 2>&1; then cloud-init status --wait >/dev/null 2>&1 || true; fi",
            timeout=900,
        )
    finally:
        connector.close()


def collect_guest_facts(sandbox_id: int) -> dict[str, Any]:
    """在 Guest 内运行同一采集器，写入 origin=guest 的不可变快照，并与目标对比。"""
    from app.environment.import_service import import_environment_report  # 局部导入避免循环

    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        template = session.get(SandboxTemplate, sandbox.template_id) if sandbox.template_id else None
        image = session.get(OSImage, template.os_image_id) if template else None
        arch = (image.arch if image else "") or "x86_64"
        connector = _ssh_connector(session, sandbox)
        domain_name = sandbox.domain_name
        plan_id = sandbox.plan_id
        target_snapshot_id = None
        plan_payload = None
        collect_paths: list[str] = []
        if plan_id:
            plan = session.get(ReproductionPlan, plan_id)
            if plan is not None:
                target_snapshot_id = plan.snapshot_id
                plan_payload = dict(plan.plan or {})
        if template is not None:
            env_req = _requested_environment(template, plan if plan_id else None)
            if env_req.get("data_disk"):
                mount_point = str(env_req["data_disk"].get("mount_point") or "")
                if MOUNT_RE.fullmatch(mount_point):
                    collect_paths.append(mount_point)
        op = _record_operation(session, sandbox.id, "guest_collect", {"arch": arch, "paths": collect_paths})
        session.commit()

    collector_local = _collector_binary(arch)
    try:
        connector.wait_ready(timeout=120)
        remote = "/tmp/vvp-collector"
        connector.upload(collector_local, remote)
        alias = f"guest-{domain_name}"
        paths_arg = f" --paths {','.join(collect_paths)}" if collect_paths else ""
        result = connector.exec(
            f"{remote} --offline --output /tmp/env-report.json --alias {alias} --mode basic{paths_arg}",
            timeout=180,
        )
        if result.exit_code != 0:
            raise ApiError(
                "COLLECTOR_FAILED",
                f"Guest 内采集失败（exit={result.exit_code}）",
                status_code=502,
                details={"stderr": result.stderr[-2000:]},
            )
        raw = connector.download_bytes("/tmp/env-report.json")
    finally:
        connector.close()

    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        assert sandbox is not None
        require_sandbox_open(sandbox)
        project = sandbox.project_id
        from app.models import Customer, Project, User

        customer = session.scalar(
            select(Customer).where(Customer.project_id == project, Customer.code == "sandbox")
        )
        if customer is None:
            customer = Customer(project_id=project, name="平台沙箱 Guest", code="sandbox")
            session.add(customer)
            session.flush()
        profile = session.scalar(
            select(EnvironmentProfile).where(
                EnvironmentProfile.project_id == project,
                EnvironmentProfile.host_alias == f"sandbox-{sandbox.id}",
            )
        )
        if profile is None:
            profile = EnvironmentProfile(
                project_id=project,
                customer_id=customer.id,
                host_alias=f"sandbox-{sandbox.id}",
                description=f"沙箱 {sandbox.name} 的 Guest 实测环境",
            )
            session.add(profile)
            session.flush()
        system_user = session.scalar(select(User).where(User.role == "admin").order_by(User.id))
        project_obj = session.get(Project, project)
        assert project_obj is not None
        assert system_user is not None
        snapshot, _duplicate = import_environment_report(
            session,
            project=project_obj,
            user=system_user,
            raw=raw,
            filename=f"guest-{sandbox.id}.json",
            host_alias=f"SANDBOX-{sandbox.id}",
        )
        snapshot.origin = "guest"
        snapshot.sandbox_id = sandbox.id
        session.flush()
        evaluation = evaluate_reproduction(
            session,
            sandbox=sandbox,
            guest_snapshot=snapshot,
            target_snapshot_id=target_snapshot_id,
            plan_payload=plan_payload,
        )
        detail = dict(sandbox.detail or {})
        configuration = (detail.get("environment_config") or {}).get("status", "")
        sandbox.repro_status = _reproduction_status(evaluation["status"], configuration)
        detail["reproduction"] = evaluation
        detail["guest_snapshot_id"] = snapshot.id
        sandbox.detail = detail
        sandbox.os_description = str((snapshot.summary or {}).get("key_facts", {}).get("os.id", {}).get("value", ""))
        for op in session.scalars(
            select(SandboxOperation).where(
                SandboxOperation.sandbox_id == sandbox_id, SandboxOperation.state == "RUNNING"
            )
        ):
            _finish_operation(session, op, result={"snapshot_id": snapshot.id, "status": sandbox.repro_status})
        session.commit()
        return {"snapshot_id": snapshot.id, **evaluation, "status": sandbox.repro_status, "comparison_status": evaluation["status"]}


def _collector_binary(arch: str) -> Path:
    settings = _settings()
    # 采集器文件名按 Go 的 GOARCH 命名（amd64/arm64），而镜像登记的 arch 是内核命名（x86_64/aarch64）；
    # 历史实现直接用镜像 arch 拼文件名，x86_64 镜像永远找不到二进制。
    aliases = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }
    names = [f"vvp-collector-linux-{arch}"]
    alias = aliases.get(normalize_arch(arch))
    if alias and alias != arch:
        names.insert(0, f"vvp-collector-linux-{alias}")
    candidates: list[Path] = []
    for name in names:
        candidates.extend(
            [
                Path(settings.runtime_assets_dir) / name,
                Path("../artifacts/bin") / name,
                Path(settings.storage_root).parent / "bin" / name,
                Path("artifacts/bin") / name,
                Path("agents/collector") / name,
            ]
        )
    # 配置项（含 .env 文件）优先；pydantic-settings 只把 .env 读进 Settings，不会注入进程环境变量，
    # 因此必须同时看 settings 与 os.environ。
    env_path = os.environ.get("VVP_COLLECTOR_BIN") or settings.collector_bin
    if env_path:
        configured = Path(env_path)
        if configured.name in names or (alias == "amd64" and not configured.name.endswith("-arm64")):
            candidates.insert(0, configured)
        elif alias:
            candidates.insert(0, configured.with_name(f"vvp-collector-linux-{alias}"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ApiError(
        "COLLECTOR_MISSING",
        f"未找到采集器二进制 vvp-collector-linux-{arch}，请先构建并放入 artifacts/bin",
        status_code=500,
    )


KEY_FACT_SPECS = [
    ("cpu.arch", "EXACT", True),
    ("os.id", "EXACT", True),
    ("os.version_id", "EXACT", False),
    ("os.kernel_release", "EXACT", False),
    ("lib.glibc", "EXACT", False),
    ("container.docker.version", "EXACT", False),
    ("os.cgroup_mode", "EXACT", False),
    ("security.selinux", "CONTROLLED", False),
    ("security.apparmor", "CONTROLLED", False),
    ("storage.path./.fs", "EXACT", False),
]

# 已实测的状态：COLLECTED 有值；NOT_PRESENT/NOT_APPLICABLE 是“实测确认不存在/不适用”，
# 都是确定结论，必须参与比较，不能与“未采集/无权限/采集失败”混为一谈。
MEASURED_STATUSES = {"COLLECTED", "NOT_PRESENT", "NOT_APPLICABLE"}


def _fact_value(fact: EnvironmentFact) -> Any:
    return fact.value if fact.status == "COLLECTED" else None


def evaluate_reproduction(
    session: Session,
    *,
    sandbox: Sandbox | None,
    guest_snapshot: EnvironmentSnapshot,
    target_snapshot_id: int | None,
    plan_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """复现门禁：只有关键约束满足才允许正式部署；与 VM 生命周期状态独立。"""
    if target_snapshot_id is None:
        return {
            "status": "UNVERIFIED",
            "reason": "未绑定客户目标快照，无法判定复现一致性",
            "differences": [],
            "guest_snapshot_id": guest_snapshot.id,
        }
    target = session.get(EnvironmentSnapshot, target_snapshot_id)
    if target is None:
        return {"status": "UNVERIFIED", "reason": "目标快照不存在", "differences": []}
    target_facts = {
        f.fact_key: f
        for f in target.facts if f.scope == "host" and not f.subject_id
    }
    guest_facts = {
        f.fact_key: f
        for f in guest_snapshot.facts if f.scope == "host" and not f.subject_id
    }
    differences: list[dict[str, Any]] = []
    blocked: list[str] = []
    degraded: list[str] = []
    unverified: list[str] = []
    # Compare every filesystem the target collected. Older collectors used different path lists.
    filesystems = [
        (key, "EXACT", False) for key in sorted(target_facts)
        if key.startswith("storage.path.") and key.endswith(".fs") and key != "storage.path./.fs"
    ]
    arm = (target_facts.get("cpu.arch") is not None and
           normalize_arch(str(target_facts["cpu.arch"].value)) == "aarch64")
    arm_keys = {"cpu.hwcap", "cpu.model", "cpu.instruction_probe.asimd", "cpu.instruction_probe.aes"}
    arm_keys.update(k for k in target_facts if k.startswith("cpu.instruction_probe."))
    required_arm = [(k, "EXACT", True) for k in sorted(arm_keys)] if arm else []
    adjustments = (plan_payload or {}).get("controlled_adjustments") or {}
    profile_keys = {"timezone": "param.timezone", "vm_swappiness": "param.sysctl.vm.swappiness"}
    controlled = {profile_keys[key]: value for key, value in adjustments.items() if key in profile_keys}
    controlled_specs = [(key, "CONTROLLED", False) for key in controlled]
    for key, fidelity, critical in [*KEY_FACT_SPECS, *filesystems, *required_arm, *controlled_specs]:
        t = target_facts.get(key)
        g = guest_facts.get(key)
        t_measured = t is not None and t.status in MEASURED_STATUSES
        g_measured = g is not None and g.status in MEASURED_STATUSES
        if arm and key in arm_keys:
            def valid(fact):
                if not fact or fact.status != "COLLECTED" or not fact.value:
                    return False
                if key.startswith("cpu.instruction_probe."):
                    return isinstance(fact.value, dict) and all(
                        isinstance(fact.value.get(k), bool) for k in ("advertised", "executed"))
                if key == "cpu.hwcap":
                    return isinstance(fact.value, list) and all(isinstance(x, str) for x in fact.value)
                return True
            t_measured, g_measured = valid(t), valid(g)
        if not (t_measured and g_measured):
            unverified.append(key)
            differences.append(
                {
                    "fact_key": key,
                    "fidelity": fidelity,
                    "target": t.value if t else None,
                    "guest": g.value if g else None,
                    "target_status": t.status if t else "MISSING",
                    "guest_status": g.status if g else "MISSING",
                    "status": "UNVERIFIED",
                    "reason": "至少一侧未实测成功，不能等同于相同或不同",
                }
            )
            continue
        t_value = _fact_value(t)  # type: ignore[arg-type]
        g_value = _fact_value(g)  # type: ignore[arg-type]
        if key == "cpu.hwcap":
            t_value, g_value = sorted(t_value), sorted(g_value)
        if t_value == g_value and t.status == g.status:
            continue
        entry = {
            "fact_key": key,
            "fidelity": fidelity,
            "target": t.value,
            "guest": g.value,
            "target_status": t.status,  # type: ignore[union-attr]
            "guest_status": g.status,  # type: ignore[union-attr]
            "status": "DIFFERENT",
            "reason": "",
        }
        if g_value is None:
            entry["reason"] = "Guest 实测确认不存在/不适用，与目标不一致"
        elif t_value is None:
            entry["reason"] = "目标侧实测不存在/不适用，Guest 存在该能力，需人工确认"
        if fidelity == "EXACT" and critical:
            entry["reason"] = (entry["reason"] + "；" if entry["reason"] else "") + "关键 EXACT 差异，禁止标记目标环境合格"
            blocked.append(key)
        elif fidelity == "EXACT":
            entry["reason"] = (entry["reason"] + "；" if entry["reason"] else "") + "EXACT 差异，需人工确认影响"
            degraded.append(key)
        else:
            if key in controlled:
                entry["reason"] = f"计划批准的 Guest 配置值为 {controlled[key]}，与客户实测值的差异保留供验收复核"
            else:
                entry["reason"] = (entry["reason"] + "；" if entry["reason"] else "") + "受控差异，需人工复核"
            degraded.append(key)
        differences.append(entry)

    # 计划已声明的偏离必须反映到门禁结论：CPU 基线无法精确复现时，即使关键事实一致也不能给 VERIFIED。
    if arm and plan_payload and plan_payload.get("backend") == "tcg":
        degraded.append("cpu.emulation")
        differences.append({"fact_key": "cpu.emulation", "status": "DIFFERENT", "fidelity": "CONTROLLED",
                            "target": "aarch64", "guest": "tcg", "reason": "仅限系统模拟功能复核，需实机认证"})
    if plan_payload and not arm:
        cpu = plan_payload.get("cpu") or {}
        baseline_exact = cpu.get("baseline_exact")
        if baseline_exact is False:
            degraded.append("cpu.baseline")
            differences.append(
                {
                    "fact_key": "cpu.baseline",
                    "fidelity": "EXACT",
                    "target": cpu.get("baseline_required"),
                    "guest": cpu.get("baseline_selected"),
                    "target_status": "COLLECTED",
                    "guest_status": "COLLECTED",
                    "status": "DIFFERENT",
                    "reason": str(cpu.get("baseline_reason") or "CPU 基线无法精确复现"),
                }
            )
        elif baseline_exact is None:
            unverified.append("cpu.baseline")
            differences.append(
                {
                    "fact_key": "cpu.baseline",
                    "fidelity": "EXACT",
                    "target": cpu.get("baseline_required"),
                    "guest": cpu.get("baseline_selected"),
                    "target_status": "COLLECTED",
                    "guest_status": "COLLECTED",
                    "status": "UNVERIFIED",
                    "reason": str(cpu.get("baseline_reason") or "CPU 基线未确认"),
                }
            )

    if blocked:
        status = "BLOCKED"
    elif unverified:
        status = "UNVERIFIED"
    elif degraded:
        status = "DEGRADED"
    else:
        status = "VERIFIED"
    return {
        "status": status,
        "target_snapshot_id": target.id,
        "guest_snapshot_id": guest_snapshot.id,
        "differences": differences,
        "blocked_facts": blocked,
        "degraded_facts": degraded,
        "unverified_facts": unverified,
    }


def sandbox_is_closed(sandbox: Sandbox) -> bool:
    return sandbox.cleanup_status == "DONE" or sandbox.state in {"DELETED", "DELETING"}


def require_sandbox_open(sandbox: Sandbox) -> None:
    if sandbox_is_closed(sandbox):
        raise ApiError("INVALID_STATE", "沙箱已清理或正在清理", status_code=409)
    if (sandbox.detail or {}).get("creation_recovery_job_id"):
        raise ApiError("SANDBOX_RECOVERY_REQUIRED", "沙箱创建已中断，请核对节点状态后清理", status_code=409)


def _compose_restore_command(spec: dict[str, Any]) -> tuple[str, str]:
    """根据部署配方生成 Guest 重启后的恢复命令：确保 Docker 守护进程运行并幂等拉起 Compose 服务。"""
    docker = str(spec.get("docker_cmd") or "sudo docker")
    ensure_docker = (
        f"set -e; if ! {docker} info >/dev/null 2>&1; then "
        "if sudo systemctl cat docker.service >/dev/null 2>&1; then sudo systemctl start docker >/dev/null 2>&1 || true; fi; "
        f"if ! {docker} info >/dev/null 2>&1; then "
        "sudo sh -c 'nohup dockerd --host=unix:///var/run/docker.sock >/var/log/dockerd.log 2>&1 &'; fi; "
        f"for i in $(seq 1 40); do {docker} info >/dev/null 2>&1 && break; sleep 2; done; fi; {docker} info >/dev/null 2>&1"
    )
    remote_dir = str(spec.get("remote_dir", "/opt/vvp-app"))
    work_dir = str(spec.get("work_dir") or "").strip("/")
    workdir = f"{remote_dir}/{work_dir}" if work_dir else remote_dir
    compose_file = str(spec.get("compose_file", "docker-compose.yml"))
    env_file = str(spec.get("env_file") or "")
    project_name = str(spec.get("project_name") or "")
    exports = "".join(
        f"export {shlex.quote(name + '=' + value)}\n"
        for name, value in (spec.get("variables") or {}).items()
    )
    parts = [docker, "compose"]
    if project_name:
        parts += ["-p", shlex.quote(project_name)]
    parts += ["-f", shlex.quote(compose_file)]
    if env_file:
        parts += ["--env-file", shlex.quote(env_file)]
    offline_flags = " --pull never --no-build" if spec.get("offline_only") else ""
    compose_up = f"cd {shlex.quote(workdir)} && {exports}{' '.join(parts)} up -d --remove-orphans{offline_flags}"
    return ensure_docker, compose_up


def _restore_runtime_after_start(sandbox_id: int, op_id: int | None = None) -> dict[str, Any]:
    """Guest 重启后恢复已部署应用运行时：Compose 启动 dockerd 并幂等拉起服务，原生模式确保 systemd 服务运行。"""
    with SessionLocal() as session:
        run = session.scalar(select(DeploymentRun).where(
            DeploymentRun.sandbox_id == sandbox_id,
            DeploymentRun.state.in_(("SUCCEEDED", "CHECKS_FAILED")),
        ).order_by(DeploymentRun.id.desc()).limit(1))
        if run is None:
            return {"status": "SKIPPED", "reason": "NO_DEPLOYMENT"}
        recipe = session.get(DeploymentRecipe, run.recipe_id)
        if recipe is None:
            return {"status": "SKIPPED", "reason": "RECIPE_MISSING"}
        sandbox = session.get(Sandbox, sandbox_id)
        if sandbox is None:
            return {"status": "SKIPPED", "reason": "SANDBOX_MISSING"}
        mode = run.mode
        run_id = run.id
        spec = dict(recipe.spec or {})
        connector = _ssh_connector(session, sandbox)
        if op_id is None:
            op = _record_operation(session, sandbox_id, "app_restore", {"run_id": run_id, "mode": mode})
            session.commit()
            op_id = op.id
    result: dict[str, Any] = {"run_id": run_id, "mode": mode}
    error = ""
    try:
        strategy = str(spec.get("install_strategy") or "compose")
        if mode == "docker" and strategy == "compose":
            ensure_docker, compose_up = _compose_restore_command(spec)
            prepare = connector.exec(ensure_docker, timeout=180)
            result["dockerd_exit"] = prepare.exit_code
            if prepare.exit_code != 0:
                raise ApiError("APP_RESTORE_FAILED",
                               f"Docker 守护进程未能恢复：{(prepare.stderr or prepare.stdout)[-500:]}", status_code=502)
            up = connector.exec(compose_up, timeout=600)
            result["compose_up_exit"] = up.exit_code
            if up.exit_code != 0:
                raise ApiError("APP_RESTORE_FAILED",
                               f"Compose 应用恢复失败：{(up.stderr or up.stdout)[-800:]}", status_code=502)
            result["status"] = "RESTORED"
            result["strategy"] = strategy
        elif mode == "native" and spec.get("service"):
            service = str(spec["service"])
            active = connector.exec(f"systemctl is-active {shlex.quote(service)}", timeout=30)
            result["service_active_before"] = active.exit_code == 0
            if active.exit_code != 0:
                started = connector.exec(f"sudo systemctl start {shlex.quote(service)}", timeout=180)
                result["service_start_exit"] = started.exit_code
                if started.exit_code != 0:
                    raise ApiError("APP_RESTORE_FAILED",
                                   f"系统服务 {service} 恢复失败：{(started.stderr or started.stdout)[-500:]}", status_code=502)
            result["status"] = "RESTORED"
            result["strategy"] = "systemd"
            result["service"] = service
        else:
            result["status"] = "SKIPPED"
            result["strategy"] = strategy or "none"
            result["reason"] = "UNSUPPORTED_RECIPE"
    except Exception as exc:
        error = str(getattr(exc, "message", None) or exc)[:1000]
        result["status"] = "FAILED"
        result["error"] = error
        logger.warning("sandbox.app_restore_failed", extra={"sandbox_id": sandbox_id, "run_id": run_id, "error": error})
    finally:
        connector.close()
        with SessionLocal() as session:
            op = session.get(SandboxOperation, op_id) if op_id else None
            if op is not None:
                _finish_operation(session, op, result=result, error=error)
            row = session.get(Sandbox, sandbox_id, with_for_update=True)
            if row is not None and not sandbox_is_closed(row):
                row.detail = {**(row.detail or {}), "app_restore": {**result, "at": utcnow().isoformat()}}
            session.commit()
    return result


def _probe_sandbox_endpoints(sandbox_id: int, *, attempts: int = 3, interval_seconds: float = 4.0) -> list[dict[str, Any]]:
    """恢复应用后刷新该沙箱所有应用入口的探测结论，等待服务就绪（有限重试）。"""
    from app.workbench.endpoints import probe_endpoint

    summary: list[dict[str, Any]] = []
    for attempt in range(max(1, attempts)):
        with SessionLocal() as session:
            endpoints = list(session.scalars(select(ApplicationEndpoint).where(
                ApplicationEndpoint.sandbox_id == sandbox_id).order_by(ApplicationEndpoint.id)))
            if not endpoints:
                return []
            summary = []
            for endpoint in endpoints:
                if attempt == 0 or endpoint.probe_status != "REACHABLE":
                    probe_endpoint(session, endpoint)
                summary.append({"endpoint_id": endpoint.id, "probe_status": endpoint.probe_status})
            session.commit()
        if all(item["probe_status"] == "REACHABLE" for item in summary) or attempt == attempts - 1:
            break
        time.sleep(interval_seconds)
    return summary


def start_sandbox(sandbox_id: int) -> dict[str, Any]:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        require_sandbox_open(sandbox)
        if sandbox.state == "RUNNING":
            return {"state": "RUNNING"}
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if node is None:
            raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
        op = _record_operation(session, sandbox.id, "start", {})
        session.commit()
        backend = backend_for(node, sandbox.backend)
        try:
            result = backend.start(sandbox.domain_name)
        except Exception as exc:
            with SessionLocal() as s2:
                sandbox2 = s2.get(Sandbox, sandbox_id, with_for_update=True)
                if sandbox2 and not sandbox_is_closed(sandbox2):
                    sandbox2.state = "ERROR"
                for item in s2.scalars(
                    select(SandboxOperation).where(
                        SandboxOperation.sandbox_id == sandbox_id, SandboxOperation.op_type == "start",
                        SandboxOperation.state == "RUNNING",
                    )
                ):
                    _finish_operation(s2, item, error=str(exc))
                s2.commit()
            raise
        session.refresh(sandbox, with_for_update=True)
        require_sandbox_open(sandbox)
        sandbox.state = "RUNNING"
        sandbox.ip_address = result.get("ip") or sandbox.ip_address
        environment = (sandbox.detail or {}).get("environment_request") or {}
        profile = environment.get("system_profile") or {}
        profile_configured = bool(profile or environment.get("offline_packages"))
        _finish_operation(session, op, result=result)
        session.commit()
    _wait_ssh(sandbox_id, timeout=180)
    if profile_configured:
        _repair_system_profile_on_start(sandbox_id, profile)
        _refresh_environment_evidence(sandbox_id)
    try:
        app_restore = _restore_runtime_after_start(sandbox_id)
    except Exception as exc:
        logger.error("sandbox.app_restore_error", extra={"sandbox_id": sandbox_id}, exc_info=True)
        app_restore = {"status": "FAILED", "error": str(exc)[:1000]}
    endpoints = _probe_sandbox_endpoints(sandbox_id)
    return {"state": "RUNNING", "app_restore": app_restore, "endpoints": endpoints}


def _revoke_sessions(session: Session, sandbox_id: int) -> None:
    from app.models import AccessSession, AccessTicket

    now = utcnow()
    for preview in session.scalars(
        select(PreviewSession).where(PreviewSession.sandbox_id == sandbox_id, PreviewSession.state == "ACTIVE")
    ):
        preview.state = "REVOKING"
        preview.revoked_at = now
        preview.token_sealed = ""
    for endpoint in session.scalars(select(ApplicationEndpoint).where(
        ApplicationEndpoint.sandbox_id == sandbox_id
    )):
        if endpoint.access_state == "active":
            endpoint.access_state = "revoked"
    for term in session.scalars(select(TerminalSession).where(
        TerminalSession.sandbox_id == sandbox_id, TerminalSession.state == "ACTIVE"
    )):
        term.state = "CLOSED"
        term.closed_at = now
    # 同步撤销该沙箱所有独立源 AccessSession 与未使用票据：沙箱停止/重置/删除后旧 Cookie 立即失效
    for acc in session.scalars(select(AccessSession).where(
        AccessSession.sandbox_id == sandbox_id, AccessSession.revoked_at.is_(None)
    )):
        acc.revoked_at = now
    for ticket in session.scalars(select(AccessTicket).where(
        AccessTicket.sandbox_id == sandbox_id, AccessTicket.revoked_at.is_(None)
    )):
        ticket.revoked_at = now


def finish_preview_relay(session: Session, preview: PreviewSession) -> None:
    sandbox = session.get(Sandbox, preview.sandbox_id)
    if sandbox and sandbox.cleanup_status != "DONE" and preview.relay_port:
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if not node or not sandbox.domain_name:
            raise ApiError("PREVIEW_CLEANUP_PENDING", "暂时无法确认预览端口释放", status_code=502)
        HostAgentClient(node).remove_relays(sandbox.domain_name, [preview.relay_port], timeout=5)
    preview.state = "REVOKED" if preview.revoked_at else "EXPIRED"
    preview.token_sealed = ""
    from app.models import AccessSession

    for acc in session.scalars(select(AccessSession).where(
        AccessSession.preview_id == preview.id, AccessSession.revoked_at.is_(None)
    )):
        acc.revoked_at = utcnow()
    if preview.endpoint_id and preview.state == "EXPIRED":
        endpoint = session.get(ApplicationEndpoint, preview.endpoint_id)
        if endpoint is not None and endpoint.access_state == "active":
            remaining = session.scalar(select(func.count(PreviewSession.id)).where(
                PreviewSession.endpoint_id == preview.endpoint_id, PreviewSession.id != preview.id,
                PreviewSession.state == "ACTIVE",
            ))
            if not remaining:
                endpoint.access_state = "revoked"


def reap_preview_relays() -> None:
    now = utcnow()
    with SessionLocal() as session:
        pending = session.scalars(select(PreviewSession.id).where(or_(
            PreviewSession.state == "REVOKING",
            and_(PreviewSession.state == "ACTIVE", PreviewSession.expires_at <= now),
        )).order_by(PreviewSession.updated_at).limit(20)).all()
    deadline = time.monotonic() + 12
    for preview_id in pending:
        if time.monotonic() >= deadline:
            break
        with SessionLocal() as db:
            preview = db.get(PreviewSession, preview_id, with_for_update=True)
            if preview is None or preview.state not in {"ACTIVE", "REVOKING"}:
                continue
            try:
                finish_preview_relay(db, preview)
            except ApiError as error:
                preview.state = "REVOKING"
                preview.updated_at = utcnow()
                logger.warning("preview.cleanup_pending", extra={"sandbox_id": preview.sandbox_id, "error_code": error.error_code})
            db.commit()


def stop_sandbox(sandbox_id: int, *, force: bool = False) -> dict[str, Any]:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        require_sandbox_open(sandbox)
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if node is None:
            raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
        _revoke_sessions(session, sandbox_id)
        op = _record_operation(session, sandbox.id, "stop", {"force": force})
        session.commit()
        backend = backend_for(node, sandbox.backend)
        result = backend.stop(sandbox.domain_name, force=force)
        session.refresh(sandbox, with_for_update=True)
        require_sandbox_open(sandbox)
        sandbox.state = "STOPPED"
        _finish_operation(session, op, result=result)
        session.commit()
    return {"state": "STOPPED"}


def snapshot_sandbox(sandbox_id: int, name: str) -> dict[str, Any]:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        require_sandbox_open(sandbox)
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if node is None:
            raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
        backend = backend_for(node, sandbox.backend)
        result = backend.snapshot(sandbox.domain_name, name)
        detail = dict(sandbox.detail or {})
        detail.setdefault("snapshots", []).append({"name": name, "at": utcnow().isoformat()})
        sandbox.detail = detail
        _record_operation(session, sandbox.id, "snapshot", {"name": name}, state="SUCCEEDED").result = result
        session.commit()
        return result


def reset_sandbox(sandbox_id: int) -> dict[str, Any]:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        require_sandbox_open(sandbox)
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        if node is None:
            raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
        environment = (sandbox.detail or {}).get("environment_request") or {}
        offline = environment.get("offline_packages")
        if offline:
            template = session.get(SandboxTemplate, sandbox.template_id)
            image = session.get(OSImage, template.os_image_id)
            bind_offline_packages(session, sandbox.project_id, image, OfflinePackageProfile.model_validate(offline))
        backend = backend_for(node, sandbox.backend)
        _revoke_sessions(session, sandbox_id)
        op = _record_operation(session, sandbox.id, "reset", {})
        session.commit()
        result = backend.reset(sandbox.domain_name)
        profile = environment.get("system_profile") or {}
        session.refresh(sandbox, with_for_update=True)
        require_sandbox_open(sandbox)
        sandbox.ip_address = result.get("ip") or sandbox.ip_address
        sandbox.state = "RUNNING"
        sandbox.repro_status = "UNVERIFIED"
        _finish_operation(session, op, result=result)
        session.commit()
    _wait_ssh(sandbox_id, timeout=180)
    if profile or offline:
        _wait_cloud_init(sandbox_id)
        _apply_system_profile(sandbox_id, profile)
        _apply_guest_offline_packages(sandbox_id, offline)
        _refresh_environment_evidence(sandbox_id)
    return {"state": "RUNNING"}


def delete_sandbox(sandbox_id: int) -> dict[str, Any]:
    """清理沙箱：先撤销预览与凭据，再销毁域/网络/overlay，最后释放预留。"""
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        if sandbox is None:
            raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
        if sandbox.state == "DELETED" and sandbox.cleanup_status == "DONE":
            return {"state": "DELETED"}
        sandbox.state = "DELETING"
        _revoke_sessions(session, sandbox_id)
        _record_operation(session, sandbox.id, "delete", {})
        node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
        session.commit()

    storage.delete(f"keys/sandbox-{sandbox_id}/id_ed25519")
    error = ""
    if node is not None and sandbox.domain_name:
        try:
            backend = backend_for(node, sandbox.backend)
            backend.delete(sandbox.domain_name)
        except Exception as exc:
            error = str(exc)
            # 域在节点上已不存在 = 已经清理干净；删除必须幂等，不能留下 FAILED 残留。
            status = (getattr(exc, "details", None) or {}).get("status")
            if status == 404:
                error = ""

    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
        assert sandbox is not None
        if sandbox.state == "DELETED" and sandbox.cleanup_status == "DONE":
            return {"state": "DELETED"}
        if error:
            sandbox.state = "ERROR"
            sandbox.cleanup_status = "FAILED"
            sandbox.cleanup_attempts += 1
            detail = dict(sandbox.detail or {})
            detail["cleanup_error"] = error[:1000]
            sandbox.detail = detail
        else:
            for reservation in session.scalars(
                select(Reservation).where(Reservation.sandbox_id == sandbox_id, Reservation.state == "RESERVED")
            ):
                reservation.state = "RELEASED"
            for preview in session.scalars(select(PreviewSession).where(
                PreviewSession.sandbox_id == sandbox_id, PreviewSession.state == "REVOKING",
            )):
                preview.state = "REVOKED" if preview.revoked_at else "EXPIRED"
            sandbox.state = "DELETED"
            sandbox.cleanup_status = "DONE"
            sandbox.ip_address = ""
        for item in session.scalars(
            select(SandboxOperation).where(
                SandboxOperation.sandbox_id == sandbox_id, SandboxOperation.state == "RUNNING"
            )
        ):
            _finish_operation(session, item, error=error)
        session.commit()
    if error:
        raise ApiError("CLEANUP_FAILED", f"沙箱清理失败: {error}", status_code=502)
    return {"state": "DELETED"}


def reconcile_node(session: Session, node: ExecutionNode) -> dict[str, Any]:
    """Host Agent 重启后对账：以 Agent 侧 libvirt 实际域列表为准，与数据库比对。"""
    observed_since = utcnow()
    client = HostAgentClient(node)
    report = client.reconcile()
    actual = client.list_domains()
    actual_names = {
        d.get("name")
        for d in actual.get("domains", [])
        if d.get("name") and str(d.get("sandbox_id") or "") not in INTERNAL_DOMAIN_SANDBOX_IDS
    }
    names = actual_names.difference(report.get("missing") or [])
    db_sandboxes = session.scalars(
        select(Sandbox).where(Sandbox.node_id == node.id,
                              Sandbox.cleanup_status != "DONE").order_by(Sandbox.id).with_for_update()
    ).all()
    db_names = {s.domain_name for s in db_sandboxes if s.domain_name}
    expected = {s.domain_name for s in db_sandboxes if s.domain_name and s.state in {"RUNNING", "STOPPED", "CREATING"}}
    missing = sorted(expected - names)
    orphans = sorted(
        (names
        | {
            str(name)
            for name in (report.get("orphan_domains") or [])
            if str(name) and str(name) not in INTERNAL_DOMAIN_SANDBOX_IDS
        }) - db_names
    )
    missing_candidates = [sandbox for sandbox in db_sandboxes
                          if sandbox.domain_name in missing and sandbox.state in {"RUNNING", "STOPPED"}]
    deferred = []
    for sandbox in missing_candidates:
        recent_action = session.scalar(select(Job.id).where(
            Job.project_id == sandbox.project_id,
            Job.type.in_(("sandbox.create", "sandbox.start", "sandbox.stop", "sandbox.reset", "sandbox.delete")),
            Job.payload["sandbox_id"].as_integer() == sandbox.id,
            or_(Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")), Job.finished_at >= observed_since),
        ).limit(1))
        if recent_action or sandbox.updated_at >= observed_since:
            deferred.append(sandbox.id)
        else:
            sandbox.state = "ERROR"
            sandbox.cleanup_status = "PENDING"
            detail = dict(sandbox.detail or {})
            detail["reconcile"] = "域在节点上不存在"
            sandbox.detail = detail
    pending_cleanup = [
        {"sandbox_id": sandbox.id, "project_id": sandbox.project_id, "domain": sandbox.domain_name,
         "domain_present": sandbox.domain_name in names, "cleanup_status": sandbox.cleanup_status,
         "manual_recovery": bool((sandbox.detail or {}).get("creation_recovery_job_id"))}
        for sandbox in db_sandboxes
        if sandbox.state == "DELETING" or (sandbox.state == "ERROR" and
            (sandbox.cleanup_status in {"PENDING", "FAILED"} or (sandbox.detail or {}).get("creation_recovery_job_id")))
    ]
    repaired = []
    for sandbox in session.scalars(select(Sandbox).where(
        Sandbox.node_id == node.id, Sandbox.cleanup_status == "DONE", Sandbox.state != "DELETED"
    ).with_for_update()):
        if sandbox.domain_name not in actual_names:
            sandbox.state = "DELETED"
            sandbox.ip_address = ""
            repaired.append(sandbox.id)
    session.commit()
    return {
        "node_id": node.id,
        "orphans": orphans,
        "missing": missing,
        "deferred_sandboxes": deferred,
        "pending_cleanup": pending_cleanup,
        "repaired_deleted": repaired,
        "agent_missing": report.get("missing") or [],
        "orphan_overlays": report.get("orphan_overlays") or [],
        "orphan_networks": report.get("orphan_networks") or [],
    }


def _sandbox_has_active_work(session: Session, sandbox_id: int) -> bool:
    """活动部署/编排中的沙箱不得被 TTL 回收静默删除。"""
    job_ids: set[int] = set()
    runs = session.scalars(select(DeploymentRun).where(
        DeploymentRun.sandbox_id == sandbox_id, DeploymentRun.state.in_(("QUEUED", "RUNNING")))).all()
    for run in runs:
        if run.job_id:
            job_ids.add(run.job_id)
    attempts = session.scalars(select(ValidationAttempt).where(ValidationAttempt.sandbox_id == sandbox_id)).all()
    for attempt in attempts:
        task = session.get(ValidationTask, attempt.task_id)
        if task is not None and attempt.revision == task.revision:
            for job_id in (attempt.sandbox_job_id, attempt.deployment_job_id):
                if job_id:
                    job_ids.add(job_id)
    if not job_ids:
        return False
    active = session.scalar(select(func.count()).select_from(Job).where(
        Job.id.in_(job_ids), Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"))))
    return bool(active)


def _sandbox_pending_acceptance(session: Session, sandbox_id: int) -> bool:
    """已部署成功但尚未业务签验（且非诊断）期间，自动续期避免长验收被 TTL 回收。"""
    run = session.scalar(select(DeploymentRun).where(
        DeploymentRun.sandbox_id == sandbox_id).order_by(DeploymentRun.id.desc()).limit(1))
    if run is None or run.state not in {"SUCCEEDED", "CHECKS_FAILED"}:
        return False
    if run.acceptance_signed_at is not None or bool((run.result or {}).get("diagnostic_mode")):
        return False
    return True


def reap_expired(session: Session) -> dict[str, Any]:
    # Both scheduled and operator-triggered cleanup call this entry point.
    if not session.scalar(select(func.pg_try_advisory_xact_lock(REAP_LOCK_KEY))):
        return {"processed": 0, "results": [], "busy": True}
    now = utcnow()
    # 1) 长安装/部署活动期间与长验收未签验期间不静默回收，并自动续期；2) 显式授权续期由 API 延长 expires_at。
    renewed: list[dict[str, Any]] = []
    for sandbox in session.scalars(select(Sandbox).where(
            Sandbox.state == "RUNNING", Sandbox.expires_at.is_not(None),
            Sandbox.expires_at < now + dt.timedelta(minutes=10))).all():
        active_work = _sandbox_has_active_work(session, sandbox.id)
        pending_acceptance = (not active_work) and _sandbox_pending_acceptance(session, sandbox.id)
        if not active_work and not pending_acceptance:
            continue
        if active_work and sandbox.expires_at < now + dt.timedelta(minutes=30):
            sandbox.expires_at = now + dt.timedelta(hours=1)
            sandbox.detail = {**(sandbox.detail or {}), "ttl_auto_extend": {"reason": "active_work", "at": now.isoformat()}}
            renewed.append({"sandbox_id": sandbox.id, "reason": "active_work", "expires_at": sandbox.expires_at.isoformat()})
        elif pending_acceptance:
            sandbox.expires_at = now + dt.timedelta(hours=24)
            sandbox.detail = {**(sandbox.detail or {}), "ttl_auto_extend": {"reason": "pending_acceptance", "at": now.isoformat()}}
            renewed.append({"sandbox_id": sandbox.id, "reason": "pending_acceptance", "expires_at": sandbox.expires_at.isoformat()})
    if renewed:
        session.commit()
    expired = session.scalars(
        select(Sandbox).where(
            or_(
                Sandbox.state.in_(("RUNNING", "STOPPED")),
                and_(Sandbox.state == "ERROR", Sandbox.detail["creation_recovery_job_id"].as_string().is_not(None)),
            ),
            Sandbox.expires_at.is_not(None),
            Sandbox.expires_at < now,
        )
    ).all()
    failed_cleanup = session.scalars(
        select(Sandbox).where(Sandbox.cleanup_status.in_(("PENDING", "FAILED")), Sandbox.state == "ERROR")
    ).all()
    targets = {s.id for s in expired} | {s.id for s in failed_cleanup}
    results = []
    for sandbox_id in targets:
        try:
            delete_sandbox(sandbox_id)
            results.append({"sandbox_id": sandbox_id, "result": "DELETED"})
        except Exception as exc:
            results.append({"sandbox_id": sandbox_id, "result": "FAILED", "error": str(exc)})
    reap_preview_relays()
    purge_expired_read_tickets()
    payload: dict[str, Any] = {"processed": len(targets), "results": results}
    if renewed:
        payload["renewed"] = renewed
    return payload


def sandbox_to_dict(sandbox: Sandbox) -> dict[str, Any]:
    return {
        "id": sandbox.id,
        "name": sandbox.name,
        "state": sandbox.state,
        "repro_status": sandbox.repro_status,
        "backend": sandbox.backend,
        "domain_name": sandbox.domain_name,
        "domain_uuid": sandbox.domain_uuid,
        "node_id": sandbox.node_id,
        "template_id": sandbox.template_id,
        "plan_id": sandbox.plan_id,
        "ip_address": sandbox.ip_address,
        "ssh_port": sandbox.ssh_port,
        "ssh_user": sandbox.ssh_user,
        "os_description": sandbox.os_description,
        "cpu_config": sandbox.cpu_config,
        "resources": sandbox.resources,
        "network_config": sandbox.network_config,
        "detail": sandbox.detail,
        "environment_config": (sandbox.detail or {}).get("environment_config") or {},
        "cleanup_status": sandbox.cleanup_status,
        "expires_at": sandbox.expires_at.isoformat() if sandbox.expires_at else None,
        "created_at": sandbox.created_at.isoformat() if sandbox.created_at else None,
    }
