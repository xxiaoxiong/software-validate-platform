"""检查复检代次、证据指纹与签验失效/阶段同步（A09 / evidence-contract.md）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.diagnostics.emit import emit_event
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    AcceptanceChecklist,
    AcceptanceSignoff,
    Artifact,
    CheckItem,
    CheckRun,
    DeploymentContractVersion,
    DeploymentRecipe,
    DeploymentRun,
    Job,
    LogFile,
    Sandbox,
    StageOperation,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)

ACTIVE_JOB_STATUSES = ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")


def _canonical_sha(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_evidence_fingerprint(
    session: Session, run: DeploymentRun, check_run: CheckRun | None = None
) -> str:
    """按证据契约绑定运行、代次、入口配置版本、交付/契约/配方/清单/计划/复现状态与当前检查明细摘要。"""
    generation = int(run.check_generation or 1)
    if check_run is None:
        check_run = session.scalar(
            select(CheckRun)
            .where(CheckRun.deployment_run_id == run.id, CheckRun.generation == generation)
            .order_by(CheckRun.id.desc())
            .limit(1)
        )
    artifact_sha = run.artifact_sha256
    if not artifact_sha and run.artifact_id:
        artifact = session.get(Artifact, run.artifact_id)
        artifact_sha = artifact.sha256 if artifact else ""
    contract_sha = ""
    if run.contract_version_id:
        contract = session.get(DeploymentContractVersion, run.contract_version_id)
        contract_sha = (contract.content_sha256 or "") if contract else ""
    recipe_version = None
    recipe_spec_sha = ""
    if run.recipe_id:
        recipe = session.get(DeploymentRecipe, run.recipe_id)
        if recipe is not None:
            recipe_version = recipe.version
            recipe_spec_sha = _canonical_sha(recipe.spec or {})
    checklist_sha = ""
    if run.checklist_id:
        checklist = session.get(AcceptanceChecklist, run.checklist_id)
        checklist_sha = (checklist.content_sha256 or "") if checklist else ""
    sandbox = session.get(Sandbox, run.sandbox_id) if run.sandbox_id else None

    item_pairs: list[list[str]] = []
    if check_run is not None:
        rows = session.execute(select(CheckItem.name, CheckItem.status).where(CheckItem.check_run_id == check_run.id)).all()
        item_pairs = sorted([[str(name or ""), str(status or "")] for name, status in rows])

    payload = {
        "deployment_run_id": run.id,
        "check_generation": generation,
        "entry_config_revision": int(run.entry_config_revision or 1),
        "artifact_sha256": artifact_sha or "",
        "bundle_manifest_sha256": run.bundle_manifest_sha256 or "",
        "contract_version_id": run.contract_version_id,
        "contract_content_sha256": contract_sha,
        "recipe_id": run.recipe_id,
        "recipe_version": recipe_version,
        "recipe_spec_sha256": recipe_spec_sha,
        "checklist_id": run.checklist_id,
        "checklist_content_sha256": checklist_sha,
        "snapshot_id": run.snapshot_id,
        "plan_id": run.plan_id,
        "sandbox_repro_status": sandbox.repro_status if sandbox else None,
        "check_run_id": check_run.id if check_run is not None else None,
        "check_items_sha256": _canonical_sha(item_pairs),
    }
    return _canonical_sha(payload)


def invalidate_current_signoff(
    session: Session, run: DeploymentRun, reason: str, *, actor: User | None = None
) -> bool:
    """当前代次已签或存在有效签验时间时，把签名快照转入 AcceptanceSignoff 并标 invalidated_at（不删历史行）。"""
    if not (run.signoff_state == "SIGNED" or run.acceptance_signed_at is not None):
        return False
    signed_gen = int(run.signed_check_generation or run.check_generation or 1)
    row = session.scalar(
        select(AcceptanceSignoff).where(
            AcceptanceSignoff.deployment_run_id == run.id, AcceptanceSignoff.generation == signed_gen
        )
    )
    if row is None:
        check_run = session.scalar(
            select(CheckRun)
            .where(CheckRun.deployment_run_id == run.id, CheckRun.generation == signed_gen)
            .order_by(CheckRun.id.desc())
            .limit(1)
        )
        row = AcceptanceSignoff(
            project_id=run.project_id,
            deployment_run_id=run.id,
            generation=signed_gen,
            check_run_id=check_run.id if check_run else None,
            entry_config_revision=int(run.entry_config_revision or 1),
            binding_fingerprint=run.evidence_fingerprint or "",
            signed_by=run.acceptance_signed_by,
            signed_at=run.acceptance_signed_at or utcnow(),
        )
        session.add(row)
        session.flush()
    if row.invalidated_at is None:
        row.invalidated_at = utcnow()
        row.invalidation_reason = (reason or "signoff_invalidated")[:128]
    run.signoff_state = "NEEDS_REVIEW"
    run.acceptance_signed_at = None
    if run.signed_check_generation is None:
        run.signed_check_generation = signed_gen
    record_audit(
        session,
        action="acceptance.signoff_invalidated",
        user=actor,
        project_id=run.project_id,
        object_type="deployment_run",
        object_id=run.id,
        outcome="SUCCEEDED",
        detail={
            "reason": reason,
            "generation": run.check_generation,
            "signed_generation": signed_gen,
        },
    )
    emit_event(
        "acceptance.signoff_invalidated",
        f"签验已失效，待重新检查复核：{reason}",
        session=session,
        dedupe_key=f"signoff-invalidate:run{run.id}:g{signed_gen}:{reason}",
        outcome="SUCCEEDED",
        project_id=run.project_id,
        deployment_run_id=run.id,
        object_type="deployment_run",
        object_id=str(run.id),
        attributes={"reason": reason, "generation": run.check_generation, "signed_generation": signed_gen},
    )
    return True


def _linked_attempts(session: Session, run: DeploymentRun) -> list[ValidationAttempt]:
    return list(
        session.scalars(
            select(ValidationAttempt)
            .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
            .where(ValidationAttempt.deployment_run_id == run.id, ValidationTask.project_id == run.project_id)
            .order_by(ValidationAttempt.id)
        ).all()
    )


def enqueue_checks_recheck(
    session: Session, project_id: int, run: DeploymentRun, user: User, request_key: str = ""
) -> dict:
    """在调用方事务内递增检查代次、失效当前签验并入队复检（绝不 commit，由调用方提交）。"""
    run = session.get(DeploymentRun, run.id, with_for_update=True, populate_existing=True)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
    if run.state in {"QUEUED", "RUNNING"}:
        raise ApiError("INVALID_STATE", "部署尚未结束", status_code=409)
    sandbox = session.get(Sandbox, run.sandbox_id)
    if sandbox is None or sandbox.project_id != project_id or sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，无法检查", status_code=409)

    active = session.scalar(
        select(Job)
        .where(
            Job.project_id == project_id,
            Job.type == "deployment.checks",
            Job.payload["deployment_run_id"].as_integer() == run.id,
            Job.status.in_(ACTIVE_JOB_STATUSES),
        )
        .order_by(Job.id.desc())
        .limit(1)
    )
    if active is not None:
        active_gen = int((active.payload or {}).get("generation") or run.check_generation or 1)
        return {"job_id": active.id, "duplicate": True, "generation": active_gen}

    previous_generation = int(run.check_generation or 1)
    run.check_generation = previous_generation + 1
    next_generation = run.check_generation
    invalidate_current_signoff(session, run, "check_rerun_requested", actor=user)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="deployment.checks",
        payload={
            "deployment_run_id": run.id,
            "generation": next_generation,
            "request_key": (request_key or "")[:64],
        },
        created_by=user.id,
        idempotency_key=f"deployment.checks:{run.id}:g{next_generation}",
        timeout_seconds=1800,
    )
    for attempt in _linked_attempts(session, run):
        row = session.scalar(
            select(StageOperation).where(StageOperation.attempt_id == attempt.id, StageOperation.stage == "checks")
        )
        if row is not None:
            row.job_id = job.id
            row.counters = {**(row.counters or {}), "queued_check_generation": next_generation, "job_id": job.id}
    record_audit(
        session,
        action="checks.rerun_queued",
        user=user,
        project_id=project_id,
        object_type="deployment_run",
        object_id=run.id,
        detail={"job_id": job.id, "generation": next_generation, "previous_generation": previous_generation},
    )
    return {"job_id": job.id, "duplicate": not created, "generation": next_generation}


def sync_check_stage_for_run(
    session: Session,
    run: DeploymentRun,
    check_run: CheckRun,
    generation: int,
    actor: User | None = None,
) -> None:
    """把复检 CheckRun 结果同步回所有关联 Attempt 的 checks StageOperation 并递增状态版本。"""
    summary = dict(check_run.summary or {})
    passed = check_run.state == "SUCCEEDED" and int(summary.get("failed") or 0) == 0
    state = "SUCCEEDED" if passed else "FAILED"
    progress = 100 if passed else 88
    now = utcnow()
    attempts = _linked_attempts(session, run)
    emitted = False
    for attempt in attempts:
        row = session.scalar(
            select(StageOperation)
            .where(StageOperation.attempt_id == attempt.id, StageOperation.stage == "checks")
            .with_for_update()
        )
        if row is not None:
            row.state = state
            row.progress = progress
            row.counters = {
                **(row.counters or {}),
                "check_run_id": check_run.id,
                "checks_summary": summary,
                "generation": generation,
                "recheck": True,
            }
            row.error = (
                {}
                if passed
                else {
                    "error_code": "CHECKS_FAILED",
                    "message": (
                        f"自动检查未全部通过：失败 {int(summary.get('failed') or 0)} 项，"
                        f"未知 {int(summary.get('unknown') or 0)} 项"
                    ),
                }
            )
            row.recovery_hint = (
                "当前代次检查通过，可进行业务验收/复核签验"
                if passed
                else "修复应用或环境后重新执行检查（retry-check），无需重新安装部署"
            )
            if row.started_at is None:
                row.started_at = check_run.started_at or now
            row.finished_at = now
            row.revision = (row.revision or 1) + 1
        attempt.state_revision = (attempt.state_revision or 1) + 1
        attempt.last_transition_at = now
        if attempt.aggregate_state not in {"CANCELLED", "DRAFT"}:
            if passed:
                if run.signoff_state == "NEEDS_REVIEW":
                    attempt.aggregate_state = "NEEDS_REVIEW"
                elif run.signoff_state == "SIGNED":
                    attempt.aggregate_state = "SIGNED"
                elif attempt.aggregate_state in {"FAILED", "RUNNING", "PENDING", "QUEUED", "BLOCKED"}:
                    attempt.aggregate_state = "WAITING_ACCEPTANCE"
            else:
                attempt.aggregate_state = "FAILED"
        emit_event(
            "checks.rerun_finished",
            "复检完成：自动检查通过" if passed else "复检完成：自动检查未通过",
            session=session,
            dedupe_key=f"checkrun:{check_run.id}:attempt:{attempt.id}",
            outcome="SUCCEEDED" if passed else "FAILED",
            severity="INFO" if passed else "ERROR",
            error_code="" if passed else "CHECKS_FAILED",
            project_id=run.project_id,
            task_id=attempt.task_id,
            attempt_id=attempt.id,
            deployment_run_id=run.id,
            stage="checks",
            attributes={"check_run_id": check_run.id, "generation": generation, "summary": summary},
            evidence_refs=[f"check:{check_run.id}"],
        )
        emitted = True
    if not emitted:
        emit_event(
            "checks.rerun_finished",
            "复检完成：自动检查通过" if passed else "复检完成：自动检查未通过",
            session=session,
            dedupe_key=f"checkrun:{check_run.id}",
            outcome="SUCCEEDED" if passed else "FAILED",
            error_code="" if passed else "CHECKS_FAILED",
            project_id=run.project_id,
            deployment_run_id=run.id,
            stage="checks",
            attributes={"check_run_id": check_run.id, "generation": generation, "summary": summary},
            evidence_refs=[f"check:{check_run.id}"],
        )


def lock_logs_for_signed_run(session: Session, run_id: int) -> None:
    session.execute(update(LogFile).where(LogFile.deployment_run_id == run_id).values(protected=True))


__all__ = [
    "compute_evidence_fingerprint",
    "enqueue_checks_recheck",
    "invalidate_current_signoff",
    "lock_logs_for_signed_run",
    "sync_check_stage_for_run",
]
