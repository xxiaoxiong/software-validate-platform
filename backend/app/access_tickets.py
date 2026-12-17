"""Consume a short-lived read ticket only for its authenticated principal and bound resource."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.errors import ApiError
from app.models import ReadTicket, User, utcnow
from app.security import token_hash

TICKET_HEADER = "x-vvp-read-ticket"
TICKET_TTL_SECONDS = 60
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")


@dataclass(frozen=True)
class ConsumedTicket:
    id: str
    expires_at: dt.datetime


def consume_read_ticket(
    request: Request, session: Session, user: User, purpose: str, project_id: int, object_id: int, target_path: str = "",
) -> ConsumedTicket | None:
    # The header-only Bearer contract remains available to existing API clients.
    supplied = request.headers.get(TICKET_HEADER)
    if supplied is None:
        return None
    if not _TOKEN.fullmatch(supplied):
        raise ApiError("READ_TICKET_INVALID", "读取票据无效或已过期", status_code=401)
    now = utcnow()
    row = session.execute(update(ReadTicket).where(
        ReadTicket.token_hash == token_hash(supplied), ReadTicket.user_id == user.id, ReadTicket.purpose == purpose,
        ReadTicket.project_id == project_id, ReadTicket.object_id == object_id, ReadTicket.target_path == target_path,
        ReadTicket.expires_at > now, ReadTicket.used_at.is_(None), ReadTicket.revoked_at.is_(None),
    ).values(used_at=now).returning(ReadTicket.id, ReadTicket.expires_at)).one_or_none()
    if row is None:
        raise ApiError("READ_TICKET_INVALID", "读取票据无效、已过期或已使用", status_code=401)
    session.commit()
    return ConsumedTicket(row.id, row.expires_at)


def purge_expired_read_tickets() -> None:
    with SessionLocal() as session:
        session.execute(delete(ReadTicket).where(ReadTicket.expires_at < utcnow() - dt.timedelta(minutes=10)))
        session.commit()
