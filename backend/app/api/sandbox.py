"""沙箱、镜像、模板、文件、终端、预览 API（P4）。"""
from __future__ import annotations

import io
import posixpath
import re
import uuid
from urllib.parse import quote
from typing import Any

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.audit import record_audit
from app.compatibility.cpu import normalize_arch
from app.config import get_settings
from app.db import SessionLocal
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    ExecutionNode,
    OSImage,
    PreviewSession,
    ReproductionPlan,
    Sandbox,
    SandboxOperation,
    SandboxTemplate,
    TerminalSession,
    User,
    utcnow,
)
from app.sandbox.service import (
    _ssh_connector,  # noqa: PLC2701 - 复用同一连接策略
    allocate_preview_relay_port,
    allocate_relay_port,
    sandbox_to_dict,
    snapshot_sandbox,
)
from app.security import decode_access_token, new_token, token_hash

router = APIRouter(tags=["sandbox"])

FILE_ALLOWED_PREFIXES = ("/home/", "/opt/", "/srv/", "/tmp/", "/var/log/", "/var/tmp/", "/data/", "/root/")
FILE_DENIED = ("/etc/shadow", "/etc/sudoers", "/boot/", "/dev/", "/proc/", "/sys/", "/run/secrets/")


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


class SandboxCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    template_id: int
    plan_id: int | None = None
    ttl_hours: int = Field(default=24, ge=1, le=720)


class FileWrite(BaseModel):
    path: str
    content: str = Field(max_length=2 * 1024 * 1024)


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
    image = session.get(OSImage, image_id)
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
    image.verified = True
    evidence = payload
    image.verification = {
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
) -> dict:
    ensure_project_access(session, user, project_id)
    total = session.scalar(select(func.count(Sandbox.id)).where(Sandbox.project_id == project_id)) or 0
    rows = session.scalars(
        select(Sandbox)
        .where(Sandbox.project_id == project_id)
        .order_by(Sandbox.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {"items": [sandbox_to_dict(s) for s in rows], "total": total, "page": page, "page_size": page_size}


@router.post("/projects/{project_id}/sandboxes", status_code=202)
def create_sandbox_endpoint(
    project_id: int, payload: SandboxCreate, user: CurrentUser, session: DbSession
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id, "engineer")
    template = session.get(SandboxTemplate, payload.template_id)
    if template is None or template.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱模板不存在", status_code=404)
    if template.backend == "tcg" and user.role != "admin":
        raise ApiError("TCG_ADMIN_REQUIRED", "隔离实验仅开放给管理员", status_code=403)
    image = session.get(OSImage, template.os_image_id)
    if image is None:
        raise ApiError("NO_IMAGE", "沙箱模板未关联系统镜像", status_code=409)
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
        expires_at=utcnow() + __import__("datetime").timedelta(hours=payload.ttl_hours),
        created_by=user.id,
        ssh_user="vvp",
        ssh_port=allocate_relay_port(session),
    )
    session.add(sandbox)
    session.flush()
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
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.start",
        payload={"sandbox_id": sandbox.id},
        created_by=user.id,
        idempotency_key=f"sandbox.start:{sandbox.id}:{sandbox.state}",
        timeout_seconds=900,
    )
    record_audit(session, action="sandbox.start", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox.id)
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/stop", status_code=202)
def stop_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.stop",
        payload={"sandbox_id": sandbox.id, "force": False},
        created_by=user.id,
        idempotency_key=f"sandbox.stop:{sandbox.id}:{utcnow().timestamp():.0f}",
        timeout_seconds=300,
    )
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/reset", status_code=202)
def reset_sandbox_endpoint(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.reset",
        payload={"sandbox_id": sandbox.id},
        created_by=user.id,
        idempotency_key=f"sandbox.reset:{sandbox.id}:{utcnow().timestamp():.0f}",
        timeout_seconds=600,
    )
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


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
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.delete",
        payload={"sandbox_id": sandbox.id},
        created_by=user.id,
        idempotency_key=f"sandbox.delete:{sandbox.id}:{int(utcnow().timestamp())}",
        timeout_seconds=600,
    )
    record_audit(session, action="sandbox.delete", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox.id)
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


def _get_sandbox(session, project_id: int, sandbox_id: int) -> Sandbox:
    sandbox = session.get(Sandbox, sandbox_id)
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    return sandbox


# --- 文件 ------------------------------------------------------------------
def _check_path(path: str) -> str:
    if not path.startswith("/") or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ApiError("INVALID_PATH", "必须使用绝对路径", status_code=400)
    normalized = posixpath.normpath(path)
    if normalized != path:
        raise ApiError("INVALID_PATH", "路径必须已规范化", status_code=400)
    if any(normalized.startswith(prefix) for prefix in FILE_DENIED):
        raise ApiError("FORBIDDEN_PATH", "该路径被策略禁止访问", status_code=403)
    if not any(normalized == p.rstrip("/") or normalized.startswith(p) for p in FILE_ALLOWED_PREFIXES):
        raise ApiError("FORBIDDEN_PATH", "仅允许在授权目录内操作文件", status_code=403)
    return normalized


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files")
def list_files(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, path: str = Query(default="/home/vvp")
) -> dict:
    ensure_project_access(session, user, project_id)
    _get_sandbox(session, project_id, sandbox_id)
    path = _check_path(path)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        entries = connector.listdir(path)
    finally:
        connector.close()
    return {"path": path, "entries": entries}


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files/content")
def read_file(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, path: str = Query(...)
) -> dict:
    ensure_project_access(session, user, project_id)
    _get_sandbox(session, project_id, sandbox_id)
    path = _check_path(path)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        content = connector.read_text(path)
    finally:
        connector.close()
    return {"path": path, "content": content}


@router.put("/projects/{project_id}/sandboxes/{sandbox_id}/files/content")
def write_file(project_id: int, sandbox_id: int, payload: FileWrite, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    _get_sandbox(session, project_id, sandbox_id)
    path = _check_path(payload.path)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        connector.write_text(path, payload.content)
    finally:
        connector.close()
    record_audit(session, action="sandbox.file_write", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox_id, detail={"path": path})
    session.commit()
    return {"path": path, "bytes": len(payload.content.encode())}


@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/files/upload")
async def upload_file(
    project_id: int,
    sandbox_id: int,
    user: CurrentUser,
    session: DbSession,
    file: UploadFile = File(...),
    path: str = Form(...),
) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    _get_sandbox(session, project_id, sandbox_id)
    path = _check_path(path)
    data = await file.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise ApiError("FILE_TOO_LARGE", "单文件上传上限 64MiB", status_code=413)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        parent = posixpath.dirname(path) or "/"
        connector.mkdir_p(parent)
        connector.upload_bytes(data, path)
    finally:
        connector.close()
    record_audit(session, action="sandbox.file_upload", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox_id, detail={"path": path, "size": len(data)})
    session.commit()
    return {"path": path, "bytes": len(data)}


@router.get("/projects/{project_id}/sandboxes/{sandbox_id}/files/download")
def download_file(
    project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession, path: str = Query(...)
):
    ensure_project_access(session, user, project_id)
    _get_sandbox(session, project_id, sandbox_id)
    path = _check_path(path)
    sandbox = session.get(Sandbox, sandbox_id)
    connector = _ssh_connector(session, sandbox)  # type: ignore[arg-type]
    try:
        data = connector.download_bytes(path)
    finally:
        connector.close()
    record_audit(session, action="sandbox.file_download", user=user, project_id=project_id, object_type="sandbox", object_id=sandbox_id, detail={"path": path})
    session.commit()
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(posixpath.basename(path))}"},
    )


# --- 终端 ------------------------------------------------------------------
@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/terminal-sessions", status_code=201)
def create_terminal_session(project_id: int, sandbox_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    if _get_sandbox(session, project_id, sandbox_id).state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "终端要求运行中的沙箱", status_code=409)
    term = TerminalSession(
        project_id=project_id,
        sandbox_id=sandbox_id,
        user_id=user.id,
        state="ACTIVE",
        meta={"audit": "终端会话绑定用户与沙箱；命令在 Guest 内执行，不可操作宿主机"},
    )
    session.add(term)
    session.flush()
    record_audit(session, action="terminal.open", user=user, project_id=project_id, object_type="terminal_session", object_id=term.id)
    session.commit()
    return {"id": term.id, "sandbox_id": sandbox_id, "state": term.state}


@router.post("/projects/{project_id}/terminal-sessions/{session_id}/close")
def close_terminal_session(project_id: int, session_id: str, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    term = session.get(TerminalSession, session_id)
    if term is None or term.project_id != project_id:
        raise ApiError("NOT_FOUND", "终端会话不存在", status_code=404)
    term.state = "CLOSED"
    term.closed_at = utcnow()
    record_audit(session, action="terminal.close", user=user, project_id=project_id, object_type="terminal_session", object_id=term.id)
    session.commit()
    return {"id": term.id, "state": term.state}


@router.websocket("/ws/terminal/{session_id}")
async def terminal_ws(websocket: WebSocket, session_id: str, token: str = Query(...)) -> None:
    try:
        payload = decode_access_token(token)
    except Exception:
        await websocket.close(code=4401)
        return
    import asyncio

    def authorized(db):
        user = db.get(User, int(payload["sub"]))
        term = db.get(TerminalSession, session_id)
        if not user or not user.is_active or not term or term.user_id != user.id or term.state != "ACTIVE":
            return None
        if (utcnow() - term.created_at).total_seconds() > 1800 or utcnow().timestamp() >= payload["exp"]:
            return None
        try:
            ensure_project_access(db, user, term.project_id, "engineer")
            sandbox = _get_sandbox(db, term.project_id, term.sandbox_id)
        except ApiError:
            return None
        return sandbox if sandbox.state == "RUNNING" else None

    with SessionLocal() as db:
        sandbox = authorized(db)
        if not sandbox:
            await websocket.close(code=4403)
            return
        connector = _ssh_connector(db, sandbox)
    await websocket.accept()
    try:
        client = await asyncio.to_thread(connector._connect)
        chan = await asyncio.to_thread(client.invoke_shell, term="xterm")
        chan.settimeout(10)
        check_at = 0.0
        loop = asyncio.get_running_loop()
        while not chan.closed:
            if loop.time() >= check_at:
                with SessionLocal() as db:
                    if not authorized(db):
                        await websocket.close(code=4403)
                        return
                check_at = loop.time() + 1
            if chan.recv_ready():
                await websocket.send_bytes(chan.recv(65536))
            try:
                msg = await asyncio.wait_for(websocket.receive(), timeout=0.05)
            except TimeoutError:
                continue
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes") or (msg.get("text") or "").encode()
            if data:
                await asyncio.to_thread(chan.sendall, data)
    except WebSocketDisconnect:
        pass
    finally:
        connector.close()
        with SessionLocal() as db:
            term = db.get(TerminalSession, session_id)
            if term and term.state == "ACTIVE":
                term.state = "CLOSED"
                term.closed_at = utcnow()
                db.commit()


# --- 预览 ------------------------------------------------------------------
@router.post("/projects/{project_id}/sandboxes/{sandbox_id}/preview-sessions", status_code=201)
def create_preview(project_id: int, sandbox_id: int, payload: PreviewCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    sandbox = _get_sandbox(session, project_id, sandbox_id)
    if sandbox.state != "RUNNING":
        raise ApiError("INVALID_STATE", "只有运行中的沙箱可创建预览", status_code=409)
    if payload.port < 80 or payload.port in {111, 135, 139, 445, 2375, 2376, 5432, 6379, 16509, 22200}:
        raise ApiError("PREVIEW_PORT_DENIED", "预览只接受业务 HTTP 端口", status_code=403)
    relay_port = allocate_preview_relay_port(session)
    node = session.get(ExecutionNode, sandbox.node_id) if sandbox.node_id else None
    if node is None:
        raise ApiError("NO_NODE", "沙箱未绑定执行节点", status_code=409)
    from app.sandbox.agent_client import HostAgentClient

    HostAgentClient(node).add_relays(sandbox.domain_name, [{"guest_port": payload.port, "host_port": relay_port}])
    token = new_token(24)
    preview = PreviewSession(
        project_id=project_id,
        sandbox_id=sandbox_id,
        port=payload.port,
        relay_port=relay_port,
        token_hash=token_hash(token),
        state="ACTIVE",
        created_by=user.id,
        expires_at=utcnow() + __import__("datetime").timedelta(seconds=payload.ttl_seconds),
    )
    session.add(preview)
    session.flush()
    record_audit(session, action="preview.create", user=user, project_id=project_id, object_type="preview_session", object_id=preview.id, detail={"port": payload.port})
    session.commit()
    base = get_settings().preview_public_base.rstrip("/")
    return {
        "id": preview.id,
        "url": f"{base}/p/{token}/",
        "port": payload.port,
        "relay_port": relay_port,
        "expires_at": preview.expires_at.isoformat() if preview.expires_at else None,
    }


@router.get("/projects/{project_id}/preview-sessions")
def list_previews(project_id: int, user: CurrentUser, session: DbSession, sandbox_id: int | None = None) -> list[dict]:
    ensure_project_access(session, user, project_id)
    stmt = select(PreviewSession).where(PreviewSession.project_id == project_id)
    if sandbox_id:
        stmt = stmt.where(PreviewSession.sandbox_id == sandbox_id)
    rows = session.scalars(stmt.order_by(PreviewSession.created_at.desc())).all()
    return [
        {
            "id": p.id,
            "sandbox_id": p.sandbox_id,
            "port": p.port,
            "relay_port": p.relay_port,
            "state": p.state,
            "expires_at": p.expires_at.isoformat() if p.expires_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        }
        for p in rows
    ]


@router.delete("/projects/{project_id}/preview-sessions/{preview_id}", status_code=204)
def revoke_preview(project_id: int, preview_id: str, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_access(session, user, project_id, "delivery")
    preview = session.get(PreviewSession, preview_id)
    if preview is None or preview.project_id != project_id:
        raise ApiError("NOT_FOUND", "预览会话不存在", status_code=404)
    preview.state = "REVOKED"
    preview.revoked_at = utcnow()
    sandbox = session.get(Sandbox, preview.sandbox_id)
    if sandbox is not None and sandbox.node_id:
        node = session.get(ExecutionNode, sandbox.node_id)
        if node is not None and preview.relay_port:
            try:
                from app.sandbox.agent_client import HostAgentClient

                HostAgentClient(node).remove_relays(sandbox.domain_name, [preview.relay_port])
            except Exception:
                pass
    record_audit(session, action="preview.revoke", user=user, project_id=project_id, object_type="preview_session", object_id=preview.id)
    session.commit()
    return Response(status_code=204)
