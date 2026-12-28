"""产品名称/版本建议与项目内去重解析（B06）。"""
from __future__ import annotations

import posixpath
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Product, ProductVersion, Project

_ARCHIVE_SUFFIXES = (
    ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tgz", ".tbz2", ".txz",
    ".tar", ".zip", ".rpm", ".deb", ".gz", ".bz2", ".xz", ".zst",
    ".bin", ".run", ".py", ".sh", ".yaml", ".yml",
)
_VERSION_RE = re.compile(r"(?<![A-Za-z0-9])(?:v)?(\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.]+)?)(?![A-Za-z0-9])")
_PLATFORM_TOKENS = {
    "linux", "windows", "win", "win64", "darwin", "macos", "osx",
    "amd64", "x86_64", "x86-64", "x86", "i386", "i686", "386",
    "arm64", "aarch64", "arm", "armv7", "armv7l", "noarch", "universal",
    "el7", "el8", "el9",
}


def normalize_product_name(name: str) -> str:
    return " ".join(str(name or "").split())


def _score_filename(name: str) -> tuple[int, int]:
    base = posixpath.basename(name.replace("\\", "/")).lower()
    score = 0
    if base.endswith((".tar.gz", ".tgz")):
        score += 30
    elif base.endswith((".tar", ".zip", ".rpm", ".deb")):
        score += 25
    if any(word in base for word in ("docker", "compose", "install", "setup", "bundle", "image")):
        score += 15
    if base.endswith((".md", ".txt", ".pdf", ".sha256", ".sig", ".log")):
        score -= 60
    return score, len(base)


def suggest_from_filenames(filenames: list[str]) -> dict[str, Any]:
    clean_files = [str(item).strip() for item in (filenames or []) if str(item or "").strip()]
    if not clean_files:
        return {"product_name": "交付软件", "version": "1.0.0", "confidence": 0.6, "source": "filename"}
    chosen = max(clean_files, key=_score_filename)
    stem = posixpath.basename(chosen.replace("\\", "/"))
    lower = stem.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            stem = stem[: -len(suffix)]
            lower = lower[: -len(suffix)]
            break

    version = ""
    match = _VERSION_RE.search(stem)
    if match:
        version = match.group(1)
        for _ in range(3):
            stripped = re.sub(r"[.-](?:x86_64|x86-64|amd64|aarch64|arm64|i386|noarch)$", "", version, flags=re.IGNORECASE)
            stripped = re.sub(r"(?:-(?:linux|windows|win64|darwin|macos))+$", "", stripped, flags=re.IGNORECASE)
            if stripped == version:
                break
            version = stripped
        remainder = stem[: match.start()] + " " + stem[match.end():]
    else:
        remainder = stem

    tokens = [tok for tok in re.split(r"[\s_\-]+", remainder) if tok]
    name_tokens = [tok for tok in tokens if tok.lower() not in _PLATFORM_TOKENS and not tok.lower().endswith(".")]
    product_name = normalize_product_name(" ".join(name_tokens)).strip(" .-_")
    if not product_name:
        fallback_tokens = [tok for tok in re.split(r"[\s_\-]+", remainder) if tok and tok.lower() not in {"linux", "amd64", "x86_64"}]
        product_name = normalize_product_name(" ".join(fallback_tokens)).strip(" .-_") or "交付软件"
    product_name = product_name[:160]
    version = (version or "1.0.0")[:64]
    if match and name_tokens:
        confidence = 0.85
    elif match:
        confidence = 0.7
    elif name_tokens:
        confidence = 0.65
    else:
        confidence = 0.6
    return {"product_name": product_name, "version": version, "confidence": confidence, "source": "filename"}


def find_or_resolve_product_version(
    session: Session,
    project_id: int,
    product_name: str,
    version_name: str,
    user_id: int,
    *,
    create: bool = True,
) -> tuple[Product, ProductVersion, bool, bool]:
    """项目内按名称（忽略大小写）与版本号精确复用或创建；项目行锁保证并发不重复建同名对象。"""
    session.execute(select(Project.id).where(Project.id == project_id).with_for_update())
    name = normalize_product_name(product_name)[:160] or "交付软件"
    ver = normalize_product_name(version_name)[:64] or "1.0.0"

    product = session.scalars(
        select(Product)
        .where(Product.project_id == project_id, func.lower(func.btrim(Product.name)) == name.lower())
        .order_by(Product.id)
        .limit(1)
    ).first()
    created_product = False
    if product is None:
        if not create:
            raise ApiError("NOT_FOUND", "产品不存在", status_code=404)
        product = Product(project_id=project_id, name=name, description="")
        session.add(product)
        session.flush()
        created_product = True

    version = session.scalar(
        select(ProductVersion).where(ProductVersion.product_id == product.id, ProductVersion.version == ver)
    )
    created_version = False
    if version is None:
        if not create:
            raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
        version = ProductVersion(product_id=product.id, version=ver, notes="")
        session.add(version)
        session.flush()
        created_version = True
    return product, version, created_product, created_version
