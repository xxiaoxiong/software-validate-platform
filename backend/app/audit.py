from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog, User


def record_audit(
    session: Session,
    *,
    action: str,
    user: User | None = None,
    project_id: int | None = None,
    object_type: str = "",
    object_id: str | int = "",
    detail: dict[str, Any] | None = None,
    ip: str = "",
    request_id: str = "",
) -> AuditLog:
    entry = AuditLog(
        project_id=project_id,
        user_id=user.id if user else None,
        username=user.username if user else "system",
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        detail=detail or {},
        ip=ip,
        request_id=request_id,
    )
    session.add(entry)
    return entry
