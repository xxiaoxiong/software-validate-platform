"""受控日志分段/尾部读取（G10/G09）：严格 LogFile 索引与受管 `logs/` 根路径约束，二次脱敏。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.audit import record_access_denied, record_audit, record_audit_independent
from app.config import get_settings
from app.deps import ensure_project_capability, ensure_system_capability, project_role
from app.errors import ApiError
from app.models import LogFile, User
from app.redaction import redact_text
from app.storage.local import storage

_LOG_AUDIT_LOCK = threading.Lock()
_LOG_AUDIT_THROTTLE: dict[tuple[int, int], float] = {}
_AUDIT_THROTTLE_SECONDS = 60.0
MAX_READ_BYTES = 262144


def resolve_managed_log_path(relative: str) -> Path:
    """仅允许解析到 `<storage>/logs/` 内的受控相对路径（拒绝 ..、绝对路径、符号链接逃逸）。"""
    rel = str(relative or "")
    if not rel.startswith("logs/") or rel.startswith(("/", "\\")) or "\\" in rel:
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "日志对象键不受控", status_code=503)
    if ".." in rel.split("/"):
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "日志对象键包含非法路径段", status_code=503)
    try:
        resolved = storage.object_path(rel)
        logs_root = (storage.root / "logs").resolve()
    except (ApiError, OSError) as exc:
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "日志路径校验失败", status_code=503) from exc
    if resolved == logs_root or not resolved.is_relative_to(logs_root):
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "日志路径越出受管日志根目录", status_code=503)
    return resolved


def _deny_log_cross_project(user: User | None, requested_project_id: int | None, log_row: LogFile | None, log_id: int) -> None:
    record_audit_independent(
        action="diagnostic.access_denied",
        user=user,
        project_id=None,
        scope="system",
        object_type="log_file",
        object_id=str(log_id)[:64],
        detail={
            "requested_project_id": requested_project_id,
            "log_project_id": log_row.project_id if log_row is not None else None,
            "reason": "cross_project_or_shared_segment",
        },
        outcome="DENIED",
        severity="WARNING",
        error_code="ACCESS_DENIED",
    )


def _should_record_log_view(user_id: int, log_id: int) -> bool:
    now = time.monotonic()
    with _LOG_AUDIT_LOCK:
        if len(_LOG_AUDIT_THROTTLE) > 8192:
            expired = [k for k, ts in _LOG_AUDIT_THROTTLE.items() if now - ts > _AUDIT_THROTTLE_SECONDS]
            for k in expired:
                _LOG_AUDIT_THROTTLE.pop(k, None)
        last = _LOG_AUDIT_THROTTLE.get((user_id, log_id))
        if last is not None and now - last < _AUDIT_THROTTLE_SECONDS:
            return False
        _LOG_AUDIT_THROTTLE[(user_id, log_id)] = now
        return True


def read_log_segment(
    session: Session,
    user: User,
    project_id: int | None,
    log_id: int,
    *,
    offset: int | None = None,
    limit_bytes: int = 65536,
    tail: bool = False,
    end_offset: int | None = None,
    is_system: bool = False,
) -> dict[str, Any]:
    log_row = session.get(LogFile, int(log_id))
    pseudonymize_ips = False

    if is_system:
        ensure_system_capability(user, "diagnostic.read_system")
        if log_row is None:
            raise ApiError("NOT_FOUND", "日志索引不存在", status_code=404)
    else:
        ensure_project_capability(session, user, int(project_id), "diagnostic.read")
        role = project_role(session, user, int(project_id))
        if log_row is None:
            raise ApiError("NOT_FOUND", "日志索引不存在", status_code=404)
        if log_row.project_id is None or log_row.project_id != int(project_id):
            _deny_log_cross_project(user, project_id, log_row, int(log_id))
            raise ApiError("NOT_FOUND", "日志索引不存在", status_code=404)
        if role not in {"delivery", "engineer", "admin"}:
            record_access_denied(
                project_id=project_id, user=user, resource="diagnostic.log_view",
                detail={"log_id": int(log_id), "role": role},
            )
            raise ApiError("FORBIDDEN", "viewer 角色不能读取原始日志文件内容", status_code=403)
        pseudonymize_ips = role == "delivery"

    if log_row.state == "EXPIRED":
        raise ApiError("LOG_EXPIRED", "日志已过期或被保留策略清理", status_code=410)
    if log_row.state == "MISSING":
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "日志源暂不可用", status_code=503)

    path = resolve_managed_log_path(log_row.path)
    if not path.is_file():
        raise ApiError("LOG_EXPIRED", "日志文件已不存在（可能已轮转或清理）", status_code=410)
    try:
        total_size = path.stat().st_size
    except OSError as exc:
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "读取日志文件状态失败", status_code=503) from exc

    limit = max(1, min(MAX_READ_BYTES, int(limit_bytes or 65536)))
    end_bound = min(total_size, int(end_offset)) if end_offset is not None else total_size

    if tail:
        start = max(0, total_size - limit)
        raw_end = total_size
    else:
        start = max(0, int(offset or 0))
        start = min(start, total_size)
        raw_end = min(end_bound, start + limit)
        if raw_end < start:
            raw_end = start

    read_start = start
    try:
        with path.open("rb") as fh:
            if tail and start > 0 and total_size > 0:
                fh.seek(start - 1)
                prev_byte = fh.read(1)
                fh.seek(start)
                data = fh.read(max(0, raw_end - start))
                if prev_byte != b"\n" and data and b"\n" in data:
                    idx = data.index(b"\n")
                    data = data[idx + 1:]
                    read_start = start + idx + 1
            else:
                fh.seek(start)
                data = fh.read(max(0, raw_end - start))
    except OSError as exc:
        raise ApiError("LOG_SOURCE_UNAVAILABLE", "读取日志文件失败", status_code=503) from exc

    text = data.decode("utf-8", errors="replace")
    secret = get_settings().jwt_secret
    safe_text = redact_text(text, pseudonymize_ips=pseudonymize_ips, ip_secret=secret, max_length=len(text) + 64)
    next_offset = raw_end
    truncated = bool(read_start > 0 or next_offset < end_bound)

    if _should_record_log_view(user.id, log_row.id):
        record_audit(
            session,
            action="diagnostic.log_view",
            user=user,
            project_id=log_row.project_id,
            scope="project" if log_row.project_id is not None else "system",
            object_type="log_file",
            object_id=log_row.id,
            detail={"log_id": log_row.id, "offset": read_start, "limit_bytes": limit, "tail": bool(tail)},
        )
        session.commit()

    return {
        "text": safe_text,
        "offset": read_start,
        "next_offset": next_offset,
        "total_bytes": total_size,
        "truncated": truncated,
        "sha256": log_row.sha256 or "",
        "log": {
            "id": log_row.id,
            "name": log_row.name,
            "kind": log_row.kind,
            "source": log_row.source,
            "state": log_row.state,
            "created_at": log_row.created_at.isoformat() if log_row.created_at else None,
            "project_id": log_row.project_id,
            "job_id": log_row.job_id,
            "sandbox_id": log_row.sandbox_id,
            "attempt_id": log_row.attempt_id,
            "task_id": log_row.task_id,
            "deployment_run_id": log_row.deployment_run_id,
            "protected": bool(log_row.protected),
        },
    }
