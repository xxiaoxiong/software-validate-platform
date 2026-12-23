"""Queue automatic node reconciliation through the ordinary job lifecycle."""
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.jobs.queue import enqueue
from app.models import ExecutionNode, Job, Project, Sandbox, utcnow

SCHEDULER_LOCK = 873_202_502


def schedule_node_reconciliation(session: Session, interval_seconds: int) -> int:
    if not session.scalar(select(func.pg_try_advisory_xact_lock(SCHEDULER_LOCK))):
        return 0
    fallback_project = session.scalar(select(func.min(Project.id)).where(Project.archived.is_(False)))
    if fallback_project is None:
        return 0
    cutoff = utcnow() - timedelta(seconds=interval_seconds)
    recent_or_active = select(Job.id).where(
        Job.type == "node.reconcile", Job.payload["node_id"].as_integer() == ExecutionNode.id,
        or_(Job.status.in_(("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")), Job.created_at >= cutoff),
    ).exists()
    eligible = session.scalars(select(ExecutionNode.id).where(
        ExecutionNode.enabled.is_(True), ExecutionNode.status == "ONLINE", ~recent_or_active,
    ).order_by(ExecutionNode.id)).all()
    for node_id in eligible:
        project_id = session.scalar(select(Sandbox.project_id).join(Project, Project.id == Sandbox.project_id).where(
            Sandbox.node_id == node_id, Sandbox.cleanup_status != "DONE", Project.archived.is_(False),
        ).order_by(Sandbox.id.desc()).limit(1)) or fallback_project
        enqueue(session, project_id=project_id, type="node.reconcile", payload={"node_id": node_id, "scheduled": True},
                timeout_seconds=600, priority=180, max_attempts=1)
    session.commit()
    return len(eligible)
