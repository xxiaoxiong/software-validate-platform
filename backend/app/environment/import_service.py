from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.environment.normalize import normalize_report
from app.errors import ApiError
from app.models import (
    Customer,
    EnvironmentFact,
    EnvironmentProfile,
    EnvironmentSnapshot,
    Project,
    User,
)
from app.storage.local import storage

MAX_REPORT_BYTES = 64 * 1024 * 1024


def _get_or_create_customer(session: Session, project: Project, customer_id: int | None) -> Customer:
    if customer_id is not None:
        customer = session.get(Customer, customer_id)
        if customer is None or customer.project_id != project.id:
            raise ApiError("NOT_FOUND", "客户不存在", status_code=404)
        return customer
    customer = session.scalar(
        select(Customer).where(Customer.project_id == project.id, Customer.code == "unassigned")
    )
    if customer is None:
        customer = Customer(project_id=project.id, name="未分类客户", code="unassigned")
        session.add(customer)
        session.flush()
    return customer


def import_environment_report(
    session: Session,
    *,
    project: Project,
    user: User,
    raw: bytes,
    filename: str,
    customer_id: int | None = None,
    host_alias: str | None = None,
) -> tuple[EnvironmentSnapshot, bool]:
    if len(raw) > MAX_REPORT_BYTES:
        raise ApiError("REPORT_TOO_LARGE", "环境报告超过 64MiB 限制", status_code=413)
    try:
        report = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ApiError("INVALID_JSON", f"报告不是合法 JSON: {exc}", status_code=422) from exc
    if not isinstance(report, dict):
        raise ApiError("INVALID_REPORT", "报告根节点必须为对象", status_code=422)

    normalized = normalize_report(report)
    report_sha256 = hashlib.sha256(raw).hexdigest()

    existing = session.scalar(
        select(EnvironmentSnapshot).where(
            EnvironmentSnapshot.project_id == project.id,
            EnvironmentSnapshot.report_id == normalized.report_id,
        )
    )
    if existing is not None:
        if existing.raw_sha256 == report_sha256:
            return existing, True
        raise ApiError(
            "REPORT_ID_CONFLICT",
            "同一 report_id 已存在不同内容，请重新生成报告（report_id 必须唯一）",
            status_code=409,
        )

    customer = _get_or_create_customer(session, project, customer_id)
    alias = (host_alias or normalized.anonymous_host_alias).strip() or "unknown-host"
    profile = session.scalar(
        select(EnvironmentProfile).where(
            EnvironmentProfile.project_id == project.id,
            EnvironmentProfile.customer_id == customer.id,
            EnvironmentProfile.host_alias == alias,
        )
    )
    if profile is None:
        profile = EnvironmentProfile(
            project_id=project.id,
            customer_id=customer.id,
            host_alias=alias,
            description=f"{normalized.os_name} {normalized.os_version}".strip(),
        )
        session.add(profile)
        session.flush()

    relative = f"evidence/p{project.id}/environment-reports/{normalized.report_id}-{report_sha256[:12]}.json"
    _, _ = storage.write_bytes(relative, raw)

    snapshot = EnvironmentSnapshot(
        project_id=project.id,
        profile_id=profile.id,
        report_id=normalized.report_id,
        schema_version=normalized.schema_version,
        tool_version=normalized.tool_version,
        collected_at=normalized.collected_at,
        collected_by=normalized.collected_by,
        source="collector",
        anonymous_host_alias=alias,
        raw_path=relative,
        raw_sha256=report_sha256,
        report_sha256=report_sha256,
        host_fingerprint=normalized.host_fingerprint,
        deep_mode=normalized.mode == "deep",
        warnings=normalized.warnings,
        summary=normalized.summary,
    )
    session.add(snapshot)
    session.flush()

    for fact in normalized.facts:
        session.add(
            EnvironmentFact(
                project_id=project.id,
                snapshot_id=snapshot.id,
                fact_key=fact.fact_key,
                scope=fact.scope,
                subject_id=fact.subject_id,
                value=fact.value,
                value_type=fact.value_type,
                unit=fact.unit,
                status=fact.status,
                source=fact.source,
                collected_at=fact.collected_at,
                evidence_ref=fact.evidence_ref,
                sensitivity=fact.sensitivity,
                note=fact.note,
            )
        )
    session.flush()
    return snapshot, False


def snapshot_to_dict(snapshot: EnvironmentSnapshot, *, include_facts: bool = False, facts: list[EnvironmentFact] | None = None) -> dict:
    payload = {
        "id": snapshot.id,
        "profile_id": snapshot.profile_id,
        "report_id": snapshot.report_id,
        "origin": snapshot.origin,
        "schema_version": snapshot.schema_version,
        "tool_version": snapshot.tool_version,
        "collected_at": _iso(snapshot.collected_at),
        "collected_by": snapshot.collected_by,
        "anonymous_host_alias": snapshot.anonymous_host_alias,
        "host_fingerprint": snapshot.host_fingerprint,
        "deep_mode": snapshot.deep_mode,
        "raw_sha256": snapshot.raw_sha256,
        "warnings": snapshot.warnings or [],
        "summary": snapshot.summary or {},
        "created_at": _iso(snapshot.created_at),
    }
    if include_facts:
        payload["facts"] = [fact_to_dict(f) for f in (facts or [])]
    return payload


def fact_to_dict(fact: EnvironmentFact) -> dict:
    return {
        "id": fact.id,
        "fact_key": fact.fact_key,
        "scope": fact.scope,
        "subject_id": fact.subject_id,
        "value": fact.value,
        "value_type": fact.value_type,
        "unit": fact.unit,
        "status": fact.status,
        "source": fact.source,
        "collected_at": _iso(fact.collected_at),
        "evidence_ref": fact.evidence_ref,
        "sensitivity": fact.sensitivity,
        "note": fact.note,
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
