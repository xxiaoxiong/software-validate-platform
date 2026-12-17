"""Expire partial uploads before removing their staging files."""
import datetime as dt
import logging

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import UploadSession, utcnow
from app.storage.local import storage

logger = logging.getLogger(__name__)
_ACTIVE = ("INIT", "UPLOADING")
_FINAL = ("ABORTED", "EXPIRED", "COMPLETED")


def remove_staging(upload: UploadSession) -> bool:
    if not upload.temp_path:
        return True
    if upload.temp_path != f"uploads/{upload.id}.part":
        logger.error("Unexpected staging key for upload %s", upload.id)
        return False
    try:
        storage.delete(upload.temp_path)
    except OSError:
        logger.warning("Upload staging cleanup will retry for %s", upload.id, exc_info=True)
        return False
    upload.temp_path = ""
    return True


def reap_upload_sessions(session: Session) -> int:
    cutoff = utcnow() - dt.timedelta(seconds=get_settings().upload_session_ttl_seconds)
    uploads = session.scalars(select(UploadSession).where(or_(
        and_(UploadSession.state.in_(_ACTIVE), UploadSession.updated_at <= cutoff),
        and_(UploadSession.state.in_(_FINAL), UploadSession.temp_path != ""),
    )).order_by(UploadSession.updated_at).limit(100).with_for_update(skip_locked=True)).all()
    if not uploads:
        return 0
    for upload in uploads:
        if upload.state in _ACTIVE:
            upload.state = "EXPIRED"
    session.commit()
    cleaned = sum(remove_staging(upload) for upload in uploads)
    session.commit()
    return cleaned
