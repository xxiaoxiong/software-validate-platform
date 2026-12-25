"""Server-side validation workspaces and immutable asset selections."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.acceptance import latest_checklist
from app.audit import record_audit
from app.db import SessionLocal
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint, Artifact, CompatibilityRun, Customer, DeploymentContractVersion, DeploymentRecipe, DeploymentRun, EnvironmentProfile,
    EnvironmentSnapshot, Job, ManualInstallationSession, Product, ProductVersion, Report, ReproductionPlan, Sandbox, StageOperation,
    ValidationAttempt, ValidationTask, utcnow,
)
from app.validation import current_task_state
from app.workbench.drafts import default_task_title, validate_draft_references
from app.workbench.planning import validate_draft

router = APIRouter(tags=["validation"])
ACTIVE = {"QUEUED", "CLAIMED", "RUNNING", "WAITING_USER", "CANCEL_REQUESTED"}
TaskPhase = Literal["prepare", "assets", "precheck", "plan", "sandbox", "deployment", "acceptance", "report"]
TaskMode = Literal["standard", "explore", "reverify"]


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=160)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    mode: TaskMode = "standard"
    draft: dict = Field(default_factory=dict)


class AttemptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    snapshot_id: int = Field(gt=0)
    product_version_id: int = Field(gt=0)
    artifact_id: int = Field(gt=0)
    contract_version_id: int = Field(gt=0)
    recipe_id: int = Field(gt=0)


def _task(session: DbSession, project_id: int, task_id: int, *, lock=False) -> ValidationTask:
    task = session.get(ValidationTask, task_id, with_for_update=lock)
    if not task or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)
    return task


def _attempt_out(session: DbSession, attempt: ValidationAttempt) -> dict:
    compatibility = session.get(CompatibilityRun, attempt.compatibility_run_id) if attempt.compatibility_run_id else None
    plan = session.get(ReproductionPlan, attempt.plan_id) if attempt.plan_id else None
    sandbox = session.get(Sandbox, attempt.sandbox_id) if attempt.sandbox_id else None
    deployment = session.get(DeploymentRun, attempt.deployment_run_id) if attempt.deployment_run_id else None
    job_ids: list[int] = []
    for key in [attempt.sandbox_job_id, attempt.deployment_job_id]:
        if key and key not in job_ids:
            job_ids.append(key)
    for key in session.scalars(select(StageOperation.job_id).where(
            StageOperation.attempt_id == attempt.id, StageOperation.job_id.is_not(None)).order_by(StageOperation.id)):
        if key and key not in job_ids:
            job_ids.append(key)
    jobs = [session.get(Job, key) for key in job_ids]
    report = session.scalar(select(Report).where(
        Report.deployment_run_id == deployment.id, Report.project_id == deployment.project_id,
    ).order_by(Report.version.desc()).limit(1)) if deployment else None
    return {
        "id": attempt.id, "revision": attempt.revision, "binding": attempt.binding,
        "compatibility_run_id": attempt.compatibility_run_id,
        "precheck": (compatibility.summary or {}).get("conclusion") if compatibility else None,
        "plan_id": attempt.plan_id, "plan_state": plan.state if plan else None,
        "sandbox_id": attempt.sandbox_id, "sandbox_state": sandbox.state if sandbox else None,
        "reproduction": sandbox.repro_status if sandbox else None,
        "deployment_run_id": attempt.deployment_run_id, "deployment_state": deployment.state if deployment else None,
        "acceptance_signed_at": deployment.acceptance_signed_at.isoformat() if deployment and deployment.acceptance_signed_at else None,
        "report_id": report.id if report else None, "report_verdict": report.verdict if report else None,
        "jobs": [{"id": job.id, "type": job.type, "status": job.status, "stage": job.stage,
                  "progress": job.progress} for job in jobs if job],
        "created_at": attempt.created_at.isoformat(),
    }


def _task_out(task: ValidationTask) -> dict:
    return {
        "id": task.id, "project_id": task.project_id, "title": task.title, "revision": task.revision,
        "mode": task.mode, "draft": task.draft or {}, "draft_revision": task.draft_revision,
        "draft_updated_at": task.draft_updated_at.isoformat() if task.draft_updated_at else None,
        "created_by": task.created_by, "created_at": task.created_at.isoformat(),
    }


def _attempt_extras(session: DbSession, attempt: ValidationAttempt | None) -> dict:
    if attempt is None:
        return {"stages": [], "endpoints": [], "manual_session": None}
    stages = session.scalars(select(StageOperation).where(StageOperation.attempt_id == attempt.id).order_by(StageOperation.id)).all()
    from app.workbench.endpoints import endpoint_with_access

    condition = ApplicationEndpoint.attempt_id == attempt.id
    if attempt.sandbox_id:
        condition = or_(condition, ApplicationEndpoint.sandbox_id == attempt.sandbox_id)
    endpoints = session.scalars(select(ApplicationEndpoint).where(condition).order_by(ApplicationEndpoint.id)).all()
    manual = session.scalar(select(ManualInstallationSession).where(
        ManualInstallationSession.attempt_id == attempt.id).order_by(ManualInstallationSession.id.desc()).limit(1))
    return {
        "stages": [{"stage": row.stage, "state": row.state, "job_id": row.job_id, "progress": row.progress,
                    "counters": row.counters or {}, "error": row.error or {}, "recovery_hint": row.recovery_hint,
                    "started_at": row.started_at.isoformat() if row.started_at else None,
                    "finished_at": row.finished_at.isoformat() if row.finished_at else None} for row in stages],
        "endpoints": [endpoint_with_access(session, e) for e in endpoints],
        "manual_session": ({"id": manual.id, "state": manual.state, "steps": manual.steps or [], "notes": manual.notes,
                            "conclusion": manual.conclusion or {}, "environment_fingerprint": manual.environment_fingerprint,
                            "operator": manual.operator_name or str(manual.operator_id)} if manual else None),
    }


@router.get("/projects/{project_id}/validation-tasks")
def list_tasks(
    project_id: int, user: CurrentUser, session: DbSession, page: int = Query(1, ge=1),
    q: str = Query("", max_length=160),
    customer: str = Query("", max_length=128), product: str = Query("", max_length=160),
    phase: TaskPhase | None = None, status: str = Query("", max_length=32),
    created_from: AwareDatetime | None = None, created_before: AwareDatetime | None = None, pending_acceptance: bool = False,
    page_size: int = Query(20, ge=1, le=100),
) -> dict:
    ensure_project_access(session, user, project_id)
    if created_from is not None and created_before is not None and created_from >= created_before:
        raise ApiError("INVALID_TIME_RANGE", "创建时间范围的结束时间必须晚于开始时间", status_code=422)

    projection = current_task_state()
    columns = projection.selected_columns
    query = (projection.add_columns(Customer.name)
             .outerjoin(EnvironmentSnapshot, and_(EnvironmentSnapshot.id == ValidationAttempt.binding["snapshot_id"].as_integer(),
                                                  EnvironmentSnapshot.project_id == project_id))
             .outerjoin(EnvironmentProfile, EnvironmentProfile.id == EnvironmentSnapshot.profile_id)
             .outerjoin(Customer, and_(Customer.id == EnvironmentProfile.customer_id, Customer.project_id == project_id))
             .where(ValidationTask.project_id == project_id))
    if q.strip():
        query = query.where(ValidationTask.title.icontains(q.strip(), autoescape=True))
    if customer.strip():
        key = customer.strip()
        query = query.where(or_(Customer.name.icontains(key, autoescape=True),
                                ValidationAttempt.binding["snapshot_alias"].as_string().icontains(key, autoescape=True)))
    if product.strip():
        query = query.where(ValidationAttempt.binding["product_name"].as_string().icontains(product.strip(), autoescape=True))
    if phase:
        query = query.where(columns.phase == phase)
    if status:
        query = query.where(columns.status == status)
    if pending_acceptance:
        query = query.where(columns.pending_acceptance)
    if created_from is not None:
        query = query.where(ValidationTask.created_at >= created_from)
    if created_before is not None:
        query = query.where(ValidationTask.created_at < created_before)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(query.order_by(ValidationTask.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    attempts = session.scalars(select(ValidationAttempt).join(ValidationTask).where(
        ValidationAttempt.task_id.in_([task.id for task, *_ in rows]), ValidationAttempt.revision == ValidationTask.revision,
    )).all()
    current = {attempt.task_id: _attempt_out(session, attempt) for attempt in attempts}
    return {"items": [{**_task_out(task), "current_attempt": current.get(task.id), "phase": stage,
                       "status": state, "pending_acceptance": pending, "customer_name": name}
                      for task, stage, state, pending, name in rows],
            "total": total, "page": page, "page_size": page_size}


@router.post("/projects/{project_id}/validation-tasks", status_code=201)
def create_task(project_id: int, payload: TaskCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    title = payload.title.strip() or (default_task_title(payload.draft) if isinstance(payload.draft, dict) else "新建部署验证")
    if len(title) > 160:
        raise ApiError("TITLE_INVALID", "任务标题过长", status_code=422)
    draft = validate_draft(payload.draft or {}) if payload.draft else {}
    if draft:
        validate_draft_references(session, project_id, draft)
    stmt = insert(ValidationTask).values(
        project_id=project_id, created_by=user.id, title=title, request_key=payload.request_key,
        revision=0, mode=payload.mode, draft=draft, draft_revision=1 if draft else 0,
        draft_updated_at=utcnow() if draft else None,
        created_at=utcnow(), updated_at=utcnow(),
    ).on_conflict_do_nothing(constraint="uq_validation_task_request").returning(ValidationTask.id)
    task_id = session.scalar(stmt)
    if task_id is None:
        task = session.scalar(select(ValidationTask).where(
            ValidationTask.project_id == project_id, ValidationTask.created_by == user.id,
            ValidationTask.request_key == payload.request_key,
        ))
        if task is None or task.title != title:
            raise ApiError("IDEMPOTENCY_CONFLICT", "请求标识已使用", status_code=409)
    else:
        task = session.get(ValidationTask, task_id)
        record_audit(session, action="validation.create", user=user, project_id=project_id,
                     object_type="validation_task", object_id=task_id)
        session.commit()
    return _task_out(task)


@router.get("/projects/{project_id}/validation-tasks/{task_id}")
def get_task(project_id: int, task_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    attempts = list(session.scalars(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id
    ).order_by(ValidationAttempt.revision.desc()).limit(50)))
    history = [_attempt_out(session, attempt) for attempt in attempts]
    current_row = next((attempt for attempt in attempts if attempt.revision == task.revision), None)
    current = next((attempt for attempt in history if attempt["revision"] == task.revision), None)
    return {**_task_out(task), "current_attempt": current, "attempts": history, **_attempt_extras(session, current_row)}


@router.get("/projects/{project_id}/validation-tasks/{task_id}/attempts/{attempt_id}")
def get_attempt(project_id: int, task_id: int, attempt_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    attempt = session.scalar(select(ValidationAttempt).where(ValidationAttempt.id == attempt_id, ValidationAttempt.task_id == task.id))
    if attempt is None:
        raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
    return {"task": _task_out(task), "attempt": _attempt_out(session, attempt)}


@router.post("/projects/{project_id}/validation-tasks/{task_id}/attempts", status_code=201)
def create_attempt(project_id: int, task_id: int, payload: AttemptCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    task = _task(session, project_id, task_id, lock=True)
    fields = payload.model_dump(exclude={"revision", "request_key"})
    repeat = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task_id, ValidationAttempt.request_key == payload.request_key
    ))
    if repeat:
        if (payload.revision + 1 != repeat.revision or repeat.revision != task.revision
                or any(repeat.binding.get(key) != value for key, value in fields.items())):
            raise ApiError("IDEMPOTENCY_CONFLICT", "请求标识已使用或不再是当前尝试", status_code=409)
        return _attempt_out(session, repeat)
    if task.revision != payload.revision:
        raise ApiError("STALE_REVISION", "任务已被更新，请刷新页面", status_code=409)
    current = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision
    ))
    if current:
        for key in (current.sandbox_job_id, current.deployment_job_id):
            job = session.get(Job, key) if key else None
            if job and job.status in ACTIVE:
                raise ApiError("ATTEMPT_RUNNING", "当前尝试仍有活动任务，请等待或取消后再新建", status_code=409)
    snapshot = session.get(EnvironmentSnapshot, payload.snapshot_id)
    version = session.get(ProductVersion, payload.product_version_id)
    product = session.get(Product, version.product_id) if version else None
    artifact = session.get(Artifact, payload.artifact_id)
    recipe = session.get(DeploymentRecipe, payload.recipe_id)
    contract = session.get(DeploymentContractVersion, payload.contract_version_id)
    if any(row is None or row.project_id != project_id for row in (snapshot, product, artifact, recipe, contract)):
        raise ApiError("NOT_FOUND", "当前项目找不到所选验证资产", status_code=404)
    if (artifact.product_version_id != version.id or recipe.product_version_id != version.id
            or contract.product_version_id != version.id or recipe.state != "published" or contract.state != "published"
            or not artifact.sha256 or (artifact.deployment_mode and artifact.deployment_mode != recipe.mode)):
        raise ApiError("INVALID_BINDING", "制品、发布契约和配方必须匹配同一产品版本", status_code=409)
    checklist = latest_checklist(session, project_id, version.id)
    task.revision += 1
    attempt = ValidationAttempt(
        task_id=task.id, revision=task.revision, request_key=payload.request_key,
        binding={**fields, "product_id": product.id, "product_name": product.name, "version_name": version.version,
                 "artifact_sha256": artifact.sha256, "snapshot_alias": snapshot.anonymous_host_alias,
                 "checklist_id": checklist.id if checklist else None},
    )
    session.add(attempt)
    session.flush()
    record_audit(session, action="validation.bind", user=user, project_id=project_id,
                 object_type="validation_attempt", object_id=attempt.id, detail={"revision": attempt.revision})
    session.commit()
    return _attempt_out(session, attempt)


@router.delete("/projects/{project_id}/validation-tasks/{task_id}")
def delete_task(project_id: int, task_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除任务及其关联验证环境；存在活动后台任务时拒绝，历史部署运行/报告保留。"""
    ensure_project_access(session, user, project_id, "delivery")
    task = _task(session, project_id, task_id, lock=True)
    attempts = list(session.scalars(select(ValidationAttempt).where(ValidationAttempt.task_id == task.id)))
    job_ids = {jid for attempt in attempts for jid in (attempt.sandbox_job_id, attempt.deployment_job_id) if jid}
    if attempts:
        job_ids.update(session.scalars(select(StageOperation.job_id).where(
            StageOperation.attempt_id.in_([a.id for a in attempts]), StageOperation.job_id.is_not(None))))
    if job_ids:
        active = session.scalar(select(func.count()).select_from(Job).where(Job.id.in_(job_ids), Job.status.in_(ACTIVE))) or 0
        if active:
            raise ApiError("TASK_RUNNING", "任务仍有后台操作在执行，请等待完成或取消后再删除", status_code=409)
    sandbox_ids = [attempt.sandbox_id for attempt in attempts if attempt.sandbox_id]
    record_audit(session, action="validation.delete", user=user, project_id=project_id,
                 object_type="validation_task", object_id=task.id,
                 detail={"title": task.title, "attempts": len(attempts), "sandboxes": sandbox_ids})
    session.commit()

    from app.sandbox.service import delete_sandbox

    for sandbox_id in dict.fromkeys(sandbox_ids):
        try:
            delete_sandbox(sandbox_id)
        except ApiError as exc:
            raise ApiError("TASK_CLEANUP_FAILED", f"关联验证环境 #{sandbox_id} 清理失败：{exc.message}", status_code=502) from exc

    with SessionLocal() as cleanup:
        row = cleanup.get(ValidationTask, task_id)
        if row is not None:
            cleanup.delete(row)
            cleanup.commit()
    return {"deleted": task_id}
