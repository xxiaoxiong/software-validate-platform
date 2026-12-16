"""Immutable checklist publication and acceptance coverage."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import AcceptanceChecklist, AcceptanceRecord, DeploymentRun


class ChecklistItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
    title: str = Field(min_length=1, max_length=160)
    procedure: str = Field(min_length=1, max_length=3000)
    expected: str = Field(min_length=1, max_length=2000)
    required: bool = True
    evidence_required: bool = False


class ChecklistCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ChecklistItem] = Field(min_length=1, max_length=100)


def validate_checklist(request: ChecklistCreate) -> tuple[list[dict[str, Any]], str]:
    items = [item.model_dump() for item in request.items]
    if len({item["id"] for item in items}) != len(items) or not any(item["required"] for item in items):
        raise ApiError("INVALID_CHECKLIST", "验收项标识必须唯一且至少有一项必测", status_code=422)
    for item in items:
        for field in ("title", "procedure", "expected"):
            item[field] = item[field].strip()
            if not item[field]:
                raise ApiError("INVALID_CHECKLIST", "验收标题、步骤与预期结果不可留空", status_code=422)
    encoded = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return items, hashlib.sha256(encoded).hexdigest()


def checklist_out(checklist: AcceptanceChecklist) -> dict[str, Any]:
    return {
        "id": checklist.id, "version": checklist.version, "product_version_id": checklist.product_version_id,
        "items": checklist.items, "content_sha256": checklist.content_sha256,
        "created_at": checklist.created_at.isoformat(),
    }


def latest_checklist(session: Session, project_id: int, product_version_id: int) -> AcceptanceChecklist | None:
    return session.scalar(select(AcceptanceChecklist).where(
        AcceptanceChecklist.project_id == project_id, AcceptanceChecklist.product_version_id == product_version_id
    ).order_by(AcceptanceChecklist.version.desc()).limit(1))


def latest_acceptance(session: Session, run: DeploymentRun) -> dict[str, AcceptanceRecord]:
    records = session.scalars(select(AcceptanceRecord).where(
        AcceptanceRecord.deployment_run_id == run.id, AcceptanceRecord.project_id == run.project_id
    ).order_by(AcceptanceRecord.id))
    return {record.item: record for record in records}


def acceptance_coverage(checklist: AcceptanceChecklist | None, records: dict[str, AcceptanceRecord]) -> dict[str, Any]:
    if checklist is None:
        return {"legacy": True, "required_count": 0, "completed_count": 0, "missing": [], "failed": [], "blocked": []}
    required = [item for item in checklist.items if item["required"]]
    missing, failed, blocked = [], [], []
    for item in required:
        record = records.get(item["id"])
        if not record or record.status == "NOT_TESTED":
            missing.append(item["id"])
        elif record.status == "FAIL":
            failed.append(item["id"])
        elif record.status == "BLOCKED":
            blocked.append(item["id"])
        elif item["evidence_required"] and not record.evidence_sha256:
            missing.append(item["id"])
    return {
        "legacy": False, "required_count": len(required), "missing": missing, "failed": failed, "blocked": blocked,
        "completed_count": len(required) - len(missing) - len(blocked),
    }
