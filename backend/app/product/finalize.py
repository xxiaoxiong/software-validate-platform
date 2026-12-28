"""上传异步最终化（A11）：流式哈希校验、原子硬链接发布、安全分析与崩溃恢复。"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import Artifact, Job, UploadSession, User, utcnow
from app.product.analysis import analyze_file, normalize_arch
from app.storage.local import storage
from app.storage.uploads import upload_storage_write

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")
TERMINAL_FAILURE_JOB_STATUSES = ("FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY")
_DETERMINISTIC_REJECT_CODES = {"CHECKSUM_MISMATCH", "UNSAFE_ARCHIVE"}


def _default_phases() -> dict[str, Any]:
    return {
        "upload": {"status": "SUCCEEDED", "percent": 100},
        "hash": {"status": "PENDING", "percent": 0},
        "verify": {"status": "PENDING"},
        "analysis": {"status": "PENDING"},
    }


def _merge_phases(current: dict | None, **updates: dict[str, Any]) -> dict[str, Any]:
    merged = _default_phases()
    for key, value in (current or {}).items():
        if isinstance(value, dict):
            merged[key] = {**merged.get(key, {}), **value}
        else:
            merged[key] = value
    for key, patch in updates.items():
        base = dict(merged.get(key) or {})
        base.update(patch)
        merged[key] = base
    return merged


def _archive_rejection_reason(analysis: dict[str, Any], kind: str) -> str:
    """提取需要拒绝整个上传的归档安全违规；普通分析告警返回空串（进入 ANALYZED_WITH_WARNINGS）。"""
    analysis = analysis if isinstance(analysis, dict) else {}
    safety = analysis.get("safety") if isinstance(analysis.get("safety"), dict) else {}
    security = analysis.get("security") if isinstance(analysis.get("security"), dict) else {}
    details = analysis.get("details") if isinstance(analysis.get("details"), dict) else {}
    violations: list[Any] = []
    if safety.get("safe_to_deploy") is False:
        violations.extend(safety.get("violations") or [])
    if analysis.get("status") == "REJECTED":
        violations.extend(analysis.get("violations") or details.get("violations") or [])
    if security.get("safe") is False or security.get("safe_to_deploy") is False:
        violations.extend(security.get("violations") or [])
    if not violations and isinstance(analysis.get("violations"), list) and analysis.get("violations"):
        if safety.get("safe_to_deploy") is not True:
            violations.extend(analysis["violations"])
    clean = [str(item)[:240] for item in violations if str(item).strip()]
    if clean:
        return "；".join(clean[:4])[:800]
    if analysis.get("status") == "REJECTED":
        return "归档安全策略拒绝该制品"
    return ""


def _actor(session: Session, user_id: int | None) -> User | None:
    return session.get(User, user_id) if user_id else None


def _delete_unreferenced_target(session: Session, target_rel: str) -> None:
    if not target_rel:
        return
    referenced = session.scalar(select(func.count(Artifact.id)).where(Artifact.storage_path == target_rel)) or 0
    if not referenced:
        try:
            storage.delete(target_rel)
        except OSError:
            logger.warning("Failed to remove unreferenced finalized target %s", target_rel)


def _fail_upload(
    upload_id: str,
    generation: int,
    *,
    code: str,
    message: str,
    abort: bool,
    cleanup_temp: bool,
    phase_patches: dict[str, dict[str, Any]] | None = None,
    detail_extra: dict[str, Any] | None = None,
    sha_actual: str = "",
) -> None:
    with SessionLocal() as session:
        upload = session.get(UploadSession, upload_id, with_for_update=True, populate_existing=True)
        if upload is None:
            session.commit()
            return
        if generation is not None and generation != (upload.finalization_generation or 0):
            session.commit()
            return
        if upload.state == "COMPLETED":
            session.commit()
            return
        upload.state = "ABORTED" if abort else "FAILED"
        upload.finalize_error = {"error_code": code, "message": message[:1000]}
        if sha_actual:
            upload.sha256_actual = sha_actual
        patches = dict(phase_patches or {})
        patches["analysis"] = {**patches.get("analysis", {}), "status": "FAILED" if abort else patches.get("analysis", {}).get("status", "PENDING")}
        upload.phases = _merge_phases(upload.phases, **patches)
        if cleanup_temp and upload.temp_path:
            try:
                storage.delete(upload.temp_path)
            except OSError:
                logger.warning("Failed to delete untrusted staging for upload %s", upload.id)
            upload.temp_path = ""
        upload.updated_at = utcnow()
        detail = {"error_code": code, "size": upload.size_bytes, "generation": upload.finalization_generation}
        detail.update(detail_extra or {})
        record_audit(
            session,
            action="artifact.finalize_failed",
            user=_actor(session, upload.created_by),
            project_id=upload.project_id,
            object_type="upload_session",
            object_id=upload.id,
            outcome="FAILED",
            error_code=code,
            detail=detail,
        )
        emit_event(
            "artifact.finalize.failed",
            message,
            session=session,
            dedupe_key=f"artifact.finalize.failed:{upload.id}:g{generation}:{code}",
            outcome="FAILED",
            error_code=code,
            project_id=upload.project_id,
            object_type="upload_session",
            object_id=upload.id,
            attributes={"generation": upload.finalization_generation},
            evidence_refs=[f"upload:{upload.id}"],
        )
        session.commit()


def _write_hash_progress(upload_id: str, generation: int, percent: int) -> None:
    with SessionLocal() as session:
        upload = session.get(UploadSession, upload_id)
        if upload is not None and upload.state == "FINALIZING" and (upload.finalization_generation or 0) == generation:
            upload.phases = _merge_phases(upload.phases, hash={"status": "RUNNING", "percent": max(0, min(100, percent))})
            upload.updated_at = utcnow()
            session.commit()


def finalize_upload(upload_id: str, generation: int | None, job: Job | None = None) -> dict[str, Any]:
    job_id = job.id if job is not None else None
    with SessionLocal() as session:
        upload = session.get(UploadSession, upload_id, with_for_update=True, populate_existing=True)
        if upload is None:
            raise ApiError("NOT_FOUND", "上传会话不存在", status_code=404)
        if upload.state == "COMPLETED" and upload.artifact_id:
            artifact_id = upload.artifact_id
            session.commit()
            return {"artifact_id": artifact_id, "state": "COMPLETED", "idempotent": True}
        current_gen = upload.finalization_generation or 0
        if generation is not None and generation != current_gen:
            session.commit()
            return {"skipped": True, "reason": "stale_generation"}
        generation = current_gen
        if upload.state not in ("FINALIZING", "UPLOADING"):
            err = upload.finalize_error or {}
            code = str(err.get("error_code") or "")
            if code in _DETERMINISTIC_REJECT_CODES:
                raise ApiError(code, err.get("message") or "上传内容未通过校验", status_code=422)
            raise ApiError("INVALID_STATE", f"上传会话状态 {upload.state} 不允许 finalize", status_code=409)
        upload.state = "FINALIZING"
        upload.phases = _merge_phases(upload.phases, hash={"status": "RUNNING", "percent": 0})
        upload.updated_at = utcnow()
        temp_path = upload.temp_path
        size_bytes = int(upload.size_bytes or 0)
        filename = upload.filename
        project_id = upload.project_id
        owner_id = upload.created_by
        params = dict((upload.phases or {}).get("request") or {})
        declared = (upload.sha256_declared or str(params.get("sha256") or "")).lower()
        kind = str(params.get("kind") or "binary")
        session.commit()

    digest = hashlib.sha256()
    measured = 0
    started = time.monotonic()
    last_progress = started
    path = storage.object_path(temp_path) if temp_path else None
    try:
        fh = open(path, "rb") if path is not None else None
    except OSError:
        fh = None
    if fh is None:
        _fail_upload(
            upload_id, generation, code="UPLOAD_DATA_LOST", message="暂存数据缺失或长度不符",
            abort=False, cleanup_temp=False,
            phase_patches={"hash": {"status": "FAILED", "percent": 0}},
        )
        raise ApiError("UPLOAD_DATA_LOST", "暂存数据缺失或长度不符", status_code=409)
    try:
        with fh:
            while True:
                block = fh.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
                measured += len(block)
                now = time.monotonic()
                if now - last_progress >= 2.0:
                    percent = int(measured * 100 / size_bytes) if size_bytes > 0 else 100
                    _write_hash_progress(upload_id, generation, percent)
                    last_progress = now
    except OSError:
        _fail_upload(
            upload_id, generation, code="UPLOAD_DATA_LOST", message="暂存数据读取失败",
            abort=False, cleanup_temp=False,
            phase_patches={"hash": {"status": "FAILED", "percent": 0}},
        )
        raise ApiError("UPLOAD_DATA_LOST", "暂存数据读取失败", status_code=409) from None

    actual_sha = digest.hexdigest()
    if measured != size_bytes:
        _fail_upload(
            upload_id, generation, code="UPLOAD_DATA_LOST",
            message=f"暂存数据长度不符（期望 {size_bytes}，实际 {measured}）",
            abort=False, cleanup_temp=False,
            phase_patches={"hash": {"status": "FAILED", "percent": 0}},
            detail_extra={"actual_size": measured},
        )
        raise ApiError("UPLOAD_DATA_LOST", "暂存数据缺失或长度不符", status_code=409)

    if declared and declared != actual_sha:
        _fail_upload(
            upload_id, generation, code="CHECKSUM_MISMATCH", message="SHA-256 校验失败，已丢弃上传内容",
            abort=False, cleanup_temp=True,
            phase_patches={
                "hash": {"status": "SUCCEEDED", "percent": 100, "sha256": actual_sha},
                "verify": {"status": "FAILED"},
            },
            detail_extra={"expected_sha256": declared, "actual_sha256": actual_sha},
            sha_actual=actual_sha,
        )
        raise ApiError("CHECKSUM_MISMATCH", "SHA-256 校验失败，已丢弃上传内容", status_code=422)

    target_rel = storage.artifact_relative(project_id, filename, upload_id=upload_id)
    try:
        with upload_storage_write():
            try:
                storage.link_upload(temp_path, target_rel)
            except FileExistsError:
                _delete_unreferenced_target_before_link(upload_id, target_rel)
                storage.link_upload(temp_path, target_rel)
    except ApiError as exc:
        _fail_upload(
            upload_id, generation, code=exc.error_code, message=exc.message,
            abort=False, cleanup_temp=False,
            phase_patches={"hash": {"status": "SUCCEEDED", "percent": 100, "sha256": actual_sha}, "verify": {"status": "FAILED"}},
            detail_extra={"actual_sha256": actual_sha},
            sha_actual=actual_sha,
        )
        raise

    with SessionLocal() as session:
        upload = session.get(UploadSession, upload_id)
        if upload is not None and (upload.finalization_generation or 0) == generation and upload.state == "FINALIZING":
            upload.sha256_actual = actual_sha
            upload.phases = _merge_phases(
                upload.phases,
                hash={"status": "SUCCEEDED", "percent": 100, "sha256": actual_sha},
                verify={"status": "SUCCEEDED", "percent": 100},
                analysis={"status": "RUNNING", "percent": 0},
            )
            upload.updated_at = utcnow()
            session.commit()

    analysis = analyze_file(str(storage.object_path(target_rel)), kind, filename)
    rejection = _archive_rejection_reason(analysis, kind)
    if rejection:
        temp_to_clean = ""
        failed_marked = False
        with SessionLocal() as session:
            upload = session.get(UploadSession, upload_id, with_for_update=True, populate_existing=True)
            if upload is not None and (upload.finalization_generation or 0) == generation and upload.state == "FINALIZING":
                _delete_unreferenced_target(session, target_rel)
                upload.state = "FAILED"
                upload.finalize_error = {"error_code": "UNSAFE_ARCHIVE", "message": rejection[:1000]}
                upload.phases = _merge_phases(upload.phases, analysis={"status": "FAILED"}, verify={"status": "SUCCEEDED", "percent": 100})
                upload.updated_at = utcnow()
                temp_to_clean = upload.temp_path
                upload.temp_path = ""
                record_audit(
                    session,
                    action="artifact.finalize_failed",
                    user=_actor(session, upload.created_by),
                    project_id=upload.project_id,
                    object_type="upload_session",
                    object_id=upload.id,
                    outcome="FAILED",
                    error_code="UNSAFE_ARCHIVE",
                    detail={"error_code": "UNSAFE_ARCHIVE", "kind": kind, "generation": generation, "size": size_bytes},
                )
                emit_event(
                    "artifact.finalize.failed", rejection, session=session,
                    dedupe_key=f"artifact.finalize.failed:{upload_id}:g{generation}:UNSAFE_ARCHIVE",
                    outcome="FAILED", error_code="UNSAFE_ARCHIVE", project_id=project_id,
                    object_type="upload_session", object_id=upload_id,
                    attributes={"generation": generation}, evidence_refs=[f"upload:{upload_id}"],
                )
                session.commit()
                failed_marked = True
        if temp_to_clean:
            try:
                storage.delete(temp_to_clean)
            except OSError:
                logger.warning("Failed to clean unsafe staging for upload %s", upload_id)
        if not failed_marked:
            with SessionLocal() as cleanup_session:
                _delete_unreferenced_target(cleanup_session, target_rel)
                cleanup_session.commit()
        raise ApiError("UNSAFE_ARCHIVE", rejection, status_code=422)

    with SessionLocal() as session:
        upload = session.get(UploadSession, upload_id, with_for_update=True, populate_existing=True)
        if upload is None:
            session.rollback()
            return {"skipped": True, "reason": "upload_missing"}
        if (upload.finalization_generation or 0) != generation:
            _delete_unreferenced_target(session, target_rel)
            session.commit()
            return {"skipped": True, "reason": "superseded"}
        if upload.state == "COMPLETED" and upload.artifact_id:
            existing_id = upload.artifact_id
            session.commit()
            return {"artifact_id": existing_id, "state": "COMPLETED", "idempotent": True}
        if upload.state != "FINALIZING":
            _delete_unreferenced_target(session, target_rel)
            session.commit()
            return {"skipped": True, "reason": "upload_state_changed"}
        if job_id is not None:
            current_job = session.get(Job, job_id)
            if current_job is not None and current_job.cancel_requested:
                _delete_unreferenced_target(session, target_rel)
                session.commit()
                raise ApiError("CANCELLED", "上传最终化已被取消", status_code=409)

        artifact = session.get(Artifact, upload.artifact_id) if upload.artifact_id else None
        if artifact is None:
            artifact = Artifact(project_id=project_id, uploaded_by=owner_id)
            session.add(artifact)
        artifact.product_version_id = params.get("product_version_id")
        artifact.name = str(params.get("name") or filename)[:256]
        artifact.kind = kind
        artifact.arch = normalize_arch(params.get("arch"))
        artifact.os_family = params.get("os_family") or ""
        artifact.deployment_mode = params.get("deployment_mode") or ""
        artifact.size_bytes = size_bytes
        artifact.sha256 = actual_sha
        artifact.storage_path = target_rel
        artifact.analysis = analysis
        artifact.uploaded_by = owner_id
        artifact.finalize_job_id = job_id
        artifact.finalize_error = {}
        artifact.state = "READY" if analysis.get("status") == "OK" else "ANALYZED_WITH_WARNINGS"
        if "architectures" in analysis or not artifact.arch:
            artifact.arch = normalize_arch(analysis.get("architecture"))
        if not artifact.os_family:
            artifact.os_family = analysis.get("os", "")
        session.flush()

        upload.state = "COMPLETED"
        upload.artifact_id = artifact.id
        upload.sha256_actual = actual_sha
        if job_id is not None:
            upload.finalize_job_id = job_id
        upload.finalize_error = {}
        upload.phases = _merge_phases(
            upload.phases,
            hash={"status": "SUCCEEDED", "percent": 100, "sha256": actual_sha},
            verify={"status": "SUCCEEDED", "percent": 100},
            analysis={"status": "SUCCEEDED", "percent": 100, "artifact_state": artifact.state, "artifact_id": artifact.id},
        )
        upload.updated_at = utcnow()
        staging_to_remove = upload.temp_path
        upload.temp_path = ""
        final_gen = upload.finalization_generation or generation
        artifact_id = artifact.id
        artifact_state = artifact.state

        record_audit(
            session,
            action="artifact.upload_complete",
            user=_actor(session, owner_id),
            project_id=project_id,
            object_type="artifact",
            object_id=artifact.id,
            detail={
                "sha256": actual_sha, "size": size_bytes, "kind": kind, "upload_id": upload.id,
                "analysis_status": analysis.get("status"), "via_async_job": True, "generation": final_gen,
            },
        )
        emit_event(
            "artifact.analysis.completed",
            f"制品 {artifact.name} 哈希校验与安全分析完成",
            session=session,
            dedupe_key=f"artifact.finalize:{upload.id}:g{final_gen}",
            outcome="SUCCEEDED",
            project_id=project_id,
            job_id=job_id,
            object_type="artifact",
            object_id=str(artifact.id),
            attributes={"upload_id": upload.id, "generation": final_gen, "artifact_state": artifact_state, "kind": kind},
            evidence_refs=[f"artifact:{artifact.id}", f"upload:{upload.id}"],
        )
        session.commit()

    if staging_to_remove:
        try:
            storage.delete(staging_to_remove)
        except OSError:
            logger.warning("Completed upload %s staging link not removed", upload_id)
    return {
        "artifact_id": artifact_id, "state": "COMPLETED", "artifact_state": artifact_state,
        "sha256": actual_sha, "generation": final_gen, "upload_id": upload_id,
    }


def _delete_unreferenced_target_before_link(upload_id: str, target_rel: str) -> None:
    with SessionLocal() as session:
        referenced = session.scalar(select(func.count(Artifact.id)).where(Artifact.storage_path == target_rel)) or 0
        if referenced:
            raise ApiError("UPLOAD_TARGET_CONFLICT", "正式制品路径已被其他已提交记录占用", status_code=409)
    storage.delete(target_rel)


def handle_artifact_finalize(payload: dict, job: Job) -> dict:
    upload_id = str((payload or {}).get("upload_id") or "")
    if not upload_id:
        raise ApiError("INVALID_REQUEST", "finalize 任务缺少 upload_id", status_code=400)
    generation = (payload or {}).get("generation")
    return finalize_upload(upload_id, int(generation) if generation is not None else None, job)


def recover_stalled_finalizations(session: Session, stale_seconds: int = 120, force: bool = False) -> int:
    """恢复进程崩溃/Worker 退出后卡死在 FINALIZING 的上传（不触碰活动租约或已排队 Job）。"""
    now = utcnow()
    cutoff = now - dt.timedelta(seconds=max(0, stale_seconds))
    candidates = list(session.scalars(
        select(UploadSession)
        .where(UploadSession.state == "FINALIZING", UploadSession.guest_target.is_(None))
        .order_by(UploadSession.updated_at)
        .limit(50)
        .with_for_update(skip_locked=True)
    ).all())
    recovered = 0
    for upload in candidates:
        job = session.get(Job, upload.finalize_job_id) if upload.finalize_job_id else None
        if job is not None and job.status in ACTIVE_JOB_STATUSES:
            if job.status == "QUEUED":
                continue
            if job.lease_expires_at is not None and job.lease_expires_at > now:
                continue
            if not force and (upload.updated_at is None or upload.updated_at > cutoff):
                continue
        elif not force and upload.updated_at is not None and upload.updated_at > cutoff:
            continue

        upload.finalization_generation = (upload.finalization_generation or 0) + 1
        upload.finalize_error = {}
        request_params = dict((upload.phases or {}).get("request") or {})
        phases = _default_phases()
        if request_params:
            phases["request"] = request_params
        upload.phases = phases
        upload.updated_at = now
        new_job, _ = enqueue(
            session,
            project_id=upload.project_id,
            type="artifact.finalize",
            payload={"upload_id": upload.id, "project_id": upload.project_id, "generation": upload.finalization_generation},
            created_by=upload.created_by,
            idempotency_key=f"artifact.finalize:{upload.id}:g{upload.finalization_generation}",
            timeout_seconds=7200,
            max_attempts=2,
        )
        upload.finalize_job_id = new_job.id
        recovered += 1
    session.commit()
    return recovered


__all__ = [
    "ACTIVE_JOB_STATUSES",
    "TERMINAL_FAILURE_JOB_STATUSES",
    "finalize_upload",
    "handle_artifact_finalize",
    "recover_stalled_finalizations",
    "_archive_rejection_reason",
]
