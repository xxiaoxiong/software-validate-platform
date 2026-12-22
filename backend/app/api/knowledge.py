"""常见问题与修复方案（P6-12）。

最小实现：结构化标签、关键字检索、与报告/部署运行关联。所有操作按项目隔离并写审计。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.models import DeploymentRun, KnowledgeNote, Report
from app.validation import deployment_validation_origin

router = APIRouter(tags=["knowledge"])


class NoteCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    symptom: str = ""
    cause: str = ""
    remediation: str = ""
    tags: list[str] = Field(default_factory=list)
    report_id: int | None = None
    deployment_run_id: int | None = None


class NoteUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    symptom: str | None = None
    cause: str | None = None
    remediation: str | None = None
    tags: list[str] | None = None
    report_id: int | None = None
    deployment_run_id: int | None = None


def _clean_tags(tags: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in tags:
        tag = str(raw).strip()
        if not tag:
            continue
        if len(tag) > 40:
            raise ApiError("INVALID_FIELD", "标签长度不能超过 40", status_code=400)
        if tag.lower() not in {item.lower() for item in cleaned}:
            cleaned.append(tag)
    if len(cleaned) > 20:
        raise ApiError("INVALID_FIELD", "标签数量不能超过 20", status_code=400)
    return cleaned


def _check_links(session, project_id: int, report_id: int | None, run_id: int | None) -> None:
    if report_id is not None:
        report = session.get(Report, report_id)
        if report is None or report.project_id != project_id:
            raise ApiError("NOT_FOUND", "报告不存在", status_code=404)
    if run_id is not None:
        run = session.get(DeploymentRun, run_id)
        if run is None or run.project_id != project_id:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)


def _to_dict(session, note: KnowledgeNote) -> dict[str, Any]:
    report = session.get(Report, note.report_id) if note.report_id else None
    run = session.get(DeploymentRun, note.deployment_run_id) if note.deployment_run_id else None
    return {
        "id": note.id,
        "title": note.title,
        "symptom": note.symptom,
        "cause": note.cause,
        "remediation": note.remediation,
        "tags": note.tags or [],
        "report_id": note.report_id,
        "report_verdict": report.verdict if report else None,
        "deployment_run_id": note.deployment_run_id,
        "deployment_run_state": run.state if run else None,
        "created_by": note.created_by,
        "created_at": note.created_at.isoformat(),
        "updated_at": note.updated_at.isoformat() if note.updated_at else None,
    }


@router.get("/projects/{project_id}/knowledge-notes")
def list_notes(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    q: str = Query(default="", max_length=200),
    tag: str = Query(default="", max_length=40),
    report_id: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort: Literal["newest", "oldest"] = "newest",
) -> dict:
    ensure_project_access(session, user, project_id)
    stmt = select(KnowledgeNote).where(KnowledgeNote.project_id == project_id)
    if q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                KnowledgeNote.title.ilike(pattern),
                KnowledgeNote.symptom.ilike(pattern),
                KnowledgeNote.cause.ilike(pattern),
                KnowledgeNote.remediation.ilike(pattern),
            )
        )
    if tag.strip():
        stmt = stmt.where(KnowledgeNote.tags.contains([tag.strip()]))
    if report_id is not None:
        stmt = stmt.where(KnowledgeNote.report_id == report_id)
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    order = KnowledgeNote.id.asc() if sort == "oldest" else KnowledgeNote.id.desc()
    rows = session.scalars(
        stmt.order_by(order).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": [_to_dict(session, note) for note in rows], "total": total, "page": page, "page_size": page_size}


@router.post("/projects/{project_id}/knowledge-notes", status_code=201)
def create_note(project_id: int, payload: NoteCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    if not payload.title.strip():
        raise ApiError("INVALID_TITLE", "问题标题不能为空", status_code=422)
    _check_links(session, project_id, payload.report_id, payload.deployment_run_id)
    note = KnowledgeNote(
        project_id=project_id,
        title=payload.title.strip(),
        symptom=payload.symptom,
        cause=payload.cause,
        remediation=payload.remediation,
        tags=_clean_tags(payload.tags),
        report_id=payload.report_id,
        deployment_run_id=payload.deployment_run_id,
        created_by=user.id,
    )
    session.add(note)
    session.flush()
    record_audit(
        session,
        action="knowledge.create",
        user=user,
        project_id=project_id,
        object_type="knowledge_note",
        object_id=note.id,
        detail={"tags": note.tags, "report_id": note.report_id},
    )
    session.commit()
    return _to_dict(session, note)


@router.get("/projects/{project_id}/knowledge-notes/{note_id}")
def get_note(project_id: int, note_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    note = session.get(KnowledgeNote, note_id)
    if note is None or note.project_id != project_id:
        raise ApiError("NOT_FOUND", "记录不存在", status_code=404)
    data = _to_dict(session, note)
    report = session.get(Report, note.report_id) if note.report_id else None
    related_runs = {note.deployment_run_id}
    if report and report.project_id == project_id:
        related_runs.add(report.deployment_run_id)
    origins = set()
    for run_id in sorted(run_id for run_id in related_runs if run_id is not None):
        origin = deployment_validation_origin(session, project_id, run_id)
        if origin:
            origins.add((origin.task_id, origin.id))
    return {**data, "validation_attempts": [
        {"task_id": task_id, "attempt_id": attempt_id} for task_id, attempt_id in sorted(origins)
    ]}


@router.patch("/projects/{project_id}/knowledge-notes/{note_id}")
def update_note(project_id: int, note_id: int, payload: NoteUpdate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    note = session.get(KnowledgeNote, note_id)
    if note is None or note.project_id != project_id:
        raise ApiError("NOT_FOUND", "记录不存在", status_code=404)
    data = payload.model_dump(exclude_unset=True)
    if "title" in data:
        if not (data["title"] or "").strip():
            raise ApiError("INVALID_TITLE", "问题标题不能为空", status_code=422)
        data["title"] = data["title"].strip()
    if "report_id" in data or "deployment_run_id" in data:
        _check_links(
            session,
            project_id,
            data.get("report_id", note.report_id),
            data.get("deployment_run_id", note.deployment_run_id),
        )
    if "tags" in data:
        data["tags"] = _clean_tags(data["tags"] or [])
    for key in ("symptom", "cause", "remediation"):
        if key in data and data[key] is None:
            data[key] = ""
    for key, value in data.items():
        setattr(note, key, value)
    record_audit(
        session,
        action="knowledge.update",
        user=user,
        project_id=project_id,
        object_type="knowledge_note",
        object_id=note.id,
        detail={"fields": sorted(data.keys())},
    )
    session.commit()
    return _to_dict(session, note)


@router.delete("/projects/{project_id}/knowledge-notes/{note_id}", status_code=204)
def delete_note(project_id: int, note_id: int, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_access(session, user, project_id, "engineer")
    note = session.get(KnowledgeNote, note_id)
    if note is None or note.project_id != project_id:
        raise ApiError("NOT_FOUND", "记录不存在", status_code=404)
    record_audit(
        session,
        action="knowledge.delete",
        user=user,
        project_id=project_id,
        object_type="knowledge_note",
        object_id=note.id,
    )
    session.delete(note)
    session.commit()
    return Response(status_code=204)
