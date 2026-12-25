from __future__ import annotations

import datetime as dt
import json
import logging
import posixpath
import re
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.access_tickets import consume_read_ticket
from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.execution.checks import CHECK_TYPES, validate_check_definition
from app.execution.recipe_inputs import recipe_asset_entries, recipe_step_credentials
from app.models import Artifact, DeploymentRecipe, Product, ProductVersion, UploadSession, User, utcnow
from app.product.analysis import analyze_file, normalize_arch
from app.product.history import product_version_summaries, version_history
from app.storage.local import storage
from app.storage.uploads import find_upload, prepare_upload, remove_staging, upload_status, upload_storage_write

router = APIRouter(tags=["products"])
logger = logging.getLogger(__name__)

KINDS = {
    "docker-archive",
    "oci-image",
    "compose",
    "rpm",
    "deb",
    "tar",
    "binary",
    "script",
    "config",
    "offline-bundle",
}


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""


class VersionCreate(BaseModel):
    version: str = Field(min_length=1, max_length=64)
    notes: str = ""


class UploadInit(BaseModel):
    filename: str = Field(min_length=1, max_length=256)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(default="", max_length=64)


class UploadComplete(BaseModel):
    name: str = ""
    kind: str = ""
    arch: str = ""
    os_family: str = ""
    deployment_mode: str = Field(default="", pattern=r"^(|docker|native)$")
    product_version_id: int | None = None
    sha256: str = ""


class RecipeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    mode: str = Field(pattern=r"^(docker|native)$")
    spec: dict[str, Any] = Field(default_factory=dict)
    save_as_draft: bool = False
    expected_updated_at: dt.datetime | None = None
    copied_from_id: int | None = Field(default=None, gt=0)


def _infer_kind(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith((".tar.gz", ".tgz")) and "image" in lower:
        return "docker-archive"
    if lower.endswith((".tar", ".tar.gz", ".tgz")):
        return "offline-bundle"
    if lower.endswith(".rpm"):
        return "rpm"
    if lower.endswith(".deb"):
        return "deb"
    if lower.endswith((".yml", ".yaml")) and "compose" in lower:
        return "compose"
    if lower.endswith((".sh", ".bash")):
        return "script"
    if lower.endswith((".conf", ".ini", ".env", ".json", ".toml")):
        return "config"
    return "binary"


@router.get("/projects/{project_id}/products")
def list_products(
    project_id: int, user: CurrentUser, session: DbSession,
    page: int | None = Query(default=None, ge=1, le=2147483647),
    page_size: int | None = Query(default=None, ge=1, le=100),
    q: str = Query(default="", max_length=160),
    sort: Literal["oldest", "newest"] = "oldest",
) -> list[dict] | dict:
    ensure_project_access(session, user, project_id)
    conditions = [Product.project_id == project_id]
    term = q.strip()
    digits = term.removeprefix("#")
    ident = int(digits) if digits.isascii() and digits.isdecimal() and len(digits) <= 10 else None
    if ident is not None and ident > 2147483647:
        ident = None
    if term.startswith("#") and ident is not None:
        conditions.append(Product.id == ident)
    elif term:
        matching = Product.name.icontains(term, autoescape=True) | Product.description.icontains(term, autoescape=True)
        if ident is not None:
            matching = matching | (Product.id == ident)
        conditions.append(matching)
    query = select(Product).where(*conditions).order_by(Product.id.desc() if sort == "newest" else Product.id.asc())
    paginated = page is not None or page_size is not None
    if paginated:
        page, page_size = page or 1, page_size or 20
        total = session.scalar(select(func.count(Product.id)).where(*conditions)) or 0
        query = query.offset((page - 1) * page_size).limit(page_size)
    rows = session.scalars(query).all()
    summaries = product_version_summaries(session, project_id, [product.id for product in rows])
    items = [
        {"id": p.id, "name": p.name, "description": p.description, "created_at": p.created_at.isoformat(),
         **summaries.get(p.id, {"version_count": 0, "latest_version": None, "architectures": [],
                                "deployment_modes": [], "validation_status": "UNVERIFIED", "validation_phase": None})}
        for p in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size} if paginated else items


@router.post("/projects/{project_id}/products", status_code=201)
def create_product(project_id: int, payload: ProductCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    product = Product(project_id=project_id, name=payload.name, description=payload.description)
    session.add(product)
    session.flush()
    record_audit(session, action="product.create", user=user, project_id=project_id, object_type="product", object_id=product.id)
    session.commit()
    return {"id": product.id, "name": product.name, "description": product.description}


@router.put("/projects/{project_id}/products/{product_id}")
def edit_product(project_id: int, product_id: int, payload: ProductCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    product = session.get(Product, product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品不存在", status_code=404)
    name = payload.name.strip()
    if not name:
        raise ApiError("INVALID_PRODUCT", "请输入产品名称", status_code=422)
    product.name = name
    product.description = payload.description.strip()
    record_audit(session, action="product.update", user=user, project_id=project_id, object_type="product", object_id=product.id)
    session.commit()
    return {"id": product.id, "name": product.name, "description": product.description}


@router.get("/projects/{project_id}/products/{product_id}")
def get_product(project_id: int, product_id: int, user: CurrentUser, session: DbSession,
                include_artifacts: bool = True, include_asset_summary: bool = False) -> dict:
    ensure_project_access(session, user, project_id)
    product = session.get(Product, product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品不存在", status_code=404)
    versions = session.scalars(
        select(ProductVersion).where(ProductVersion.product_id == product_id).order_by(ProductVersion.id)
    ).all()
    version_ids = [v.id for v in versions]
    artifacts = session.scalars(select(Artifact).where(
        Artifact.project_id == project_id, Artifact.product_version_id.in_(version_ids),
    ).order_by(Artifact.id.desc())).all() if include_artifacts and versions else []
    version_rows = [{"id": v.id, "version": v.version, "notes": v.notes} for v in versions]
    if include_asset_summary and version_ids:
        summaries = {vid: {"artifact_count": 0, "architectures": set(), "deployment_modes": set()} for vid in version_ids}
        projection = select(Artifact.product_version_id, Artifact.arch, Artifact.deployment_mode,
                            Artifact.analysis["architectures"], Artifact.analysis["architecture"].as_string()).where(
            Artifact.project_id == project_id, Artifact.product_version_id.in_(version_ids),
        )
        for version_id, arch, mode, architectures, architecture in session.execute(projection):
            summary = summaries[version_id]
            summary["artifact_count"] += 1
            if isinstance(architectures, list):
                summary["architectures"].update(item for item in architectures if isinstance(item, str))
            elif architecture or arch:
                summary["architectures"].add(architecture or arch)
            if mode:
                summary["deployment_modes"].add(mode)
        for version in version_rows:
            summary = summaries[version["id"]]
            version.update(artifact_count=summary["artifact_count"], architectures=sorted(summary["architectures"]),
                           deployment_modes=sorted(summary["deployment_modes"]))
    return {
        "id": product.id,
        "name": product.name,
        "description": product.description,
        "versions": version_rows,
        "artifacts": [artifact_to_dict(a) for a in artifacts],
    }


@router.post("/projects/{project_id}/products/{product_id}/versions", status_code=201)
def create_version(project_id: int, product_id: int, payload: VersionCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    product = session.get(Product, product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品不存在", status_code=404)
    if session.scalar(
        select(ProductVersion).where(
            ProductVersion.product_id == product_id, ProductVersion.version == payload.version
        )
    ):
        raise ApiError("VERSION_EXISTS", "版本已存在", status_code=409)
    version = ProductVersion(product_id=product_id, version=payload.version, notes=payload.notes)
    session.add(version)
    session.flush()
    record_audit(session, action="product.version_create", user=user, project_id=project_id, object_type="product_version", object_id=version.id)
    session.commit()
    return {"id": version.id, "product_id": product_id, "version": version.version}


@router.get("/projects/{project_id}/products/{product_id}/versions/{version_id}/validation-history")
def product_validation_history(project_id: int, product_id: int, version_id: int, user: CurrentUser, session: DbSession,
                               page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)) -> dict:
    ensure_project_access(session, user, project_id)
    version = session.scalar(select(ProductVersion.id).join(Product).where(
        ProductVersion.id == version_id, Product.id == product_id, Product.project_id == project_id,
    ))
    if version is None:
        raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
    history = version_history(project_id, [version_id])
    size = page_size
    total = session.scalar(select(func.count()).select_from(history)) or 0
    records = session.execute(select(history).order_by(history.c.created_at.desc(), history.c.record_id.desc(), history.c.source)
                              .offset((page - 1) * size).limit(size)).mappings().all()
    return {"items": [{**row, "created_at": row["created_at"].isoformat()} for row in records],
            "total": total, "page": page, "page_size": size}


# --- 上传会话 --------------------------------------------------------------
@router.post("/projects/{project_id}/artifacts/upload-sessions", status_code=201)
def create_upload_session(project_id: int, payload: UploadInit, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    if payload.sha256 and not re_full_sha256(payload.sha256):
        raise ApiError("INVALID_FIELD", "sha256 格式错误", status_code=400)
    session_obj = prepare_upload(session, project_id, user.id, payload.filename, payload.size_bytes, payload.sha256)
    record_audit(
        session,
        action="artifact.upload_init",
        user=user,
        project_id=project_id,
        object_type="upload_session",
        object_id=session_obj.id,
        detail={"filename": session_obj.filename, "size": payload.size_bytes},
    )
    session.commit()
    return {
        "id": session_obj.id,
        "chunk_size": session_obj.chunk_size,
        "filename": session_obj.filename,
        "size_bytes": session_obj.size_bytes,
        "received_chunks": [],
        "state": session_obj.state,
    }


def re_full_sha256(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"[a-f0-9]{64}", value))


@router.put("/projects/{project_id}/artifacts/upload-sessions/{session_id}/chunks/{index}")
async def upload_chunk(
    project_id: int,
    session_id: str,
    index: int,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> dict:
    owner_id = user.id
    expected = await run_in_threadpool(_read_chunk_size, session, user, project_id, session_id, index)
    data = bytearray()
    try:
        async for block in request.stream():
            if len(data) + len(block) > expected:
                raise ApiError("INVALID_CHUNK", "分片长度超过声明大小", status_code=400)
            data.extend(block)
    except ClientDisconnect as failure:
        raise ApiError("UPLOAD_DISCONNECTED", "连接已中断，当前分片可重试", status_code=400) from failure
    if len(data) != expected:
        raise ApiError(
            "INVALID_CHUNK",
            f"分片长度不符：期望 {expected} 字节，实际 {len(data)}",
            status_code=400,
        )
    return await run_in_threadpool(_store_chunk, session, owner_id, project_id, session_id, index, data)


def _chunk_size(upload: UploadSession, index: int) -> int:
    if upload.state != "UPLOADING":
        raise ApiError("INVALID_STATE", f"上传会话状态 {upload.state} 不允许写入", status_code=409)
    max_index = (upload.size_bytes + upload.chunk_size - 1) // upload.chunk_size - 1
    if index < 0 or index > max_index:
        raise ApiError("INVALID_CHUNK", f"分片序号越界（0..{max_index}）", status_code=400)
    return min(upload.chunk_size, upload.size_bytes - index * upload.chunk_size)


def _read_chunk_size(session: DbSession, owner: User, project_id: int, session_id: str, index: int) -> int:
    ensure_project_access(session, owner, project_id, "engineer")
    size = _chunk_size(find_upload(session, project_id, owner.id, session_id), index)
    session.commit()  # Release the connection while the request body is still arriving.
    return size


def _store_chunk(session: DbSession, owner_id: int, project_id: int, session_id: str, index: int, data: bytearray) -> dict:
    owner = session.get(User, owner_id, populate_existing=True)
    if owner is None or not owner.is_active:
        raise ApiError("UNAUTHORIZED", "账号不存在或已禁用", status_code=401)
    ensure_project_access(session, owner, project_id, "engineer")
    upload = find_upload(session, project_id, owner_id, session_id, lock=True)
    _chunk_size(upload, index)
    chunks = set(upload.received_chunks or [])
    offset = index * upload.chunk_size
    try:
        if index in chunks:
            if not storage.chunk_matches(upload.temp_path, offset, data):
                raise ApiError("CHUNK_CONFLICT", "已接收的分片内容与重试请求不同", status_code=409)
        else:
            with upload_storage_write():
                storage.append_chunk(upload.temp_path, offset, data)
    except FileNotFoundError as failure:
        raise ApiError("UPLOAD_DATA_LOST", "上传暂存文件缺失，请重新上传", status_code=409) from failure
    if index not in chunks:
        upload.received_chunks = sorted(chunks | {index})
        upload.received_bytes += len(data)
    session.commit()
    return {"index": index, "received_chunks": upload.received_chunks, "received_bytes": upload.received_bytes}


@router.get("/projects/{project_id}/artifacts/upload-sessions/{session_id}")
def get_upload_session(project_id: int, session_id: str, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    return upload_status(find_upload(session, project_id, user.id, session_id))


@router.delete("/projects/{project_id}/artifacts/upload-sessions/{session_id}", status_code=204)
def abort_upload_session(project_id: int, session_id: str, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_access(session, user, project_id, "engineer")
    upload = find_upload(session, project_id, user.id, session_id, lock=True)
    if upload.state == "COMPLETED":
        raise ApiError("INVALID_STATE", "上传已完成，无法取消", status_code=409)
    if upload.state not in {"ABORTED", "EXPIRED"}:
        upload.state = "ABORTED"
        session.commit()
    cleaned = remove_staging(upload)
    session.commit()
    if not cleaned:
        raise ApiError("UPLOAD_CLEANUP_PENDING", "上传已停止，暂存文件等待清理", status_code=503)
    return Response(status_code=204)


@router.post("/projects/{project_id}/artifacts/upload-sessions/{session_id}/complete", status_code=201)
def complete_upload(
    project_id: int, session_id: str, payload: UploadComplete, user: CurrentUser, session: DbSession
) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    upload = find_upload(session, project_id, user.id, session_id, lock=True)
    if upload.guest_target is not None:
        raise ApiError("INVALID_STATE", "请从目标沙箱完成 Guest 文件上传", status_code=409)
    if upload.state == "COMPLETED" and upload.artifact_id:
        artifact = session.get(Artifact, upload.artifact_id)
        return artifact_to_dict(artifact) if artifact else {}
    if upload.state != "UPLOADING":
        raise ApiError("INVALID_STATE", f"上传会话状态 {upload.state} 不允许完成", status_code=409)
    received = set(upload.received_chunks or [])
    total_chunks = (upload.size_bytes + upload.chunk_size - 1) // upload.chunk_size
    missing = sorted(set(range(total_chunks)) - received)
    if missing:
        raise ApiError("INCOMPLETE_UPLOAD", "分片未全部上传", status_code=409, details={"missing": missing[:50]})

    if payload.sha256 and upload.sha256_declared and payload.sha256.lower() != upload.sha256_declared:
        raise ApiError("CHECKSUM_MISMATCH", "完成请求中的 SHA-256 与创建会话时声明不同", status_code=422)
    try:
        if storage.object_path(upload.temp_path).stat().st_size != upload.size_bytes:
            raise ApiError("UPLOAD_DATA_LOST", "上传暂存文件长度与声明不符，请重新上传", status_code=409)
        actual_sha = storage.hash_file(upload.temp_path)
    except FileNotFoundError as exc:
        raise ApiError("UPLOAD_DATA_LOST", "上传暂存文件缺失，请重新上传", status_code=409) from exc
    declared = upload.sha256_declared or payload.sha256
    if declared and declared.lower() != actual_sha:
        upload.state = "ABORTED"
        session.commit()
        remove_staging(upload)
        session.commit()
        raise ApiError("CHECKSUM_MISMATCH", "SHA-256 校验失败，已丢弃上传内容", status_code=422)

    kind = payload.kind or _infer_kind(upload.filename)
    if kind not in KINDS:
        raise ApiError("INVALID_FIELD", f"未知制品类型: {kind}", status_code=400)

    version = None
    if payload.product_version_id is not None:
        version = session.get(ProductVersion, payload.product_version_id)
        if version is None:
            raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
        product = session.get(Product, version.product_id)
        if product is None or product.project_id != project_id:
            raise ApiError("NOT_FOUND", "产品版本不属于当前项目", status_code=404)

    target_rel = storage.artifact_relative(project_id, upload.filename, upload_id=upload.id)
    analysis = analyze_file(str(storage.object_path(upload.temp_path)), kind, upload.filename)
    with upload_storage_write():
        storage.link_upload(upload.temp_path, target_rel)
    artifact = Artifact(
        project_id=project_id,
        product_version_id=payload.product_version_id,
        name=payload.name or upload.filename,
        kind=kind,
        arch=normalize_arch(payload.arch),
        os_family=payload.os_family,
        deployment_mode=payload.deployment_mode,
        size_bytes=upload.size_bytes,
        sha256=actual_sha,
        storage_path=target_rel,
        state="ANALYZING",
        uploaded_by=user.id,
    )
    session.add(artifact)
    session.flush()
    artifact.analysis = analysis
    artifact.state = "READY" if analysis["status"] == "OK" else "ANALYZED_WITH_WARNINGS"
    if "architectures" in analysis or not artifact.arch:
        artifact.arch = normalize_arch(analysis.get("architecture"))
    if not artifact.os_family:
        artifact.os_family = analysis.get("os", "")
    upload.state = "COMPLETED"
    upload.artifact_id = artifact.id
    record_audit(
        session,
        action="artifact.upload_complete",
        user=user,
        project_id=project_id,
        object_type="artifact",
        object_id=artifact.id,
        detail={"sha256": actual_sha, "size": upload.size_bytes, "kind": kind},
    )
    session.commit()
    try:
        storage.delete(upload.temp_path)
    except OSError:
        logger.warning("Completed upload %s staging link not removed", upload.id)
    return artifact_to_dict(artifact)


def artifact_to_dict(artifact: Artifact | None) -> dict:
    if artifact is None:
        return {}
    return {
        "id": artifact.id,
        "name": artifact.name,
        "kind": artifact.kind,
        "arch": artifact.arch,
        "os_family": artifact.os_family,
        "deployment_mode": artifact.deployment_mode,
        "size_bytes": artifact.size_bytes,
        "sha256": artifact.sha256,
        "state": artifact.state,
        "product_version_id": artifact.product_version_id,
        "analysis": artifact.analysis or {},
        "created_at": artifact.created_at.isoformat() if artifact.created_at else None,
    }


@router.get("/projects/{project_id}/artifacts")
def list_artifacts(
    project_id: int, user: CurrentUser, session: DbSession, page: int = Query(default=1, ge=1, le=2147483647),
    page_size: int = Query(default=20, ge=1, le=200), version_id: int | None = Query(default=None, gt=0),
    q: str = Query(default="", max_length=160),
    deployment_mode: Literal["docker", "native"] | None = None,
    sort: Literal["oldest", "newest"] = "newest",
    summary: bool = False,
) -> dict:
    ensure_project_access(session, user, project_id)
    conditions = [Artifact.project_id == project_id]
    if version_id is not None:
        conditions.append(Artifact.product_version_id == version_id)
    if deployment_mode is not None:
        conditions.append(Artifact.deployment_mode == deployment_mode)
    term = q.strip().removeprefix("#")
    if term.isascii() and term.isdecimal() and len(term) <= 18:
        conditions.append(Artifact.id == int(term))
    elif term:
        conditions.append(Artifact.name.icontains(term, autoescape=True))
    total = session.scalar(select(func.count(Artifact.id)).where(*conditions)) or 0
    order = Artifact.id.asc() if sort == "oldest" else Artifact.id.desc()
    projection = select(Artifact)
    if summary:
        projection = (
            select(Artifact.id, Artifact.name, Artifact.kind, Artifact.arch, Artifact.os_family, Artifact.deployment_mode,
                   Artifact.size_bytes, Artifact.sha256, Artifact.state, Artifact.product_version_id, Artifact.created_at,
                   Artifact.analysis["architectures"].label("architectures"),
                   Artifact.analysis["architecture"].as_string().label("architecture"),
                   ProductVersion.version.label("product_version"), Product.name.label("product_name"), Product.id.label("product_id"))
            .outerjoin(ProductVersion, ProductVersion.id == Artifact.product_version_id)
            .outerjoin(Product, and_(Product.id == ProductVersion.product_id, Product.project_id == project_id))
        )
    query = (
        projection
        .where(*conditions)
        .order_by(order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    if summary:
        items = [dict(row) for row in session.execute(query).mappings()]
        for row in items:
            row["analysis"] = {"architectures": row.pop("architectures"), "architecture": row.pop("architecture")}
            if row["product_id"] is None:
                row["product_version"] = None
    else:
        items = [artifact_to_dict(a) for a in session.scalars(query)]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/projects/{project_id}/artifacts/{artifact_id}")
def get_artifact(project_id: int, artifact_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    artifact = session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    return artifact_to_dict(artifact)


@router.get("/projects/{project_id}/artifacts/{artifact_id}/download")
def download_artifact(project_id: int, artifact_id: int, request: Request, user: CurrentUser, session: DbSession):
    ensure_project_access(session, user, project_id)
    artifact = session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    consume_read_ticket(request, session, user, "artifact.download", project_id, artifact_id)
    path = storage.object_path(artifact.storage_path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "制品文件缺失", status_code=404)
    record_audit(session, action="artifact.download", user=user, project_id=project_id, object_type="artifact", object_id=artifact.id)
    session.commit()
    return FileResponse(path, media_type="application/octet-stream", filename=artifact.name,
                        headers={"Cache-Control": "private, no-store"})


@router.post("/projects/{project_id}/artifacts/{artifact_id}/analyze")
def reanalyze_artifact(project_id: int, artifact_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    artifact = session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    path = storage.object_path(artifact.storage_path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "制品文件缺失", status_code=404)
    analysis = analyze_file(str(path), artifact.kind, artifact.name)
    artifact.analysis = analysis
    if "architectures" in analysis:
        artifact.arch = normalize_arch(analysis.get("architecture"))
    else:
        artifact.arch = normalize_arch(analysis.get("architecture")) or artifact.arch
    artifact.os_family = analysis.get("os") or artifact.os_family
    artifact.state = "READY" if analysis["status"] == "OK" else "ANALYZED_WITH_WARNINGS"
    record_audit(session, action="artifact.analyze", user=user, project_id=project_id, object_type="artifact", object_id=artifact.id)
    session.commit()
    return artifact_to_dict(artifact)


@router.delete("/projects/{project_id}/artifacts/{artifact_id}")
def delete_artifact(project_id: int, artifact_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除未被交付包、部署运行或验收证据引用的制品，并清理存储文件。"""
    ensure_project_access(session, user, project_id, "engineer")
    artifact = session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    from app.models import AcceptanceRecord, DeliveryBundle, DeploymentRun

    for bundle in session.scalars(select(DeliveryBundle).where(DeliveryBundle.project_id == project_id)):
        if any(int(f.get("artifact_id") or 0) == artifact.id for f in (bundle.files or [])):
            raise ApiError("ARTIFACT_REFERENCED", f"制品已被交付包 #{bundle.id} 引用，请先删除对应草稿交付包", status_code=409)
    if session.scalar(select(func.count()).select_from(DeploymentRun).where(DeploymentRun.artifact_id == artifact.id)):
        raise ApiError("ARTIFACT_REFERENCED", "制品已被部署运行引用，不能删除", status_code=409)
    if session.scalar(select(func.count()).select_from(AcceptanceRecord).where(AcceptanceRecord.evidence_artifact_id == artifact.id)):
        raise ApiError("ARTIFACT_REFERENCED", "制品已被验收记录作为证据引用，不能删除", status_code=409)
    path = artifact.storage_path
    record_audit(session, action="artifact.delete", user=user, project_id=project_id, object_type="artifact",
                 object_id=artifact.id, detail={"name": artifact.name, "size_bytes": artifact.size_bytes})
    session.delete(artifact)
    session.commit()
    if path:
        try:
            storage.delete(path)
        except OSError:
            logger.warning("Deleted artifact %s storage file left behind", artifact_id)
    return {"deleted": artifact_id}


# --- 部署配方 --------------------------------------------------------------
def validate_recipe_draft(spec: dict[str, Any]) -> None:
    if len(json.dumps(spec, ensure_ascii=False).encode()) > 1024 * 1024:
        raise ApiError("INVALID_RECIPE", "草稿超过 1 MiB 上限", status_code=422)
    for key, limit in (("steps", 200), ("checks", 200)):
        entries = spec.get(key, [])
        if not isinstance(entries, list) or len(entries) > limit or any(not isinstance(entry, dict) for entry in entries):
            raise ApiError("INVALID_RECIPE", f"草稿的 {key} 必须是最多 {limit} 项的对象数组", status_code=422)
    assets = spec.get("assets", [])
    if (not isinstance(assets, list) or len(assets) > 32 or any(
        not isinstance(asset, str) and (
            not isinstance(asset, dict) or not isinstance(asset.get("name", ""), str) or not isinstance(asset.get("sha256", ""), str)
        ) for asset in assets
    )):
        raise ApiError("INVALID_RECIPE", "草稿的 assets 必须是最多 32 项的依赖数组", status_code=422)
    variables = spec.get("variables", {})
    if not isinstance(variables, dict) or any(not isinstance(value, str) for value in variables.values()):
        raise ApiError("INVALID_RECIPE", "草稿的 variables 必须是对象", status_code=422)


def recipe_out(recipe: DeploymentRecipe) -> dict:
    return {"id": recipe.id, "name": recipe.name, "mode": recipe.mode, "version": recipe.version, "state": recipe.state,
            "spec": recipe.spec, "product_version_id": recipe.product_version_id, "updated_at": recipe.updated_at.isoformat()}


def validate_recipe_spec(spec: dict[str, Any], mode: str) -> None:
    if not isinstance(spec.get("offline_only", False), bool):
        raise ApiError("INVALID_RECIPE", "offline_only 需要布尔值", status_code=422)
    recipe_asset_entries(spec)
    for key in ("settle_seconds", "observe_seconds"):
        seconds = spec.get(key, 5)
        if type(seconds) is not int or not 0 <= seconds <= 300:
            raise ApiError("INVALID_RECIPE", f"{key} 需要 0–300 的整数", status_code=422)
    if "ready_timeout_seconds" in spec:
        ready = spec["ready_timeout_seconds"]
        if type(ready) is not int or not 0 <= ready <= 600:
            raise ApiError("INVALID_RECIPE", "ready_timeout_seconds 需要 0–600 的整数", status_code=422)
    if "check_interval_seconds" in spec:
        interval = spec["check_interval_seconds"]
        if type(interval) not in (int, float) or not 0.1 <= float(interval) <= 60:
            raise ApiError("INVALID_RECIPE", "check_interval_seconds 需要 0.1–60 的数字", status_code=422)
    steps = spec.get("steps")
    # V3 Compose 方案由内置 Compose 适配器执行步骤；允许 steps 为空（仍需登记自动检查）
    compose_builtin = mode == "docker" and spec.get("install_strategy") == "compose"
    if not isinstance(steps, list) or (not steps and not compose_builtin):
        raise ApiError("INVALID_RECIPE", "recipe 必须包含非空 steps 数组（内置 Compose 方案可为空）", status_code=422)
    if len(steps) > 200:
        raise ApiError("INVALID_RECIPE", "步骤过多", status_code=422)
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or any(
            not isinstance(step.get(key), str) or not step[key].strip() for key in ("name", "command")
        ):
            raise ApiError("INVALID_RECIPE", f"steps[{i}] 需要 name 与 command", status_code=422)
        timeout = step.get("timeout_seconds", 600)
        if type(timeout) is not int or not 1 <= timeout <= 7200:
            raise ApiError("INVALID_RECIPE", f"steps[{i}].timeout_seconds 需要 1–7200 的整数", status_code=422)
        if not isinstance(step.get("required", True), bool):
            raise ApiError("INVALID_RECIPE", f"steps[{i}].required 需要布尔值", status_code=422)
        if step.get("run_as", "guest") not in ("guest", "root"):
            raise ApiError("INVALID_RECIPE", f"steps[{i}].run_as 需要 guest 或 root", status_code=422)
        expected = step.get("expected_exit_code", 0)
        if type(expected) is not int or not 0 <= expected <= 255:
            raise ApiError("INVALID_RECIPE", f"steps[{i}].expected_exit_code 需要 0–255 的整数", status_code=422)
        recipe_step_credentials(step, offline=spec.get("offline_only", False))
    variables = spec.get("variables", {})
    if not isinstance(variables, dict) or any(
        not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
        or not isinstance(value, str) or "\x00" in value
        for key, value in variables.items()
    ):
        raise ApiError("INVALID_RECIPE", "variables 需要有效的环境变量名和文本值", status_code=422)
    checks = spec.get("checks", [])
    if not isinstance(checks, list) or len(checks) > 200:
        raise ApiError("INVALID_RECIPE", "checks 必须是最多 200 项的数组", status_code=422)
    check_names: set[str] = set()
    for index, check in enumerate(checks):
        if not isinstance(check, dict) or not isinstance(check.get("type"), str) or check["type"] not in CHECK_TYPES:
            raise ApiError("INVALID_RECIPE", f"checks[{index}].type 不受支持", status_code=422)
        name = check.get("name", f"check-{index}")
        if not isinstance(name, str) or not name.strip() or name.strip() in check_names:
            raise ApiError("INVALID_RECIPE", f"checks[{index}].name 为空或重复", status_code=422)
        check_names.add(name.strip())
        if not isinstance(check.get("required", True), bool):
            raise ApiError("INVALID_RECIPE", f"checks[{index}].required 需要布尔值", status_code=422)
        try:
            validate_check_definition(check)
        except ValueError as exc:
            raise ApiError("INVALID_RECIPE", f"checks[{index}]: {exc}", status_code=422) from exc
        if "when_path_exists" in check:
            path = check["when_path_exists"]
            if (check.get("required", True) or not isinstance(path, str) or not 1 <= len(path) <= 512
                    or not path.startswith("/") or path != posixpath.normpath(path)
                    or any(ord(character) < 32 or ord(character) == 127 for character in path)):
                raise ApiError("INVALID_RECIPE", f"checks[{index}].when_path_exists 仅用于可选检查，须为规范的 Guest 绝对路径",
                               status_code=422)
    for key in ("remote_dir", "artifact_path"):
        if key not in spec:
            continue
        path = spec[key]
        if not isinstance(path, str) or not path.startswith("/") or ".." in path.split("/") or "\x00" in path:
            raise ApiError("INVALID_RECIPE", f"{key} 必须是绝对 Guest 路径", status_code=422)
    if mode == "docker" and not spec.get("artifact_path"):
        raise ApiError("INVALID_RECIPE", "docker recipe 需要 artifact_path（制品在 Guest 内的落盘路径）", status_code=422)


@router.get("/projects/{project_id}/product-versions/{version_id}/recipes")
def list_recipes(project_id: int, version_id: int, user: CurrentUser, session: DbSession, include_drafts: bool = False) -> list[dict]:
    ensure_project_access(session, user, project_id, "engineer" if include_drafts else "viewer")
    query = select(DeploymentRecipe).where(DeploymentRecipe.project_id == project_id, DeploymentRecipe.product_version_id == version_id)
    if not include_drafts:
        query = query.where(DeploymentRecipe.state == "published")
    return [recipe_out(recipe) for recipe in session.scalars(query.order_by(DeploymentRecipe.id))]


@router.post("/projects/{project_id}/product-versions/{version_id}/recipes", status_code=201)
def create_recipe(project_id: int, version_id: int, payload: RecipeCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    version = session.get(ProductVersion, version_id)
    if version is None:
        raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
    product = session.get(Product, version.product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品版本不属于当前项目", status_code=404)
    if payload.copied_from_id is not None:
        source = session.get(DeploymentRecipe, payload.copied_from_id)
        if source is None or source.project_id != project_id or source.product_version_id != version_id:
            raise ApiError("NOT_FOUND", "当前产品版本没有此配方", status_code=404)
    if payload.save_as_draft:
        validate_recipe_draft(payload.spec)
    else:
        validate_recipe_spec(payload.spec, payload.mode)
    recipe = DeploymentRecipe(
        project_id=project_id,
        product_version_id=version_id,
        name=payload.name,
        mode=payload.mode,
        spec=payload.spec,
        state="draft" if payload.save_as_draft else "published",
        version=1,
        created_by=user.id,
    )
    session.add(recipe)
    session.flush()
    record_audit(session, action="recipe.draft_create" if payload.save_as_draft else "recipe.create",
                 user=user, project_id=project_id, object_type="deployment_recipe", object_id=recipe.id,
                 detail={"source_recipe_id": payload.copied_from_id} if payload.copied_from_id is not None else None)
    session.commit()
    return recipe_out(recipe)


@router.get("/projects/{project_id}/recipes/{recipe_id}")
def get_recipe(project_id: int, recipe_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    recipe = session.get(DeploymentRecipe, recipe_id)
    if recipe is None or recipe.project_id != project_id:
        raise ApiError("NOT_FOUND", "巡检/部署配方不存在", status_code=404)
    if recipe.state == "draft":
        ensure_project_access(session, user, project_id, "engineer")
    return recipe_out(recipe)


@router.put("/projects/{project_id}/recipes/{recipe_id}")
def update_recipe(project_id: int, recipe_id: int, payload: RecipeCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    recipe = session.get(DeploymentRecipe, recipe_id, with_for_update=True)
    if recipe is None or recipe.project_id != project_id:
        raise ApiError("NOT_FOUND", "配方不存在", status_code=404)
    if recipe.mode != payload.mode:
        raise ApiError("INVALID_RECIPE", "不允许修改部署模式，请新建配方", status_code=400)
    if recipe.state == "draft":
        if payload.expected_updated_at != recipe.updated_at:
            raise ApiError("RECIPE_DRAFT_CHANGED", "草稿已有更新，请重新打开最新版本", status_code=409)
        if payload.save_as_draft:
            validate_recipe_draft(payload.spec)
        else:
            validate_recipe_spec(payload.spec, payload.mode)
        recipe.name = payload.name
        recipe.mode = payload.mode
        recipe.spec = payload.spec
        recipe.state = "draft" if payload.save_as_draft else "published"
        recipe.updated_at = utcnow()
        record_audit(session, action="recipe.draft_save" if payload.save_as_draft else "recipe.publish",
                     user=user, project_id=project_id, object_type="deployment_recipe", object_id=recipe.id,
                     detail={"version": recipe.version})
        session.commit()
        return recipe_out(recipe)
    if payload.expected_updated_at is not None:
        raise ApiError("RECIPE_DRAFT_CHANGED", "配方已发布，请重新打开配方", status_code=409)
    if payload.save_as_draft:
        validate_recipe_draft(payload.spec)
    else:
        validate_recipe_spec(payload.spec, payload.mode)
    parent_id = recipe.id
    # 已发布版本永久保留，现有部署、报告继续引用原始配方。
    recipe = DeploymentRecipe(
        project_id=project_id, product_version_id=recipe.product_version_id,
        name=payload.name, mode=recipe.mode, version=recipe.version + 1,
        spec=payload.spec, state="draft" if payload.save_as_draft else "published", created_by=user.id,
    )
    session.add(recipe)
    session.flush()
    record_audit(session, action="recipe.draft_create" if payload.save_as_draft else "recipe.update",
                 user=user, project_id=project_id, object_type="deployment_recipe", object_id=recipe.id,
                 detail={"version": recipe.version, "source_recipe_id": parent_id})
    session.commit()
    return recipe_out(recipe)
