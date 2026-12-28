from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.audit import record_access_denied, record_audit
from app.deps import (
    CurrentUser,
    DbSession,
    effective_member_role,
    ensure_project_access,
    ensure_project_capability,
    project_role,
    require_admin,
)
from app.errors import ApiError
from app.models import Project, ProjectMember, User
from app.user_directory import match_account

router = APIRouter(tags=["projects"])


class ProjectCreate(BaseModel):
    key: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9\-_]+$")
    name: str = Field(min_length=1, max_length=128)
    description: str = ""


class ProjectOut(BaseModel):
    id: int
    key: str
    name: str
    description: str
    archived: bool
    role: str

    @classmethod
    def of(cls, project: Project, role: str) -> "ProjectOut":
        return cls(
            id=project.id,
            key=project.key,
            name=project.name,
            description=project.description,
            archived=project.archived,
            role=role,
        )


class MemberAdd(BaseModel):
    user_id: int
    role: str = Field(default="viewer", pattern=r"^(engineer|delivery|viewer)$")


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(user: CurrentUser, session: DbSession) -> list[ProjectOut]:
    if user.role == "admin":
        projects = session.scalars(select(Project).order_by(Project.id)).all()
        return [ProjectOut.of(p, "admin") for p in projects]
    members = session.scalars(select(ProjectMember).where(ProjectMember.user_id == user.id)).all()
    role_by_project = {m.project_id: m.role for m in members}
    projects = session.scalars(
        select(Project).where(Project.id.in_(list(role_by_project) or [-1]), Project.archived.is_(False)).order_by(Project.id)
    ).all()
    return [ProjectOut.of(p, effective_member_role(user.role, role_by_project[p.id])) for p in projects]


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(payload: ProjectCreate, user: CurrentUser, session: DbSession) -> ProjectOut:
    require_admin(user)
    if session.scalar(select(Project).where(Project.key == payload.key)):
        raise ApiError("PROJECT_EXISTS", "项目标识已存在", status_code=409)
    project = Project(key=payload.key, name=payload.name, description=payload.description, created_by=user.id)
    session.add(project)
    session.flush()
    session.add(ProjectMember(project_id=project.id, user_id=user.id, role="engineer"))
    record_audit(session, action="project.create", user=user, project_id=project.id, object_type="project", object_id=project.id)
    session.commit()
    return ProjectOut.of(project, "admin")


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project_detail(project_id: int, user: CurrentUser, session: DbSession) -> ProjectOut:
    project = ensure_project_access(session, user, project_id)
    return ProjectOut.of(project, project_role(session, user, project_id) or "viewer")


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: int, payload: dict[str, Any], user: CurrentUser, session: DbSession) -> ProjectOut:
    ensure_project_access(session, user, project_id, "engineer")
    project = session.get(Project, project_id)
    assert project is not None
    previous = {k: getattr(project, k) for k in ("name", "description", "archived") if k in payload}
    for key in ("name", "description"):
        if key in payload:
            setattr(project, key, str(payload[key]))
    if "archived" in payload:
        if user.role != "admin":
            session.rollback()
            record_access_denied(project_id=project_id, user=user, resource="project.archive", detail={"role": project_role(session, user, project_id)})
            raise ApiError("FORBIDDEN", "仅管理员可归档项目", status_code=403)
        project.archived = bool(payload["archived"])
    record_audit(session, action="project.update", user=user, project_id=project_id, object_type="project", object_id=project_id, detail={**payload, "previous": previous})
    session.commit()
    return ProjectOut.of(project, project_role(session, user, project_id) or "viewer")


@router.get("/projects/{project_id}/members")
def list_members(
    project_id: int, user: CurrentUser, session: DbSession,
    page: int | None = Query(default=None, ge=1, le=2147483647),
    page_size: int | None = Query(default=None, ge=1, le=100),
    q: str = Query(default="", max_length=160),
    role: Literal["engineer", "delivery", "viewer"] | None = None,
    sort: Literal["oldest", "newest"] = "oldest",
) -> list[dict[str, Any]] | dict[str, Any]:
    ensure_project_access(session, user, project_id)
    conditions = [ProjectMember.project_id == project_id]
    if q.strip():
        conditions.append(match_account(q))
    if role:
        conditions.append(ProjectMember.role == role)
    scoped = select(ProjectMember, User).join(User, User.id == ProjectMember.user_id).where(*conditions)
    query = scoped.order_by(ProjectMember.id.desc() if sort == "newest" else ProjectMember.id.asc())
    paginated = page is not None or page_size is not None
    if paginated:
        page, page_size = page or 1, page_size or 20
        total = session.scalar(select(func.count()).select_from(scoped.with_only_columns(ProjectMember.id).subquery())) or 0
        query = query.offset((page - 1) * page_size).limit(page_size)
    items = [
        {"id": m.id, "user_id": u.id, "username": u.username, "display_name": u.display_name, "role": m.role,
         "effective_role": "admin" if u.role == "admin" else effective_member_role(u.role, m.role),
         **({"account_role": u.role, "assigned_at": m.created_at.isoformat()} if paginated and user.role == "admin" else {})}
        for m, u in session.execute(query)
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size} if paginated else items


@router.get("/projects/{project_id}/member-candidates")
def list_member_candidates(
    project_id: int, user: CurrentUser, session: DbSession,
    page: int = Query(default=1, ge=1, le=2147483647),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str = Query(default="", max_length=160),
) -> dict[str, Any]:
    require_admin(user)
    ensure_project_access(session, user, project_id)
    existing = select(ProjectMember.id).where(ProjectMember.project_id == project_id, ProjectMember.user_id == User.id)
    conditions = [User.is_active.is_(True), User.role != "admin", ~existing.exists()]
    if q.strip():
        conditions.append(match_account(q))
    total = session.scalar(select(func.count(User.id)).where(*conditions)) or 0
    query = (
        select(User.id, User.username, User.display_name, User.role)
        .where(*conditions).order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    return {"items": [dict(row) for row in session.execute(query).mappings()], "total": total, "page": page, "page_size": page_size}


@router.post("/projects/{project_id}/members", status_code=201)
def add_member(project_id: int, payload: MemberAdd, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    ensure_project_capability(session, user, project_id, "project.members")
    target = session.get(User, payload.user_id)
    if target is None:
        raise ApiError("NOT_FOUND", "用户不存在", status_code=404)
    existing = session.scalar(
        select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == payload.user_id)
    )
    prev_role = existing.role if existing is not None else None
    if existing is not None:
        existing.role = payload.role
        member = existing
    else:
        member = ProjectMember(project_id=project_id, user_id=payload.user_id, role=payload.role)
        session.add(member)
    record_audit(
        session,
        action="project.member_add",
        user=user,
        project_id=project_id,
        object_type="project_member",
        object_id=payload.user_id,
        detail={
            "role": payload.role, "previous_role": prev_role,
            "change_type": ("role_change" if prev_role is not None and prev_role != payload.role else ("member_add" if prev_role is None else "member_unchanged")),
        },
    )
    session.commit()
    return {"id": member.id, "user_id": payload.user_id, "role": payload.role}


@router.delete("/projects/{project_id}/members/{user_id}", status_code=204)
def remove_member(project_id: int, user_id: int, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_capability(session, user, project_id, "project.members")
    member = session.scalar(
        select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id)
    )
    if member is None:
        raise ApiError("NOT_FOUND", "成员不存在", status_code=404)
    removed_role = member.role
    session.delete(member)
    record_audit(session, action="project.member_remove", user=user, project_id=project_id, object_type="project_member", object_id=user_id, detail={"previous_role": removed_role, "removed_user_id": user_id})
    session.commit()
    return Response(status_code=204)
