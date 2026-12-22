from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.access_tickets import TICKET_TTL_SECONDS
from app.audit import record_audit
from app.deps import ADMIN_ONLY_JOBS, CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.models import Artifact, EnvironmentSnapshot, Job, ReadTicket, Report, Sandbox, User, utcnow
from app.sandbox.guest import check_guest_path
from app.security import decode_access_token, new_token, token_hash

router = APIRouter(tags=["read-tickets"])
Purpose = Literal["report.download", "artifact.download", "snapshot.raw", "guest.download", "job.stream"]
_MODELS = {"report.download": Report, "artifact.download": Artifact, "snapshot.raw": EnvironmentSnapshot,
           "guest.download": Sandbox, "job.stream": Job}


class TicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Purpose
    object_id: int = Field(gt=0, le=2**63 - 1)
    path: str = Field(default="", max_length=512)


@router.post("/projects/{project_id}/read-tickets", status_code=201)
def issue_read_ticket(project_id: int, payload: TicketCreate, request: Request, response: Response,
                      user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    target = session.get(_MODELS[payload.purpose], payload.object_id)
    if target is None or target.project_id != project_id:
        raise ApiError("NOT_FOUND", "项目内未找到该对象", status_code=404)
    if isinstance(target, Job) and user.role != "admin" and target.type in ADMIN_ONLY_JOBS:
        raise ApiError("NOT_FOUND", "项目内未找到该对象", status_code=404)
    if payload.purpose == "guest.download":
        path = check_guest_path(payload.path)
    elif payload.path:
        raise ApiError("INVALID_FIELD", "该票据用途不接受文件路径", status_code=422)
    else:
        path = ""
    session.execute(select(User.id).where(User.id == user.id).with_for_update())
    now = utcnow()
    pending = session.scalar(select(func.count()).select_from(ReadTicket).where(
        ReadTicket.user_id == user.id, ReadTicket.expires_at > now,
        ReadTicket.used_at.is_(None), ReadTicket.revoked_at.is_(None),
    )) or 0
    if pending >= 32:
        raise ApiError("READ_TICKET_LIMIT", "未使用的读取票据已达上限", status_code=429)
    credential = decode_access_token(request.headers["authorization"].split(" ", 1)[1].strip())
    expires_at = min(now + dt.timedelta(seconds=TICKET_TTL_SECONDS), dt.datetime.fromtimestamp(credential["exp"], tz=dt.timezone.utc))
    token = new_token()
    ticket = ReadTicket(user_id=user.id, project_id=project_id, purpose=payload.purpose, object_id=target.id,
                        target_path=path, token_hash=token_hash(token), expires_at=expires_at)
    session.add(ticket)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": ticket.id, "ticket": token, "expires_at": expires_at.isoformat()}


@router.delete("/projects/{project_id}/read-tickets/{ticket_id}", status_code=204)
def revoke_read_ticket(project_id: int, ticket_id: str, user: CurrentUser, session: DbSession) -> Response:
    ensure_project_access(session, user, project_id)
    ticket = session.get(ReadTicket, ticket_id, with_for_update=True)
    if ticket is None or ticket.project_id != project_id or ticket.user_id != user.id:
        raise ApiError("NOT_FOUND", "该读取票据不存在", status_code=404)
    if ticket.revoked_at is None:
        ticket.revoked_at = utcnow()
        record_audit(session, action="read_ticket.revoke", user=user, project_id=project_id,
                     object_type="read_ticket", object_id=ticket.id, detail={"purpose": ticket.purpose})
        session.commit()
    return Response(status_code=204)
