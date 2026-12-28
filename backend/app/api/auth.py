from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from app.audit import record_audit, record_audit_independent
from app.deps import CurrentUser, DbSession, require_admin
from app.errors import ApiError
from app.models import AccessSession, User, utcnow
from app.redaction import redact_text
from app.security import create_access_token, hash_password, verify_password
from app.user_directory import match_account

router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.\-]+$")
    password: str = Field(min_length=10, max_length=256)
    display_name: str = ""
    role: str = Field(default="viewer", pattern=r"^(admin|engineer|delivery|viewer)$")


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool

    @classmethod
    def of(cls, user: User) -> "UserOut":
        return cls(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
            is_active=user.is_active,
        )


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class PasswordChange(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


@router.post("/auth/login", response_model=LoginResponse)
def login(payload: LoginRequest, request: Request, session: DbSession) -> LoginResponse:
    user = session.scalar(select(User).where(User.username == payload.username))
    ip = request.client.host if request.client else ""
    safe_username = redact_text(payload.username[:64], max_length=64)
    if user is None or not verify_password(payload.password, user.password_hash):
        uid = user.id if user is not None else None
        session.rollback()
        record_audit_independent(
            action="auth.login_failed", user=None, username=safe_username,
            project_id=None, object_type="user", object_id=(str(uid) if uid is not None else ""),
            detail={"reason": "invalid_credentials", "username": safe_username},
            ip=ip, outcome="DENIED", severity="WARNING", error_code="INVALID_CREDENTIALS", scope="system",
        )
        raise ApiError("INVALID_CREDENTIALS", "用户名或密码错误", status_code=401)
    if not user.is_active:
        uid, uname = user.id, user.username
        session.rollback()
        record_audit_independent(
            action="auth.account_disabled", user=None, username=uname,
            project_id=None, object_type="user", object_id=str(uid),
            detail={"username": uname}, ip=ip, outcome="DENIED", severity="WARNING",
            error_code="ACCOUNT_DISABLED", scope="system",
        )
        raise ApiError("ACCOUNT_DISABLED", "账号已禁用", status_code=403)
    from app.models import utcnow as _utcnow

    user.last_login_at = _utcnow()
    record_audit(session, action="auth.login", user=user)
    session.commit()
    token = create_access_token(user_id=user.id, username=user.username, role=user.role)
    return LoginResponse(access_token=token, user=UserOut.of(user))


@router.post("/auth/logout")
def logout(user: CurrentUser, session: DbSession) -> dict[str, bool]:
    try:
        from app.workbench.access_session import revoke_user_sessions

        revoke_user_sessions(session, user.id)
    except ImportError:
        pass
    # 幂等 SQL 兜底：即使 P0-2 模块尚未就绪，也确保当前用户所有未撤销 AccessSession 被注销
    session.execute(
        update(AccessSession)
        .where(AccessSession.user_id == user.id, AccessSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    record_audit(session, action="auth.logout", user=user, project_id=None, scope="system")
    session.commit()
    return {"ok": True}


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    return UserOut.of(user)


@router.post("/auth/password")
def change_password(payload: PasswordChange, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    user = session.get(User, user.id, with_for_update=True, populate_existing=True)
    if user is None or not user.is_active:
        raise ApiError("UNAUTHORIZED", "账号不存在或已禁用", status_code=401)
    if not verify_password(payload.old_password, user.password_hash):
        uid, uname = user.id, user.username
        session.rollback()
        record_audit_independent(
            action="auth.password_change_failed", user=None, username=uname,
            project_id=None, object_type="user", object_id=str(uid),
            detail={"reason": "old_password_mismatch", "username": uname},
            outcome="DENIED", severity="WARNING", error_code="INVALID_CREDENTIALS", scope="system",
        )
        raise ApiError("INVALID_CREDENTIALS", "原密码错误", status_code=400)
    user.password_hash = hash_password(payload.new_password)
    record_audit(session, action="auth.password_change", user=user)
    session.commit()
    return {"ok": True}


class UserDirectoryItem(UserOut):
    created_at: datetime


class UserPage(BaseModel):
    items: list[UserDirectoryItem]
    total: int
    page: int
    page_size: int


@router.get("/users", response_model=list[UserOut] | UserPage)
def list_users(
    user: CurrentUser, session: DbSession,
    page: int | None = Query(default=None, ge=1, le=2147483647),
    page_size: int | None = Query(default=None, ge=1, le=100),
    q: str = Query(default="", max_length=160),
    role: Literal["admin", "engineer", "delivery", "viewer"] | None = None,
    active: bool | None = None,
    sort: Literal["oldest", "newest"] = "oldest",
) -> list[UserOut] | UserPage:
    require_admin(user)
    conditions = []
    if q.strip():
        conditions.append(match_account(q))
    if role:
        conditions.append(User.role == role)
    if active is not None:
        conditions.append(User.is_active.is_(active))
    query = select(User).where(*conditions).order_by(User.id.desc() if sort == "newest" else User.id.asc())
    if page is None and page_size is None:
        return [UserOut.of(row) for row in session.scalars(query)]
    page, page_size = page or 1, page_size or 20
    total = session.scalar(select(func.count(User.id)).where(*conditions)) or 0
    rows = session.scalars(query.offset((page - 1) * page_size).limit(page_size))
    return UserPage(
        items=[UserDirectoryItem(**UserOut.of(row).model_dump(), created_at=row.created_at) for row in rows],
        total=total, page=page, page_size=page_size,
    )


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(payload: UserCreate, user: CurrentUser, session: DbSession) -> UserOut:
    require_admin(user)
    if session.scalar(select(User).where(User.username == payload.username)):
        raise ApiError("USER_EXISTS", "用户名已存在", status_code=409)
    created = User(
        username=payload.username,
        display_name=payload.display_name or payload.username,
        role=payload.role,
        password_hash=hash_password(payload.password),
    )
    session.add(created)
    session.flush()
    record_audit(
        session,
        action="user.create",
        user=user,
        object_type="user",
        object_id=created.id,
        detail={"username": created.username, "role": created.role},
    )
    session.commit()
    return UserOut.of(created)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: dict[str, Any],
    user: CurrentUser,
    session: DbSession,
) -> UserOut:
    require_admin(user)
    target = session.get(User, user_id)
    if target is None:
        raise ApiError("NOT_FOUND", "用户不存在", status_code=404)
    allowed = {"display_name", "role", "is_active"}
    unknown = set(payload) - allowed
    if unknown:
        raise ApiError("INVALID_FIELD", f"不支持修改字段: {sorted(unknown)}", status_code=400)
    if "role" in payload and payload["role"] not in {"admin", "engineer", "delivery", "viewer"}:
        raise ApiError("INVALID_FIELD", "非法角色", status_code=400)
    if "is_active" in payload and not isinstance(payload["is_active"], bool):
        raise ApiError("INVALID_FIELD", "is_active 必须为布尔值", status_code=400)
    if target.id == user.id and (payload.get("is_active") is False or payload.get("role", "admin") != "admin"):
        raise ApiError("ADMIN_SELF_UPDATE", "管理员无法停用或降级当前账号", status_code=409)
    for key, value in payload.items():
        setattr(target, key, value)
    record_audit(session, action="user.update", user=user, object_type="user", object_id=target.id, detail=payload)
    session.commit()
    return UserOut.of(target)
