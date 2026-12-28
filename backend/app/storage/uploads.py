"""Expire partial uploads before removing their staging files."""
import datetime as dt
import errno
import logging
from contextlib import contextmanager

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import ApiError
from app.models import Job, Project, UploadSession, utcnow
from app.storage.local import safe_filename, storage

logger = logging.getLogger(__name__)
_ACTIVE = ("INIT", "UPLOADING")
_FINAL = ("ABORTED", "EXPIRED", "COMPLETED", "FAILED")
_FINALIZE_TERMINAL_FAILURES = ("FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY")


@contextmanager
def upload_storage_write():
    try:
        yield
    except OSError as failure:
        if failure.errno not in {errno.ENOSPC, errno.EDQUOT}:
            raise
        raise ApiError("UPLOAD_STORAGE_FULL", "上传暂存空间不足，释放空间后可重试", status_code=507) from failure


def prepare_upload(session: Session, project_id: int, owner_id: int, filename: str, size: int, sha256: str,
                   guest_target: dict | None = None) -> UploadSession:
    settings = get_settings()
    if size > settings.max_upload_bytes:
        raise ApiError("FILE_TOO_LARGE", "超过单文件上传上限", status_code=413)
    limit = settings.project_upload_pending_bytes
    if limit > 0:
        session.execute(select(Project.id).where(Project.id == project_id).with_for_update()).scalar_one()
        reserved = int(session.scalar(select(func.coalesce(func.sum(UploadSession.size_bytes), 0)).where(
            UploadSession.project_id == project_id, UploadSession.state.in_(_ACTIVE),
        )))
        if reserved + size > limit:
            raise ApiError("UPLOAD_QUOTA_EXCEEDED", "项目待完成上传超过暂存配额", status_code=409,
                           details={"reserved_bytes": reserved, "requested_bytes": size, "limit_bytes": limit})
    upload = UploadSession(project_id=project_id, filename=safe_filename(filename), size_bytes=size, sha256_declared=sha256,
                           chunk_size=settings.chunk_size, state="INIT", received_chunks=[], created_by=owner_id,
                           guest_target=guest_target)
    session.add(upload)
    session.flush()
    with upload_storage_write():
        _, upload.temp_path = storage.new_upload_temp(upload.id)
    upload.state = "UPLOADING"
    return upload


def find_upload(session: Session, project_id: int, owner_id: int, session_id: str, *, lock: bool = False) -> UploadSession:
    upload = session.get(UploadSession, session_id, with_for_update=lock, populate_existing=lock)
    if (upload is None or upload.project_id != project_id or
            (upload.guest_target is not None and upload.created_by != owner_id)):
        raise ApiError("NOT_FOUND", "上传会话不存在", status_code=404)
    return upload


def upload_status(upload: UploadSession, session: Session | None = None) -> dict:
    missing = upload.state in _ACTIVE and (
        not upload.temp_path or not storage.object_path(upload.temp_path).is_file()
    )
    raw_phases = upload.phases if isinstance(upload.phases, dict) else {}
    upload_done = upload.state in {"FINALIZING", "COMPLETED"} or (upload.size_bytes == 0 and upload.state == "COMPLETED")
    percent = 100 if upload_done or (upload.size_bytes and (upload.received_bytes or 0) >= upload.size_bytes) else 0
    phases: dict[str, dict] = {}
    for key, default in (
        ("upload", {"status": "SUCCEEDED" if upload_done else ("RUNNING" if upload.state == "UPLOADING" else "PENDING"), "percent": int(percent or 0)}),
        ("hash", {"status": "PENDING", "percent": 0}),
        ("verify", {"status": "PENDING", "percent": 0}),
        ("analysis", {"status": "PENDING", "percent": 0}),
    ):
        patch = raw_phases.get(key)
        phases[key] = {**default, **patch} if isinstance(patch, dict) else dict(default)

    state = "MISSING" if missing else upload.state
    error: dict = dict(upload.finalize_error or {})
    if session is not None and upload.state == "FINALIZING" and upload.finalize_job_id:
        job = session.get(Job, upload.finalize_job_id)
        if job is not None and job.status in _FINALIZE_TERMINAL_FAILURES:
            state = "FAILED"
            if not error:
                job_error = job.error if isinstance(job.error, dict) else {}
                error = {k: v for k, v in job_error.items() if k in {"error_code", "message", "details"}}
                if not error:
                    error = {"error_code": "FINALIZE_FAILED", "message": f"后台最终化任务已终止（{job.status}）"}
    return {
        "id": upload.id, "filename": upload.filename, "size_bytes": upload.size_bytes, "chunk_size": upload.chunk_size,
        "sha256": upload.sha256_declared, "received_chunks": upload.received_chunks or [], "received_bytes": upload.received_bytes,
        "state": state, "artifact_id": upload.artifact_id, "guest_receipt": upload.guest_receipt,
        "phases": phases, "finalize_job_id": upload.finalize_job_id, "sha256_actual": upload.sha256_actual or None,
        "generation": upload.finalization_generation or 0, "error": error,
    }


def remove_staging(upload: UploadSession) -> bool:
    if not upload.temp_path:
        return True
    if upload.temp_path != f"uploads/{upload.id}.part":
        logger.error("Unexpected staging key for upload %s", upload.id)
        return False
    try:
        if upload.state in {"ABORTED", "EXPIRED"} and upload.guest_target is None:
            target = storage.artifact_relative(upload.project_id, upload.filename, upload_id=upload.id)
            storage.discard_upload_link(upload.temp_path, target)
        storage.delete(upload.temp_path)
    except OSError:
        logger.warning("Upload staging cleanup will retry for %s", upload.id, exc_info=True)
        return False
    upload.temp_path = ""
    return True


def reap_upload_sessions(session: Session) -> int:
    cutoff = utcnow() - dt.timedelta(seconds=get_settings().upload_session_ttl_seconds)
    uploads = session.scalars(select(UploadSession).where(or_(
        and_(UploadSession.state.in_(_ACTIVE), UploadSession.updated_at <= cutoff),
        and_(UploadSession.state.in_(_FINAL), UploadSession.temp_path != ""),
    )).order_by(UploadSession.updated_at).limit(100).with_for_update(skip_locked=True)).all()
    cleaned = 0
    if uploads:
        for upload in uploads:
            if upload.state in _ACTIVE:
                upload.state = "EXPIRED"
        session.commit()
        cleaned = sum(remove_staging(upload) for upload in uploads)
        session.commit()
    try:
        from app.product.finalize import recover_stalled_finalizations

        recover_stalled_finalizations(session)
    except Exception:
        logger.warning("Stalled upload finalize recovery failed", exc_info=True)
        session.rollback()
    return cleaned
