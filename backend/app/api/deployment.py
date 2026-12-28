"""部署运行、检查、人工验收与报告 API（P5/P6）。"""
from __future__ import annotations

from typing import Any, Literal

import paramiko
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from app.acceptance import ChecklistCreate, acceptance_coverage, checklist_out, latest_acceptance, latest_checklist, validate_checklist
from app.access_tickets import consume_read_ticket
from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access, ensure_project_capability
from app.diagnostics.emit import emit_event
from app.errors import ApiError
from app.execution.adapters import ensure_diagnostic_scope, ensure_offline_network
from app.execution.checks import check_name
from app.execution.recheck import (
    compute_evidence_fingerprint,
    enqueue_checks_recheck,
    lock_logs_for_signed_run,
)
from app.jobs.queue import enqueue
from app.models import (
    AcceptanceChecklist,
    AcceptanceRecord,
    AcceptanceSignoff,
    Artifact,
    CheckRun,
    CompatibilityRun,
    Customer,
    DeploymentContractVersion,
    DeploymentRecipe,
    DeploymentRun,
    DeploymentStep,
    EnvironmentProfile,
    EnvironmentSnapshot,
    JobEvent,
    Product,
    ProductVersion,
    Report,
    ReproductionPlan,
    Sandbox,
    utcnow,
)
from app.sandbox.service import _ssh_connector
from app.storage.local import storage
from app.validation import deployment_validation_origin, lock_attempt, match_binding

router = APIRouter(tags=["deployment"])


class DeploymentRunCreate(BaseModel):
    sandbox_id: int
    artifact_id: int
    recipe_id: int
    plan_id: int | None = None
    contract_version_id: int | None = None
    diagnostic_mode: bool = False
    checklist_id: int | None = None
    validation_attempt_id: int | None = None


class AcceptanceItem(BaseModel):
    model_config = {"extra": "forbid"}
    item: str = Field(min_length=1, max_length=160)
    status: str = Field(pattern=r"^(PASS|FAIL|BLOCKED|NOT_TESTED)$")
    note: str = Field(default="", max_length=2000)
    attachment_ref: str = Field(default="", max_length=512)
    evidence_artifact_id: int | None = None


class AcceptanceSubmit(BaseModel):
    model_config = {"extra": "forbid"}
    items: list[AcceptanceItem] = Field(default_factory=list, max_length=100)
    sign: bool = False


def _checklist_version(session: DbSession, project_id: int, version_id: int, *, lock: bool = False) -> None:
    version = session.get(ProductVersion, version_id, with_for_update=lock)
    product = session.get(Product, version.product_id) if version else None
    if not product or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)


@router.get("/projects/{project_id}/product-versions/{version_id}/acceptance-checklists")
def list_checklists(project_id: int, version_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    _checklist_version(session, project_id, version_id)
    rows = session.scalars(select(AcceptanceChecklist).where(
        AcceptanceChecklist.project_id == project_id, AcceptanceChecklist.product_version_id == version_id
    ).order_by(AcceptanceChecklist.version.desc()))
    return [checklist_out(row) for row in rows]


@router.post("/projects/{project_id}/product-versions/{version_id}/acceptance-checklists", status_code=201)
def publish_checklist(
    project_id: int, version_id: int, payload: ChecklistCreate, user: CurrentUser, session: DbSession
) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    _checklist_version(session, project_id, version_id, lock=True)
    items, digest = validate_checklist(payload)
    previous = latest_checklist(session, project_id, version_id)
    if previous and previous.content_sha256 == digest:
        return checklist_out(previous)
    record = AcceptanceChecklist(project_id=project_id, product_version_id=version_id, items=items,
                                 version=previous.version + 1 if previous else 1, content_sha256=digest, created_by=user.id)
    session.add(record)
    session.flush()
    record_audit(session, action="acceptance.checklist_publish", user=user, project_id=project_id,
                 object_type="acceptance_checklist", object_id=record.id, detail={"sha256": digest})
    session.commit()
    return checklist_out(record)


def run_to_dict(run: DeploymentRun, *, include_steps: bool = False) -> dict[str, Any]:
    payload = {
        "id": run.id,
        "sandbox_id": run.sandbox_id,
        "product_version_id": run.product_version_id,
        "artifact_id": run.artifact_id,
        "recipe_id": run.recipe_id,
        "contract_version_id": run.contract_version_id,
        "plan_id": run.plan_id,
        "snapshot_id": run.snapshot_id,
        "mode": run.mode,
        "state": run.state,
        "artifact_sha256": run.artifact_sha256,
        "checklist_id": run.checklist_id,
        "acceptance_signed_at": run.acceptance_signed_at.isoformat() if run.acceptance_signed_at else None,
        "check_generation": run.check_generation or 1,
        "signed_check_generation": run.signed_check_generation,
        "signoff_state": run.signoff_state or "UNSIGNED",
        "entry_config_revision": run.entry_config_revision or 1,
        "evidence_fingerprint": run.evidence_fingerprint or "",
        "result": run.result,
        "drift": run.drift,
        "job_id": run.job_id,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if include_steps:
        payload["steps"] = [
            {
                "id": s.id,
                "seq": s.seq,
                "name": s.name,
                "kind": s.kind,
                "status": s.status,
                "exit_code": s.exit_code,
                "expected_exit_code": (s.detail or {}).get("expected_exit_code"),
                "run_as": (s.detail or {}).get("run_as"),
                "command": s.command,
                "duration_seconds": (s.detail or {}).get("duration_seconds"),
                "log_path": s.log_path,
                "has_log": bool(s.log_path),
            }
            for s in run.steps
        ]
    return payload


def create_deployment_record(
    session: DbSession, project_id: int, payload: DeploymentRunCreate, user, attempt
):
    """校验门禁并创建 DeploymentRun 行（不排队任务）。返回 (run, duplicate, existing_job_id)。"""
    match_binding(attempt, artifact_id=payload.artifact_id, recipe_id=payload.recipe_id, contract_version_id=payload.contract_version_id)
    if attempt and (payload.plan_id != attempt.plan_id or (
        payload.checklist_id is not None and payload.checklist_id != attempt.binding.get("checklist_id")
    )):
        raise ApiError("ATTEMPT_BINDING_MISMATCH", "计划或清单版本与当前尝试不一致", status_code=409)
    if attempt and attempt.deployment_run_id:
        existing = session.get(DeploymentRun, attempt.deployment_run_id)
        if bool(existing.result.get("diagnostic_mode")) != payload.diagnostic_mode:
            raise ApiError("ATTEMPT_BINDING_MISMATCH", "当前尝试已有不同方式的部署运行", status_code=409)
        return existing, True, attempt.deployment_job_id
    sandbox = session.get(Sandbox, payload.sandbox_id, with_for_update=True)
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    artifact = session.get(Artifact, payload.artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    recipe = session.get(DeploymentRecipe, payload.recipe_id)
    if recipe is None or recipe.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署配方不存在", status_code=404)
    if recipe.state != "published":
        raise ApiError("RECIPE_NOT_PUBLISHED", "配方尚未发布，请选择已发布版本", status_code=409)
    ensure_offline_network(sandbox, recipe)
    if sandbox.backend == "tcg":
        from app.config import get_settings
        from app.deps import require_admin
        require_admin(user)
        if recipe.created_by != user.id:
            raise ApiError("TCG_RECIPE_DENIED", "仅允许管理员执行本人审核登记的配方", status_code=403)
        get_settings().require_tcg_trust(artifact.sha256)
    ensure_diagnostic_scope(sandbox, payload.diagnostic_mode)
    if artifact.product_version_id != recipe.product_version_id:
        raise ApiError("INVALID_REQUEST", "制品与配方不属于同一产品版本", status_code=400)
    if artifact.deployment_mode and artifact.deployment_mode != recipe.mode:
        raise ApiError("MODE_MISMATCH", "制品与配方部署方式不一致", status_code=409)
    checklist_id = attempt.binding.get("checklist_id") if attempt else payload.checklist_id
    checklist = (session.get(AcceptanceChecklist, checklist_id) if checklist_id is not None
                 else (None if attempt else latest_checklist(session, project_id, recipe.product_version_id)))
    if checklist_id is not None and (
        not checklist or checklist.project_id != project_id or checklist.product_version_id != recipe.product_version_id
    ):
        raise ApiError("CHECKLIST_MISMATCH", "验收清单与本次部署的项目或产品版本不匹配", status_code=409)
    if payload.plan_id is not None and payload.plan_id != sandbox.plan_id:
        raise ApiError("PLAN_MISMATCH", "必须使用创建当前沙箱的计划", status_code=409)
    plan = session.get(ReproductionPlan, sandbox.plan_id) if sandbox.plan_id else None
    compat = session.get(CompatibilityRun, plan.run_id) if plan else None
    contract_id = payload.contract_version_id or (compat.contract_version_id if compat else None)
    contract = session.get(DeploymentContractVersion, contract_id) if contract_id else None
    if contract_id and (not contract or contract.project_id != project_id):
        raise ApiError("NOT_FOUND", "契约不存在", status_code=404)
    if contract and (contract.product_version_id != recipe.product_version_id or contract.state != "published"):
        raise ApiError("CONTRACT_MISMATCH", "契约未发布或与产品版本不匹配", status_code=409)
    if plan and (not compat or plan.project_id != project_id or compat.project_id != project_id
                 or plan.product_version_id != recipe.product_version_id or plan.snapshot_id != compat.snapshot_id
                 or compat.contract_version_id != contract_id or compat.artifact_id != artifact.id):
        raise ApiError("PLAN_MISMATCH", "计划的项目、快照、版本、制品或契约与本次部署不匹配", status_code=409)
    if not payload.diagnostic_mode:
        if not plan or plan.state != "CONFIRMED" or not contract or not compat:
            raise ApiError("PLAN_REQUIRED", "正式部署需要已确认计划及绑定制品的预检", status_code=409)
        if (plan.plan or {}).get("blocking_reasons") or compat.summary.get("conclusion") not in {"PASS", "PASS_WITH_RISK"}:
            raise ApiError("PRECHECK_BLOCKED", "关键阻断项或未知证据未解决", status_code=409)
        if sandbox.repro_status not in {"VERIFIED", "DEGRADED"} or not (sandbox.detail or {}).get("guest_snapshot_id"):
            raise ApiError("REPRO_GATE_BLOCKED", "缺少可部署的 Guest 实测结论", status_code=409)
        if not (recipe.spec or {}).get("checks"):
            raise ApiError("CHECKS_REQUIRED", "正式部署必须登记自动检查", status_code=409)
    previous = session.scalar(select(DeploymentRun).where(
        DeploymentRun.sandbox_id == sandbox.id, DeploymentRun.state.in_(("QUEUED", "RUNNING", "UNKNOWN"))
    ))
    if previous:
        if (previous.state != "UNKNOWN" and previous.artifact_id == artifact.id and previous.recipe_id == recipe.id
                and (payload.checklist_id is None or previous.checklist_id == payload.checklist_id)
                and bool(previous.result.get("diagnostic_mode")) == payload.diagnostic_mode):
            return previous, True, previous.job_id
        raise ApiError("DEPLOYMENT_CONFLICT", "沙箱已有活动或待恢复的部署", status_code=409)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，不能部署", status_code=409)

    run = DeploymentRun(
        project_id=project_id,
        sandbox_id=sandbox.id,
        product_version_id=recipe.product_version_id,
        artifact_id=artifact.id,
        recipe_id=recipe.id,
        contract_version_id=contract_id,
        plan_id=plan.id if plan else sandbox.plan_id,
        snapshot_id=plan.snapshot_id if plan else None,
        mode=recipe.mode,
        state="QUEUED",
        artifact_sha256=artifact.sha256,
        bundle_id=artifact_bundle_id(attempt),
        bundle_manifest_sha256=str((attempt.binding or {}).get("bundle_manifest_sha256", "")) if attempt else "",
        checklist_id=checklist.id if checklist else None,
        check_generation=1,
        signed_check_generation=None,
        signoff_state="UNSIGNED",
        entry_config_revision=1,
        evidence_fingerprint="",
        result={"diagnostic_mode": payload.diagnostic_mode, "recipe_version": recipe.version,
                "image_verification": (sandbox.detail or {}).get("image_probe"),
                "guest_snapshot_id": (sandbox.detail or {}).get("guest_snapshot_id"),
                "reproduction": (sandbox.detail or {}).get("reproduction", {}),
                "repro_status": sandbox.repro_status,
                "install_strategy": (recipe.spec or {}).get("install_strategy", "compose" if run_mode(recipe) == "docker" else "legacy")},
        created_by=user.id,
    )
    session.add(run)
    session.flush()
    if attempt:
        attempt.deployment_run_id = run.id
    return run, False, None


def artifact_bundle_id(attempt) -> int | None:
    if attempt is None:
        return None
    value = (attempt.binding or {}).get("bundle_id")
    return int(value) if isinstance(value, int) else None


def run_mode(recipe) -> str:
    return recipe.mode


@router.post("/projects/{project_id}/deployment-runs", status_code=202)
def create_deployment_run(
    project_id: int, payload: DeploymentRunCreate, user: CurrentUser, session: DbSession
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id, "delivery")
    attempt = lock_attempt(session, project_id, payload.validation_attempt_id, parent=("sandbox_id", payload.sandbox_id))
    run, duplicate, existing_job_id = create_deployment_record(session, project_id, payload, user, attempt)
    if duplicate:
        session.rollback()
        return {"deployment_run": run_to_dict(run), "job_id": existing_job_id, "duplicate": True}
    job, created = enqueue(
        session,
        project_id=project_id,
        type="deployment.execute",
        payload={"deployment_run_id": run.id},
        created_by=user.id,
        idempotency_key=f"deployment.execute:{run.id}",
        timeout_seconds=7200,
    )
    run.job_id = job.id
    if attempt:
        attempt.deployment_run_id = run.id
        attempt.deployment_job_id = job.id
    record_audit(
        session,
        action="deployment.create",
        user=user,
        project_id=project_id,
        object_type="deployment_run",
        object_id=run.id,
        detail={"mode": run.mode, "artifact": run.artifact_id, "diagnostic": payload.diagnostic_mode},
    )
    session.commit()
    return {"deployment_run": run_to_dict(run), "job_id": job.id, "duplicate": not created}


@router.get("/projects/{project_id}/deployment-runs")
def list_deployment_runs(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    state: str = Query(default="", max_length=24),
    mode: str = Query(default="", pattern=r"^(native|docker|)$"),
    deployment_id: int | None = Query(default=None, ge=1, le=2147483647),
    sort: str = Query(default="newest", pattern=r"^(newest|oldest)$"),
) -> dict:
    ensure_project_access(session, user, project_id)
    scope = [DeploymentRun.project_id == project_id]
    if state:
        scope.append(DeploymentRun.state == state)
    if mode:
        scope.append(DeploymentRun.mode == mode)
    if deployment_id is not None:
        scope.append(DeploymentRun.id == deployment_id)
    total = session.scalar(select(func.count(DeploymentRun.id)).where(*scope)) or 0
    rows = session.scalars(
        select(DeploymentRun)
        .where(*scope)
        .order_by(DeploymentRun.id.asc() if sort == "oldest" else DeploymentRun.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {"items": [run_to_dict(r) for r in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/projects/{project_id}/deployment-runs/{run_id}")
def get_deployment_run(project_id: int, run_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    run = session.get(DeploymentRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    data = run_to_dict(run, include_steps=True)
    link = deployment_validation_origin(session, project_id, run.id)
    if link:
        data["validation_task_id"], data["validation_attempt_id"] = link
    sandbox = session.get(Sandbox, run.sandbox_id)
    data["sandbox_state"] = sandbox.state if sandbox and sandbox.project_id == project_id else None
    recipe = session.get(DeploymentRecipe, run.recipe_id)
    specs = (recipe.spec or {}).get("checks", []) if recipe and recipe.project_id == project_id else []
    requirements = {check_name(spec, index)[:128]: spec.get("required", True) for index, spec in enumerate(specs)}
    checks = session.scalars(
        select(CheckRun).where(CheckRun.deployment_run_id == run_id).order_by(CheckRun.id.desc())
    ).all()
    data["check_runs"] = [
        {
            "id": cr.id,
            "generation": cr.generation,
            "state": cr.state,
            "summary": cr.summary,
            "items": [
                {
                    "name": i.name,
                    "status": i.status,
                    "required": (i.evidence or {}).get("required", requirements.get(i.name)),
                    "expected": i.expected,
                    "actual": i.actual,
                    "detail": i.detail,
                    "evidence": i.evidence or {},
                }
                for i in cr.items
            ],
            "started_at": cr.started_at.isoformat() if cr.started_at else None,
            "finished_at": cr.finished_at.isoformat() if cr.finished_at else None,
        }
        for cr in checks
    ]
    records = latest_acceptance(session, run)
    checklist = session.get(AcceptanceChecklist, run.checklist_id) if run.checklist_id else None
    data["checklist"] = checklist_out(checklist) if checklist else None
    data["acceptance_coverage"] = acceptance_coverage(checklist, records)
    data["acceptance"] = [
        {
            "item": a.item,
            "status": a.status,
            "note": a.note,
            "reviewer": a.reviewer_name,
            "attachment_ref": a.attachment_ref,
            "evidence_artifact_id": a.evidence_artifact_id,
            "evidence_sha256": a.evidence_sha256,
            "revision_id": a.id,
            "created_at": a.created_at.isoformat(),
        }
        for a in records.values()
    ]
    reports = session.scalars(
        select(Report).where(Report.deployment_run_id == run_id).order_by(Report.version.desc())
    ).all()
    data["reports"] = [
        {"id": r.id, "version": r.version, "verdict": r.verdict, "created_at": r.created_at.isoformat()}
        for r in reports
    ]
    return data


@router.get("/projects/{project_id}/deployment-runs/{run_id}/recovery")
def inspect_deployment_recovery(project_id: int, run_id: int, user: CurrentUser, session: DbSession,
                                response: Response) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    run = session.get(DeploymentRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    if run.state != "UNKNOWN":
        raise ApiError("RECOVERY_NOT_REQUIRED", "仅需人工恢复的部署可核验旧执行单元", status_code=409)
    response.headers["Cache-Control"] = "no-store"
    event = session.scalar(select(JobEvent).where(JobEvent.job_id == run.job_id, JobEvent.type == "step_started")
                           .order_by(JobEvent.seq.desc()).limit(1)) if run.job_id else None
    unit = event.payload.get("unit") if event else None
    state = "not_recorded"
    if unit:
        state = "unverified"
        sandbox = session.get(Sandbox, run.sandbox_id)
        if sandbox and sandbox.project_id == project_id and sandbox.state == "RUNNING":
            connector = None
            try:
                connector = _ssh_connector(session, sandbox)
                state = connector.deployment_unit_state(run.id, unit)
            except (ApiError, OSError, paramiko.SSHException):
                pass
            finally:
                if connector:
                    connector.close()
    return {"unit": unit, "step": event.message if event else None, "state": state,
            "checked_at": utcnow().isoformat()}


@router.get("/projects/{project_id}/deployment-runs/{run_id}/steps/{step_id}/log")
def get_step_log(project_id: int, run_id: int, step_id: int, user: CurrentUser, session: DbSession,
                 response: Response) -> dict:
    ensure_project_access(session, user, project_id)
    step = session.scalar(select(DeploymentStep).join(DeploymentRun).where(
        DeploymentRun.project_id == project_id, DeploymentStep.run_id == run_id, DeploymentStep.id == step_id,
    ))
    if step is None or not step.log_path:
        raise ApiError("NOT_FOUND", "该步骤没有可用日志", status_code=404)
    path = storage.object_path(step.log_path)
    if not path.is_relative_to(storage.object_path(f"logs/p{project_id}/deployment")):
        raise ApiError("NOT_FOUND", "该步骤没有可用日志", status_code=404)
    maximum = 64 * 1024
    with storage.stream_read(step.log_path) as stream:
        total = stream.seek(0, 2)
        start = max(0, total - maximum)
        stream.seek(start)
        tail = stream.read(maximum)
    response.headers["Cache-Control"] = "no-store"
    return {"text": tail.decode("utf-8", errors="replace"), "total_bytes": total, "shown_bytes": len(tail),
            "truncated": start > 0, "sha256": (step.detail or {}).get("log_sha256")}


@router.post("/projects/{project_id}/deployment-runs/{run_id}/checks", status_code=202)
def trigger_checks(
    project_id: int,
    run_id: int,
    user: CurrentUser,
    session: DbSession,
    request_key: str = Query(default="", max_length=64),
) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    run = session.get(DeploymentRun, run_id, with_for_update=True)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    result = enqueue_checks_recheck(session, project_id, run, user, request_key)
    session.commit()
    return result


@router.post("/projects/{project_id}/deployment-runs/{run_id}/acceptance", status_code=201)
def submit_acceptance(
    project_id: int, run_id: int, payload: AcceptanceSubmit, user: CurrentUser, session: DbSession
) -> dict:
    ensure_project_capability(session, user, project_id, "acceptance.sign" if payload.sign else "acceptance.record")
    run = session.get(DeploymentRun, run_id, with_for_update=True)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    if run.state in {"QUEUED", "RUNNING", "UNKNOWN"}:
        raise ApiError("NOT_READY", "部署尚未结束或需要人工恢复", status_code=409)
    if run.acceptance_signed_at or (run.signoff_state == "SIGNED" and run.signed_check_generation == (run.check_generation or 1)):
        raise ApiError("ACCEPTANCE_SIGNED", "本次部署当前代次已签验；历史记录不得覆盖", status_code=409)
    if not payload.items and not payload.sign:
        raise ApiError("INVALID_ACCEPTANCE", "请至少提交一项验收记录", status_code=422)
    if len({item.item.strip() for item in payload.items}) != len(payload.items) or any(not i.item.strip() for i in payload.items):
        raise ApiError("INVALID_ACCEPTANCE", "验收项须非空且不重复", status_code=422)
    checklist = session.get(AcceptanceChecklist, run.checklist_id) if run.checklist_id else None
    items_by_id = {item["id"]: item for item in checklist.items} if checklist else {}
    records = latest_acceptance(session, run)
    created = []
    for item in payload.items:
        key = item.item.strip()
        if checklist and key not in items_by_id:
            raise ApiError("CHECKLIST_ITEM_UNKNOWN", "验收项不在本次部署绑定的清单版本内", status_code=422)
        if checklist and item.status == "NOT_TESTED" and not items_by_id[key]["required"] and not item.note.strip():
            raise ApiError("SKIP_REASON_REQUIRED", "跳过选测项时须提供原因", status_code=422)
        evidence = session.get(Artifact, item.evidence_artifact_id) if item.evidence_artifact_id else None
        if item.evidence_artifact_id and (
            not evidence or evidence.project_id != project_id or not evidence.sha256
        ):
            raise ApiError("NOT_FOUND", "验收证据制品不存在", status_code=404)
        record = AcceptanceRecord(
            project_id=project_id, deployment_run_id=run_id, item=key, status=item.status, note=item.note,
            attachment_ref=item.attachment_ref, reviewer_id=user.id, reviewer_name=user.username,
            evidence_artifact_id=evidence.id if evidence else None, evidence_sha256=evidence.sha256 if evidence else None,
        )
        session.add(record)
        records[key] = record
        created.append(record)
    coverage = acceptance_coverage(checklist, records)
    if payload.sign:
        if run.state != "SUCCEEDED" or (run.result or {}).get("diagnostic_mode") or not checklist:
            raise ApiError("ACCEPTANCE_NOT_SIGNABLE", "缺少固定清单或成功的正式部署，不能签验", status_code=409)
        if coverage["missing"] or coverage["blocked"]:
            raise ApiError("ACCEPTANCE_INCOMPLETE", "必测项尚未完整结论或缺少证据", status_code=422, details=coverage)
        current_generation = run.check_generation or 1
        check_run = session.scalar(
            select(CheckRun).where(CheckRun.deployment_run_id == run.id).order_by(CheckRun.id.desc()).limit(1)
        )
        if check_run is None or (check_run.generation or 1) != current_generation:
            raise ApiError(
                "GENERATION_MISMATCH",
                "当前检查代次尚未完成或结果不匹配，请先重新执行检查",
                status_code=409,
                details={"check_generation": current_generation, "latest_check_generation": check_run.generation if check_run else None},
            )
        if check_run.state != "SUCCEEDED" or int((check_run.summary or {}).get("failed") or 0) > 0:
            raise ApiError("SIGNOFF_NEEDS_REVIEW", "最新自动检查未通过，不能签验", status_code=409)
        bound_entry_rev = (run.result or {}).get("entry_config_revision")
        if bound_entry_rev is not None and int(bound_entry_rev) != (run.entry_config_revision or 1):
            raise ApiError("SIGNOFF_NEEDS_REVIEW", "入口配置已变更，请重新执行检查后再签验", status_code=409)
        run.result = {
            **(run.result or {}),
            "checks_summary": check_run.summary,
            "last_check_run_id": check_run.id,
            "check_generation": current_generation,
        }
        fp = compute_evidence_fingerprint(session, run, check_run)
        now = utcnow()
        signoff = AcceptanceSignoff(
            project_id=project_id,
            deployment_run_id=run.id,
            generation=current_generation,
            check_run_id=check_run.id,
            entry_config_revision=run.entry_config_revision or 1,
            binding_fingerprint=fp,
            verdict="",
            signed_by=user.id,
            signed_by_name=(user.username or "")[:64],
            signed_at=now,
        )
        try:
            with session.begin_nested():
                session.add(signoff)
                session.flush()
        except IntegrityError as exc:
            raise ApiError("ACCEPTANCE_SIGNED", "该检查代次已存在签验记录，历史不可覆盖", status_code=409) from exc
        run.acceptance_signed_at = now
        run.acceptance_signed_by = user.id
        run.signed_check_generation = current_generation
        run.signoff_state = "SIGNED"
        run.evidence_fingerprint = fp
        lock_logs_for_signed_run(session, run.id)
        emit_event(
            "acceptance.signed",
            "完成当前证据代次验收签验",
            session=session,
            dedupe_key=f"signoff:run{run.id}:g{current_generation}",
            outcome="SUCCEEDED",
            project_id=project_id,
            deployment_run_id=run.id,
            object_type="deployment_run",
            object_id=str(run.id),
            attributes={
                "generation": current_generation,
                "binding_fingerprint": fp,
                "check_run_id": check_run.id,
            },
            evidence_refs=[f"check:{check_run.id}", f"signoff:{signoff.id or ''}"],
        )
    record_audit(
        session,
        action="acceptance.submit",
        user=user,
        project_id=project_id,
        object_type="deployment_run",
        object_id=run_id,
        detail={
            "count": len(payload.items),
            "signed": payload.sign,
            "checklist_id": run.checklist_id,
            "generation": run.check_generation,
            "evidence_fingerprint": run.evidence_fingerprint if payload.sign else "",
        },
    )
    session.commit()
    return {
        "items": [{"item": r.item, "status": r.status, "revision_id": r.id} for r in created],
        "coverage": coverage,
        "signed_at": run.acceptance_signed_at.isoformat() if run.acceptance_signed_at else None,
        "generation": run.check_generation,
        "signoff_state": run.signoff_state or "UNSIGNED",
    }


@router.post("/projects/{project_id}/deployment-runs/{run_id}/reports", status_code=201)
def create_report(project_id: int, run_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_capability(session, user, project_id, "report.publish")
    run = session.get(DeploymentRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    from app.reports.render import generate_report

    result = generate_report(run_id, created_by=user.id)
    record_audit(
        session,
        action="report.generate",
        user=user,
        project_id=project_id,
        object_type="report",
        object_id=result["report_id"],
        detail={"verdict": result["verdict"]},
    )
    session.commit()
    return result


@router.delete("/projects/{project_id}/reports/{report_id}")
def delete_report(project_id: int, report_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除归档报告及 HTML 文件（知识库引用由外键置空）。"""
    ensure_project_capability(session, user, project_id, "report.publish")
    report = session.get(Report, report_id)
    if report is None or report.project_id != project_id:
        raise ApiError("NOT_FOUND", "报告不存在", status_code=404)
    path = report.path
    record_audit(session, action="report.delete", user=user, project_id=project_id, object_type="report",
                 object_id=report.id, detail={"title": report.title, "version": report.version, "verdict": report.verdict})
    session.delete(report)
    session.commit()
    if path:
        try:
            storage.delete(path)
        except OSError:
            pass
    return {"deleted": report_id}


@router.get("/projects/{project_id}/reports")
def list_reports(
    project_id: int, user: CurrentUser, session: DbSession, page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100),
    customer_id: int | None = Query(default=None, ge=1), product_id: int | None = Query(default=None, ge=1),
    version_id: int | None = Query(default=None, ge=1), verdict: str = Query(default="", max_length=24),
    report_id: int | None = Query(default=None, gt=0, le=2147483647),
    sort: Literal["newest", "oldest"] = "newest",
) -> dict:
    ensure_project_access(session, user, project_id)
    scoped = (
        select(Report, Customer.name, Product.name, ProductVersion.version)
        .outerjoin(DeploymentRun, and_(DeploymentRun.id == Report.deployment_run_id, DeploymentRun.project_id == project_id))
        .outerjoin(EnvironmentSnapshot, and_(EnvironmentSnapshot.id == DeploymentRun.snapshot_id, EnvironmentSnapshot.project_id == project_id))
        .outerjoin(EnvironmentProfile, and_(EnvironmentProfile.id == EnvironmentSnapshot.profile_id, EnvironmentProfile.project_id == project_id))
        .outerjoin(Customer, and_(Customer.id == EnvironmentProfile.customer_id, Customer.project_id == project_id))
        .outerjoin(ProductVersion, ProductVersion.id == DeploymentRun.product_version_id)
        .outerjoin(Product, and_(Product.id == ProductVersion.product_id, Product.project_id == project_id))
        .where(Report.project_id == project_id)
    )
    if customer_id is not None:
        scoped = scoped.where(Customer.id == customer_id)
    if product_id is not None:
        scoped = scoped.where(Product.id == product_id)
    if version_id is not None:
        scoped = scoped.where(ProductVersion.id == version_id, Product.id.is_not(None))
    if verdict:
        scoped = scoped.where(Report.verdict == verdict)
    if report_id is not None:
        scoped = scoped.where(Report.id == report_id)
    total = session.scalar(select(func.count()).select_from(scoped.with_only_columns(Report.id).subquery())) or 0
    rows = session.execute(scoped.options(defer(Report.content)).order_by(Report.id.asc() if sort == "oldest" else Report.id.desc())
                           .offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [
            {
                "id": r.id,
                "title": r.title,
                "version": r.version,
                "verdict": r.verdict,
                "deployment_run_id": r.deployment_run_id,
                "customer": customer,
                "product": product,
                "product_version": version,
                "created_at": r.created_at.isoformat(),
            }
            for r, customer, product, version in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/projects/{project_id}/reports/{report_id}")
def get_report(project_id: int, report_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    report = session.get(Report, report_id)
    if report is None or report.project_id != project_id:
        raise ApiError("NOT_FOUND", "报告不存在", status_code=404)
    attempt = deployment_validation_origin(session, project_id, report.deployment_run_id)
    revisions = session.execute(select(Report.id, Report.version, Report.verdict).where(
        Report.project_id == project_id, Report.deployment_run_id == report.deployment_run_id,
    ).order_by(Report.version.desc())).all() if report.deployment_run_id else []
    return {
        "id": report.id,
        "title": report.title,
        "version": report.version,
        "verdict": report.verdict,
        "content": report.content,
        "sha256": report.sha256,
        "created_at": report.created_at.isoformat(),
        "deployment_run_id": report.deployment_run_id,
        "validation_task_id": attempt.task_id if attempt else None,
        "validation_attempt_id": attempt.id if attempt else None,
        "revisions": [{"id": row.id, "version": row.version, "verdict": row.verdict} for row in revisions],
    }


@router.get("/projects/{project_id}/reports/{report_id}/download")
def download_report(project_id: int, report_id: int, request: Request, user: CurrentUser, session: DbSession):
    ensure_project_access(session, user, project_id)
    report = session.get(Report, report_id)
    if report is None or report.project_id != project_id:
        raise ApiError("NOT_FOUND", "报告不存在", status_code=404)
    consume_read_ticket(request, session, user, "report.download", project_id, report_id)
    path = storage.object_path(report.path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "报告文件缺失", status_code=404)
    if storage.hash_file(report.path) != report.sha256:
        raise ApiError("REPORT_CORRUPTED", "报告摘要与归档不一致", status_code=409)
    record_audit(session, action="report.download", user=user, project_id=project_id, object_type="report", object_id=report.id)
    session.commit()
    return FileResponse(path, media_type="text/html", filename=f"report-{report.id}-v{report.version}.html",
                        headers={"Cache-Control": "private, no-store"})
