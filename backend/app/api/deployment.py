"""部署运行、检查、人工验收与报告 API（P5/P6）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.audit import record_audit
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    AcceptanceRecord,
    Artifact,
    CheckRun,
    CompatibilityRun,
    DeploymentContractVersion,
    DeploymentRecipe,
    DeploymentRun,
    Report,
    ReproductionPlan,
    Sandbox,
    utcnow,
)
from app.storage.local import storage

router = APIRouter(tags=["deployment"])


class DeploymentRunCreate(BaseModel):
    sandbox_id: int
    artifact_id: int
    recipe_id: int
    plan_id: int | None = None
    contract_version_id: int | None = None
    diagnostic_mode: bool = False


class AcceptanceItem(BaseModel):
    item: str = Field(min_length=1, max_length=160)
    status: str = Field(pattern=r"^(PASS|FAIL|BLOCKED|NOT_TESTED)$")
    note: str = Field(default="", max_length=2000)
    attachment_ref: str = Field(default="", max_length=512)


class AcceptanceSubmit(BaseModel):
    items: list[AcceptanceItem] = Field(min_length=1)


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
                "seq": s.seq,
                "name": s.name,
                "status": s.status,
                "exit_code": s.exit_code,
                "command": s.command,
                "duration_seconds": (s.detail or {}).get("duration_seconds"),
                "log_path": s.log_path,
            }
            for s in run.steps
        ]
    return payload


@router.post("/projects/{project_id}/deployment-runs", status_code=202)
def create_deployment_run(
    project_id: int, payload: DeploymentRunCreate, user: CurrentUser, session: DbSession
) -> dict[str, Any]:
    ensure_project_access(session, user, project_id, "delivery")
    sandbox = session.get(Sandbox, payload.sandbox_id, with_for_update=True)
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    artifact = session.get(Artifact, payload.artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    recipe = session.get(DeploymentRecipe, payload.recipe_id)
    if recipe is None or recipe.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署配方不存在", status_code=404)
    if sandbox.backend == "tcg":
        from app.config import get_settings
        from app.deps import require_admin
        require_admin(user)
        if recipe.created_by != user.id:
            raise ApiError("TCG_RECIPE_DENIED", "仅允许管理员执行本人审核登记的配方", status_code=403)
        get_settings().require_tcg_trust(artifact.sha256)
    if artifact.product_version_id != recipe.product_version_id:
        raise ApiError("INVALID_REQUEST", "制品与配方不属于同一产品版本", status_code=400)
    if artifact.deployment_mode and artifact.deployment_mode != recipe.mode:
        raise ApiError("MODE_MISMATCH", "制品与配方部署方式不一致", status_code=409)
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
                and bool(previous.result.get("diagnostic_mode")) == payload.diagnostic_mode):
            return {"deployment_run": run_to_dict(previous), "job_id": previous.job_id, "duplicate": True}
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
        result={"diagnostic_mode": payload.diagnostic_mode, "recipe_version": recipe.version,
                "guest_snapshot_id": (sandbox.detail or {}).get("guest_snapshot_id"),
                "reproduction": (sandbox.detail or {}).get("reproduction", {}),
                "repro_status": sandbox.repro_status},
        created_by=user.id,
    )
    session.add(run)
    session.flush()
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
    record_audit(
        session,
        action="deployment.create",
        user=user,
        project_id=project_id,
        object_type="deployment_run",
        object_id=run.id,
        detail={"mode": run.mode, "artifact": artifact.id, "diagnostic": payload.diagnostic_mode},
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
) -> dict:
    ensure_project_access(session, user, project_id)
    total = session.scalar(
        select(func.count(DeploymentRun.id)).where(DeploymentRun.project_id == project_id)
    ) or 0
    rows = session.scalars(
        select(DeploymentRun)
        .where(DeploymentRun.project_id == project_id)
        .order_by(DeploymentRun.id.desc())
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
    checks = session.scalars(
        select(CheckRun).where(CheckRun.deployment_run_id == run_id).order_by(CheckRun.id.desc())
    ).all()
    data["check_runs"] = [
        {
            "id": cr.id,
            "state": cr.state,
            "summary": cr.summary,
            "items": [
                {
                    "name": i.name,
                    "status": i.status,
                    "expected": i.expected,
                    "actual": i.actual,
                    "detail": i.detail,
                }
                for i in cr.items
            ],
            "started_at": cr.started_at.isoformat() if cr.started_at else None,
        }
        for cr in checks
    ]
    acceptance = session.scalars(
        select(AcceptanceRecord)
        .where(AcceptanceRecord.deployment_run_id == run_id)
        .order_by(AcceptanceRecord.id)
    ).all()
    data["acceptance"] = [
        {
            "item": a.item,
            "status": a.status,
            "note": a.note,
            "reviewer": a.reviewer_name,
            "attachment_ref": a.attachment_ref,
            "created_at": a.created_at.isoformat(),
        }
        for a in acceptance
    ]
    reports = session.scalars(
        select(Report).where(Report.deployment_run_id == run_id).order_by(Report.version.desc())
    ).all()
    data["reports"] = [
        {"id": r.id, "version": r.version, "verdict": r.verdict, "created_at": r.created_at.isoformat()}
        for r in reports
    ]
    return data


@router.post("/projects/{project_id}/deployment-runs/{run_id}/checks", status_code=202)
def trigger_checks(project_id: int, run_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    run = session.get(DeploymentRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    if run.state == "RUNNING":
        raise ApiError("INVALID_STATE", "部署尚未结束", status_code=409)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="deployment.checks",
        payload={"deployment_run_id": run.id},
        created_by=user.id,
        idempotency_key=f"deployment.checks:{run.id}:{utcnow().timestamp():.0f}",
        timeout_seconds=1800,
    )
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


@router.post("/projects/{project_id}/deployment-runs/{run_id}/acceptance", status_code=201)
def submit_acceptance(
    project_id: int, run_id: int, payload: AcceptanceSubmit, user: CurrentUser, session: DbSession
) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    run = session.get(DeploymentRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    if run.state in {"QUEUED", "RUNNING", "UNKNOWN"}:
        raise ApiError("NOT_READY", "部署尚未结束或需要人工恢复", status_code=409)
    if len({item.item.strip() for item in payload.items}) != len(payload.items) or any(not i.item.strip() for i in payload.items):
        raise ApiError("INVALID_ACCEPTANCE", "验收项须非空且不重复", status_code=422)
    existing = {
        a.item
        for a in session.scalars(
            select(AcceptanceRecord).where(AcceptanceRecord.deployment_run_id == run_id)
        )
    }
    created = []
    for item in payload.items:
        if item.item in existing:
            record = session.scalar(
                select(AcceptanceRecord).where(
                    AcceptanceRecord.deployment_run_id == run_id, AcceptanceRecord.item == item.item
                )
            )
            assert record is not None
            record.status = item.status
            record.note = item.note
            record.attachment_ref = item.attachment_ref
            record.reviewer_id = user.id
            record.reviewer_name = user.username
        else:
            record = AcceptanceRecord(
                project_id=project_id,
                deployment_run_id=run_id,
                item=item.item,
                status=item.status,
                note=item.note,
                attachment_ref=item.attachment_ref,
                reviewer_id=user.id,
                reviewer_name=user.username,
            )
            session.add(record)
        created.append(record)
    record_audit(
        session,
        action="acceptance.submit",
        user=user,
        project_id=project_id,
        object_type="deployment_run",
        object_id=run_id,
        detail={"count": len(payload.items)},
    )
    session.commit()
    return {"items": [{"item": r.item, "status": r.status} for r in created]}


@router.post("/projects/{project_id}/deployment-runs/{run_id}/reports", status_code=201)
def create_report(project_id: int, run_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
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


@router.get("/projects/{project_id}/reports")
def list_reports(
    project_id: int, user: CurrentUser, session: DbSession, page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100)
) -> dict:
    ensure_project_access(session, user, project_id)
    total = session.scalar(select(func.count(Report.id)).where(Report.project_id == project_id)) or 0
    rows = session.scalars(
        select(Report)
        .where(Report.project_id == project_id)
        .order_by(Report.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "title": r.title,
                "version": r.version,
                "verdict": r.verdict,
                "deployment_run_id": r.deployment_run_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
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
    return {
        "id": report.id,
        "title": report.title,
        "version": report.version,
        "verdict": report.verdict,
        "content": report.content,
        "sha256": report.sha256,
        "created_at": report.created_at.isoformat(),
    }


@router.get("/projects/{project_id}/reports/{report_id}/download")
def download_report(project_id: int, report_id: int, user: CurrentUser, session: DbSession):
    ensure_project_access(session, user, project_id)
    report = session.get(Report, report_id)
    if report is None or report.project_id != project_id:
        raise ApiError("NOT_FOUND", "报告不存在", status_code=404)
    path = storage.object_path(report.path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "报告文件缺失", status_code=404)
    if storage.hash_file(report.path) != report.sha256:
        raise ApiError("REPORT_CORRUPTED", "报告摘要与归档不一致", status_code=409)
    record_audit(session, action="report.download", user=user, project_id=project_id, object_type="report", object_id=report.id)
    session.commit()
    return FileResponse(path, media_type="text/html", filename=f"report-{report.id}-v{report.version}.html")
