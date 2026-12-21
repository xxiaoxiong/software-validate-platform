"""Lock and verify the active workflow revision before creating external work."""
from typing import Any

from sqlalchemy import and_, case, func, select, true
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Artifact, CompatibilityRun, DeploymentRun, Report, ReproductionPlan, Sandbox, ValidationAttempt, ValidationTask


def deployment_validation_origin(session: Session, project_id: int, run_id: int | None):
    if run_id is None:
        return None
    return session.execute(select(ValidationAttempt.task_id, ValidationAttempt.id)
                           .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
                           .where(ValidationTask.project_id == project_id, ValidationAttempt.deployment_run_id == run_id)).first()


def latest_deployment_report(run_id, project_id):
    return (select(Report.id, Report.version, Report.verdict).where(Report.deployment_run_id == run_id, Report.project_id == project_id)
            .order_by(Report.version.desc(), Report.id.desc()).limit(1).lateral())


def deployment_outcome(report):
    return case(
        (report.c.id.is_not(None), report.c.verdict),
        (DeploymentRun.acceptance_signed_at.is_not(None), "SIGNED"),
        (DeploymentRun.state == "SUCCEEDED", "WAITING_USER"),
        else_=DeploymentRun.state,
    )


def current_task_state(*, include_attempt_history: bool = False):
    """Share the attempt outcome projection across current tasks and product history."""
    report = latest_deployment_report(ValidationAttempt.deployment_run_id, ValidationTask.project_id)
    phase = case(
        (report.c.id.is_not(None), "report"), (DeploymentRun.state == "SUCCEEDED", "acceptance"),
        (DeploymentRun.id.is_not(None), "deployment"), (Sandbox.id.is_not(None), "sandbox"),
        (ReproductionPlan.id.is_not(None), "plan"), (CompatibilityRun.id.is_not(None), "precheck"),
        (ValidationAttempt.id.is_not(None), "assets"), else_="prepare",
    )
    outcome = func.coalesce(deployment_outcome(report), case(
        (Sandbox.repro_status == "BLOCKED", "BLOCKED"),
        (Sandbox.state.in_(("CREATING", "ERROR", "STOPPED", "DELETED")), Sandbox.state),
        (Sandbox.id.is_not(None), Sandbox.repro_status), (ReproductionPlan.id.is_not(None), ReproductionPlan.state),
        (CompatibilityRun.id.is_not(None), CompatibilityRun.summary["conclusion"].as_string()),
    ), "UNVERIFIED")
    pending = func.coalesce(and_(
        DeploymentRun.state == "SUCCEEDED", DeploymentRun.acceptance_signed_at.is_(None),
        DeploymentRun.checklist_id.is_not(None), ~func.coalesce(DeploymentRun.result["diagnostic_mode"].as_boolean(), False),
    ), False)
    selection = select(ValidationTask, phase.label("phase"), outcome.label("status"), pending.label("pending_acceptance")).select_from(ValidationTask)
    binding = ValidationAttempt.task_id == ValidationTask.id
    if include_attempt_history:
        selection = selection.add_columns(report.c.id.label("report_id"), report.c.version.label("report_version"))
    else:
        binding = and_(binding, ValidationAttempt.revision == ValidationTask.revision)
    return (selection.outerjoin(ValidationAttempt, binding)
            .outerjoin(CompatibilityRun, and_(CompatibilityRun.id == ValidationAttempt.compatibility_run_id,
                                              CompatibilityRun.project_id == ValidationTask.project_id))
            .outerjoin(ReproductionPlan, and_(ReproductionPlan.id == ValidationAttempt.plan_id,
                                              ReproductionPlan.project_id == ValidationTask.project_id))
            .outerjoin(Sandbox, and_(Sandbox.id == ValidationAttempt.sandbox_id, Sandbox.project_id == ValidationTask.project_id))
            .outerjoin(DeploymentRun, and_(DeploymentRun.id == ValidationAttempt.deployment_run_id,
                                          DeploymentRun.project_id == ValidationTask.project_id))
            .outerjoin(report, true()))


def lock_attempt(
    session: Session, project_id: int, attempt_id: int | None, *, parent: tuple[str, int | None] | None = None
) -> ValidationAttempt | None:
    if attempt_id is None:
        if parent and parent[1] is not None:
            field, reference = parent
            if session.scalar(select(ValidationAttempt.id).where(getattr(ValidationAttempt, field) == reference)):
                raise ApiError("ATTEMPT_REQUIRED", "请从绑定的验证尝试操作", status_code=409)
        return None
    candidate = session.get(ValidationAttempt, attempt_id)
    if candidate is None:
        raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
    task = session.get(ValidationTask, candidate.task_id, with_for_update=True, populate_existing=True)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
    attempt = session.get(ValidationAttempt, attempt_id, with_for_update=True, populate_existing=True)
    if not attempt or attempt.revision != task.revision:
        raise ApiError("STALE_ATTEMPT", "验证选择已更新，请打开当前尝试", status_code=409)
    if parent and (parent[1] is None or getattr(attempt, parent[0]) is None or getattr(attempt, parent[0]) != parent[1]):
        raise ApiError("ATTEMPT_BINDING_MISMATCH", "操作对象与当前验证尝试不匹配", status_code=409)
    artifact = session.get(Artifact, attempt.binding["artifact_id"])
    if artifact is None or artifact.project_id != project_id or artifact.sha256 != attempt.binding["artifact_sha256"]:
        raise ApiError("ATTEMPT_ARTIFACT_CHANGED", "绑定制品已变化，请固定新版本后重试", status_code=409)
    return attempt


def match_binding(attempt: ValidationAttempt | None, **expected: Any) -> None:
    if attempt is not None and any(attempt.binding.get(field) != value for field, value in expected.items()):
        raise ApiError("ATTEMPT_BINDING_MISMATCH", "当前操作与已固定的环境或软件版本不一致", status_code=409)
