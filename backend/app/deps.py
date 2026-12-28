from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_access_denied
from app.db import get_session
from app.errors import ApiError
from app.models import Job, Project, ProjectMember, User
from app.observability import bind_context, clear_actor, project_id_var, set_actor
from app.security import decode_access_token

ROLE_ORDER = {"viewer": 1, "delivery": 2, "engineer": 3, "admin": 4}
ADMIN_ONLY_JOBS = ("node.reconcile", "sandbox.reap")
_READ = frozenset({"project.read"})
_DELIVERY = _READ | {"validation.run", "deployment.execute", "acceptance.record", "acceptance.sign", "report.publish"}
_ENGINEERING = _DELIVERY | {"asset.manage", "sandbox.manage", "project.members"}
PROJECT_CAPABILITIES = {
    "viewer": _READ | {"endpoint.access", "diagnostic.read"},
    "delivery": _DELIVERY | {"endpoint.access", "diagnostic.read", "diagnostic.export"},
    "engineer": _ENGINEERING | {"endpoint.access", "diagnostic.read", "diagnostic.export", "audit.read"},
    "admin": _ENGINEERING | {
        "project.quota", "infrastructure.manage", "endpoint.access", "diagnostic.read",
        "diagnostic.export", "audit.read",
    },
}
SYSTEM_CAPABILITIES = frozenset({
    "audit.read_system", "diagnostic.read_system", "diagnostic.export_system", "retention.manage",
})


def has_project_capability(role: str | None, capability: str) -> bool:
    return bool(role and capability in PROJECT_CAPABILITIES.get(role, frozenset()))


def get_current_user(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError("UNAUTHORIZED", "缺少 Bearer 访问令牌", status_code=401)
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = decode_access_token(token)
    except Exception as exc:  # 过期/签名错误统一按未授权处理
        raise ApiError("UNAUTHORIZED", f"访问令牌无效: {exc}", status_code=401) from exc
    user = session.get(User, int(payload["sub"]))
    if user is None or not user.is_active:
        clear_actor()
        raise ApiError("UNAUTHORIZED", "账号不存在或已禁用", status_code=401)
    request.state.user = user
    set_actor(user.id, user.username, "user")
    if hasattr(request.state, "project_id") and request.state.project_id:
        project_id_var.set(int(request.state.project_id))
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[Session, Depends(get_session)]


def require_admin(user: CurrentUser) -> User:
    if user.role != "admin":
        record_access_denied(project_id=None, user=user, resource="platform_admin_capability", detail={"required_role": "admin"})
        raise ApiError("FORBIDDEN", "需要管理员权限", status_code=403)
    return user


def get_project(session: Session, user: User, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None or project.archived:
        raise ApiError("NOT_FOUND", "项目不存在", status_code=404)
    return project


def effective_member_role(account_role: str, member_role: str) -> str:
    return min(account_role, member_role, key=lambda role: ROLE_ORDER.get(role, 0))


def project_role(session: Session, user: User, project_id: int) -> str | None:
    if user.role == "admin":
        return "admin"
    member = session.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )
    if member is None:
        return None
    return effective_member_role(user.role, member.role)


def ensure_project_access(
    session: Session, user: User, project_id: int, minimum: str = "viewer"
) -> Project:
    project = get_project(session, user, project_id)
    role = project_role(session, user, project_id)
    if role is None:
        # 不泄露项目是否存在；独立事务保留拒绝事实
        record_access_denied(project_id=project_id, user=user, resource="project_access", detail={"minimum_role": minimum}, cross_project=True)
        raise ApiError("NOT_FOUND", "项目不存在", status_code=404)
    if ROLE_ORDER.get(role, 0) < ROLE_ORDER.get(minimum, 0):
        record_access_denied(project_id=project_id, user=user, resource="project_role", detail={"minimum_role": minimum, "role": role})
        raise ApiError(
            "FORBIDDEN",
            f"当前角色 {role} 无权执行该操作（需要 {minimum}）",
            status_code=403,
        )
    # 通过服务端 ACL 后才写入关联 project_id（日志上下文可信来源）
    bind_context(project_id=project_id)
    return project


def ensure_project_role(session: Session, user: User, project_id: int, minimum: str) -> None:
    ensure_project_access(session, user, project_id, minimum)


def ensure_job_access(session: Session, user: User, job: Job, minimum: str = "viewer") -> None:
    ensure_project_access(session, user, job.project_id, minimum)
    if user.role != "admin" and job.type in ADMIN_ONLY_JOBS:
        raise ApiError("NOT_FOUND", "任务不存在", status_code=404)


def ensure_project_capability(session: Session, user: User, project_id: int, capability: str) -> Project:
    project = get_project(session, user, project_id)
    role = project_role(session, user, project_id)
    if role is None:
        record_access_denied(project_id=project_id, user=user, resource="project_capability", detail={"capability": capability}, cross_project=True)
        raise ApiError("NOT_FOUND", "项目不存在", status_code=404)
    if capability not in PROJECT_CAPABILITIES.get(role, frozenset()):
        record_access_denied(project_id=project_id, user=user, resource="project_capability", detail={"capability": capability, "role": role})
        raise ApiError("FORBIDDEN", "当前项目角色无权执行该操作", status_code=403)
    bind_context(project_id=project_id)
    return project


def ensure_system_capability(user: User, capability: str) -> User:
    if capability not in SYSTEM_CAPABILITIES or user.role != "admin":
        record_access_denied(project_id=None, user=user, resource="system_capability", detail={"capability": capability})
        raise ApiError("FORBIDDEN", "需要平台系统权限", status_code=403)
    return user
