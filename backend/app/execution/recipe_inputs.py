"""Validate recipe references and resolve the worker's trusted local inputs."""
from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from app.config import get_settings
from app.errors import ApiError

_CREDENTIAL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_CREDENTIAL_MAX_BYTES = 8192


def recipe_step_credentials(step: dict, *, offline: bool) -> list[str]:
    names = step.get("credential_refs", [])
    if (not isinstance(names, list) or len(names) > 8 or
            any(not isinstance(name, str) or not _CREDENTIAL_NAME.fullmatch(name) for name in names) or
            len(set(names)) != len(names)):
        raise ApiError("INVALID_RECIPE", "每个步骤最多可引用 8 个不同的项目凭据名", status_code=422)
    if names and not offline:
        raise ApiError("INVALID_RECIPE", "项目凭据仅可用于要求隔离网络的离线配方", status_code=422)
    return names


def resolve_recipe_credentials(project_id: int, spec: dict) -> dict[str, bytes]:
    names = dict.fromkeys(
        name for step in spec.get("steps", []) for name in recipe_step_credentials(step, offline=spec.get("offline_only") is True)
    )
    if not names:
        return {}
    location = get_settings().recipe_credentials_dir
    if not location or os.name != "posix":
        raise ApiError("RECIPE_CREDENTIALS_UNAVAILABLE", "执行服务未配置项目凭据目录", status_code=409)

    result = {}
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root = os.open(location, directory_flags)
        try:
            directory = os.open(str(project_id), directory_flags, dir_fd=root)
        finally:
            os.close(root)
    except OSError:
        raise ApiError("RECIPE_CREDENTIALS_UNAVAILABLE", "执行服务未配置当前项目的凭据目录", status_code=409) from None
    try:
        for name in names:
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_nlink != 1:
                        raise OSError("invalid credential file")
                    data = source.read(_CREDENTIAL_MAX_BYTES + 1)
                    if not 0 < len(data) <= _CREDENTIAL_MAX_BYTES:
                        raise OSError("invalid credential length")
            except OSError:
                raise ApiError("RECIPE_CREDENTIAL_UNAVAILABLE", f"当前项目凭据不可用（{name}）", status_code=409) from None
            result[name] = data
    finally:
        os.close(directory)
    return result


def recipe_asset_entries(spec: dict, *, allow_historical: bool = False) -> list[tuple[str, str]]:
    entries = spec.get("assets", [])
    if allow_historical and entries is None:
        return []
    if not isinstance(entries, list) or len(entries) > 32:
        raise ApiError("INVALID_RECIPE", "assets 需要最多 32 项的数组", status_code=422)
    result = []
    seen = set()
    for entry in entries:
        if isinstance(entry, dict):
            name, digest = entry.get("name"), entry.get("sha256")
            if allow_historical and "sha256" not in entry:
                digest = ""
            elif not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ApiError("INVALID_RECIPE", "离线依赖需要完整的小写 SHA-256", status_code=422)
        else:
            name, digest = entry, ""
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,159}", name) or name in seen:
            raise ApiError("INVALID_RECIPE", "离线依赖文件名无效或重复", status_code=422)
        seen.add(name)
        result.append((name, digest))
    return result


def resolve_recipe_assets(spec: dict) -> list[tuple[Path, str]]:
    directory = Path(get_settings().runtime_assets_dir).resolve()
    assets = []
    for name, pinned_digest in recipe_asset_entries(spec, allow_historical=True):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ApiError("ASSET_UNAVAILABLE", f"离线依赖不可用（{name}）", status_code=409)
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if pinned_digest and digest != pinned_digest:
            raise ApiError("ASSET_DIGEST_MISMATCH", f"离线依赖 SHA-256 不符（{name}）", status_code=409)
        assets.append((path, digest))
    return assets
