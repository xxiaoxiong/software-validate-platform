"""Lock and verify the active workflow revision before creating external work."""
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Artifact, ValidationAttempt, ValidationTask


def lock_attempt(
    session: Session, project_id: int, attempt_id: int | None, *, parent: tuple[str, int | None] | None = None
) -> ValidationAttempt | None:
    if attempt_id is None:
        if parent and parent[1] is not None:
            field, reference = parent
            if session.scalar(select(ValidationAttempt.id).where(getattr(ValidationAttempt, field) == reference)):
                raise ApiError("ATTEMPT_REQUIRED", "请从绑定的验证尝试操作", status_code=409)
        return None
    candidate = session.get(ValidationAttempt, attempt_id)
    if candidate is None:
        raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
    task = session.get(ValidationTask, candidate.task_id, with_for_update=True)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
    attempt = session.get(ValidationAttempt, attempt_id, with_for_update=True, populate_existing=True)
    if not attempt or attempt.revision != task.revision:
        raise ApiError("STALE_ATTEMPT", "验证选择已更新，请打开当前尝试", status_code=409)
    if parent and (parent[1] is None or getattr(attempt, parent[0]) is None or getattr(attempt, parent[0]) != parent[1]):
        raise ApiError("ATTEMPT_BINDING_MISMATCH", "操作对象与当前验证尝试不匹配", status_code=409)
    artifact = session.get(Artifact, attempt.binding["artifact_id"])
    if artifact is None or artifact.project_id != project_id or artifact.sha256 != attempt.binding["artifact_sha256"]:
        raise ApiError("ATTEMPT_ARTIFACT_CHANGED", "绑定制品已变化，请固定新版本后重试", status_code=409)
    return attempt


def match_binding(attempt: ValidationAttempt | None, **expected: Any) -> None:
    if attempt is not None and any(attempt.binding.get(field) != value for field, value in expected.items()):
        raise ApiError("ATTEMPT_BINDING_MISMATCH", "当前操作与已固定的环境或软件版本不一致", status_code=409)
