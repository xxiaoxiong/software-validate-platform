"""部署运行编排（P5-02/P5-06/P5-07）。"""
from __future__ import annotations

import hashlib
import shlex
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.execution.adapters import StepFailure, StepResult, adapter_for, ensure_offline_network
from app.execution.checks import collect_key_facts, compare_drift, run_checks
from app.execution.live_output import LiveDeploymentOutput, redact_log
from app.execution.recipe_inputs import resolve_recipe_assets, resolve_recipe_credentials
from app.jobs.queue import append_event
from app.models import (
    Artifact,
    CheckItem,
    CheckRun,
    DeploymentContractVersion,
    DeploymentRecipe,
    EnvironmentSnapshot,
    Job,
    ProductVersion,
    DeploymentRun,
    DeploymentStep,
    LogFile,
    OSImage,
    Sandbox,
    SandboxTemplate,
    utcnow,
)
from app.sandbox.service import _collector_binary, _ssh_connector, collect_guest_facts, verify_environment_config
from app.storage.local import storage


def verify_artifact_integrity(artifact: Artifact) -> str:
    path = storage.object_path(artifact.storage_path)
    if not path.is_file():
        raise ApiError("ARTIFACT_MISSING", "制品文件缺失，无法部署", status_code=409)
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    if artifact.sha256 and actual != artifact.sha256:
        raise ApiError(
            "ARTIFACT_CORRUPTED",
            "制品 SHA-256 与登记值不一致，拒绝部署",
            status_code=409,
            details={"expected": artifact.sha256, "actual": actual},
        )
    return actual


def guard_job(session: Session, job: Job | None) -> Job | None:
    if not job:
        return None
    current = session.get(Job, job.id, populate_existing=True, with_for_update=True)
    if (not current or current.fencing_token != job.fencing_token or current.status not in {"RUNNING", "CANCEL_REQUESTED"}
            or not current.lease_expires_at or current.lease_expires_at <= utcnow()):
        raise ApiError("FENCED", "部署租约已失效，需对账", status_code=409)
    if current.cancel_requested:
        raise ApiError("CANCELLED", "收到取消请求，停止后续步骤", status_code=409)
    if current.started_at and (utcnow() - current.started_at).total_seconds() >= current.timeout_seconds:
        raise ApiError("TIMED_OUT", "部署超时，停止后续步骤", status_code=409)
    return current


def execute_deployment(run_id: int, job: Job | None = None) -> dict[str, Any]:
    from app.compatibility.engine import run_compatibility

    def before_step():
        with SessionLocal() as control:
            guard_job(control, job)

    before_step()
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        if run is None:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
        sandbox = session.get(Sandbox, run.sandbox_id)
        artifact = session.get(Artifact, run.artifact_id)
        recipe = session.get(DeploymentRecipe, run.recipe_id)
        if sandbox is None or artifact is None or recipe is None:
            raise ApiError("INVALID_RUN", "部署运行关联对象缺失", status_code=409)
        ensure_offline_network(sandbox, recipe)
        if sandbox.backend == "tcg":
            get_settings().require_tcg_trust(artifact.sha256)
        if sandbox.state != "RUNNING":
            raise ApiError("SANDBOX_NOT_RUNNING", f"沙箱状态 {sandbox.state} 不可部署", status_code=409)
        diagnostic_mode = bool((run.result or {}).get("diagnostic_mode"))
        if run.state != "QUEUED":
            raise ApiError("REPLAY_DENIED", "部署已经开始或结束，禁止重放", status_code=409)
        assets = resolve_recipe_assets(recipe.spec or {})
        credentials = resolve_recipe_credentials(run.project_id, recipe.spec or {})
        if not diagnostic_mode:
            measured = collect_guest_facts(sandbox.id)
            verify_environment_config(sandbox.id)
            session.refresh(sandbox)
            snapshot = session.get(EnvironmentSnapshot, measured["snapshot_id"])
            contract = session.get(DeploymentContractVersion, run.contract_version_id) if run.contract_version_id else None
            version = session.get(ProductVersion, run.product_version_id)
            if not contract or not version or not snapshot or snapshot.sandbox_id != sandbox.id:
                raise ApiError("INVALID_RUN", "部署缺少绑定的契约、版本或 Guest 快照", status_code=409)
            actual = run_compatibility(session, project_id=run.project_id, snapshot=snapshot, contract=contract,
                                       artifact=artifact, product_version=version, created_by=run.created_by)
            guard_job(session, job)
            run.result = {**run.result, "guest_snapshot_id": snapshot.id, "guest_compatibility_id": actual.id,
                          "guest_conclusion": actual.summary.get("conclusion"), "repro_status": sandbox.repro_status,
                          "reproduction": (sandbox.detail or {}).get("reproduction", {})}
            session.commit()
            if actual.summary.get("conclusion") not in {"PASS", "PASS_WITH_RISK"}:
                raise ApiError("GUEST_PRECHECK_FAILED", "部署前 Guest 契约复核被阻断或存在关键未知", status_code=409)
        env_config = (sandbox.detail or {}).get("environment_config") or {}
        if env_config.get("status") in {"FAILED", "ERROR"} and not diagnostic_mode:
            raise ApiError(
                "ENVIRONMENT_CONFIG_FAILED",
                "目标环境配置（数据盘文件系统/运行库/安全策略）未在 Guest 内生效，禁止正式部署；"
                "可按诊断模式执行并标记",
                status_code=409,
                details={"environment_config": env_config.get("items", [])[:20]},
            )
        if sandbox.repro_status not in {"VERIFIED", "DEGRADED"} and not diagnostic_mode:
            raise ApiError(
                "REPRO_GATE_BLOCKED",
                f"复现门禁为 {sandbox.repro_status}，禁止正式部署；可显式开启诊断模式并标记",
                status_code=409,
            )
        digest = verify_artifact_integrity(artifact)
        guard_job(session, job)
        run.artifact_sha256 = digest
        run.state = "RUNNING"
        run.started_at = utcnow()
        collector_path = "/tmp/vvp-collector-collect"
        connector = _ssh_connector(session, sandbox)
        local_collector = _collector_binary(_arch_of(session, sandbox))
        context = {"artifact": artifact}
        expected_changes = list((recipe.spec or {}).get("expected_environment_changes", []))
        session.commit()

    try:
        before_step()
        connector.wait_ready(timeout=120)
        # 上传采集器用于部署前后事实比对
        before_step()
        connector.upload(local_collector, collector_path)
        before = collect_key_facts(connector, collector_path)
        remote_dir = "/opt/vvp-artifacts"
        from app.storage.local import safe_filename

        remote_path = f"{remote_dir}/{safe_filename(artifact.name)}"
        # vvp 用户对 /opt 无写权限：目录必须 sudo 创建后把属主交回连接用户，否则 SFTP 上传直接失败。
        connector.exec(
            f"sudo mkdir -p {remote_dir} && sudo chown $(id -u):$(id -g) {remote_dir}", timeout=60
        )
        before_step()
        connector.upload(storage.object_path(artifact.storage_path), remote_path)
        before_step()
        hash_check = connector.exec(f"sha256sum {shlex.quote(remote_path)} | awk '{{print $1}}'", timeout=180)
        remote_sha = hash_check.stdout.strip().split()[0] if hash_check.stdout.strip() else ""
        if artifact.sha256 and remote_sha != artifact.sha256:
            raise ApiError(
                "ARTIFACT_TRANSFER_CORRUPTED",
                "制品上传到 Guest 后哈希不一致",
                status_code=502,
                details={"expected": artifact.sha256, "remote": remote_sha},
            )

        executor = adapter_for(run.mode, connector, sandbox, recipe)
        _update_artifact_path(executor.spec, remote_path)
        seq_holder = {"seq": 0}

        def persist_step(step: StepResult) -> None:
            seq_holder["seq"] += 1
            with SessionLocal() as s2:
                current = guard_job(s2, job)
                seq = seq_holder["seq"]
                _save_step(s2, run_id, seq, step)
                if current is not None:
                    append_event(s2, current, "step_finished", redact_log(step.name),
                                 {"step_seq": seq, "exit_code": step.exit_code, "expected_exit_code": step.expected_exit_code,
                                  "run_as": step.run_as, "status": step.status})
                s2.commit()

        executor.before_step = before_step
        executor.on_step = persist_step
        executor.credentials = credentials

        def execute_step(name: str, command: str, *, timeout: int, run_as: str, credentials: dict[str, bytes]):
            seq = seq_holder["seq"] + 1
            preview = LiveDeploymentOutput()

            def publish(event_type: str, message: str, payload: dict) -> None:
                if job is not None:
                    with SessionLocal() as events:
                        current = guard_job(events, job)
                        append_event(events, current, event_type, message, {"step_seq": seq, **payload})
                        events.commit()

            def show_output(stdout: bytes, stderr: bytes, *, final: bool = False) -> None:
                update = preview.receive(stdout, stderr, final=final)
                if update:
                    publish("step_output", "", update)

            publish("step_started", redact_log(name), {"run_as": run_as, "output_hidden": bool(credentials)})
            result = connector.exec_deployment_step(
                run_id, command, timeout=timeout, checkpoint=before_step, run_as=run_as, credentials=credentials,
                on_output=show_output if job and not credentials else None,
            )
            if job and not credentials:
                show_output(b"", b"", final=True)
            return result

        if job or credentials:
            executor.run_command = execute_step

        def upload_assets() -> None:
            if not assets:
                return
            connector.exec("sudo mkdir -p /opt/vvp-assets && sudo chown $(id -u):$(id -g) /opt/vvp-assets", timeout=60)
            for local, local_sha in assets:
                before_step()
                remote_asset = f"/opt/vvp-assets/{local.name}"
                started = time.time()
                connector.upload(local, remote_asset)
                remote_sha = connector.exec(f"sha256sum {shlex.quote(remote_asset)} | awk '{{print $1}}'", timeout=300).stdout.strip()
                persist_step(
                    StepResult(
                        name=f"upload-asset-{local.name}",
                        command=f"upload {local.name} -> {remote_asset}",
                        exit_code=0 if remote_sha == local_sha else 1,
                        stdout=f"sha256={remote_sha} size={local.stat().st_size}",
                        stderr="" if remote_sha == local_sha else f"sha256 不一致 expected={local_sha}",
                        duration_seconds=time.time() - started,
                        kind="upload",
                    )
                )
                if remote_sha != local_sha:
                    raise ApiError("ASSET_TRANSFER_CORRUPTED", f"资产 {local.name} 上传后哈希不一致", status_code=502)

        upload_assets()
        before_check_count = seq_holder["seq"]
        try:
            execution = executor.run(context)
            success, error = True, ""
        except StepFailure as exc:
            execution = None
            success, error = False, str(exc)

        with SessionLocal() as session:
            run = session.get(DeploymentRun, run_id)
            assert run is not None
            if not success:
                guard_job(session, job)
                # 失败保留现场；步骤已逐条落库
                run.state = "FAILED"
                run.finished_at = utcnow()
                run.result = {
                    **(run.result or {}),
                    "error": error,
                    "failed_step": _failed_step_name(session, run_id),
                }
                session.commit()
                _record_logs(session, run, artifact)
                session.commit()
                connector.close()
                return {"state": "FAILED", "error": error}

            assert execution is not None
            # 自动检查必须由编排层统一执行：适配器只负责部署动作，检查清单在 Guest 内真实跑一遍。
            check_specs = list((recipe.spec or {}).get("checks") or [])
            before_step()
            check_results = (
                run_checks(connector, check_specs, observe_seconds=int((recipe.spec or {}).get("observe_seconds", 5)))
                if check_specs
                else []
            )
            check_run = _persist_checks(session, run, check_results)
            after = collect_key_facts(connector, collector_path)
            guard_job(session, job)
            drift = compare_drift(before, after, expected_changes)
            run.drift = drift
            run.result = {
                **(run.result or {}),
                "facts": execution.facts,
                "checks_summary": check_run.summary,
                "drift_status": drift["status"],
            }
            failed_checks = [i for i in check_run.items if i.status in {"FAIL", "ERROR"}]
            run.state = "CHECKS_FAILED" if failed_checks else "SUCCEEDED"
            run.finished_at = utcnow()
            _record_logs(session, run, artifact)
            session.commit()
            connector.close()
            return {
                "state": run.state,
                "checks": check_run.summary,
                "drift": drift["status"],
                "steps": seq_holder["seq"] - before_check_count,
            }
    finally:
        connector.close()


def mark_deployment_failed(run_id: int, error: str) -> None:
    """Job 侧异常兜底：部署运行不能停留在 RUNNING，否则前端与报告都会误判。"""
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        if run is None or run.state in {"SUCCEEDED", "CHECKS_FAILED", "FAILED", "CANCELLED"}:
            return
        if run.state == "UNKNOWN":
            return
        run.state = "UNKNOWN" if run.state == "RUNNING" else "FAILED"
        run.finished_at = utcnow()
        run.result = {**(run.result or {}), "error": error[-2000:]}
        session.commit()


def rerun_checks(run_id: int) -> dict[str, Any]:
    """对已完成部署重新执行自动检查（不重新部署）。"""
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        if run is None:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
        sandbox = session.get(Sandbox, run.sandbox_id)
        recipe = session.get(DeploymentRecipe, run.recipe_id)
        if sandbox is None or recipe is None:
            raise ApiError("INVALID_RUN", "部署运行关联对象缺失", status_code=409)
        if sandbox.state != "RUNNING":
            raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，无法检查", status_code=409)
        checks = list((recipe.spec or {}).get("checks", []))
        connector = _ssh_connector(session, sandbox)
    try:
        connector.wait_ready(timeout=60)
        results = run_checks(connector, checks, observe_seconds=int((recipe.spec or {}).get("observe_seconds", 5)))
    finally:
        connector.close()
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        assert run is not None
        check_run = _persist_checks(session, run, results)
        run.result = {**(run.result or {}), "checks_summary": check_run.summary}
        if run.state in {"SUCCEEDED", "CHECKS_FAILED"}:
            run.state = "CHECKS_FAILED" if check_run.summary["failed"] else "SUCCEEDED"
        session.commit()
        return {"check_run_id": check_run.id, "summary": check_run.summary}


def _save_step(session: Session, run_id: int, seq: int, step: StepResult) -> None:
    relative = storage.log_relative(
        _project_of_run(session, run_id), "deployment", f"{run_id}-{seq}-{step.name}"
    )
    content = f"$ {step.command}\n--- stdout ---\n{step.stdout}\n--- stderr ---\n{step.stderr}\nexit={step.exit_code}\n"
    _, sha = storage.write_text(relative, redact_log(content))
    session.add(
        DeploymentStep(
            run_id=run_id,
            seq=seq,
            name=step.name,
            kind=step.kind,
            status=step.status,
            command=redact_log(step.command)[:4000],
            exit_code=step.exit_code,
            log_path=relative,
            detail={"duration_seconds": step.duration_seconds, "log_sha256": sha,
                    "expected_exit_code": step.expected_exit_code, "run_as": step.run_as},
            started_at=utcnow(),
            finished_at=utcnow(),
        )
    )


def _project_of_run(session: Session, run_id: int) -> int:
    run = session.get(DeploymentRun, run_id)
    return run.project_id if run else 0


def _failed_step_name(session: Session, run_id: int) -> str:
    row = session.execute(
        select(DeploymentStep.name)
        .where(DeploymentStep.run_id == run_id, DeploymentStep.status == "FAILED")
        .order_by(DeploymentStep.seq.desc())
        .limit(1)
    ).first()
    return row[0] if row else ""


def _persist_checks(session: Session, run: DeploymentRun, checks: list[dict]) -> CheckRun:
    check_run = CheckRun(
        project_id=run.project_id,
        deployment_run_id=run.id,
        kind="auto",
        state="SUCCEEDED",
        started_at=utcnow(),
    )
    session.add(check_run)
    session.flush()
    passed = failed = skipped = 0
    for check in checks:
        status = check.get("status", "SKIP")
        if status == "PASS":
            passed += 1
        elif status in {"FAIL", "ERROR"}:
            failed += 1
        else:
            skipped += 1
        session.add(
            CheckItem(
                check_run_id=check_run.id,
                name=str(check.get("name", ""))[:128],
                status=status,
                expected=check.get("expected"),
                actual=redact_log(check["actual"]) if isinstance(check.get("actual"), str) else check.get("actual"),
                detail=redact_log(str(check.get("detail", "")))[:2000],
                evidence={k: v for k, v in check.items() if k not in {"name", "status", "expected", "actual", "detail"}},
            )
        )
    check_run.state = "FAILED" if failed else "SUCCEEDED"
    check_run.summary = {"passed": passed, "failed": failed, "skipped": skipped, "total": len(checks)}
    check_run.finished_at = utcnow()
    session.flush()
    return check_run


def _record_logs(session: Session, run: DeploymentRun, artifact: Artifact) -> None:
    steps = session.scalars(select(DeploymentStep).where(DeploymentStep.run_id == run.id)).all()
    for step in steps:
        if not step.log_path:
            continue
        path = storage.object_path(step.log_path)
        size = path.stat().st_size if path.is_file() else 0
        session.add(
            LogFile(
                project_id=run.project_id,
                name=f"deploy-{run.id}-step{step.seq}-{step.name}",
                path=step.log_path,
                size_bytes=size,
                sha256=(step.detail or {}).get("log_sha256", ""),
            )
        )


def _update_artifact_path(spec: dict, remote_path: str) -> None:
    spec["artifact_path"] = remote_path


def _arch_of(session: Session, sandbox: Sandbox) -> str:
    template = session.get(SandboxTemplate, sandbox.template_id) if sandbox.template_id else None
    image = session.get(OSImage, template.os_image_id) if template else None
    return image.arch if image else "x86_64"
