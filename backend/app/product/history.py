"""Product-version summaries derived from actual validation records."""
from sqlalchemy import case, func, literal, select, true
from sqlalchemy.orm import Session

from app.models import Artifact, DeploymentRun, ProductVersion, ValidationAttempt, ValidationTask
from app.validation import current_task_state, deployment_outcome, latest_deployment_report


def version_history(project_id: int, version_ids: list[int]):
    projection = current_task_state(include_attempt_history=True)
    columns = projection.selected_columns
    version_id = ValidationAttempt.binding["product_version_id"].as_integer()
    attempts = projection.with_only_columns(
        version_id.label("product_version_id"), ValidationAttempt.id.label("record_id"), ValidationTask.id.label("task_id"),
        ValidationAttempt.revision.label("revision"), ValidationTask.title.label("title"), columns.phase, columns.status,
        DeploymentRun.id.label("deployment_id"), columns.report_id, columns.report_version,
        ValidationAttempt.created_at.label("created_at"), literal("attempt").label("source"),
    ).where(ValidationTask.project_id == project_id, version_id.in_(version_ids))

    # Older deployment runs may predate ValidationTask. Include them exactly once.
    report = latest_deployment_report(DeploymentRun.id, DeploymentRun.project_id)
    phase = case((report.c.id.is_not(None), "report"), (DeploymentRun.state == "SUCCEEDED", "acceptance"), else_="deployment")
    standalone = (select(
        DeploymentRun.product_version_id, DeploymentRun.id, literal(None), literal(None), literal(None), phase,
        deployment_outcome(report), DeploymentRun.id, report.c.id, report.c.version, DeploymentRun.created_at, literal("deployment"),
    ).select_from(DeploymentRun)
        .outerjoin(ValidationAttempt, ValidationAttempt.deployment_run_id == DeploymentRun.id)
        .outerjoin(report, true())
        .where(DeploymentRun.project_id == project_id, DeploymentRun.product_version_id.in_(version_ids), ValidationAttempt.id.is_(None)))
    return attempts.union_all(standalone).subquery("product_version_validation")


def product_version_summaries(session: Session, project_id: int, product_ids: list[int]) -> dict:
    if not product_ids:
        return {}
    versions = (select(
        ProductVersion.id, ProductVersion.product_id, ProductVersion.version, ProductVersion.created_at,
        func.count().over(partition_by=ProductVersion.product_id).label("version_count"),
        func.row_number().over(partition_by=ProductVersion.product_id, order_by=ProductVersion.id.desc()).label("position"),
    ).where(ProductVersion.product_id.in_(product_ids)).subquery())
    latest = session.execute(select(versions).where(versions.c.position == 1)).all()
    if not latest:
        return {}
    summaries = {row.id: {"version_count": row.version_count,
                          "latest_version": {"id": row.id, "version": row.version, "created_at": row.created_at.isoformat()},
                          "architectures": set(), "deployment_modes": set(), "validation_status": "UNVERIFIED", "validation_phase": None}
                 for row in latest}
    artifacts = session.execute(select(Artifact.product_version_id, Artifact.arch, Artifact.deployment_mode,
                                       Artifact.analysis["architectures"], Artifact.analysis["status"].as_string()).where(
        Artifact.project_id == project_id, Artifact.product_version_id.in_(list(summaries)),
    )).all()
    for version, architecture, mode, analyzed, status in artifacts:
        summary = summaries[version]
        if isinstance(analyzed, list) and status == "OK":
            summary["architectures"].update(analyzed)
        elif architecture:
            summary["architectures"].add(architecture)
        if mode:
            summary["deployment_modes"].add(mode)

    history = version_history(project_id, list(summaries)).c
    latest_history = (select(history.product_version_id, history.status, history.phase,
                             func.row_number().over(partition_by=history.product_version_id,
                                                    order_by=(history.created_at.desc(), history.record_id.desc(), history.source)).label("position"))
                      .subquery())
    records = session.execute(select(latest_history.c.product_version_id, latest_history.c.status, latest_history.c.phase)
                              .where(latest_history.c.position == 1)).all()
    for version, status, phase in records:
        summaries[version]["validation_status"] = status
        summaries[version]["validation_phase"] = phase
    for summary in summaries.values():
        summary["architectures"] = sorted(summary["architectures"])
        summary["deployment_modes"] = sorted(summary["deployment_modes"])
    return {row.product_id: summaries[row.id] for row in latest}
