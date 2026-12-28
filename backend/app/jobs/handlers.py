"""任务处理器注册表：所有长任务都通过真实执行模块完成。"""
from __future__ import annotations

from typing import Any, Callable

from app.errors import ApiError
from app.models import Job, utcnow


def handle_sandbox_create(payload: dict, job: Job) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.jobs.queue import append_event
    from app.sandbox.service import _fail_sandbox, create_sandbox

    sandbox_id = int(payload["sandbox_id"])

    def record_stage(stage: str, message: str, progress: int) -> None:
        with SessionLocal() as session:
            current = session.get(Job, job.id, with_for_update=True)
            if (current is None or current.status not in {"RUNNING", "CANCEL_REQUESTED"} or current.fencing_token != job.fencing_token
                    or current.lease_expires_at is None or current.lease_expires_at <= utcnow()):
                raise ApiError("FENCED", "创建任务租约失效，需核对 Guest 与预留状态", status_code=409)
            if current.cancel_requested:
                raise ApiError("CANCELLED", "创建已在安全检查点中止", status_code=409)
            current.stage = stage
            current.progress = progress
            append_event(session, current, "sandbox_stage_started", message, {"stage": stage, "sandbox_id": sandbox_id})
            session.commit()

    try:
        return create_sandbox(sandbox_id, job_id=job.id, report_stage=record_stage)
    except Exception as exc:
        if isinstance(exc, ApiError) and exc.error_code == "CANCELLED":
            return cancel_sandbox_creation(job, sandbox_id)
        # 准入/校验阶段（如资源不足 CAPACITY_EXCEEDED）在创建流水线的 try 之外抛出，
        # 若不在这里兜底，沙箱会永久停留在 CREATING 并占住 relay 端口。
        if not isinstance(exc, ApiError) or exc.error_code != "FENCED":
            _fail_sandbox(sandbox_id, f"{type(exc).__name__}: {exc}")
        raise


def cancel_sandbox_creation(job: Job, sandbox_id: int) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.jobs.queue import append_event
    from app.sandbox.service import delete_sandbox

    with SessionLocal() as session:
        current = session.get(Job, job.id, with_for_update=True)
        if (current is None or current.status != "CANCEL_REQUESTED" or current.fencing_token != job.fencing_token
                or current.lease_expires_at is None or current.lease_expires_at <= utcnow()):
            raise ApiError("FENCED", "取消创建时租约失效，需核对 Guest 清理状态", status_code=409)
        append_event(session, current, "sandbox_cancel_cleanup", "已停止创建，正在清理沙箱与资源预留", {"sandbox_id": sandbox_id})
        session.commit()
    try:
        delete_sandbox(sandbox_id)
    except Exception as exc:
        raise ApiError("SANDBOX_CLEANUP_REQUIRED", "创建已停止，沙箱清理需复核", status_code=409,
                       details={"sandbox_id": sandbox_id}) from exc
    return {"sandbox_id": sandbox_id, "state": "DELETED", "cleanup_status": "DONE"}


def handle_sandbox_start(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import start_sandbox

    return start_sandbox(int(payload["sandbox_id"]))


def handle_sandbox_stop(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import stop_sandbox

    return stop_sandbox(int(payload["sandbox_id"]), force=bool(payload.get("force")))


def handle_sandbox_reset(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import reset_sandbox

    return reset_sandbox(int(payload["sandbox_id"]))


def handle_sandbox_delete(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import delete_sandbox

    return delete_sandbox(int(payload["sandbox_id"]))


def handle_sandbox_collect(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import collect_guest_facts

    return collect_guest_facts(int(payload["sandbox_id"]))


def handle_deployment_execute(payload: dict, job: Job) -> dict[str, Any]:
    from app.execution.runner import execute_deployment, mark_deployment_failed

    run_id = int(payload["deployment_run_id"])
    try:
        return execute_deployment(run_id, job)
    except Exception as exc:
        if getattr(exc, "error_code", "") != "FENCED":
            mark_deployment_failed(run_id, f"{type(exc).__name__}: {exc}")
        raise


def handle_deployment_checks(payload: dict, job: Job) -> dict[str, Any]:
    from app.execution.runner import rerun_checks

    return rerun_checks(int(payload["deployment_run_id"]), job)


def handle_report_generate(payload: dict, job: Job) -> dict[str, Any]:
    from app.reports.render import generate_report

    return generate_report(int(payload["deployment_run_id"]), created_by=payload.get("created_by"))


def handle_sandbox_reap(payload: dict, job: Job) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.sandbox.service import reap_expired

    with SessionLocal() as session:
        return reap_expired(session)


def handle_node_reconcile(payload: dict, job: Job) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.models import ExecutionNode
    from app.sandbox.service import reconcile_node

    with SessionLocal() as session:
        node = session.get(ExecutionNode, int(payload["node_id"]))
        assert node is not None
        result = reconcile_node(session, node)
    return result


def handle_image_validation(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.image_probe import probe_image

    return probe_image(payload, job)


def handle_validation_orchestrate(payload: dict, job: Job) -> dict[str, Any]:
    from app.workbench.orchestrator import handle_validation_orchestrate as run

    return run(payload, job)


def handle_artifact_finalize(payload: dict, job: Job) -> dict[str, Any]:
    from app.product.finalize import handle_artifact_finalize as run

    return run(payload, job)


def handle_diagnostic_export(payload: dict, job: Job) -> dict[str, Any]:
    from app.diagnostics.export import handle_diagnostic_export as run

    return run(payload, job)


def handle_audit_retention(payload: dict, job: Job) -> dict[str, Any]:
    from app.diagnostics.retention import run_retention_job

    return run_retention_job(payload, job)


HANDLERS: dict[str, Callable[[dict, Job], dict[str, Any]]] = {
    "validation.orchestrate": handle_validation_orchestrate,
    "sandbox.create": handle_sandbox_create,
    "sandbox.start": handle_sandbox_start,
    "sandbox.stop": handle_sandbox_stop,
    "sandbox.reset": handle_sandbox_reset,
    "sandbox.delete": handle_sandbox_delete,
    "sandbox.collect": handle_sandbox_collect,
    "sandbox.reap": handle_sandbox_reap,
    "deployment.execute": handle_deployment_execute,
    "deployment.checks": handle_deployment_checks,
    "report.generate": handle_report_generate,
    "node.reconcile": handle_node_reconcile,
    "image.validate": handle_image_validation,
    "artifact.finalize": handle_artifact_finalize,
    "diagnostic.export": handle_diagnostic_export,
    "audit.retention": handle_audit_retention,
}
