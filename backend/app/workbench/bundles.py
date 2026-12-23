"""交付集合（DeliveryBundle）：多文件清单、角色、相对路径、冻结 manifest 摘要。"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Artifact, DeliveryBundle, Product, ProductVersion, User, utcnow

ROLES = ["image", "compose", "env", "script", "package", "config", "data", "docs", "binary", "other"]
MAX_FILES = 200
UNSAFE_KINDS = {"docker-archive", "oci-image", "tar", "offline-bundle", "rpm", "deb", "compose"}


def infer_role(kind: str, name: str = "") -> str:
    lower = (name or "").lower()
    if kind in {"docker-archive", "oci-image"}:
        return "image"
    if kind == "compose" or lower.endswith(("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")):
        return "compose"
    if kind == "script" or lower.endswith((".sh", ".py", ".bash")):
        return "script"
    if kind in {"deb", "rpm"} or lower.endswith((".deb", ".rpm")):
        return "package"
    if kind == "config":
        return "config"
    if kind == "binary":
        return "binary"
    if lower.endswith((".md", ".txt", ".pdf", ".rst")):
        return "docs"
    if lower.startswith(".env") or lower.endswith((".env", ".env.example")):
        return "env"
    return "other"


def normalize_logical_path(value: str) -> str:
    raw = (value or "").strip().replace("\\", "/")
    if not raw or len(raw) > 512 or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise ApiError("INVALID_BUNDLE_PATH", "交付文件相对路径无效", status_code=422)
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ApiError("INVALID_BUNDLE_PATH", f"交付文件必须使用相对路径：{raw}", status_code=422)
    normalized = posixpath.normpath(raw)
    if normalized in {".", ".."} or normalized.startswith("../") or "/../" in f"/{normalized}/":
        raise ApiError("INVALID_BUNDLE_PATH", f"交付文件路径不允许越界：{raw}", status_code=422)
    if normalized.startswith("/") or len(normalized) > 512:
        raise ApiError("INVALID_BUNDLE_PATH", f"交付文件相对路径无效：{raw}", status_code=422)
    return normalized


def canonical_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [
        {
            "artifact_id": int(item["artifact_id"]),
            "logical_path": item["logical_path"],
            "role": item.get("role") or "other",
            "sha256": item.get("sha256", ""),
            "size_bytes": int(item.get("size_bytes", 0)),
            "kind": item.get("kind", ""),
            "name": item.get("name", ""),
        }
        for item in files
    ]
    return sorted(rows, key=lambda row: row["logical_path"])


def compute_manifest(files: list[dict[str, Any]]) -> str:
    rows = canonical_files(files)
    encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _artifact_unsafe(artifact: Artifact) -> str:
    analysis = artifact.analysis or {}
    safety = analysis.get("safety") or {}
    if safety.get("safe_to_deploy") is False:
        violations = safety.get("violations") or []
        return "交付文件未通过归档安全检查" + (f"：{'；'.join(violations[:3])}" if violations else "")
    if analysis.get("status") == "UNVERIFIED" and artifact.kind in UNSAFE_KINDS:
        errors = analysis.get("errors") or []
        return "交付文件分析未通过" + (f"：{'；'.join(str(e) for e in errors[:2])}" if errors else "")
    return ""


def build_file_entries(session: Session, project_id: int, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise ApiError("INVALID_BUNDLE", "files 必须是数组", status_code=422)
    if len(entries) > MAX_FILES:
        raise ApiError("INVALID_BUNDLE", f"单个交付包最多 {MAX_FILES} 个文件", status_code=422)
    result: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_artifacts: set[int] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ApiError("INVALID_BUNDLE", f"files[{index}] 需要对象", status_code=422)
        try:
            artifact_id = int(entry.get("artifact_id"))
        except (TypeError, ValueError):
            raise ApiError("INVALID_BUNDLE", f"files[{index}].artifact_id 无效", status_code=422) from None
        artifact = session.get(Artifact, artifact_id)
        if artifact is None or artifact.project_id != project_id:
            raise ApiError("NOT_FOUND", f"当前项目找不到制品 #{artifact_id}", status_code=404)
        if not artifact.sha256 or len(artifact.sha256) != 64:
            raise ApiError("ARTIFACT_DIGEST_REQUIRED", f"制品 {artifact.name} 缺少完整摘要，不能加入交付包", status_code=409)
        if artifact.state not in {"READY", "ANALYZED_WITH_WARNINGS"}:
            raise ApiError("ARTIFACT_NOT_READY", f"制品 {artifact.name} 仍在分析或未就绪", status_code=409)
        unsafe = _artifact_unsafe(artifact)
        if unsafe:
            raise ApiError("ARTIFACT_UNSAFE", f"{artifact.name}：{unsafe}", status_code=409)
        if artifact_id in seen_artifacts:
            raise ApiError("DUPLICATE_ARTIFACT", f"制品 {artifact.name} 在交付包中重复引用", status_code=409)
        logical_path = normalize_logical_path(entry.get("logical_path") or artifact.name)
        if logical_path in seen_paths:
            raise ApiError("DUPLICATE_PATH", f"交付包内路径冲突：{logical_path}；同名文件请放入不同目录", status_code=409)
        role = str(entry.get("role") or infer_role(artifact.kind, logical_path))
        if role not in ROLES:
            raise ApiError("INVALID_BUNDLE", f"不支持的交付文件角色：{role}", status_code=422)
        seen_paths.add(logical_path)
        seen_artifacts.add(artifact_id)
        result.append({
            "artifact_id": artifact.id, "logical_path": logical_path, "role": role, "sha256": artifact.sha256,
            "size_bytes": artifact.size_bytes, "kind": artifact.kind, "name": artifact.name,
        })
    return canonical_files(result)


def resolve_product_version(
    session: Session, project_id: int, *, version_id: int | None, product_id: int | None,
    product_name: str = "", version_name: str = "",
) -> tuple[Product | None, ProductVersion | None]:
    if version_id:
        version = session.get(ProductVersion, version_id)
        product = session.get(Product, version.product_id) if version else None
        if version is None or product is None or product.project_id != project_id:
            raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
        return product, version
    if product_id:
        product = session.get(Product, product_id)
        if product is None or product.project_id != project_id:
            raise ApiError("NOT_FOUND", "产品不存在", status_code=404)
        if not version_name.strip():
            return product, None
        existing = session.scalar(select(ProductVersion).where(
            ProductVersion.product_id == product.id, ProductVersion.version == version_name.strip()[:64]))
        if existing:
            return product, existing
        version = ProductVersion(product_id=product.id, version=version_name.strip()[:64])
        session.add(version)
        session.flush()
        return product, version
    name = product_name.strip()[:160]
    version_text = version_name.strip()[:64]
    if not name or not version_text:
        return None, None
    product = session.scalar(select(Product).where(Product.project_id == project_id, Product.name == name).order_by(Product.id))
    if product is None:
        product = Product(project_id=project_id, name=name)
        session.add(product)
        session.flush()
    version = session.scalar(select(ProductVersion).where(
        ProductVersion.product_id == product.id, ProductVersion.version == version_text))
    if version is None:
        version = ProductVersion(product_id=product.id, version=version_text)
        session.add(version)
        session.flush()
    return product, version


def bundle_to_dict(bundle: DeliveryBundle, *, include_artifact: bool = False) -> dict[str, Any]:
    data = {
        "id": bundle.id,
        "project_id": bundle.project_id,
        "product_version_id": bundle.product_version_id,
        "name": bundle.name,
        "version": bundle.version,
        "state": bundle.state,
        "revision": bundle.revision,
        "files": bundle.files or [],
        "manifest_sha256": bundle.manifest_sha256,
        "notes": bundle.notes,
        "total_bytes": sum(int(item.get("size_bytes") or 0) for item in (bundle.files or [])),
        "published_at": bundle.published_at.isoformat() if bundle.published_at else None,
        "created_at": bundle.created_at.isoformat() if bundle.created_at else None,
        "updated_at": bundle.updated_at.isoformat() if bundle.updated_at else None,
    }
    return data


def create_bundle(
    session: Session, *, project_id: int, user: User, name: str, files: list[dict[str, Any]],
    version_id: int | None = None, product_id: int | None = None, product_name: str = "", version_name: str = "",
    notes: str = "",
) -> DeliveryBundle:
    product, version = resolve_product_version(
        session, project_id, version_id=version_id, product_id=product_id, product_name=product_name, version_name=version_name)
    entries = build_file_entries(session, project_id, files)
    if not entries:
        raise ApiError("BUNDLE_EMPTY", "交付包至少需要一个已上传文件", status_code=422)
    version_number = 1
    if version is not None:
        latest = session.scalar(select(func.max(DeliveryBundle.version)).where(
            DeliveryBundle.project_id == project_id, DeliveryBundle.product_version_id == version.id,
            DeliveryBundle.name == (name or version.version)))
        version_number = int(latest or 0) + 1
    bundle = DeliveryBundle(
        project_id=project_id, product_version_id=version.id if version else None,
        name=(name or (version.version if version else "交付包")).strip()[:160],
        version=version_number, state="draft", revision=1, files=entries, notes=notes[:4000], created_by=user.id,
    )
    session.add(bundle)
    session.flush()
    return bundle


def update_bundle(
    session: Session, bundle: DeliveryBundle, *, expected_revision: int, name: str | None = None,
    files: list[dict[str, Any]] | None = None, notes: str | None = None, product_version_id: int | None = None,
) -> DeliveryBundle:
    if bundle.state != "draft":
        raise ApiError("BUNDLE_PUBLISHED", "已发布交付包不可修改；请创建新版本", status_code=409)
    if expected_revision is not None and expected_revision != bundle.revision:
        raise ApiError("BUNDLE_STALE", "交付包已被更新，请重新读取最新草稿", status_code=409)
    if product_version_id is not None:
        version = session.get(ProductVersion, product_version_id)
        product = session.get(Product, version.product_id) if version else None
        if version is None or product is None or product.project_id != bundle.project_id:
            raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
        for item in bundle.files or []:
            artifact = session.get(Artifact, item["artifact_id"])
            if artifact and artifact.product_version_id not in (None, version.id):
                raise ApiError("VERSION_MISMATCH", "交付文件已绑定其它产品版本", status_code=409)
        bundle.product_version_id = version.id
    if files is not None:
        entries = build_file_entries(session, bundle.project_id, files)
        if not entries:
            raise ApiError("BUNDLE_EMPTY", "交付包至少需要一个已上传文件", status_code=422)
        bundle.files = entries
    if name is not None and name.strip():
        bundle.name = name.strip()[:160]
    if notes is not None:
        bundle.notes = notes[:4000]
    bundle.revision += 1
    bundle.updated_at = utcnow()
    session.flush()
    return bundle


def publish_bundle(session: Session, bundle: DeliveryBundle, user: User) -> DeliveryBundle:
    if bundle.state == "published":
        return bundle
    if bundle.state != "draft":
        raise ApiError("BUNDLE_STATE", "交付包当前状态不能发布", status_code=409)
    files = bundle.files or []
    if not files:
        raise ApiError("BUNDLE_EMPTY", "交付包为空，不能发布", status_code=409)
    if bundle.product_version_id is None:
        raise ApiError("BUNDLE_PRODUCT_REQUIRED", "发布前需要绑定产品与版本（产品或版本名）", status_code=409)
    version = session.get(ProductVersion, bundle.product_version_id)
    product = session.get(Product, version.product_id) if version else None
    if version is None or product is None or product.project_id != bundle.project_id:
        raise ApiError("NOT_FOUND", "交付包绑定的产品版本不存在", status_code=404)
    seen_paths: set[str] = set()
    verified: list[dict[str, Any]] = []
    for item in files:
        artifact = session.get(Artifact, item.get("artifact_id"))
        if artifact is None or artifact.project_id != bundle.project_id:
            raise ApiError("NOT_FOUND", "交付包引用了不存在或跨项目的文件", status_code=404)
        if not artifact.sha256 or not re.fullmatch(r"[a-f0-9]{64}", artifact.sha256):
            raise ApiError("ARTIFACT_DIGEST_REQUIRED", f"文件 {artifact.name} 缺少完整 SHA-256，不能发布", status_code=409)
        if item.get("sha256") and item["sha256"] != artifact.sha256:
            raise ApiError("ARTIFACT_CHANGED", f"文件 {artifact.name} 摘要与清单不一致", status_code=409)
        if artifact.product_version_id is not None and artifact.product_version_id != version.id:
            raise ApiError("VERSION_MISMATCH", f"文件 {artifact.name} 属于其它产品版本", status_code=409)
        if artifact.state not in {"READY", "ANALYZED_WITH_WARNINGS"}:
            raise ApiError("ARTIFACT_NOT_READY", f"文件 {artifact.name} 尚未完成分析", status_code=409)
        unsafe = _artifact_unsafe(artifact)
        if unsafe:
            raise ApiError("ARTIFACT_UNSAFE", f"{artifact.name}：{unsafe}", status_code=409)
        path = normalize_logical_path(item.get("logical_path") or artifact.name)
        if path in seen_paths:
            raise ApiError("DUPLICATE_PATH", f"交付包内路径冲突：{path}", status_code=409)
        seen_paths.add(path)
        if artifact.product_version_id is None:
            artifact.product_version_id = version.id
        verified.append({
            "artifact_id": artifact.id, "logical_path": path,
            "role": item.get("role") or infer_role(artifact.kind, path),
            "sha256": artifact.sha256, "size_bytes": artifact.size_bytes, "kind": artifact.kind, "name": artifact.name,
        })
    bundle.files = canonical_files(verified)
    bundle.manifest_sha256 = compute_manifest(bundle.files)
    bundle.state = "published"
    bundle.published_at = utcnow()
    bundle.published_by = user.id
    bundle.revision += 1
    session.flush()
    return bundle


def revise_bundle(session: Session, bundle: DeliveryBundle, user: User) -> DeliveryBundle:
    if bundle.state != "published":
        raise ApiError("BUNDLE_NOT_PUBLISHED", "只有已发布交付包可以创建修订草稿", status_code=409)
    latest = session.scalar(select(func.max(DeliveryBundle.version)).where(
        DeliveryBundle.project_id == bundle.project_id, DeliveryBundle.product_version_id == bundle.product_version_id,
        DeliveryBundle.name == bundle.name))
    copy = DeliveryBundle(
        project_id=bundle.project_id, product_version_id=bundle.product_version_id, name=bundle.name,
        version=int(latest or bundle.version) + 1, state="draft", revision=1, files=list(bundle.files or []),
        notes=bundle.notes, created_by=user.id,
    )
    session.add(copy)
    session.flush()
    return copy


def resolve_bundle(session: Session, project_id: int, bundle_id: int) -> DeliveryBundle:
    bundle = session.get(DeliveryBundle, bundle_id)
    if bundle is None or bundle.project_id != project_id:
        raise ApiError("NOT_FOUND", "交付包不存在", status_code=404)
    return bundle


def bundle_artifacts(session: Session, bundle: DeliveryBundle) -> list[tuple[Artifact, dict[str, Any]]]:
    result = []
    for item in bundle.files or []:
        artifact = session.get(Artifact, item["artifact_id"])
        if artifact is None or artifact.project_id != bundle.project_id:
            raise ApiError("BUNDLE_ARTIFACT_MISSING", f"交付包文件缺失：{item.get('logical_path')}", status_code=409)
        if artifact.sha256 != item.get("sha256"):
            raise ApiError("BUNDLE_ARTIFACT_CHANGED", f"交付文件摘要已变化：{item.get('logical_path')}", status_code=409)
        result.append((artifact, item))
    return result
