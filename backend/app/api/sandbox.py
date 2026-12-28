"""沙箱、镜像、模板、文件、终端、预览 API（P4）。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import posixpath
import re
import shlex
import uuid
from collections.abc import Callable
from contextlib import suppress
from threading import Event
from urllib.parse import quote
from typing import Any

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, case, func, or_, select
from anyio import CancelScope
from starlette.concurrency import run_in_threadpool

from app.access_tickets import consume_read_ticket
from app.audit import record_audit
from app.compatibility.cpu import normalize_arch
from app.config import get_settings
from app.db import SessionLocal
from app.deps import CurrentUser, DbSession, ensure_project_access, require_admin
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    Artifact,
    ExecutionNode,
    Job,
    OSImage,
    PreviewSession,
    ReproductionPlan,
    Sandbox,
    SandboxOperation,
    SandboxTemplate,
    TerminalSession,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.sandbox.agent_client import HostAgentClient
from app.sandbox.guest import GUEST_TEXT_LIMIT, check_guest_path, guest_directory_breadcrumbs
from app.sandbox.image_probe import supports_image_probe
from app.sandbox.offline_packages import OfflinePackageProfile, bind_offline_packages
from app.sandbox.provisioning import SystemProfile
from app.sandbox.service import (
    _ssh_connector,  # noqa: PLC2701 - 复用同一连接策略
    allocate_preview_relay_port,
    allocate_relay_port,
    finish_preview_relay,
    require_sandbox_open,
    sandbox_to_dict,
    snapshot_sandbox,
)
from app.security import decode_access_token, new_token, open_secret, seal_secret, token_hash
from app.storage.local import storage
from app.validation import lock_attempt

router = APIRouter(tags=["sandbox"])
TERMINAL_OUTPUT_CHUNK_BYTES = 16 * 1024
TERMINAL_OUTPUT_BYTES_PER_SECOND = 1024 * 1024


class ImageCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    arch: str = Field(pattern=r"^(x86_64|aarch64|loongarch64|sw64|mips64|ppc64le|s390x)$")
    os_version: str = ""
    source: str = ""
    license: str = ""
    path: str = Field(min_length=1, description="Host Agent 节点上的镜像路径")
    format: str = "qcow2"
    sha256: str = ""
    boot_mode: str = "bios"
    machine: str = ""
    firmware: str = ""
    init_method: str = "cloud-init"
    backend: str = Field(default="kvm", pattern=r"^(kvm|tcg)$")


class ImageVerify(BaseModel):
    """镜像实测确认：把节点上真实启动/SSH/采集的证据引用一并入库，便于后续追溯。"""

    evidence_ref: str = Field(default="", max_length=500)
    note: str = Field(default="", max_length=500)
    checks: dict[str, Any] = Field(default_factory=dict)


class ImageProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: int = Field(gt=0)


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    os_image_id: int
    backend: str = Field(default="kvm", pattern=r"^(kvm|tcg)$")
    vcpu: int = Field(default=2, ge=1, le=64)
    memory_mb: int = Field(default=2048, ge=512, le=262144)
    disk_gb: int = Field(default=20, ge=5, le=2048)
    cpu_model: str = ""
    cpu_features: dict[str, Any] = Field(default_factory=dict)
    network: dict[str, Any] = Field(default_factory=dict)
    init: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("init")
    @classmethod
    def validate_profiles(cls, value):
        config = dict(value)
        if "system_profile" in config:
            profile = SystemProfile.model_validate(config["system_profile"])
            config["system_profile"] = profile.model_dump(exclude_none=True)
        if "offline_packages" in config:
            if config.get("packages"):
                raise ValueError("离线依赖清单与旧版软件源包名不能同时配置")
            profile = OfflinePackageProfile.model_validate(config["offline_packages"])
            config["offline_packages"] = profile.model_dump(exclude_none=True)
        return config


class SandboxCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    template_id: int
    plan_id: int | None = None
    ttl_hours: int = Field(default=24, ge=1, le=720)
    validation_attempt_id: int | None = None


class SandboxExtend(BaseModel):
    ttl_hours: int = Field(ge=1, le=720)


class FileWrite(BaseModel):
    path: str
    content: str = Field(max_length=GUEST_TEXT_LIMIT)
    expected_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class GuestArtifactCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: int = Field(gt=0)
    path: str = Field(min_length=1, max_length=512)
    overwrite: bool = False


class GuestFileResponse(StreamingResponse):
    def __init__(self, *args, cleanup, **kwargs):
        super().__init__(*args, **kwargs)
        self.cleanup = cleanup

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(self.cleanup)

class PreviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port: int = Field(ge=1, le=65535)
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)


# --- 镜像 ------------------------------------------------------------------
@router.get("/projects/{project_id}/os-images")
def list_images(project_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    rows = session.scalars(
        select(OSImage).where((OSImage.project_id == project_id) | (OSImage.project_id.is_(None)))
    ).all()
    return [image_to_dict(r) for r in rows]


def image_to_dict(image: OSImage) -> dict:
    return {
        "id": image.id,
        "name": image.name,
        "arch": image.arch,
        "os_version": image.os_version,
        "source": image.source,
        "license": image.license,
        "path": image.path,
        "format": image.format,
        "sha256": image.sha256,
        "boot_mode": image.boot_mode,
        "machine": image.machine,
        "firmware": image.firmware,
        "init_method": image.init_method,
        "backend": image.backend,
        "verified": image.verified,
        "verification": image.verification,
    }


@router.post("/projects/{project_id}/os-images", status_code=201)
def create_image(project_id: int, payload: ImageCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    # 导入阶段拒绝非文件名路径：禁止绝对路径、目录穿越、URL 与符号链接式引用；
    # backing chain / 符号链接由 Host Agent 在创建时用 qemu-img 元数据再次校验。
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", payload.path):
        raise ApiError(
            "INVALID_IMAGE_PATH",
            "镜像路径必须是镜像目录下的文件名（禁止路径分隔符、..、URL 或绝对路径）",
            status_code=400,
        )
    image = OSImage(
        project_id=project_id,
        name=payload.name,
        arch=payload.arch,
        os_version=payload.os_version,
        source=payload.source,
        license=payload.license,
        path=payload.path,
        format=payload.format,
        sha256=payload.sha256,
        boot_mode=payload.boot_mode,
        machine=payload.machine,
        firmware=payload.firmware,
        init_method=payload.init_method,
        backend=payload.backend,
        verified=False,
        verification={"note": "登记后必须在节点上实测（启动/SSH/采集）才能标记 verified"},
    )
    session.add(image)
    session.flush()
    record_audit(session, action="os_image.create", user=user, project_id=project_id, object_type="os_image", object_id=image.id)
    session.commit()
    return image_to_dict(image)


@router.post("/projects/{project_id}/os-images/{image_id}/verify")
def verify_image(
    project_id: int,
    image_id: int,
    user: CurrentUser,
    session: DbSession,
    payload: ImageVerify | None = None,
) -> dict:
    """由实测结果标记镜像可用：必须提供节点返回的实测证据摘要。"""
    ensure_project_access(session, user, project_id, "engineer")
    image = session.get(OSImage, image_id, with_for_update=True)
    if image is None or image.project_id not in (None, project_id):
        raise ApiError("NOT_FOUND", "镜像不存在", status_code=404)
    if image.project_id != project_id and user.role != "admin":
        raise ApiError("FORBIDDEN", "仅管理员可确认公共镜像", status_code=403)
    if not (image.source.strip() and image.license.strip() and re.fullmatch(r"[a-f0-9]{64}", image.sha256)):
        raise ApiError("IMAGE_METADATA_REQUIRED", "验证前须登记来源、许可和 SHA-256", status_code=409)
    if payload is None or not payload.evidence_ref.strip() or not all(
        payload.checks.get(k) is True for k in ("boot", "ssh", "collector")
    ):
        raise ApiError("IMAGE_EVIDENCE_REQUIRED", "需提供启动、SSH、采集实测结果与证据路径", status_code=422)
    body = {"verified": True}
    if (image.verification or {}).get("method") in {"agent_boot", "invalidated_agent_boot"}:
        raise ApiError("SYSTEM_EVIDENCE_FIXED", "镜像已有系统实测记录，请使用执行节点重新实测", status_code=409)
    image.verified = True
    evidence = payload
    image.verification = {
        "method": "legacy_manual",
        "note": "人工确认：已在执行节点完成启动、SSH、采集器实测",
        **body,
        "evidence_ref": evidence.evidence_ref,
        "checks": evidence.checks,
        "detail": evidence.note,
        "verified_by": user.username,
        "verified_at": utcnow().isoformat(),
    }
    record_audit(session, action="os_image.verify", user=user, project_id=project_id, object_type="os_image", object_id=image.id)
    session.commit()
    return image_to_dict(image)


@router.post("/projects/{project_id}/os-images/{image_id}/probe", status_code=202)
def probe_image_endpoint(project_id: int, image_id: int, body: ImageProbeRequest, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    require_admin(user)
    image = session.get(OSImage, image_id, with_for_update=True)
    node = session.get(ExecutionNode, body.node_id)
    if image is None or image.project_id not in (None, project_id) or node is None:
        raise ApiError("NOT_FOUND", "镜像或节点不存在", status_code=404)
    if not image.source.strip() or not image.license.strip() or not re.fullmatch(r"[a-f0-9]{64}", image.sha256):
        raise ApiError("IMAGE_METADATA_REQUIRED", "验证前须登记来源、许可和 SHA-256", status_code=409)
    if not supports_image_probe(node, image):
        raise ApiError("IMAGE_PROBE_UNAVAILABLE", "请选择已同步并在线的同架构 KVM 节点，或获准且已隔离的 ARM64 TCG 节点", status_code=409)
    prior = session.scalar(select(Job).where(
        Job.project_id == project_id, Job.type == "image.validate",
        Job.payload["image_id"].as_integer() == image_id,
        Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
    ).order_by(Job.id.desc()).limit(1))
    if prior:
        if prior.payload.get("node_id") != body.node_id:
            raise ApiError("IMAGE_PROBE_ACTIVE", "同一镜像已有其他节点实测任务", status_code=409)
        return {"job_id": prior.id, "duplicate": True}
    job, _ = enqueue(session, project_id=project_id, type="image.validate",
                     payload={"image_id": image_id, "node_id": body.node_id}, created_by=user.id,
                     timeout_seconds=1800, max_attempts=1)
    session.commit()
    return {"job_id": job.id, "duplicate": False}


# --- 模板 ------------------------------------------------------------------
@router.get("/projects/{project_id}/sandbox-templates")
def list_templates(project_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    rows = session.scalars(select(SandboxTemplate).where(SandboxTemplate.project_id == project_id)).all()
    return [template_to_dict(r) for r in rows]


def template_to_dict(template: SandboxTemplate) -> dict:
    return {
        "id": template.id,
        "name": template.name,
        "version": template.version,
        "os_image_id": template.os_image_id,
        "backend": template.backend,
        "vcpu": template.vcpu,
        "memory_mb": template.memory_mb,
        "disk_gb": template.disk_gb,
        "cpu_model": template.cpu_model,
        "cpu_features": template.cpu_features,
        "network": template.network,
        "init": template.init,
        "tags": template.tags,
    }


@router.post("/projects/{project_id}/sandbox-templates", status_code=201)
def create_template(project_id: int, payload: TemplateCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    image = session.get(OSImage, payload.os_image_id)
    if image is None or image.project_id not in (None, project_id):
        raise ApiError("NOT_FOUND", "镜像不存在", status_code=404)
    if payload.init.get("offline_packages"):
        if payload.backend != "kvm":
            raise ApiError("OFFLINE_BACKEND_UNSUPPORTED", "该离线依赖配置需要 KVM", status_code=409)
        bind_offline_packages(session, project_id, image, OfflinePackageProfile.model_validate(payload.init["offline_packages"]))
    template = SandboxTemplate(
        project_id=project_id,
        name=payload.name,
        os_image_id=payload.os_image_id,
        backend=payload.backend,
        vcpu=payload.vcpu,
        memory_mb=payload.memory_mb,
        disk_gb=payload.disk_gb,
        cpu_model=payload.cpu_model,
        cpu_features=payload.cpu_features,
        network=payload.network,
        init=payload.init,
        tags=payload.tags,
    )
    session.add(template)
    session.flush()
    record_audit(session, action="sandbox_template.create", user=user, project_id=project_id, object_type="sandbox_template", object_id=template.id)
    session.commit()
    return template_to_dict(template)


@router.post("/projects/{project_id}/sandbox-templates/{template_id}/duplicate", status_code=201)
def duplicate_template(
    project_id: int,
    template_id: int,
    user: CurrentUser,
    session: DbSession,
    name: str = Query(default="", max_length=160),
) -> dict:
    """环境模板版本化：复制现有模板并递增 version，用于保留历史配置（旧沙箱仍指向旧版本）。"""
    ensure_project_access(session, user, project_id, "engineer")
    source = session.get(SandboxTemplate, template_id)
    if source is None or source.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱模板不存在", status_code=404)
    version = int(source.version or 1) + 1
    clone = SandboxTemplate(
        project_id=project_id,
        name=(name or f"{source.name}-v{version}")[:160],
        version=version,
        os_image_id=source.os_image_id,
        backend=source.backend,
        vcpu=source.vcpu,
        memory_mb=source.memory_mb,
        disk_gb=source.disk_gb,
        cpu_model=source.cpu_model,
        cpu_features=dict(source.cpu_features or {}),
        network=dict(source.network or {}),
        init=dict(source.init or {}),
        tags=list(source.tags or []),
    )
    session.add(clone)
    session.flush()
    record_audit(
        session,
        action="sandbox_template.duplicate",
        user=user,
        project_id=project_id,
        object_type="sandbox_template",
        object_id=clone.id,
        detail={"source_id": source.id, "version": version},
    )
    session.commit()
    return template_to_dict(clone)


# --- 沙箱 ------------------------------------------------------------------
@router.get("/projects/{project_id}/sandboxes")
def list_sandboxes(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str = Query(default="", max_length=160),
    state: str = Query(default="", max_length=32),
    backend: str = Query(default="", pattern=r"^(kvm|tcg)?$"),
    summary: bool = False,
) -> dict:
    ensure_project_access(session, user, project_id)
    filters = [Sandbox.project_id == project_id]
    if state:
        filters.append(Sandbox.state == state.upper())
    if backend:
        filters.append(Sandbox.backend == backend)
    query = q.strip()
    if query:
        matches = [Sandbox.name.icontains(query, autoescape=True)]
        number = query.removeprefix("#")
        if re.fullmatch(r"[0-9]{1,10}", number) and 0 < int(number) <= 2**31 - 1:
            matches.append(Sandbox.id == int(number))
        filters.append(or_(*matches))
    total = session.scalar(select(func.count(Sandbox.id)).where(*filters)) or 0
    offset = (page - 1) * page_size
    if summary:
        stmt = (
            select(Sandbox.id, Sandbox.name, Sandbox.state, Sandbox.repro_status, Sandbox.backend, Sandbox.plan_id,
                   Sandbox.os_description, Sandbox.resources, Sandbox.cleanup_status, Sandbox.expires_at,
                   OSImage.arch.label("image_arch"), OSImage.name.label("image_name"),
                   ValidationTask.id.label("validation_task_id"),
                   case((ValidationTask.id.is_not(None), ValidationAttempt.id)).label("validation_attempt_id"))
            .select_from(Sandbox)
            .outerjoin(SandboxTemplate, SandboxTemplate.id == Sandbox.template_id)
            .outerjoin(OSImage, OSImage.id == SandboxTemplate.os_image_id)
            .outerjoin(ValidationAttempt, ValidationAttempt.sandbox_id == Sandbox.id)
            .outerjoin(ValidationTask, and_(ValidationTask.id == ValidationAttempt.task_id, ValidationTask.project_id == project_id))
        )
        items = [dict(row) for row in session.execute(stmt.where(*filters).order_by(Sandbox.id.desc()).offset(offset).limit(page_size)).mappings()]
    else:
        rows = session.scalars(select(Sandbox).where(*filters).order_by(Sandbox.id.desc()).offset(offset).limit(page_size))
        items = [sandbox_to_dict(sandbox) for sandbox in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def create_sandbox_record(
    session: DbSession, project_id: int, payload: SandboxCreate, user: User, attempt: ValidationAttempt | None
) -> Sandbox:
    """校验并创建 Sandbox 行（不排队任务）。供沙箱 API 与 V3 编排器复用同一准入门禁。"""
    template = session.get(SandboxTemplate, payload.template_id)
    if template is None or template.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱模板不存在", status_code=404)
    if template.backend == "tcg" and user.role != "admin":
        raise ApiError("TCG_ADMIN_REQUIRED", "隔离实验仅开放给管理员", status_code=403)
    image = session.get(OSImage, template.os_image_id)
    if image is None:
        raise ApiError("NO_IMAGE", "沙箱模板未关联系统镜像", status_code=409)
    proof = image.verification or {}
    if attempt and (proof.get("method") != "agent_boot" or proof.get("actual_sha256") != image.sha256 or not proof.get("node_id")):
        raise ApiError("IMAGE_PROBE_REQUIRED", "当前验证需要先对镜像运行系统实测任务", status_code=409)
    if not image.verified:
        # 快速失败：不要让用户等到 Job 内部才失败
        raise ApiError(
            "IMAGE_NOT_VERIFIED",
            "系统镜像尚未在本平台实测验证，禁止用于沙箱；请先在执行节点完成启动/SSH/采集实测并标记验证",
            status_code=409,
        )
    plan = None
    if payload.plan_id is not None:
        plan = session.get(ReproductionPlan, payload.plan_id)
        if plan is None or plan.project_id != project_id:
            raise ApiError("NOT_FOUND", "复现计划不存在", status_code=404)
        if plan.state != "CONFIRMED":
            raise ApiError("PLAN_NOT_CONFIRMED", "复现计划未确认，不能创建沙箱", status_code=409)
        if plan.plan.get("selected_template_id") is not None and plan.plan["selected_template_id"] != template.id:
            raise ApiError("PLAN_TEMPLATE_MISMATCH", "当前计划固定了环境模板，请使用该模板创建沙箱", status_code=409)
        if ((plan.plan.get("image") or {}).get("match") or {}).get("grade") == "MISMATCH":
            raise ApiError("PLAN_IMAGE_OS_MISMATCH", "镜像实测操作系统与目标不匹配，请准备目标系统镜像并重新规划", status_code=409)
        if plan.os_image_id and plan.os_image_id != image.id:
            raise ApiError("PLAN_IMAGE_MISMATCH", "镜像与已确认计划不符", status_code=409)
        if plan.plan.get("backend") and plan.plan["backend"] != template.backend:
            raise ApiError("PLAN_BACKEND_MISMATCH", "后端与已确认计划不符", status_code=409)
        target_arch = normalize_arch(str((plan.plan or {}).get("target_arch") or ""))
        if target_arch and normalize_arch(image.arch) != target_arch:
            raise ApiError(
                "ARCH_MISMATCH",
                f"复现计划目标架构 {target_arch} 与镜像架构 {image.arch} 不一致，禁止用其他架构镜像冒充目标环境",
                status_code=409,
                details={"target_arch": target_arch, "image_arch": image.arch},
            )
    cpu_config = {
        "model": template.cpu_model,
        "features": (template.cpu_features or {}).get("features", []),
        "arch": str((template.cpu_features or {}).get("arch", "")),
        **(plan.plan.get("cpu", {}) if plan and plan.plan else {}),
    }
    template_network = dict(template.network or {})
    network_config = {
        "mode": str(template_network.get("mode") or "isolated"),
        "allowlist": template_network.get("allowlist") or template_network.get("egress") or [],
    }
    sandbox = Sandbox(
        project_id=project_id,
        name=payload.name,
        template_id=template.id,
        plan_id=plan.id if plan else None,
        backend=template.backend,
        state="CREATING",
        repro_status="UNVERIFIED",
        cpu_config=cpu_config,
        resources={"vcpu": template.vcpu, "memory_mb": template.memory_mb, "disk_gb": template.disk_gb},
        network_config=network_config,
        detail={"image_probe": proof} if attempt else {},
        expires_at=utcnow() + __import__("datetime").timedelta(hours=payload.ttl_hours),
        created_by=user.id,
        ssh_user="vvp",
        ssh_port=allocate_relay_port(session),
    )
    session.add(sandbox)
    session.flush()
    return sandbox


@router.post("/projects/{project_id}/sandboxes", status_code=202)
def create_sandbox_endpoint(
    project_id: int, payload: SandboxCreate, user: CurrentUser, session: DbSession
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id, "engineer")
    attempt = lock_attempt(session, project_id, payload.validation_attempt_id, parent=("plan_id", payload.plan_id))
    if attempt and attempt.sandbox_id:
        existing = session.get(Sandbox, attempt.sandbox_id)
        if existing.template_id != payload.template_id:
            raise ApiError("ATTEMPT_BINDING_MISMATCH", "当前尝试已经绑定沙箱模板", status_code=409)
        return {"sandbox": sandbox_to_dict(existing), "job_id": attempt.sandbox_job_id, "duplicate": True}
    sandbox = create_sandbox_record(session, project_id, payload, user, attempt)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.create",
        payload={"sandbox_id": sandbox.id},
        created_by=user.id,
        idempotency_key=f"sandbox.create:{sandbox.id}",
        timeout_seconds=2400,
    )
    record_audit(session, action="sandbox.create", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox.id, detail={"job_id": job.id})
    if attempt:
        attempt.sandbox_id = sandbox.id
        attempt.sandbox_job_id = job.id
    session.commit()
    return {"sandbox": sandbox_to_dict(sandbox), "job_id": job.id, "duplicate": not created}


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}")
def get_sandbox(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    sandbox = session.get(Sandbox, sandbox_id)
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    operations = session.scalars(
        select(SandboxOperation).where(SandboxOperation.sandbox_id == sandbox_id).order_by(SandboxOperation.id.desc()).limit(20)
    ).all()
    data = sandbox_to_dict(sandbox)
    data["operations"] = [
        {
            "operation_id": op.operation_id,
            "op_type": op.op_type,
            "state": op.state,
            "params": op.params,
            "result": op.result,
            "error": op.error,
            "started_at": op.started_at.isoformat() if op.started_at else None,
            "finished_at": op.finished_at.isoformat() if op.finished_at else None,
        }
        for op in operations
    ]
    return data


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/start", status_code=202)
def start_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    return _queue_lifecycle_action(session, project_id, sandbox_id, user, "sandbox.start", 900)


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/stop", status_code=202)
def stop_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    return _queue_lifecycle_action(session, project_id, sandbox_id, user, "sandbox.stop", 300)


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/extend")
def extend_sandbox_endpoint(project_id: int, sandbox_id: int, payload: SandboxExtend, user: CurrentUser, session: DbSession) -> dict:
    """显式授权续期：从当前到期时间与现在较晚者起延长，不改变已运行 Guest 或部署现场。"""
    ensure_project_access(session, user, project_id, "engineer")
    sandbox = session.scalar(select(Sandbox).where(Sandbox.id == sandbox_id, Sandbox.project_id == project_id).with_for_update())
    if sandbox is None:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    if sandbox.state not in {"RUNNING", "STOPPED"}:
        raise ApiError("SANDBOX_STATE", f"沙箱状态 {sandbox.state} 不支持续期", status_code=409)
    now = utcnow()
    base = max(now, sandbox.expires_at or now)
    sandbox.expires_at = base + __import__("datetime").timedelta(hours=payload.ttl_hours)
    sandbox.detail = {**(sandbox.detail or {}), "ttl_last_extend": {"by": user.username, "hours": payload.ttl_hours, "at": now.isoformat()}}
    record_audit(session, action="sandbox.extend", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox.id,
                 detail={"ttl_hours": payload.ttl_hours, "expires_at": sandbox.expires_at.isoformat()})
    session.commit()
    return sandbox_to_dict(sandbox)


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/reset", status_code=202)
def reset_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    return _queue_lifecycle_action(session, project_id, sandbox_id, user, "sandbox.reset", 600)


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/egress/revoke")
def revoke_sandbox_egress(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    sandbox = session.scalar(select(Sandbox).where(Sandbox.project_id == project_id, Sandbox.id == sandbox_id).with_for_update())
    if sandbox is None:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    require_sandbox_open(sandbox)
    if sandbox.backend != "kvm" or sandbox.state not in {"RUNNING", "STOPPED"}:
        raise ApiError("INVALID_STATE", "撤销出站放行需要已创建的 KVM 沙箱", status_code=409)
    if active := _active_lifecycle_job(session, project_id, sandbox_id):
        raise ApiError("SANDBOX_OPERATION_ACTIVE", "请等待当前沙箱操作结束后重试", status_code=409,
                       details={"job_id": active.id})
    node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
    if node is None or not sandbox.domain_name:
        raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
    identity = f"sbx-{sandbox.id}"
    receipt = HostAgentClient(node).revoke_domain_egress(sandbox.domain_name, identity)
    if receipt.get("mode") != "isolated" or receipt.get("sandbox_id") != identity or receipt.get("name") != sandbox.domain_name:
        raise ApiError("ISOLATION_UNCONFIRMED", "执行节点未确认该沙箱已应用默认隔离", status_code=502)
    current = dict(sandbox.network_config or {})
    new = {**current, "mode": "isolated", "allowlist": []}
    new.pop("egress", None)
    if current != new:
        sandbox.network_config = new
        record_audit(session, action="sandbox.egress_revoke", user=user, project_id=project_id,
                     object_type="sandbox", object_id=sandbox_id, detail={"previous": current, "mode": "isolated"})
    session.commit()
    return {"network_config": new}


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/snapshots")
def snapshot_endpoint(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, payload: dict[str, Any]
) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    _get_sandbox(session, project_id, sandbox_id)
    name = str(payload.get("name") or f"snap-{uuid.uuid4().hex[:8]}")
    result = snapshot_sandbox(sandbox_id, name)
    return {"snapshot": name, "agent": result}


@router.delete("/projects/{project_id}/sandboxes/{sandbox_id}", status_code=202)
def delete_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    return _queue_lifecycle_action(session, project_id, sandbox_id, user, "sandbox.delete", 600)


def _active_lifecycle_job(session, project_id: int, sandbox_id: int) -> Job | None:
    return session.scalar(select(Job).where(
        Job.project_id == project_id,
        Job.type.in_(("sandbox.create", "sandbox.start", "sandbox.stop", "sandbox.reset", "sandbox.delete")),
        Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")),
        Job.payload["sandbox_id"].as_integer() == sandbox_id,
    ).order_by(Job.id).limit(1))


def _queue_lifecycle_action(session, project_id: int, sandbox_id: int, user: User, action: str, timeout: int) -> dict:
    # Serialize admission for this sandbox. A completed cycle may legitimately return to the same state.
    sandbox = session.scalar(select(Sandbox).where(Sandbox.project_id == project_id, Sandbox.id == sandbox_id).with_for_update())
    if sandbox is None:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    active = _active_lifecycle_job(session, project_id, sandbox_id)
    if active:
        if active.type == action:
            return {"job_id": active.id, "duplicate": True}
        raise ApiError("SANDBOX_OPERATION_ACTIVE", "请等待当前沙箱操作结束后重试", status_code=409,
                       details={"job_id": active.id})
    if action != "sandbox.delete":
        require_sandbox_open(sandbox)
    job, _ = enqueue(
        session,
        project_id=project_id,
        type=action,
        payload={"sandbox_id": sandbox_id},
        created_by=user.id,
        timeout_seconds=timeout,
    )
    record_audit(session, action=action, user=user, project_id=project_id, object_type="sandbox", object_id=sandbox_id)
    session.commit()
    return {"job_id": job.id, "duplicate": False}


def _get_sandbox(session, project_id: int, sandbox_id: int) -> Sandbox:
    sandbox = session.get(Sandbox, sandbox_id)
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    return sandbox


# --- 文件 ------------------------------------------------------------------
@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files")
def list_files(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, path: str = Query(default="/home/vvp")
) -> dict:
    ensure_project_access(session, user, project_id)
    _get_sandbox(session, project_id, sandbox_id)
    path = check_guest_path(path)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        entries = connector.listdir(path)
    except FileNotFoundError as exc:
        raise ApiError("NOT_FOUND", "Guest 目录不存在", status_code=404) from exc
    except PermissionError as exc:
        raise ApiError("FORBIDDEN_PATH", "Guest 账号无权读取该目录", status_code=403) from exc
    finally:
        connector.close()
    return {"path": path, "breadcrumbs": guest_directory_breadcrumbs(path), "entries": entries}


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files/content")
def read_file(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, path: str = Query(...)
) -> dict:
    ensure_project_access(session, user, project_id)
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    path = check_guest_path(path)
    connector = _ssh_connector(session, sandbox)
    try:
        content = connector.read_text(path)
    except FileNotFoundError as exc:
        raise ApiError("NOT_FOUND", "Guest 文件不存在", status_code=404) from exc
    except PermissionError as exc:
        raise ApiError("FORBIDDEN_PATH", "Guest 账号无权读取该文件", status_code=403) from exc
    finally:
        connector.close()
    return {"path": path, "content": content, "sha256": hashlib.sha256(content.encode()).hexdigest()}


@router.put("/projects/{project_id}/sandboxes/{sandbox_id}/files/content")
def write_file(project_id: int, sandbox_id: int, payload: FileWrite, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    path = check_guest_path(payload.path)
    sandbox = _reserve_file_transfer(session, project_id, sandbox_id)
    require_sandbox_open(sandbox)
    connector = _ssh_connector(session, sandbox)
    try:
        receipt = connector.write_text(path, payload.content, payload.expected_sha256)
    except FileNotFoundError as exc:
        raise ApiError("NOT_FOUND", "Guest 目录或文件不存在", status_code=404) from exc
    except PermissionError as exc:
        raise ApiError("FORBIDDEN_PATH", "Guest 账号无权保存该文件或保留其权限", status_code=403) from exc
    finally:
        connector.close()
    record_audit(session, action="sandbox.file_write", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox_id, detail={"path": path})
    session.commit()
    return {"path": path, **receipt}


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/files/upload")
async def upload_file(
    project_id: int,
    sandbox_id: int,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    file: UploadFile = File(...),
    path: str = Form(...),
) -> dict:
    return await _transfer_until_disconnect(request, _upload_file, project_id, sandbox_id, user, session, file, path)


async def _transfer_until_disconnect(request: Request, transfer: Callable[..., dict], *args: Any) -> dict:
    disconnected = Event()

    async def watch_disconnect() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            continue
        disconnected.set()

    def checkpoint() -> None:
        if disconnected.is_set():
            raise ApiError("GUEST_TRANSFER_CANCELLED", "客户端已取消 Guest 文件传输", status_code=409)

    watcher = asyncio.create_task(watch_disconnect())
    try:
        return await run_in_threadpool(transfer, *args, checkpoint)
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


def _upload_file(project_id: int, sandbox_id: int, user: User, session: DbSession, file: UploadFile, path: str,
                 checkpoint: Callable[[], None]) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    path = check_guest_path(path)
    target = _reserve_file_transfer(session, project_id, sandbox_id)
    size = file.size
    if size is None or size > get_settings().max_upload_bytes:
        raise ApiError("FILE_TOO_LARGE", "文件超过配置的上传上限", status_code=413)
    digest = hashlib.file_digest(file.file, "sha256").hexdigest()
    file.file.seek(0)
    connector = _ssh_connector(session, target)
    try:
        connector.publish_file(file.file, path, size, digest, overwrite=True, checkpoint=checkpoint)
    finally:
        connector.close()
    record_audit(session, action="sandbox.file_upload", user=user, project_id=project_id, object_type="sandbox",
                 object_id=sandbox_id, detail={"path": path, "size": size, "sha256": digest})
    session.commit()
    return {"path": path, "bytes": size, "sha256": digest}


def _reserve_file_transfer(session: DbSession, project_id: int, sandbox_id: int) -> Sandbox:
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "文件传输需要运行中的沙箱", status_code=409)
    if not session.scalar(select(func.pg_try_advisory_xact_lock(19031, sandbox_id))):
        raise ApiError("FILE_TRANSFER_ACTIVE", "同一沙箱已有文件写入任务，请稍后重试", status_code=409)
    return sandbox


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/files/from-artifact")
async def copy_artifact_to_guest(
    project_id: int, sandbox_id: int, request: Request, payload: GuestArtifactCopy, user: CurrentUser, session: DbSession,
) -> dict:
    return await _transfer_until_disconnect(request, _copy_artifact_to_guest, project_id, sandbox_id, payload, user, session)


def _copy_artifact_to_guest(
    project_id: int, sandbox_id: int, payload: GuestArtifactCopy, user: User, session: DbSession, checkpoint: Callable[[], None],
) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    path = check_guest_path(payload.path)
    sandbox = _reserve_file_transfer(session, project_id, sandbox_id)
    artifact = session.get(Artifact, payload.artifact_id)
    if not artifact or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    if artifact.size_bytes > get_settings().max_upload_bytes:
        raise ApiError("FILE_TOO_LARGE", "制品超过配置的单文件上限", status_code=413)
    source = storage.object_path(artifact.storage_path)
    if not source.is_file() or source.stat().st_size != artifact.size_bytes:
        raise ApiError("ARTIFACT_INVALID", "制品文件缺失或长度不一致", status_code=409)
    connector = _ssh_connector(session, sandbox)
    try:
        with source.open("rb") as handle:
            sha256 = connector.publish_file(handle, path, artifact.size_bytes, artifact.sha256,
                                            overwrite=payload.overwrite, checkpoint=checkpoint)
    finally:
        connector.close()
    record_audit(session, action="sandbox.artifact_copy", user=user, project_id=project_id, object_type="sandbox",
                 object_id=sandbox_id, detail={"path": path, "artifact_id": artifact.id, "sha256": sha256})
    session.commit()
    return {"path": path, "bytes": artifact.size_bytes, "sha256": sha256}


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files/download")
def download_file(
    project_id: int, sandbox_id: int, request: Request, user: CurrentUser, session: DbSession, path: str = Query(...)
):
    ensure_project_access(session, user, project_id)
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    path = check_guest_path(path)
    consume_read_ticket(request, session, user, "guest.download", project_id, sandbox_id, path)
    connector = _ssh_connector(session, sandbox)
    try:
        sftp, handle, size = connector.open_file_stream(path)
    except FileNotFoundError as exc:
        connector.close()
        raise ApiError("NOT_FOUND", "Guest 文件不存在", status_code=404) from exc
    except Exception:
        connector.close()
        raise

    def cleanup():
        try:
            handle.close()
            sftp.close()
        finally:
            connector.close()

    def stream(start, stop):
        # Keep both memory and outstanding SFTP requests bounded for large files.
        block_size = 512 * 1024
        for offset in range(start, stop, block_size):
            length = min(block_size, stop - offset)
            data = next(handle.readv([(offset, length)], max_concurrent_prefetch_requests=16))
            if len(data) != length:
                raise OSError("Guest file changed during download")
            yield data

    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(posixpath.basename(path))}",
               "Cache-Control": "private, no-store", "Accept-Ranges": "bytes"}
    status = 200
    start, stop = 0, size
    byte_range = request.headers.get("range")
    precondition = request.headers.get("if-match")
    try:
        if precondition or byte_range or request.headers.get("x-vvp-checksum") == "sha256":
            result = connector.exec(f"sha256sum -- {shlex.quote(path)}", timeout=600)
            digest = result.stdout.split(maxsplit=1)[0] if result.stdout.strip() else ""
            if result.exit_code or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ApiError("GUEST_DOWNLOAD_HASH_UNAVAILABLE", "Guest 文件摘要无法确认", status_code=409)
            etag = f'"sha256-{digest}"'
            if precondition and precondition.strip() != "*" and etag not in {value.strip() for value in precondition.split(",")}:
                raise ApiError("GUEST_DOWNLOAD_CHANGED", "Guest 文件已变化，请重新下载", status_code=412)
            headers.update({"ETag": etag, "X-VVP-SHA256": digest})
        if byte_range:
            interval = _download_interval(byte_range, size)
            if interval is None:
                cleanup()
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
            start, stop = interval
            status = 206
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
        record_audit(session, action="sandbox.file_download", user=user, project_id=project_id, object_type="sandbox",
                     object_id=sandbox_id, detail={"path": path, "size": size, "offset": start, "bytes": stop - start})
        session.commit()
    except Exception:
        cleanup()
        raise
    return GuestFileResponse(
        stream(start, stop), cleanup=cleanup, status_code=status,
        media_type="application/octet-stream",
        headers={**headers, "Content-Length": str(stop - start)},
    )


def _download_interval(value: str, size: int) -> tuple[int, int] | None:
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", value.strip())
    if not match or not size:
        return None
    first, last = match.groups()
    if not first:
        length = int(last or "0")
        return (max(0, size - length), size) if length else None
    start = int(first)
    stop = min(size, int(last) + 1) if last else size
    return (start, stop) if start < stop else None


# --- 终端 ------------------------------------------------------------------
@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/terminal-sessions", status_code=201)
def create_terminal_session(project_id: int, sandbox_id: int, request: Request, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    sandbox = session.get(Sandbox, sandbox_id, with_for_update=True)
    if not sandbox or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "终端要求运行中的沙箱", status_code=409)
    now = utcnow()
    access = decode_access_token(request.headers["authorization"].split(" ", 1)[1].strip())
    expires = min(now.timestamp() + 1800, access["exp"])
    active_terms = session.scalars(select(TerminalSession).where(
        TerminalSession.sandbox_id == sandbox_id, TerminalSession.state == "ACTIVE"
    ).with_for_update()).all()
    occupied = 0
    for previous in active_terms:
        meta = previous.meta or {}
        deadline = meta.get("expires_at") if meta.get("connected") else meta.get("ticket_expires_at")
        if not deadline or deadline <= now.timestamp():
            previous.state = "CLOSED"
            previous.closed_at = now
        else:
            occupied += 1
    if occupied >= 4:
        raise ApiError("TERMINAL_LIMIT", "沙箱活动终端已达上限", status_code=409)
    ticket = new_token()
    ticket_expires = min(now.timestamp() + 90, expires)
    term = TerminalSession(
        project_id=project_id,
        sandbox_id=sandbox_id,
        user_id=user.id,
        state="ACTIVE",
        meta={"ticket_sha256": token_hash(ticket), "ticket_expires_at": ticket_expires, "expires_at": expires},
    )
    session.add(term)
    session.flush()
    record_audit(session, action="terminal.open", user=user, project_id=project_id, object_type="terminal_session", object_id=term.id)
    session.commit()
    return {"id": term.id, "sandbox_id": sandbox_id, "state": term.state, "ticket": ticket,
            "ticket_expires_at": ticket_expires, "protocol": "vvp.terminal.v2"}


@router.post("/projects/{project_id}/terminal-sessions/{session_id}/close")
def close_terminal_session(project_id: int, session_id: str, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    term = session.get(TerminalSession, session_id, with_for_update=True)
    if term is None or term.project_id != project_id or (term.user_id != user.id and user.role != "admin"):
        raise ApiError("NOT_FOUND", "终端会话不存在", status_code=404)
    term.state = "CLOSED"
    term.closed_at = utcnow()
    record_audit(session, action="terminal.close", user=user, project_id=project_id, object_type="terminal_session", object_id=term.id)
    session.commit()
    return {"id": term.id, "state": term.state}


@router.websocket("/ws/terminal/{session_id}")
async def terminal_ws(websocket: WebSocket, session_id: str) -> None:
    protocol = "vvp.terminal.v2"
    offered = websocket.scope.get("subprotocols", [])
    tickets = [value.removeprefix("ticket.") for value in offered if value.startswith("ticket.")]
    if protocol not in offered or len(tickets) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", tickets[0]):
        await websocket.close(code=4401)
        return

    def authorized(db, term, *, first_connection=False):
        if not term or term.state != "ACTIVE":
            return None
        meta = term.meta or {}
        now = utcnow().timestamp()
        if now >= meta.get("expires_at", 0):
            return None
        if first_connection:
            if meta.get("connected") or now >= meta.get("ticket_expires_at", 0) or not hmac.compare_digest(
                meta.get("ticket_sha256", ""), token_hash(tickets[0])
            ):
                return None
        user = db.get(User, term.user_id)
        if not user or not user.is_active:
            return None
        try:
            ensure_project_access(db, user, term.project_id, "engineer")
            sandbox = _get_sandbox(db, term.project_id, term.sandbox_id)
        except ApiError:
            return None
        return sandbox if sandbox.state == "RUNNING" else None

    def claim_terminal():
        with SessionLocal() as db:
            term = db.get(TerminalSession, session_id, with_for_update=True)
            sandbox = authorized(db, term, first_connection=True)
            if sandbox is None:
                return None
            connector = _ssh_connector(db, sandbox)
            term.meta = {**term.meta, "connected": True, "ticket_sha256": ""}
            db.commit()
            return connector

    def terminal_is_active():
        with SessionLocal() as db:
            return authorized(db, db.get(TerminalSession, session_id)) is not None

    def release_terminal():
        try:
            connector.close()
        finally:
            with SessionLocal() as db:
                term = db.get(TerminalSession, session_id, with_for_update=True)
                if term and term.state == "ACTIVE":
                    term.state = "CLOSED"
                    term.closed_at = utcnow()
                    actor = db.get(User, term.user_id) if term.user_id else None
                    record_audit(
                        db, action="terminal.close", user=actor, project_id=term.project_id,
                        object_type="terminal_session", object_id=term.id,
                        detail={"close_reason": "ws_disconnected", "sandbox_id": term.sandbox_id},
                    )
                    db.commit()

    # Terminal row locks can be held by HTTP routes whose finalizers need the event loop.
    connector = await run_in_threadpool(claim_terminal)
    if connector is None:
        await websocket.close(code=4403)
        return
    try:
        await websocket.accept(subprotocol=protocol)
        client = await asyncio.to_thread(connector._connect)
        chan = await asyncio.to_thread(client.invoke_shell, term="xterm-256color")
        chan.settimeout(10)
        check_at = 0.0
        output_ready_at = 0.0
        loop = asyncio.get_running_loop()
        while not chan.closed or chan.recv_ready():
            if loop.time() >= check_at:
                if not await run_in_threadpool(terminal_is_active):
                    await websocket.close(code=4403)
                    return
                check_at = loop.time() + 1
            if chan.recv_ready() and loop.time() >= output_ready_at:
                output = chan.recv(TERMINAL_OUTPUT_CHUNK_BYTES)
                await websocket.send_bytes(output)
                output_ready_at = loop.time() + len(output) / TERMINAL_OUTPUT_BYTES_PER_SECOND
            wait = 0.05
            if chan.recv_ready():
                wait = min(wait, max(0.001, output_ready_at - loop.time()))
            try:
                msg = await asyncio.wait_for(websocket.receive(), timeout=wait)
            except TimeoutError:
                continue
            if msg["type"] == "websocket.disconnect":
                return
            if chan.closed:
                continue
            data = msg.get("bytes")
            if msg.get("text") is not None:
                try:
                    resize = json.loads(msg["text"])
                    cols, rows = resize["cols"], resize["rows"]
                except (ValueError, KeyError, TypeError):
                    await websocket.close(code=4400)
                    return
                if (resize.get("type") != "resize" or type(cols) is not int or type(rows) is not int
                        or not 2 <= cols <= 500 or not 2 <= rows <= 250):
                    await websocket.close(code=4400)
                    return
                await asyncio.to_thread(chan.resize_pty, width=cols, height=rows)
                continue
            if data and len(data) > 65536:
                await websocket.close(code=1009)
                return
            if data:
                await asyncio.to_thread(chan.sendall, data)
        await websocket.close(code=1000)
    except WebSocketDisconnect:
        pass
    finally:
        with CancelScope(shield=True):
            await run_in_threadpool(release_terminal)


# --- 预览 ------------------------------------------------------------------
def _legacy_preview_token(preview: PreviewSession, now=None) -> str:
    now = now or utcnow()
    if preview.state != "ACTIVE" or (preview.access_mode and preview.access_mode != "path"):
        return ""
    if preview.expires_at and preview.expires_at <= now:
        return ""
    if not preview.token_sealed:
        return ""
    try:
        token = open_secret(preview.token_sealed)
    except Exception:
        return ""
    return token if token_hash(token) == preview.token_hash else ""


def _legacy_preview_url(preview: PreviewSession, now=None) -> str | None:
    token = _legacy_preview_token(preview, now)
    return f"{get_settings().preview_public_base.rstrip('/')}/p/{token}/" if token else None


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/preview-sessions", status_code=201)
def create_preview(project_id: int, sandbox_id: int, payload: PreviewCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    if sandbox.state != "RUNNING":
        raise ApiError("INVALID_STATE", "只有运行中的沙箱可创建预览", status_code=409)
    if payload.port < 80 or payload.port in {111, 135, 139, 445, 2375, 2376, 5432, 6379, 16509, 22200}:
        raise ApiError("PREVIEW_PORT_DENIED", "预览只接受业务 HTTP 端口", status_code=403)
    node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
    if node is None:
        raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
    from app.sandbox.agent_client import HostAgentClient

    now = utcnow()
    expires_at = now + __import__("datetime").timedelta(seconds=payload.ttl_seconds)
    legacy_active = list(session.scalars(select(PreviewSession).where(
        PreviewSession.sandbox_id == sandbox_id,
        PreviewSession.endpoint_id.is_(None),
        PreviewSession.state == "ACTIVE",
    ).order_by(PreviewSession.created_at.desc()).with_for_update()).all())
    reusable = next((p for p in legacy_active if p.port == payload.port and _legacy_preview_token(p, now)), None)
    preview = reusable or PreviewSession(
        project_id=project_id,
        sandbox_id=sandbox_id,
        port=payload.port,
        relay_port=0,
        state="ACTIVE",
        access_mode="path",
        created_by=user.id,
    )
    if reusable is None:
        relay_port = allocate_preview_relay_port(session)
        token = new_token(24)
        preview.relay_port = relay_port
        preview.token_hash = token_hash(token)
        preview.token_sealed = seal_secret(token)
        preview.access_mode = "path"
        session.add(preview)
        session.flush()
    else:
        token = _legacy_preview_token(reusable, now)

    HostAgentClient(node).add_relays(sandbox.domain_name, [{"guest_port": payload.port, "host_port": preview.relay_port}])
    preview.state = "ACTIVE"
    preview.revoked_at = None
    preview.expires_at = expires_at
    preview.created_by = user.id

    # 临时端口诊断一次只保留一个活跃入口，切换端口时自动停用旧的诊断预览，避免堆积多个链接。
    for stale in legacy_active:
        if stale.id == preview.id:
            continue
        stale.state = "REVOKING"
        stale.revoked_at = now
        try:
            finish_preview_relay(session, stale)
        except ApiError:
            pass

    record_audit(session, action="preview.create", user=user, project_id=project_id, object_type="preview_session", object_id=preview.id,
                 detail={"port": payload.port, "reused": reusable is not None})
    session.commit()
    url = f"{get_settings().preview_public_base.rstrip('/')}/p/{token}/"
    return {
        "id": preview.id,
        "url": url,
        "port": payload.port,
        "relay_port": preview.relay_port,
        "state": "ACTIVE",
        "access_mode": "path",
        "reused": reusable is not None,
        "expires_at": preview.expires_at.isoformat() if preview.expires_at else None,
    }


@router.get("/projects/{project_id}/preview-sessions")
def list_previews(project_id: int, user: CurrentUser, session: DbSession, sandbox_id: int | None = None) -> list[dict]:
    ensure_project_access(session, user, project_id)
    stmt = select(PreviewSession).where(PreviewSession.project_id == project_id)
    if sandbox_id:
        stmt = stmt.where(PreviewSession.sandbox_id == sandbox_id)
    rows = session.scalars(stmt.order_by(PreviewSession.created_at.desc())).all()
    now = utcnow()
    return [
        {
            "id": p.id,
            "sandbox_id": p.sandbox_id,
            "port": p.port,
            "relay_port": p.relay_port,
            "state": "EXPIRED" if p.state == "ACTIVE" and p.expires_at and p.expires_at <= now else p.state,
            "url": _legacy_preview_url(p, now),
            "access_mode": p.access_mode or "path",
            "endpoint_id": p.endpoint_id,
            "expires_at": p.expires_at.isoformat() if p.expires_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in rows
    ]


@router.delete("/projects/{project_id}/preview-sessions/{preview_id}", status_code=204)
def revoke_preview(project_id: int, preview_id: str, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_access(session, user, project_id, "delivery")
    preview = session.get(PreviewSession, preview_id, with_for_update=True)
    if preview is None or preview.project_id != project_id:
        raise ApiError("NOT_FOUND", "预览会话不存在", status_code=404)
    if preview.state in {"REVOKED", "EXPIRED"}:
        preview.token_sealed = ""
        session.commit()
        return Response(status_code=204)
    preview.state = "REVOKING"
    preview.revoked_at = utcnow()
    preview.token_sealed = ""
    record_audit(session, action="preview.revoke", user=user, project_id=project_id, object_type="preview_session", object_id=preview.id)
    session.commit()
    preview = session.get(PreviewSession, preview_id, with_for_update=True, populate_existing=True)
    if preview and preview.state == "REVOKING":
        try:
            finish_preview_relay(session, preview)
        except ApiError:
            return Response(status_code=202)
        session.commit()
    return Response(status_code=204)
