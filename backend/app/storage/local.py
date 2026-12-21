from __future__ import annotations

import hashlib
import os
import re
import uuid
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

from app.config import get_settings
from app.errors import ApiError

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")


def safe_filename(name: str) -> str:
    base = os.path.basename(name.replace("\\", "/")).strip()
    base = _SAFE_NAME.sub("_", base)
    base = base.lstrip(".")
    return base[:180] or "artifact.bin"


class LocalStorage:
    """本地 NVMe 制品存储：流式写入、SHA-256 校验、路径约束。

    Storage 接口按对象键工作，后续替换 S3/MinIO 时只需实现同一组方法。
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.root = self.settings.storage_path
        for sub in ("artifacts", "uploads", "logs", "reports", "keys", "evidence"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    # --- 路径约束 ---------------------------------------------------------
    def _resolve(self, relative: str) -> Path:
        if relative.startswith(("/", "\\")) or ".." in Path(relative).parts:
            raise ApiError("INVALID_PATH", f"非法存储路径: {relative}", status_code=400)
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise ApiError("INVALID_PATH", "路径越界", status_code=400)
        return path

    def object_path(self, relative: str) -> Path:
        return self._resolve(relative)

    # --- 上传临时文件 -----------------------------------------------------
    def new_upload_temp(self, session_id: str) -> tuple[Path, str]:
        rel = f"uploads/{session_id}.part"
        path = self._resolve(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        return path, rel

    def append_chunk(self, relative: str, offset: int, data: bytes) -> int:
        path = self._resolve(relative)
        with open(path, "r+b") as fh:
            fh.seek(offset)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        return os.path.getsize(path)

    def chunk_matches(self, relative: str, offset: int, data: bytes) -> bool:
        with self._resolve(relative).open("rb") as stream:
            stream.seek(offset)
            return stream.read(len(data)) == data

    def hash_file(self, relative: str) -> str:
        path = self._resolve(relative)
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    # --- 制品发布 ---------------------------------------------------------
    def link_upload(self, temp_relative: str, target_relative: str) -> None:
        """Keep staged bytes until the caller commits the published artifact row."""
        src = self._resolve(temp_relative)
        dst = self._resolve(target_relative)
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
        except FileExistsError:
            if not dst.samefile(src):
                raise

    def discard_upload_link(self, temp_relative: str, target_relative: str) -> None:
        src = self._resolve(temp_relative)
        dst = self._resolve(target_relative)
        with suppress(FileNotFoundError):
            if dst.samefile(src):
                dst.unlink()

    def artifact_relative(self, project_id: int, filename: str, *, upload_id: str) -> str:
        return f"artifacts/p{project_id}/{uuid.UUID(upload_id).hex}-{safe_filename(filename)}"

    def log_relative(self, project_id: int, kind: str, name: str) -> str:
        return f"logs/p{project_id}/{kind}/{uuid.uuid4().hex[:10]}-{safe_filename(name)}.log"

    def write_text(self, relative: str, content: str) -> tuple[Path, str]:
        path = self._resolve(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(data)
        return path, hashlib.sha256(data).hexdigest()

    def write_bytes(self, relative: str, content: bytes) -> tuple[Path, str]:
        path = self._resolve(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content)
        return path, hashlib.sha256(content).hexdigest()

    def stream_read(self, relative: str) -> BinaryIO:
        path = self._resolve(relative)
        if not path.is_file():
            raise ApiError("NOT_FOUND", "存储对象不存在", status_code=404)
        return open(path, "rb")

    def delete(self, relative: str) -> None:
        try:
            path = self._resolve(relative)
        except ApiError:
            return
        if path.is_file():
            path.unlink(missing_ok=True)


storage = LocalStorage()
