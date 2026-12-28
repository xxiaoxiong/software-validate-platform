"""独立源短期授权会话与一次性票据（ADR-0002）：URL 非秘密，Cookie 为 host-only HttpOnly，库中只存 hash。"""
from __future__ import annotations

import datetime as dt
import hmac
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from fastapi import Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.deps import project_role
from app.errors import ApiError
from app.models import (
    AccessSession,
    AccessTicket,
    ApplicationEndpoint,
    PreviewSession,
    Sandbox,
    User,
    utcnow,
)
from app.security import new_token, token_hash
from app.workbench.endpoints import (
    ORIGIN_KEY_RE,
    _origin_public_url,
    ensure_origin_key,
    ensure_relay_binding,
    issue_access,
    origin_root_url,
    stable_origin_url,
)

SESSION_COOKIE_NAME = "vvp_app_session"
BOOTSTRAP_TICKET_TTL_SECONDS = 120


@dataclass
class SessionAuthResult:
    ok: bool
    reason: str
    session_row: AccessSession | None = None
    endpoint: ApplicationEndpoint | None = None
    sandbox: Sandbox | None = None
    preview: PreviewSession | None = None
    user: User | None = None


def _parse_cookie_value(cookie_header: str, name: str) -> str:
    if not cookie_header:
        return ""
    try:
        jar = SimpleCookie()
        jar.load(cookie_header)
        if name in jar:
            return jar[name].value or ""
    except Exception:
        pass
    for part in cookie_header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v.strip().strip('"')
    return ""


def expected_host_netloc(endpoint: ApplicationEndpoint, settings=None) -> str:
    settings = settings or get_settings()
    ensure_origin_key(endpoint)
    return _origin_public_url(endpoint.origin_key, endpoint, settings)[1].lower()


def _host_matches_endpoint(endpoint: ApplicationEndpoint, host: str, settings=None) -> bool:
    host_clean = (host or "").strip().lower()
    if not host_clean:
        return False
    expected = expected_host_netloc(endpoint, settings)
    return host_clean == expected


def create_session_ticket(
    session: Session, endpoint: ApplicationEndpoint, user: User, *,
    ttl_seconds: int | None = None, ip: str = "",
) -> dict[str, Any]:
    """为本人签发一次性 bootstrap ticket，并确保中继绑定与固定 origin URL 就绪。"""
    settings = get_settings()
    access = issue_access(session, endpoint, user, ttl_seconds=ttl_seconds, commit=False)
    now = utcnow()
    plain_ticket = new_token(32)
    ticket = AccessTicket(
        token_hash=token_hash(plain_ticket), project_id=endpoint.project_id, endpoint_id=endpoint.id,
        sandbox_id=endpoint.sandbox_id or int(access.get("sandbox_id") or 0),
        user_id=user.id, kind="bootstrap", label="bootstrap", created_by=user.id, max_uses=1, used_count=0,
        expires_at=now + dt.timedelta(seconds=BOOTSTRAP_TICKET_TTL_SECONDS),
    )
    session.add(ticket)
    session.flush()
    stable_url = access["url"]
    origin_root = origin_root_url(endpoint, settings)
    launch_url = f"{origin_root}/__vvp_session?ticket={plain_ticket}"
    # 审计复用 issue_access 已写入的 endpoint.access_issue（含上下文 ip），不重复写第二条同事实审计；
    # 兑换成功时再写 access.session_create，形成“签发入口访问 → 建立会话”的清晰两段式链路。
    session.commit()
    return {
        **access,
        "url": stable_url,
        "launch_url": launch_url,
        "origin_stable": True,
        "expires_in": BOOTSTRAP_TICKET_TTL_SECONDS,
        "ticket_expires_at": ticket.expires_at.isoformat(),
        "session_expires_at": access.get("session_expires_at") or access.get("expires_at"),
    }


def issue_user_access(
    session: Session, endpoint: ApplicationEndpoint, user: User, *,
    ttl_seconds: int | None = None, ip: str = "",
) -> dict[str, Any]:
    return create_session_ticket(session, endpoint, user, ttl_seconds=ttl_seconds, ip=ip)


def redeem_ticket_response(
    session: Session, ticket_plain: str, *, host: str, ip: str = "", user_agent: str = "",
) -> Response:
    """校验一次性/分享票据并颁发 host-only HttpOnly 会话 Cookie，302 到干净路径（Location 不含票据）。"""
    settings = get_settings()
    plain = (ticket_plain or "").strip()
    if not plain or len(plain) > 256:
        raise ApiError("ACCESS_TICKET_INVALID", "会话票据无效", status_code=403)
    ticket = session.scalar(select(AccessTicket).where(AccessTicket.token_hash == token_hash(plain)).with_for_update())
    if ticket is None:
        raise ApiError("ACCESS_TICKET_INVALID", "会话票据无效或不存在", status_code=403)
    now = utcnow()
    if ticket.revoked_at is not None:
        raise ApiError("ACCESS_TICKET_REVOKED", "会话票据已被撤销", status_code=403)
    if ticket.expires_at <= now:
        raise ApiError("ACCESS_TICKET_EXPIRED", "会话票据已过期", status_code=403)
    if int(ticket.used_count or 0) >= int(ticket.max_uses or 1):
        raise ApiError("ACCESS_TICKET_USED", "会话票据已使用或次数耗尽", status_code=403)

    endpoint = session.get(ApplicationEndpoint, ticket.endpoint_id, with_for_update=True)
    if endpoint is None or endpoint.project_id != ticket.project_id:
        raise ApiError("ACCESS_TICKET_INVALID", "会话票据绑定的入口不存在", status_code=403)
    ensure_origin_key(endpoint)
    if not _host_matches_endpoint(endpoint, host, settings):
        raise ApiError("ACCESS_HOST_MISMATCH", "票据兑换主机与应用入口不匹配", status_code=403)

    user: User | None = None
    if ticket.kind == "share":
        kind = "share"
        sess_user_id = None
        meta_actor = session.get(User, ticket.created_by) if ticket.created_by else None
        try:
            preview, meta = ensure_relay_binding(session, endpoint, meta_actor)
        except ApiError as exc:
            raise ApiError("PREVIEW_DENIED", f"当前无法开启应用访问：{exc.message}", status_code=403) from exc
        session_exp = now + dt.timedelta(seconds=settings.app_access_ttl_seconds)
        for cap in (ticket.expires_at, meta["session_expires_at"]):
            if cap is not None and cap < session_exp:
                session_exp = cap
        session_expires_at = session_exp
    else:
        kind = "user"
        user = session.get(User, ticket.user_id) if ticket.user_id else None
        if user is None or not user.is_active or project_role(session, user, ticket.project_id) is None:
            raise ApiError("ACCESS_DENIED", "授权用户已失效或已无该项目访问权限", status_code=403)
        sess_user_id = user.id
        try:
            preview, meta = ensure_relay_binding(session, endpoint, user)
        except ApiError as exc:
            raise ApiError("PREVIEW_DENIED", f"当前无法开启应用访问：{exc.message}", status_code=403) from exc
        session_expires_at = meta["session_expires_at"]
        if session_expires_at <= now:
            raise ApiError("PREVIEW_EXPIRED", "沙箱即将到期或已过期，请延长环境有效期后再试", status_code=403)

    ticket.used_count = int(ticket.used_count or 0) + 1
    ticket.last_used_at = now
    secret = new_token(32)
    sess = AccessSession(
        project_id=ticket.project_id, endpoint_id=endpoint.id, sandbox_id=preview.sandbox_id,
        preview_id=preview.id, user_id=sess_user_id, ticket_id=ticket.id, kind=kind,
        token_hash=token_hash(secret), created_ip=(ip or "")[:64], expires_at=session_expires_at,
    )
    session.add(sess)
    session.flush()
    max_age = max(1, int((session_expires_at - now).total_seconds()))
    clean_path = endpoint.path if endpoint.path and endpoint.path.startswith("/") else "/"
    record_audit(
        session, action="access.session_create", user=user, project_id=endpoint.project_id,
        object_type="access_session", object_id=sess.id, ip=ip,
        detail={"kind": kind, "session_id": sess.id, "endpoint_id": endpoint.id, "ticket_kind": ticket.kind,
                "expires_at": session_expires_at.isoformat()},
    )
    from app.diagnostics.emit import emit_event

    emit_event(
        "access.session_create", "已建立独立源应用会话", category="timeline", source="api", origin="domain",
        outcome="SUCCEEDED", project_id=endpoint.project_id, endpoint_id=endpoint.id, sandbox_id=sandbox_id_of(sess),
        object_type="access_session", object_id=str(sess.id),
        attributes={"kind": kind, "ticket_kind": ticket.kind},
    )
    session.commit()

    origin_scheme = urlsplit(origin_root_url(endpoint, settings)).scheme or "http"
    response = RedirectResponse(url=clean_path, status_code=302)
    response.set_cookie(
        key=SESSION_COOKIE_NAME, value=f"{sess.id}.{secret}", max_age=max_age, path="/",
        httponly=True, samesite="lax", secure=(origin_scheme == "https"),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def sandbox_id_of(sess: AccessSession) -> int | None:
    return sess.sandbox_id


def validate_session_cookie(
    session: Session,
    cookie_header: str,
    *,
    expected_host: str = "",
    expected_endpoint_id: int | None = None,
    touch: bool = False,
) -> SessionAuthResult:
    raw_cookie = _parse_cookie_value(cookie_header, SESSION_COOKIE_NAME)
    if not raw_cookie or "." not in raw_cookie:
        return SessionAuthResult(False, "no_session_cookie")
    sid, _, secret = raw_cookie.partition(".")
    if not sid or not secret or len(secret) < 16:
        return SessionAuthResult(False, "malformed_session_cookie")
    row = session.get(AccessSession, sid)
    if row is None or not hmac.compare_digest(str(row.token_hash or ""), token_hash(secret)):
        return SessionAuthResult(False, "session_secret_mismatch")
    now = utcnow()
    if row.revoked_at is not None:
        return SessionAuthResult(False, "session_revoked", row)
    if row.expires_at is None or row.expires_at <= now:
        return SessionAuthResult(False, "session_expired", row)
    if expected_endpoint_id is not None and int(row.endpoint_id or 0) != int(expected_endpoint_id):
        return SessionAuthResult(False, "session_endpoint_mismatch", row)

    endpoint = session.get(ApplicationEndpoint, row.endpoint_id)
    if endpoint is None or endpoint.project_id != row.project_id:
        return SessionAuthResult(False, "endpoint_missing", row)
    if endpoint.access_state == "revoked":
        return SessionAuthResult(False, "endpoint_revoked", row, endpoint)
    if expected_host and not _host_matches_endpoint(endpoint, expected_host):
        return SessionAuthResult(False, "host_mismatch", row, endpoint)

    sandbox = session.get(Sandbox, row.sandbox_id) if row.sandbox_id else (
        session.get(Sandbox, endpoint.sandbox_id) if endpoint.sandbox_id else None
    )
    if sandbox is None or sandbox.state != "RUNNING":
        return SessionAuthResult(False, "sandbox_not_running", row, endpoint, sandbox)

    preview = session.get(PreviewSession, row.preview_id) if row.preview_id else None
    if preview is None or preview.state != "ACTIVE" or preview.revoked_at is not None:
        return SessionAuthResult(False, "relay_binding_inactive", row, endpoint, sandbox, preview)
    if preview.expires_at is not None and preview.expires_at <= now:
        return SessionAuthResult(False, "relay_binding_expired", row, endpoint, sandbox, preview)

    user: User | None = None
    if row.kind == "share":
        # share 会话严格跟随来源 share 票据的撤销与到期；与 bootstrap 票据 120s 寿命无关
        src_ticket = session.get(AccessTicket, row.ticket_id) if row.ticket_id else None
        if src_ticket is None or src_ticket.revoked_at is not None or src_ticket.expires_at <= now:
            return SessionAuthResult(False, "share_ticket_revoked_or_expired", row, endpoint, sandbox, preview)
        # 校验来源确实是 share 票据
        if src_ticket.kind != "share":
            return SessionAuthResult(False, "share_ticket_kind_mismatch", row, endpoint, sandbox, preview)
    elif row.user_id is not None:
        user = session.get(User, row.user_id)
        if user is None or not user.is_active:
            return SessionAuthResult(False, "user_disabled", row, endpoint, sandbox, preview, None)
        if project_role(session, user, row.project_id) is None:
            return SessionAuthResult(False, "user_role_removed", row, endpoint, sandbox, preview, user)
    elif row.ticket_id:
        # 兼容历史 kind 字段异常但关联 user 的情况
        return SessionAuthResult(False, "session_owner_missing", row, endpoint, sandbox, preview)

    if touch and (row.last_used_at is None or (now - row.last_used_at) >= dt.timedelta(seconds=60)):
        row.last_used_at = now
        row.updated_at = now
        session.flush()
    return SessionAuthResult(True, "ok", row, endpoint, sandbox, preview, user)


def check_session_still_valid(cookie_value: str, endpoint_id: int) -> bool:
    """供长连接看门狗在独立短事务中轮询会话与沙箱状态（不依赖长事务快照）。

    仅在明确判定会话无效（撤销/过期/成员移除/沙箱非 RUNNING/share 失效）时返回 False；
    数据库瞬断异常返回 True 避免误杀，下一轮继续复查。
    """
    from app.db import SessionLocal

    try:
        with SessionLocal() as db:
            return validate_session_cookie(
                db, f"{SESSION_COOKIE_NAME}={cookie_value}", expected_endpoint_id=endpoint_id
            ).ok
    except Exception:
        return True


def revoke_user_sessions(session: Session, user_id: int) -> int:
    """注销指定平台用户的全部 AccessSession（不 commit，由调用方提交）。"""
    now = utcnow()
    rows = list(session.scalars(select(AccessSession).where(
        AccessSession.user_id == user_id, AccessSession.revoked_at.is_(None)).with_for_update()).all())
    for r in rows:
        r.revoked_at = now
    return len(rows)


def _upstream_for(preview: PreviewSession, sandbox: Sandbox) -> str:
    settings = get_settings()
    relay_host = (sandbox.gateway_config or {}).get("preview_host") or settings.preview_backend_host
    return f"{relay_host}:{preview.relay_port}"


def _ok_auth_response(preview: PreviewSession, sandbox: Sandbox) -> Response:
    preview.last_access_at = utcnow()
    return Response(
        status_code=200,
        headers={
            "X-Preview-Upstream": _upstream_for(preview, sandbox),
            "X-Preview-Sandbox": str(sandbox.id),
            "X-Preview-Mode": preview.access_mode or "path",
        },
    )


def preview_authorize(
    session: Session, *, x_preview_token: str = "", host: str = "", cookie_header: str = "",
) -> Response:
    """供 Nginx auth_request / 纵深防御兼容：

    - 路径模式 `/p/<token>/`：校验 X-Preview-Token 且必须属于 access_mode='path' 的 PreviewSession；
    - 独立源 Host：Host 首标签仅是非秘密 origin_key，必须同时携带有效 vvp_app_session Cookie 才 200；
      旧 32hex token 首标签书签返回 403 引导回工作台（绝不把 URL/Host 当长期凭据）。
    """
    settings = get_settings()
    if x_preview_token:
        preview = session.scalar(select(PreviewSession).where(PreviewSession.token_hash == token_hash(x_preview_token)))
        if preview is not None and (preview.access_mode or "path") != "path":
            preview = None
        if preview is None or preview.state != "ACTIVE" or preview.revoked_at is not None:
            raise ApiError("PREVIEW_DENIED", "预览链接无效或已撤销", status_code=403)
        if preview.expires_at and preview.expires_at < utcnow():
            raise ApiError("PREVIEW_EXPIRED", "预览链接已过期", status_code=403)
        sandbox = session.get(Sandbox, preview.sandbox_id)
        if sandbox is None or sandbox.state != "RUNNING":
            raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，预览已关闭", status_code=403)
        if preview.created_by:
            owner = session.get(User, preview.created_by)
            if owner is None or not owner.is_active or project_role(session, owner, preview.project_id) is None:
                raise ApiError("PREVIEW_DENIED", "授权用户已失效或已无项目访问权限", status_code=403)
        resp = _ok_auth_response(preview, sandbox)
        session.commit()
        return resp

    host_value = (host or "").strip().lower().rstrip(".")
    hostname = host_value.split(":", 1)[0] if host_value else ""
    label = hostname.split(".", 1)[0] if hostname else ""
    if label and len(label) == 32 and all(c in "0123456789abcdef" for c in label):
        raise ApiError("PREVIEW_LEGACY_TOKEN_DISABLED", "旧版含令牌预览地址已停用，请回到验证工作台重新打开应用", status_code=403)
    if not label or not ORIGIN_KEY_RE.fullmatch(label):
        raise ApiError("PREVIEW_DENIED", "应用独立源 Host 无效", status_code=403)
    endpoint = session.scalar(select(ApplicationEndpoint).where(ApplicationEndpoint.origin_key == label))
    if endpoint is None or not _host_matches_endpoint(endpoint, host_value, settings):
        raise ApiError("PREVIEW_DENIED", "应用独立源 Host 与入口不匹配", status_code=403)
    res = validate_session_cookie(session, cookie_header, expected_host=host_value, expected_endpoint_id=endpoint.id)
    if not res.ok or res.preview is None or res.sandbox is None:
        raise ApiError("PREVIEW_DENIED", "应用访问会话缺失、已过期或已撤销，请通过验证工作台重新授权", status_code=403)
    res.preview.last_access_at = utcnow()
    res.session_row.last_used_at = utcnow() if res.session_row else None
    resp = _ok_auth_response(res.preview, res.sandbox)
    resp.headers["X-Preview-Mode"] = "origin"
    session.commit()
    return resp


# --- 显式分享与会话管理 -------------------------------------------------------
def share_to_dict(t: AccessTicket, *, endpoint: ApplicationEndpoint | None = None) -> dict[str, Any]:
    now = utcnow()
    state = "ACTIVE"
    if t.revoked_at is not None:
        state = "REVOKED"
    elif t.expires_at <= now:
        state = "EXPIRED"
    elif int(t.used_count or 0) >= int(t.max_uses or 1) and t.kind != "share":
        state = "EXHAUSTED"
    stable_url = stable_origin_url(endpoint) if endpoint is not None and endpoint.origin_key else None
    data = {
        "id": t.id,
        "share_id": t.id,
        "label": t.label or "",
        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "used_count": int(t.used_count or 0),
        "max_uses": int(t.max_uses or 1),
        "revoked": t.revoked_at is not None,
        "revoked_at": t.revoked_at.isoformat() if t.revoked_at else None,
        "state": state,
    }
    if stable_url:
        data["stable_url"] = stable_url
    return data


def create_share(
    session: Session, endpoint: ApplicationEndpoint, user: User, *,
    ttl_seconds: int, label: str = "", max_uses: int | None = None, ip: str = "",
) -> dict[str, Any]:
    if not endpoint.origin_key:
        endpoint.origin_key = ensure_origin_key(endpoint)
    now = utcnow()
    ttl = max(60, min(604800, int(ttl_seconds or 3600)))
    plain = new_token(32)
    cap_uses = int(max_uses) if max_uses else 1000000
    ticket = AccessTicket(
        token_hash=token_hash(plain), project_id=endpoint.project_id, endpoint_id=endpoint.id,
        sandbox_id=endpoint.sandbox_id or 0,
        user_id=None, kind="share", label=(label or "应用分享").strip()[:80] or "应用分享",
        created_by=user.id, max_uses=max(1, min(1000000, cap_uses)), used_count=0,
        expires_at=now + dt.timedelta(seconds=ttl),
    )
    if not ticket.sandbox_id and endpoint.attempt_id:
        from app.models import ValidationAttempt

        att = session.get(ValidationAttempt, endpoint.attempt_id)
        ticket.sandbox_id = att.sandbox_id if att and att.sandbox_id else 0
    session.add(ticket)
    session.flush()
    url = f"{origin_root_url(endpoint)}/__vvp_session?ticket={plain}"
    record_audit(
        session, action="endpoint.share_create", user=user, project_id=endpoint.project_id,
        object_type="application_endpoint", object_id=endpoint.id, ip=ip,
        detail={"share_id": ticket.id, "ttl_seconds": ttl, "max_uses": ticket.max_uses, "label": ticket.label},
    )
    session.commit()
    return {
        **share_to_dict(ticket),
        "url": url,
        "launch_url": url,
        "endpoint_id": endpoint.id,
        "origin_key": endpoint.origin_key,
        "ttl_seconds": ttl,
    }


def list_shares(session: Session, endpoint: ApplicationEndpoint) -> list[dict[str, Any]]:
    rows = session.scalars(select(AccessTicket).where(
        AccessTicket.endpoint_id == endpoint.id, AccessTicket.kind == "share",
    ).order_by(AccessTicket.created_at.desc()).limit(200)).all()
    return [share_to_dict(t, endpoint=endpoint) for t in rows]


def revoke_share(session: Session, endpoint: ApplicationEndpoint, user: User, share_id: str, *, ip: str = "") -> dict[str, Any]:
    ticket = session.get(AccessTicket, share_id, with_for_update=True)
    if ticket is None or ticket.project_id != endpoint.project_id or ticket.endpoint_id != endpoint.id or ticket.kind != "share":
        raise ApiError("NOT_FOUND", "分享不存在", status_code=404)
    now = utcnow()
    if ticket.revoked_at is None:
        ticket.revoked_at = now
    updated = session.execute(
        update(AccessSession)
        .where(AccessSession.ticket_id == ticket.id, AccessSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_audit(
        session, action="endpoint.share_revoke", user=user, project_id=endpoint.project_id,
        object_type="application_endpoint", object_id=endpoint.id, ip=ip,
        detail={"share_id": ticket.id, "revoked_sessions": updated.rowcount or 0},
    )
    session.commit()
    return {"revoked": True, "share_id": ticket.id, "revoked_sessions": updated.rowcount or 0}


def session_metadata(row: AccessSession, *, user: User | None = None, label: str = "") -> dict[str, Any]:
    now = utcnow()
    active = row.revoked_at is None and row.expires_at > now
    return {
        "id": row.id,
        "session_id": row.id,
        "kind": row.kind,
        "user_id": row.user_id,
        "username": user.username if user else ("" if row.kind == "share" else ""),
        "label": label or ("分享会话" if row.kind == "share" else "本人会话"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "active": active,
    }


def list_access_sessions(session: Session, endpoint: ApplicationEndpoint) -> list[dict[str, Any]]:
    rows = session.scalars(select(AccessSession).where(
        AccessSession.endpoint_id == endpoint.id,
    ).order_by(AccessSession.created_at.desc()).limit(200)).all()
    user_ids = {r.user_id for r in rows if r.user_id}
    users = {u.id: u for u in session.scalars(select(User).where(User.id.in_(user_ids))).all()} if user_ids else {}
    ticket_ids = {r.ticket_id for r in rows if r.ticket_id}
    tickets = {t.id: t for t in session.scalars(select(AccessTicket).where(AccessTicket.id.in_(ticket_ids))).all()} if ticket_ids else {}
    out = []
    for r in rows:
        t = tickets.get(r.ticket_id) if r.ticket_id else None
        out.append(session_metadata(r, user=users.get(r.user_id) if r.user_id else None, label=(t.label if t and t.kind == "share" else "")))
    return out


def revoke_access_session(
    session: Session, endpoint: ApplicationEndpoint, user: User, session_id: str, *,
    privileged: bool = False, ip: str = "",
) -> dict[str, Any]:
    row = session.get(AccessSession, session_id, with_for_update=True)
    if row is None or row.endpoint_id != endpoint.id or row.project_id != endpoint.project_id:
        raise ApiError("NOT_FOUND", "会话不存在", status_code=404)
    if not privileged and row.user_id != user.id:
        raise ApiError("FORBIDDEN", "只能撤销本人会话", status_code=403)
    if row.revoked_at is None:
        row.revoked_at = utcnow()
    record_audit(
        session, action="access.session_revoke", user=user, project_id=endpoint.project_id,
        object_type="access_session", object_id=row.id, ip=ip,
        detail={"session_id": row.id, "kind": row.kind},
    )
    session.commit()
    return {"revoked": True, "session_id": row.id}


def access_info_for_user(session: Session, endpoint: ApplicationEndpoint, user: User) -> dict[str, Any]:
    from app.workbench.endpoints import endpoint_with_access

    data = endpoint_with_access(session, endpoint, user=user)
    acc = data.get("access") or {}
    return {
        "endpoint_id": endpoint.id,
        "url": acc.get("url"),
        "launch_url": None,
        "mode": acc.get("mode"),
        "configured_mode": acc.get("configured_mode"),
        "authorized": bool(acc.get("authorized")),
        "session_expires_at": acc.get("session_expires_at"),
        "expires_at": acc.get("session_expires_at") or acc.get("expires_at"),
        "access_state": data.get("access_state"),
        "origin_stable": bool(acc.get("origin_stable")),
        "warnings": acc.get("warnings") or [],
    }


__all__ = [
    "SESSION_COOKIE_NAME", "BOOTSTRAP_TICKET_TTL_SECONDS", "SessionAuthResult",
    "create_session_ticket", "issue_user_access", "redeem_ticket_response", "validate_session_cookie",
    "check_session_still_valid", "revoke_user_sessions", "preview_authorize",
    "create_share", "list_shares", "revoke_share", "list_access_sessions", "revoke_access_session",
    "access_info_for_user",
]
