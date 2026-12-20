"""任务处理器注册表：所有长任务都通过真实执行模块完成。"""
from __future__ import annotations

from typing import Any, Callable

from app.models import Job


def handle_sandbox_create(payload: dict, job: Job) -> dict[str, Any]:
    from app.sandbox.service import _fail_sandbox, create_sandbox

    sandbox_id = int(payload["sandbox_id"])
    try:
        return create_sandbox(sandbox_id, job_id=job.id)
    except Exception as exc:
        # 准入/校验阶段（如资源不足 CAPACITY_EXCEEDED）在创建流水线的 try 之外抛出，
        # 若不在这里兜底，沙箱会永久停留在 CREATING 并占住 relay 端口。
        _fail_sandbox(sandbox_id, f"{type(exc).__name__}: {exc}")
        raise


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


HANDLERS: dict[str, Callable[[dict, Job], dict[str, Any]]] = {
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
}
