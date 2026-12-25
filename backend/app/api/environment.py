from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import lazyload

from app.access_tickets import consume_read_ticket
from app.audit import record_audit
from app.config import get_settings
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.environment.collector_release import collector_release
from app.environment.diff import compare_snapshots
from app.environment.import_service import (
    import_environment_report,
    snapshot_to_dict,
)
from app.errors import ApiError
from app.models import Customer, EnvironmentFact, EnvironmentProfile, EnvironmentSnapshot
from app.storage.local import storage

router = APIRouter(tags=["environment"])

DOMAINS = ("cpu", "os", "lib", "container", "storage", "network", "security", "param", "external")


class DiffRequest(BaseModel):
    base_snapshot_id: int
    target_snapshot_id: int


@router.get("/projects/{project_id}/collectors")
def collectors(project_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    return collector_release()


@router.get("/projects/{project_id}/collectors/{architecture}/download")
def download_collector(project_id: int, architecture: Literal["amd64", "arm64"], user: CurrentUser, session: DbSession,
                       sha256: str = Query(pattern=r"^[0-9a-f]{64}$")) -> FileResponse:
    ensure_project_access(session, user, project_id)
    entry, = collector_release(architecture)
    if not entry["available"]:
        raise ApiError("COLLECTOR_UNAVAILABLE", "该架构的采集器尚未随当前发行包提供", status_code=404)
    if entry["sha256"] != sha256:
        raise ApiError("COLLECTOR_CHANGED", "采集器已更新，请刷新下载列表", status_code=409)
    name = entry["name"]
    return FileResponse(Path(get_settings().runtime_assets_dir) / name, filename=name, media_type="application/octet-stream",
                        headers={"Cache-Control": "private, no-store", "X-Checksum-Sha256": entry["sha256"]})


@router.post("/projects/{project_id}/customers", status_code=201)
def create_customer(project_id: int, payload: dict[str, Any], user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    name = str(payload.get("name", "")).strip()
    if not name:
        raise ApiError("INVALID_FIELD", "客户名称不能为空", status_code=400)
    customer = Customer(project_id=project_id, name=name, code=str(payload.get("code", ""))[:64])
    session.add(customer)
    record_audit(session, action="customer.create", user=user, project_id=project_id, object_type="customer", object_id=0, detail={"name": name})
    session.commit()
    return {"id": customer.id, "name": customer.name, "code": customer.code}


@router.get("/projects/{project_id}/customers")
def list_customers(project_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    rows = session.scalars(select(Customer).where(Customer.project_id == project_id).order_by(Customer.id)).all()
    return [{"id": c.id, "name": c.name, "code": c.code} for c in rows]


@router.post("/projects/{project_id}/environment-reports/import", status_code=201)
async def import_report(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    file: UploadFile = File(...),
    customer_id: int | None = Form(default=None),
    host_alias: str | None = Form(default=None),
) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    raw = await file.read()
    project = ensure_project_access(session, user, project_id, "delivery")
    snapshot, duplicate = import_environment_report(
        session,
        project=project,
        user=user,
        raw=raw,
        filename=file.filename or "report.json",
        customer_id=customer_id,
        host_alias=host_alias,
    )
    record_audit(
        session,
        action="environment.import" + (".duplicate" if duplicate else ""),
        user=user,
        project_id=project_id,
        object_type="environment_snapshot",
        object_id=snapshot.id,
        detail={"report_id": snapshot.report_id, "duplicate": duplicate},
    )
    session.commit()
    data = snapshot_to_dict(snapshot)
    data["duplicate"] = duplicate
    return data


@router.get("/projects/{project_id}/environment-profiles")
def list_profiles(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    page: int | None = Query(default=None, ge=1, le=2147483647),
    page_size: int | None = Query(default=None, ge=1, le=100),
    q: str = Query(default="", max_length=160),
    customer_id: int | None = Query(default=None, gt=0, le=2147483647),
    sort: Literal["oldest", "newest"] = "oldest",
) -> list[dict] | dict:
    ensure_project_access(session, user, project_id)
    conditions = [EnvironmentProfile.project_id == project_id, Customer.project_id == project_id]
    if customer_id is not None:
        conditions.append(Customer.id == customer_id)
    term = q.strip()
    digits = term.removeprefix("#")
    ident = int(digits) if digits.isascii() and digits.isdecimal() and len(digits) <= 10 else None
    if ident is not None and ident > 2147483647:
        ident = None
    if term.startswith("#") and ident is not None:
        conditions.append(EnvironmentProfile.id == ident)
    elif term:
        matching = EnvironmentProfile.host_alias.icontains(term, autoescape=True) | Customer.name.icontains(term, autoescape=True)
        if ident is not None:
            matching = matching | (EnvironmentProfile.id == ident)
        conditions.append(matching)
    snapshot_count = (
        select(func.count(EnvironmentSnapshot.id))
        .where(EnvironmentSnapshot.profile_id == EnvironmentProfile.id, EnvironmentSnapshot.project_id == project_id)
        .scalar_subquery()
    )
    scoped = (
        select(EnvironmentProfile, Customer, snapshot_count)
        .join(Customer, Customer.id == EnvironmentProfile.customer_id)
        .where(*conditions)
    )
    query = scoped.order_by(EnvironmentProfile.id.desc() if sort == "newest" else EnvironmentProfile.id.asc())
    paginated = page is not None or page_size is not None
    if paginated:
        page, page_size = page or 1, page_size or 20
        total = session.scalar(select(func.count()).select_from(scoped.with_only_columns(EnvironmentProfile.id).subquery())) or 0
        query = query.offset((page - 1) * page_size).limit(page_size)
    items = [
        {
            "id": p.id,
            "host_alias": p.host_alias,
            "description": p.description,
            "customer": {"id": c.id, "name": c.name},
            "snapshot_count": count,
            "created_at": p.created_at.isoformat(),
        }
        for p, c, count in session.execute(query)
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size} if paginated else items


@router.get("/projects/{project_id}/environment-profiles/{profile_id}")
def get_profile(project_id: int, profile_id: int, user: CurrentUser, session: DbSession,
                snapshot_limit: int | None = Query(default=None, ge=1, le=100)) -> dict:
    ensure_project_access(session, user, project_id)
    profile = session.get(EnvironmentProfile, profile_id)
    if profile is None or profile.project_id != project_id:
        raise ApiError("NOT_FOUND", "环境档案不存在", status_code=404)
    query = (
        select(EnvironmentSnapshot)
        .options(lazyload(EnvironmentSnapshot.facts))
        .where(EnvironmentSnapshot.profile_id == profile_id, EnvironmentSnapshot.project_id == project_id)
        .order_by(EnvironmentSnapshot.collected_at.desc(), EnvironmentSnapshot.id.desc())
    )
    if snapshot_limit is not None:
        query = query.limit(snapshot_limit)
    snapshots = session.scalars(query).all()
    return {
        "id": profile.id,
        "host_alias": profile.host_alias,
        "description": profile.description,
        "customer_id": profile.customer_id,
        "snapshots": [snapshot_to_dict(s) for s in snapshots],
    }


@router.get("/projects/{project_id}/environment-profiles/{profile_id}/snapshots")
def list_profile_snapshots(project_id: int, profile_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    rows = session.scalars(
        select(EnvironmentSnapshot)
        .where(EnvironmentSnapshot.profile_id == profile_id, EnvironmentSnapshot.project_id == project_id)
        .order_by(EnvironmentSnapshot.collected_at.desc())
    ).all()
    return [snapshot_to_dict(s) for s in rows]


@router.get("/projects/{project_id}/environment-snapshots/{snapshot_id}")
def get_snapshot(
    project_id: int,
    snapshot_id: int,
    user: CurrentUser,
    session: DbSession,
    domain: str | None = None,
    status: str | None = None,
    q: str | None = None,
    include_facts: bool = Query(default=True),
) -> dict:
    ensure_project_access(session, user, project_id)
    snapshot = session.get(EnvironmentSnapshot, snapshot_id)
    if snapshot is None or snapshot.project_id != project_id:
        raise ApiError("NOT_FOUND", "环境快照不存在", status_code=404)
    facts: list[EnvironmentFact] = []
    if include_facts:
        stmt = select(EnvironmentFact).where(EnvironmentFact.snapshot_id == snapshot_id)
        if domain:
            if domain not in DOMAINS:
                raise ApiError("INVALID_FIELD", f"未知信息域: {domain}", status_code=400)
            stmt = stmt.where(EnvironmentFact.fact_key.like(f"{domain}.%"))
        if status:
            stmt = stmt.where(EnvironmentFact.status == status)
        if q:
            like = f"%{q}%"
            stmt = stmt.where((EnvironmentFact.fact_key.like(like)) | (EnvironmentFact.subject_id.like(like)))
        facts = list(session.scalars(stmt.order_by(EnvironmentFact.fact_key)).all())
    return snapshot_to_dict(snapshot, include_facts=include_facts, facts=facts)


@router.get("/projects/{project_id}/environment-snapshots/{snapshot_id}/raw")
def download_raw_report(project_id: int, snapshot_id: int, request: Request, user: CurrentUser, session: DbSession):
    ensure_project_access(session, user, project_id)
    snapshot = session.get(EnvironmentSnapshot, snapshot_id)
    if snapshot is None or snapshot.project_id != project_id or not snapshot.raw_path:
        raise ApiError("NOT_FOUND", "原始报告不存在", status_code=404)
    consume_read_ticket(request, session, user, "snapshot.raw", project_id, snapshot_id)
    path = storage.object_path(snapshot.raw_path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "原始报告文件缺失", status_code=404)
    record_audit(session, action="environment.raw_read", user=user, project_id=project_id,
                 object_type="environment_snapshot", object_id=snapshot_id)
    session.commit()
    return FileResponse(path, media_type="application/json", filename=f"{snapshot.report_id}.json",
                        headers={"Cache-Control": "private, no-store"})


@router.post("/projects/{project_id}/environment-diffs")
def diff_snapshots(project_id: int, payload: DiffRequest, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    base = session.get(EnvironmentSnapshot, payload.base_snapshot_id)
    target = session.get(EnvironmentSnapshot, payload.target_snapshot_id)
    if base is None or target is None or base.project_id != project_id or target.project_id != project_id:
        raise ApiError("NOT_FOUND", "快照不存在", status_code=404)
    if base.id == target.id:
        raise ApiError("INVALID_REQUEST", "请选择两个不同快照", status_code=400)
    result = compare_snapshots(session, base, target)
    record_audit(
        session,
        action="environment.diff",
        user=user,
        project_id=project_id,
        object_type="environment_snapshot",
        object_id=f"{base.id}->{target.id}",
        detail=result["summary"],
    )
    session.commit()
    return result


@router.get("/projects/{project_id}/environment-snapshots")
def list_snapshots(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    q: str = Query(default="", max_length=160),
    origin: str | None = Query(default=None, pattern=r"^(customer|guest)$"),
) -> dict:
    ensure_project_access(session, user, project_id)
    conditions = [EnvironmentSnapshot.project_id == project_id]
    if origin:
        conditions.append(EnvironmentSnapshot.origin == origin)
    term = q.strip().removeprefix("#")
    if term.isascii() and term.isdecimal() and len(term) <= 18:
        conditions.append(EnvironmentSnapshot.id == int(term))
    elif term:
        conditions.append(EnvironmentSnapshot.anonymous_host_alias.icontains(term, autoescape=True)
                          | EnvironmentSnapshot.report_id.icontains(term, autoescape=True))
    total = session.scalar(select(func.count(EnvironmentSnapshot.id)).where(*conditions))
    rows = session.scalars(
        select(EnvironmentSnapshot)
        .where(*conditions)
        .order_by(EnvironmentSnapshot.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {"items": [snapshot_to_dict(s) for s in rows], "total": total or 0, "page": page, "page_size": page_size}


@router.delete("/projects/{project_id}/environment-snapshots/{snapshot_id}")
def delete_snapshot(project_id: int, snapshot_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除未被预检、计划、验证任务、部署运行或沙箱证据引用的环境快照及原始报告。"""
    ensure_project_access(session, user, project_id, "delivery")
    snapshot = session.get(EnvironmentSnapshot, snapshot_id)
    if snapshot is None or snapshot.project_id != project_id:
        raise ApiError("NOT_FOUND", "环境快照不存在", status_code=404)
    from app.models import CompatibilityRun, DeploymentRun, ReproductionPlan, Sandbox, ValidationAttempt

    reasons = []
    if session.scalar(select(func.count()).select_from(CompatibilityRun).where(CompatibilityRun.snapshot_id == snapshot_id)):
        reasons.append("兼容性预检")
    if session.scalar(select(func.count()).select_from(ReproductionPlan).where(ReproductionPlan.snapshot_id == snapshot_id)):
        reasons.append("复现计划")
    if session.scalar(select(func.count()).select_from(ValidationAttempt).where(
            ValidationAttempt.binding["snapshot_id"].as_integer() == snapshot_id)):
        reasons.append("验证任务")
    if session.scalar(select(func.count()).select_from(DeploymentRun).where(DeploymentRun.snapshot_id == snapshot_id)):
        reasons.append("部署运行")
    if snapshot.origin == "guest":
        if session.scalar(select(func.count()).select_from(Sandbox).where(
                Sandbox.detail["guest_snapshot_id"].as_integer() == snapshot_id)) or session.scalar(
                select(func.count()).select_from(DeploymentRun).where(
                    DeploymentRun.result["guest_snapshot_id"].as_integer() == snapshot_id)):
            reasons.append("沙箱实测证据")
    if reasons:
        raise ApiError("SNAPSHOT_REFERENCED", f"快照已被{'、'.join(reasons)}引用，不能删除", status_code=409)
    raw_path = snapshot.raw_path
    record_audit(session, action="environment.snapshot_delete", user=user, project_id=project_id,
                 object_type="environment_snapshot", object_id=snapshot.id,
                 detail={"report_id": snapshot.report_id, "origin": snapshot.origin})
    for fact in session.scalars(select(EnvironmentFact).where(EnvironmentFact.snapshot_id == snapshot_id)):
        session.delete(fact)
    session.delete(snapshot)
    session.commit()
    if raw_path:
        try:
            storage.delete(raw_path)
        except OSError:
            pass
    return {"deleted": snapshot_id}


@router.delete("/projects/{project_id}/environment-profiles/{profile_id}")
def delete_profile(project_id: int, profile_id: int, user: CurrentUser, db: DbSession) -> dict:
    """删除没有快照的环境档案。"""
    ensure_project_access(db, user, project_id, "delivery")
    profile = db.get(EnvironmentProfile, profile_id)
    if profile is None or profile.project_id != project_id:
        raise ApiError("NOT_FOUND", "环境档案不存在", status_code=404)
    count = db.scalar(select(func.count()).select_from(EnvironmentSnapshot).where(EnvironmentSnapshot.profile_id == profile_id)) or 0
    if count:
        raise ApiError("PROFILE_NOT_EMPTY", f"档案下仍有 {count} 份快照，请先删除快照", status_code=409)
    record_audit(db, action="environment.profile_delete", user=user, project_id=project_id,
                 object_type="environment_profile", object_id=profile.id, detail={"host_alias": profile.host_alias})
    db.delete(profile)
    db.commit()
    return {"deleted": profile_id}


@router.delete("/projects/{project_id}/customers/{customer_id}")
def delete_customer(project_id: int, customer_id: int, user: CurrentUser, db: DbSession) -> dict:
    """删除没有环境档案的客户。"""
    ensure_project_access(db, user, project_id, "delivery")
    customer = db.get(Customer, customer_id)
    if customer is None or customer.project_id != project_id:
        raise ApiError("NOT_FOUND", "客户不存在", status_code=404)
    count = db.scalar(select(func.count()).select_from(EnvironmentProfile).where(EnvironmentProfile.customer_id == customer_id)) or 0
    if count:
        raise ApiError("CUSTOMER_NOT_EMPTY", f"客户下仍有 {count} 个环境档案，请先删除档案", status_code=409)
    record_audit(db, action="customer.delete", user=user, project_id=project_id,
                 object_type="customer", object_id=customer.id, detail={"name": customer.name})
    db.delete(customer)
    db.commit()
    return {"deleted": customer_id}
