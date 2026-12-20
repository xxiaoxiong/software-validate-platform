"""Resumable browser uploads to a fixed, authorized Guest file destination."""
from __future__ import annotations

import hashlib
import posixpath
from collections.abc import Callable

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.sandbox import _active_lifecycle_job, _get_sandbox, _reserve_file_transfer, _transfer_until_disconnect
from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.models import Sandbox, UploadSession, User
from app.sandbox.guest import check_guest_path
from app.sandbox.service import _ssh_connector, require_sandbox_open
from app.storage.local import storage
from app.storage.uploads import find_upload, prepare_upload, remove_staging, upload_status

router = APIRouter(tags=["sandbox"])
PATH = "/projects/{project_id}/sandboxes/{sandbox_id}/files/upload-sessions"


class GuestUploadInit(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    overwrite: bool = False


def _guest_identity(sandbox: Sandbox) -> str:
    key = (sandbox.gateway_config or {}).get("ssh_host_key")
    if not isinstance(key, str) or not key:
        raise ApiError("SSH_HOST_KEY_REQUIRED", "该 Guest 缺少已绑定的 SSH 主机公钥", status_code=409)
    return hashlib.sha256(f"{sandbox.domain_uuid}\n{key}".encode()).hexdigest()


def _bound_target(upload: UploadSession, guest: Sandbox) -> dict:
    target = upload.guest_target or {}
    if target.get("sandbox_id") != guest.id:
        raise ApiError("NOT_FOUND", "该沙箱没有此上传会话", status_code=404)
    if _guest_identity(guest) != target.get("identity"):
        raise ApiError("GUEST_UPLOAD_TARGET_CHANGED", "沙箱身份已变化，请新建文件上传", status_code=409)
    return target


@router.post(PATH, status_code=201)
def create_guest_upload(project_id: int, sandbox_id: int, payload: GuestUploadInit, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    guest = _get_sandbox(session, project_id, sandbox_id)
    require_sandbox_open(guest)
    if guest.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "文件传输需要运行中的沙箱", status_code=409)
    path = check_guest_path(payload.path)
    target = {"sandbox_id": sandbox_id, "path": path, "overwrite": payload.overwrite, "identity": _guest_identity(guest)}
    upload = prepare_upload(session, project_id, user.id, posixpath.basename(path), payload.size_bytes, payload.sha256, target)
    record_audit(session, action="sandbox.file_upload_init", user=user, project_id=project_id, object_type="sandbox",
                 object_id=sandbox_id, detail={"path": path, "size": upload.size_bytes, "session_id": upload.id})
    session.commit()
    return {"id": upload.id, "chunk_size": upload.chunk_size, "state": upload.state, "received_chunks": [], "received_bytes": 0}


@router.get(PATH + "/{session_id}")
def guest_upload_status(project_id: int, sandbox_id: int, session_id: str, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    guest = _get_sandbox(session, project_id, sandbox_id)
    upload = find_upload(session, project_id, user.id, session_id)
    _bound_target(upload, guest)
    return upload_status(upload)


@router.post(PATH + "/{session_id}/complete", status_code=201)
async def complete_guest_upload(project_id: int, sandbox_id: int, session_id: str, request: Request,
                                user: CurrentUser, session: DbSession) -> dict:
    return await _transfer_until_disconnect(request, _publish_guest_upload, project_id, sandbox_id, session_id, user, session)


def _publish_guest_upload(project_id: int, sandbox_id: int, session_id: str, user: User, session: DbSession,
                          checkpoint: Callable[[], None]) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    upload = find_upload(session, project_id, user.id, session_id, lock=True)
    guest = _get_sandbox(session, project_id, sandbox_id)
    target = _bound_target(upload, guest)
    if upload.state == "COMPLETED" and upload.guest_receipt is not None:
        return upload.guest_receipt
    if upload.state != "UPLOADING":
        raise ApiError("INVALID_STATE", "当前上传会话尚不可提交", status_code=409)
    if upload.received_bytes != upload.size_bytes:
        raise ApiError("MISSING_CHUNKS", "仍有分片未收到", status_code=409)
    guest = _reserve_file_transfer(session, project_id, sandbox_id)
    session.refresh(guest, with_for_update=True)
    require_sandbox_open(guest)
    if guest.state != "RUNNING" or _active_lifecycle_job(session, project_id, sandbox_id):
        raise ApiError("SANDBOX_OPERATION_ACTIVE", "请等待当前沙箱操作结束后继续传输", status_code=409)
    _bound_target(upload, guest)
    path = check_guest_path(target["path"])
    if not upload.temp_path or not storage.object_path(upload.temp_path).is_file():
        raise ApiError("UPLOAD_MISSING", "上传暂存已失效，请重新上传", status_code=409)

    with storage.stream_read(upload.temp_path) as source:
        hash_state = hashlib.sha256()
        while block := source.read(1024 * 1024):
            checkpoint()
            hash_state.update(block)
        digest = hash_state.hexdigest()
        if digest != upload.sha256_declared:
            upload.state = "ABORTED"
            session.commit()
            remove_staging(upload)
            session.commit()
            raise ApiError("CHECKSUM_MISMATCH", "上传文件的 SHA-256 与登记不符", status_code=422)
        source.seek(0)
        connector = _ssh_connector(session, guest)
        try:
            digest = connector.publish_file(source, path, upload.size_bytes, digest, overwrite=target["overwrite"], checkpoint=checkpoint)
        finally:
            connector.close()

    receipt = {"path": path, "bytes": upload.size_bytes, "sha256": digest}
    upload.state = "COMPLETED"
    upload.guest_receipt = receipt
    record_audit(session, action="sandbox.file_upload", user=user, project_id=project_id, object_type="sandbox",
                 object_id=sandbox_id, detail={**receipt, "session_id": upload.id})
    session.commit()
    remove_staging(upload)
    session.commit()
    return receipt
