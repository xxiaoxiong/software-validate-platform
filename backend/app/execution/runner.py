"""部署运行编排（P5-02/P5-06/P5-07）。"""
from __future__ import annotations

import datetime as dt
import hashlib
import posixpath
import shlex
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.execution.adapters import StepFailure, StepResult, adapter_for, ensure_diagnostic_scope, ensure_offline_network
from app.execution.checks import collect_key_facts, compare_drift, run_checks
from app.execution.live_output import LiveDeploymentOutput, redact_log
from app.execution.recipe_inputs import resolve_recipe_assets, resolve_recipe_credentials
from app.jobs.queue import append_event
from app.models import (
    Artifact,
    CheckItem,
    DeliveryBundle,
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
    StageOperation,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.sandbox.service import _collector_binary, _ssh_connector, collect_guest_facts, verify_environment_config
from app.storage.local import safe_filename, storage


def verify_artifact_integrity(artifact: Artifact, progress: Callable[[int, int], None]) -> str:
    path = storage.object_path(artifact.storage_path)
    if not path.is_file():
        raise ApiError("ARTIFACT_MISSING", "制品文件缺失，无法部署", status_code=409)
    digest = hashlib.sha256()
    measured = 0
    size = path.stat().st_size
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
            measured += len(block)
            progress(measured, size)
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


class DeploymentTrace:
    def __init__(self, run_id: int, job: Job | None) -> None:
        self.run_id = run_id
        self.job = job
        self.sequence = 0
        self.next_progress = 0.0

    def publish(self, kind: str, message: str, data: dict) -> None:
        if self.job is not None:
            with SessionLocal() as session:
                current = guard_job(session, self.job)
                append_event(session, current, kind, redact_log(message), {"step_seq": self.sequence + 1, **data})
                session.commit()

    def start(self, name: str, kind: str = "shell", *, run_as: str = "guest", output_hidden: bool = False,
              unit: str | None = None) -> None:
        self.next_progress = 0.0
        self.publish("step_started", name, {"kind": kind, "run_as": run_as, "output_hidden": output_hidden, "unit": unit})

    def progress(self, measured: int, total: int) -> None:
        now = time.monotonic()
        if now >= self.next_progress or measured == total:
            self.next_progress = now + 1
            self.publish("step_progress", "", {"bytes_processed": measured, "total_bytes": total})

    def finish(self, step: StepResult) -> None:
        sequence = self.sequence + 1
        with SessionLocal() as session:
            current = guard_job(session, self.job)
            _save_step(session, self.run_id, sequence, step)
            if current is not None:
                append_event(session, current, "step_finished", redact_log(step.name),
                             {"step_seq": sequence, "exit_code": step.exit_code, "expected_exit_code": step.expected_exit_code,
                              "run_as": step.run_as, "status": step.status})
            session.commit()
        self.sequence = sequence

    @contextmanager
    def phase(self, name: str, command: str, kind: str) -> Iterator[StepResult]:
        self.start(name, kind)
        started = time.monotonic()
        result = StepResult(name, command, None, "", "", 0.0, kind=kind)
        try:
            yield result
        except Exception as failure:
            if getattr(failure, "error_code", "") not in {"FENCED", "CANCELLED", "TIMED_OUT"}:
                result.exit_code = 1
                result.stderr = f"{failure.error_code} · {failure.message}" if isinstance(failure, ApiError) else type(failure).__name__
                result.duration_seconds = time.monotonic() - started
                self.finish(result)
            raise
        else:
            if result.exit_code is None:
                result.exit_code = 0
            result.duration_seconds = time.monotonic() - started
            self.finish(result)


def execute_deployment(run_id: int, job: Job | None = None) -> dict[str, Any]:
    from app.compatibility.engine import run_compatibility

    def before_step():
        with SessionLocal() as control:
            guard_job(control, job)

    trace = DeploymentTrace(run_id, job)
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
        ensure_diagnostic_scope(sandbox, diagnostic_mode)
        if run.state != "QUEUED":
            raise ApiError("REPLAY_DENIED", "部署已经开始或结束，禁止重放", status_code=409)
        assets = resolve_recipe_assets(recipe.spec or {})
        credentials = resolve_recipe_credentials(run.project_id, recipe.spec or {})
        bundle_files: list[dict[str, Any]] = []
        if run.bundle_id:
            from app.workbench.bundles import bundle_artifacts, compute_manifest

            bundle = session.get(DeliveryBundle, run.bundle_id)
            if bundle is None or bundle.project_id != run.project_id or bundle.state != "published":
                raise ApiError("BUNDLE_INVALID", "部署绑定的交付包不存在或未发布", status_code=409)
            computed = compute_manifest(bundle.files or [])
            if not computed or computed != bundle.manifest_sha256 or computed != run.bundle_manifest_sha256:
                raise ApiError("BUNDLE_MANIFEST_MISMATCH", "交付包清单摘要与绑定时不一致，拒绝部署", status_code=409)
            for bundle_artifact, item in bundle_artifacts(session, bundle):
                if not bundle_artifact.sha256 or not bundle_artifact.storage_path:
                    raise ApiError("BUNDLE_ARTIFACT_MISSING", f"交付文件 {item.get('logical_path')} 缺少摘要或存储", status_code=409)
                bundle_files.append({
                    "artifact_id": bundle_artifact.id, "logical_path": item["logical_path"],
                    "storage_path": bundle_artifact.storage_path, "sha256": bundle_artifact.sha256,
                    "size_bytes": int(bundle_artifact.size_bytes or 0), "kind": bundle_artifact.kind,
                    "role": item.get("role") or "", "name": bundle_artifact.name,
                })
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
        with trace.phase("verify-artifact", "校验平台制品 SHA-256", "verify") as verification:
            digest = verify_artifact_integrity(artifact, trace.progress)
            verification.stdout = f"sha256={digest}"
        guard_job(session, job)
        run.artifact_sha256 = digest
        run.state = "RUNNING"
        run.started_at = utcnow()
        collector_path = "/tmp/vvp-collector-collect"
        connector = _ssh_connector(session, sandbox)
        local_collector = _collector_binary(_arch_of(session, sandbox))
        context = {"artifact": artifact, "bundle_files": []}
        expected_changes = list((recipe.spec or {}).get("expected_environment_changes", []))
        session.commit()

    execution_started = False
    try:
        before_step()
        connector.wait_ready(timeout=120)
        # 上传采集器用于部署前后事实比对
        before_step()
        connector.upload(local_collector, collector_path)
        before = collect_key_facts(connector, collector_path)
        remote_dir = "/opt/vvp-artifacts"
        remote_path = f"{remote_dir}/{safe_filename(artifact.name)}"
        from app.workbench.planning import check_guest_free_space

        transfer_required = (
            sum(int(entry.get("size_bytes") or 0) for entry in bundle_files)
            if bundle_files
            else int(artifact.size_bytes or 0)
        )
        check_guest_free_space(connector, transfer_required, path="/opt/vvp-app" if bundle_files else remote_dir)
        if bundle_files:
            bundle_root = "/opt/vvp-app"
            directories = sorted({posixpath.dirname(f"{bundle_root}/{entry['logical_path']}") or bundle_root for entry in bundle_files})
            setup = connector.exec(
                "sudo mkdir -p " + " ".join(shlex.quote(path) for path in directories)
                + f" && sudo chown -R $(id -u):$(id -g) {shlex.quote(bundle_root)}", timeout=120)
            if setup.exit_code != 0:
                raise ApiError("BUNDLE_TRANSFER_FAILED", "Guest 交付目录准备失败", status_code=502)
            for entry in bundle_files:
                target_path = f"{bundle_root}/{entry['logical_path']}"
                with trace.phase(f"transfer-{entry['logical_path']}", f"SFTP {entry['logical_path']} → {target_path}", "upload") as transfer:
                    local_path = storage.object_path(entry["storage_path"])
                    if not local_path.is_file():
                        raise ApiError("ARTIFACT_MISSING", f"交付文件 {entry['logical_path']} 存储缺失", status_code=409)
                    hashing = hashlib.sha256()
                    measured = 0
                    expected_size = entry["size_bytes"] or local_path.stat().st_size
                    next_checkpoint = 0.0
                    with local_path.open("rb") as local:
                        for block in iter(lambda: local.read(1024 * 1024), b""):
                            if time.monotonic() >= next_checkpoint:
                                before_step()
                                next_checkpoint = time.monotonic() + 1
                            hashing.update(block)
                            measured += len(block)
                            trace.progress(measured, expected_size)
                    local_digest = hashing.hexdigest()
                    if entry["sha256"] and local_digest != entry["sha256"]:
                        raise ApiError("ARTIFACT_CORRUPTED", f"交付文件 {entry['logical_path']} 摘要与清单不一致，拒绝传输", status_code=409)
                    if measured != expected_size:
                        raise ApiError("ARTIFACT_CORRUPTED", f"交付文件 {entry['logical_path']} 长度与清单不一致", status_code=409)
                    mode = 0o755 if entry.get("role") == "script" or entry["logical_path"].lower().endswith(".sh") else 0o644
                    try:
                        with local_path.open("rb") as source:
                            remote_sha = connector.publish_file(source, target_path, measured, local_digest, overwrite=True,
                                                                mode=mode, checkpoint=before_step, on_progress=trace.progress)
                    except ApiError as failure:
                        if failure.error_code != "GUEST_TRANSFER_MISMATCH":
                            raise
                        raise ApiError("ARTIFACT_TRANSFER_CORRUPTED", f"交付文件 {entry['logical_path']} 上传到 Guest 后校验失败",
                                       status_code=502, details=failure.details) from failure
                    transfer.stdout = f"sha256={remote_sha} size={measured} path={target_path}"
            context["bundle_files"] = [{
                "logical_path": entry["logical_path"], "remote_path": f"{bundle_root}/{entry['logical_path']}",
                "kind": entry["kind"], "role": entry.get("role", ""), "artifact_id": entry["artifact_id"],
            } for entry in bundle_files]
        else:
            with trace.phase("transfer-artifact", f"SFTP {safe_filename(artifact.name)} → {remote_path}", "upload") as transfer:
                setup = connector.exec(f"sudo mkdir -p {remote_dir} && sudo chown $(id -u):$(id -g) {remote_dir}", timeout=60)
                if setup.exit_code != 0:
                    raise ApiError("ARTIFACT_TRANSFER_FAILED", "Guest 制品目录准备失败", status_code=502)
                size = artifact.size_bytes or storage.object_path(artifact.storage_path).stat().st_size
                try:
                    with storage.stream_read(artifact.storage_path) as source:
                        remote_sha = connector.publish_file(source, remote_path, size, digest, overwrite=True, mode=0o755,
                                                            checkpoint=before_step, on_progress=trace.progress)
                except ApiError as failure:
                    if failure.error_code != "GUEST_TRANSFER_MISMATCH":
                        raise
                    raise ApiError("ARTIFACT_TRANSFER_CORRUPTED", "制品上传到 Guest 后校验失败", status_code=502, details=failure.details) from failure
                transfer.stdout = f"sha256={remote_sha} size={size}"

        executor = adapter_for(run.mode, connector, sandbox, recipe)
        if not bundle_files:
            _update_artifact_path(executor.spec, remote_path)
        executor.before_step = before_step
        executor.on_step = trace.finish
        executor.credentials = credentials

        def execute_step(name: str, command: str, *, timeout: int, run_as: str, credentials: dict[str, bytes]):
            preview = LiveDeploymentOutput()

            def show_output(stdout: bytes, stderr: bytes, *, final: bool = False) -> None:
                update = preview.receive(stdout, stderr, final=final)
                if update:
                    trace.publish("step_output", "", update)

            try:
                result = connector.exec_deployment_step(
                    run_id, command, timeout=timeout, checkpoint=before_step, run_as=run_as, credentials=credentials,
                    on_unit=lambda unit: trace.start(name, run_as=run_as, output_hidden=bool(credentials), unit=unit),
                    on_output=show_output if job and not credentials else None,
                )
            except ApiError as failure:
                details = failure.details or {}
                if (failure.error_code == "DEPLOYMENT_RECOVERY_REQUIRED" and details.get("cause") == "TimeoutError"
                        and details.get("unit_stopped")):
                    # 步骤超时且已停止并复核执行单元：记录为明确的超时失败步骤（exit 124），保留现场与日志，
                    # 让用户看到具体步骤与修复建议；其余不确定副作用的恢复错误仍按 RECOVERY_REQUIRED 处理。
                    from app.sandbox.guest import CommandResult

                    message = f"执行超时：超过 {timeout}s，已停止并复核执行单元（{details.get('unit', '')}），请核对部分安装副作用"
                    result = CommandResult(exit_code=124, stdout="", stderr=message + "\n", duration_seconds=float(timeout))
                    if job and not credentials:
                        show_output(b"", (message + "\n").encode(), final=True)
                else:
                    raise
            if job and not credentials:
                show_output(b"", b"", final=True)
            return result

        if job or credentials:
            executor.run_command = execute_step

        def upload_assets() -> None:
            if not assets:
                return
            setup = connector.exec("sudo mkdir -p /opt/vvp-assets && sudo chown $(id -u):$(id -g) /opt/vvp-assets", timeout=60)
            if setup.exit_code != 0:
                raise ApiError("ASSET_TRANSFER_FAILED", "Guest 离线依赖目录准备失败", status_code=502)
            for local, local_sha in assets:
                remote_asset = f"/opt/vvp-assets/{local.name}"
                with trace.phase(f"upload-asset-{local.name}", f"SFTP {local.name} → {remote_asset}", "upload") as transfer:
                    size = local.stat().st_size
                    try:
                        with local.open("rb") as source:
                            remote_sha = connector.publish_file(source, remote_asset, size, local_sha, overwrite=True, mode=0o755,
                                                                checkpoint=before_step, on_progress=trace.progress)
                    except ApiError as failure:
                        if failure.error_code != "GUEST_TRANSFER_MISMATCH":
                            raise
                        raise ApiError("ASSET_TRANSFER_CORRUPTED", f"资产 {local.name} 上传后校验失败", status_code=502,
                                       details=failure.details) from failure
                    transfer.stdout = f"sha256={remote_sha} size={size}"

        upload_assets()
        before_check_count = trace.sequence
        execution_started = True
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
            installation_steps = trace.sequence - before_check_count
            # 自动检查必须由编排层统一执行：适配器只负责部署动作，检查清单在 Guest 内真实跑一遍。
            check_specs = list((recipe.spec or {}).get("checks") or [])
            checks_started = utcnow()
            check_results = []
            if check_specs:
                def publish_check(name: str, status: str) -> None:
                    trace.publish("step_output", "", {"stdout": f"{redact_log(name)[:128]} · {status}\n"})

                with trace.phase("automatic-checks", "运行配方登记的 Guest 自动检查", "check") as checking:
                    check_results = run_checks(
                        connector, check_specs, observe_seconds=int((recipe.spec or {}).get("observe_seconds", 5)),
                        ready_timeout_seconds=int((recipe.spec or {}).get("ready_timeout_seconds", 0)),
                        check_interval_seconds=float((recipe.spec or {}).get("check_interval_seconds", 2)),
                        checkpoint=before_step, on_result=publish_check)
                    checking.exit_code = int(any(check["status"] in {"FAIL", "ERROR", "UNKNOWN"} for check in check_results))
                    checking.stdout = "\n".join(f"{check['name']} · {check['status']}" for check in check_results)
            before_step()
            check_run = _persist_checks(session, run, check_results, checks_started, generation=run.check_generation or 1)
            after = collect_key_facts(connector, collector_path)
            guard_job(session, job)
            drift = compare_drift(before, after, expected_changes)
            run.drift = drift
            run.result = {
                **(run.result or {}),
                "facts": execution.facts,
                "checks_summary": check_run.summary,
                "last_check_run_id": check_run.id,
                "check_generation": run.check_generation or 1,
                "entry_config_revision": run.entry_config_revision or 1,
                "drift_status": drift["status"],
            }
            run.state = "CHECKS_FAILED" if check_run.summary["failed"] else "SUCCEEDED"
            run.finished_at = utcnow()
            from app.execution.recheck import compute_evidence_fingerprint

            run.evidence_fingerprint = compute_evidence_fingerprint(session, run, check_run)
            _record_logs(session, run, artifact)
            session.commit()
            connector.close()
            return {
                "state": run.state,
                "checks": check_run.summary,
                "drift": drift["status"],
                "steps": installation_steps,
            }
    except ApiError as exc:
        if not execution_started:
            # 失败/取消发生在交付传输/前置阶段（安装尚未开始）：未完成暂存文件由 publish_file finally 清理，
            # 明确落 CANCELLED/FAILED 终态，避免停在 RUNNING/UNKNOWN 误导为仍在执行。
            with SessionLocal() as session:
                run = session.get(DeploymentRun, run_id, with_for_update=True)
                if run is not None and run.state == "RUNNING":
                    run.state = "CANCELLED" if exc.error_code == "CANCELLED" else "FAILED"
                    run.finished_at = utcnow()
                    detail = ("用户取消，已停止传输并清理未完成暂存文件" if exc.error_code == "CANCELLED"
                              else f"{exc.error_code} · {exc.message}")
                    run.result = {**(run.result or {}), "error": detail, "failed_step": _failed_step_name(session, run_id)}
                    session.commit()
        raise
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
        if failed_step := _failed_step_name(session, run_id):
            run.result = {**run.result, "failed_step": failed_step}
        session.commit()


def rerun_checks(run_id: int, job: Job | None = None) -> dict[str, Any]:
    """对已完成部署重新执行自动检查（不重新部署），按目标代次同步 StageOperation。"""
    from app.execution.recheck import compute_evidence_fingerprint, sync_check_stage_for_run

    payload_dict = dict(job.payload or {}) if job is not None else {}
    actor_id = job.created_by if job is not None else None
    with SessionLocal() as session:
        guard_job(session, job)
        run = session.get(DeploymentRun, run_id)
        if run is None:
            raise ApiError("NOT_FOUND", "部署运行不存在", status_code=404)
        sandbox = session.get(Sandbox, run.sandbox_id)
        recipe = session.get(DeploymentRecipe, run.recipe_id)
        if sandbox is None or recipe is None:
            raise ApiError("INVALID_RUN", "部署运行关联对象缺失", status_code=409)
        if sandbox.state != "RUNNING":
            raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，无法检查", status_code=409)
        recipe_spec = dict(recipe.spec or {})
        target_generation = int(payload_dict.get("generation") or run.check_generation or 1)
        if actor_id is None:
            actor_id = run.created_by
        attempts = list(session.scalars(
            select(ValidationAttempt)
            .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
            .where(ValidationAttempt.deployment_run_id == run.id, ValidationTask.project_id == run.project_id)
        ).all())
        for attempt in attempts:
            row = session.scalar(select(StageOperation).where(
                StageOperation.attempt_id == attempt.id, StageOperation.stage == "checks"
            ))
            if row is not None and row.state != "RUNNING":
                row.state = "RUNNING"
                row.finished_at = None
                row.started_at = utcnow()
                row.error = {}
                row.recovery_hint = "正在执行新代次自动检查复检"
                row.counters = {**(row.counters or {}), "generation": target_generation, "recheck": True}
                if job is not None:
                    row.job_id = job.id
                row.revision = (row.revision or 1) + 1
                attempt.state_revision = (attempt.state_revision or 1) + 1
                attempt.last_transition_at = utcnow()
        checks = list(recipe_spec.get("checks", []))
        connector = _ssh_connector(session, sandbox)
        session.commit()

    def checkpoint() -> None:
        if job is not None:
            with SessionLocal() as session:
                guard_job(session, job)

    checks_started = utcnow()
    try:
        connector.wait_ready(timeout=60)
        results = run_checks(
            connector, checks, observe_seconds=int(recipe_spec.get("observe_seconds", 5)),
            ready_timeout_seconds=int(recipe_spec.get("ready_timeout_seconds", 0)),
            check_interval_seconds=float(recipe_spec.get("check_interval_seconds", 2)),
            checkpoint=checkpoint)
    finally:
        connector.close()
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id, with_for_update=True)
        assert run is not None
        guard_job(session, job)
        check_run = _persist_checks(session, run, results, checks_started, generation=target_generation)
        if target_generation != (run.check_generation or 1):
            existing_result = dict(run.result or {})
            superseded = list(existing_result.get("superseded_check_runs") or [])
            if check_run.id not in superseded:
                superseded.append(check_run.id)
            run.result = {
                **existing_result,
                "superseded_check_runs": superseded,
                "superseded_check_run_ids": list(superseded),
            }
            session.commit()
            return {"check_run_id": check_run.id, "summary": check_run.summary, "superseded": True, "generation": target_generation}
        run.result = {
            **(run.result or {}),
            "checks_summary": check_run.summary,
            "last_check_run_id": check_run.id,
            "check_generation": target_generation,
            "entry_config_revision": run.entry_config_revision or 1,
        }
        if run.state in {"SUCCEEDED", "CHECKS_FAILED"}:
            run.state = "CHECKS_FAILED" if check_run.summary["failed"] else "SUCCEEDED"
        run.evidence_fingerprint = compute_evidence_fingerprint(session, run, check_run)
        actor_user = session.get(User, actor_id) if actor_id else None
        sync_check_stage_for_run(session, run, check_run, target_generation, actor=actor_user)
        record_audit(
            session,
            action="checks.rerun",
            user=actor_user,
            project_id=run.project_id,
            object_type="deployment_run",
            object_id=run.id,
            detail={"generation": target_generation, "check_run_id": check_run.id, "summary": check_run.summary},
        )
        session.commit()
        return {"check_run_id": check_run.id, "summary": check_run.summary, "generation": target_generation}


def _bounded_step_name(name: str, limit: int = 128) -> str:
    """部署步骤名称需落入 deployment_steps.name(128)，过长时保留首尾并截断中间部分。"""
    text = (name or "step").strip() or "step"
    if len(text) <= limit:
        return text
    tail = min(48, limit // 2)
    head = limit - tail - 1
    return text[:head] + "…" + text[-tail:]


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
            name=_bounded_step_name(step.name),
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


def _persist_checks(
    session: Session, run: DeploymentRun, checks: list[dict], started_at: dt.datetime, *, generation: int | None = None
) -> CheckRun:
    gen = int(generation if generation is not None else (getattr(run, "check_generation", 1) or 1))
    check_run = CheckRun(
        project_id=run.project_id,
        deployment_run_id=run.id,
        kind="auto",
        generation=gen,
        state="SUCCEEDED",
        started_at=started_at,
    )
    session.add(check_run)
    session.flush()
    passed = failed = skipped = unknown = 0
    for check in checks:
        status = check.get("status", "SKIP")
        if status == "PASS":
            passed += 1
        elif status in {"FAIL", "ERROR"}:
            failed += 1
        elif status == "SKIP":
            skipped += 1
        else:
            unknown += 1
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
    check_run.state = "FAILED" if failed else "UNKNOWN" if unknown else "SUCCEEDED"
    check_run.summary = {"passed": passed, "failed": failed, "skipped": skipped, "unknown": unknown, "total": len(checks)}
    check_run.finished_at = utcnow()
    session.flush()
    return check_run


def _record_logs(session: Session, run: DeploymentRun, artifact: Artifact) -> None:
    session.execute(select(DeploymentRun.id).where(DeploymentRun.id == run.id).with_for_update())
    session.flush()
    steps = session.scalars(select(DeploymentStep).where(DeploymentStep.run_id == run.id)).all()
    attempt = session.scalar(
        select(ValidationAttempt)
        .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
        .where(ValidationAttempt.deployment_run_id == run.id, ValidationTask.project_id == run.project_id)
        .order_by(ValidationAttempt.id)
        .limit(1)
    )
    protected = bool(run.signoff_state == "SIGNED" and run.acceptance_signed_at is not None)
    paths = sorted({s.log_path for s in steps if s.log_path})
    by_path = {
        row.path: row
        for row in (session.scalars(select(LogFile).where(LogFile.path.in_(paths)).order_by(LogFile.id)).all() if paths else [])
    }
    for step in steps:
        if not step.log_path:
            continue
        path = storage.object_path(step.log_path)
        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        existing = by_path.get(step.log_path)
        values = {
            "project_id": run.project_id,
            "job_id": run.job_id,
            "sandbox_id": run.sandbox_id,
            "task_id": attempt.task_id if attempt else None,
            "attempt_id": attempt.id if attempt else None,
            "deployment_run_id": run.id,
            "kind": "deployment",
            "source": "guest",
            "size_bytes": size,
            "byte_end": size,
            "sha256": (step.detail or {}).get("log_sha256", "") if exists else "",
            "started_at": step.started_at,
            "ended_at": step.finished_at,
            "retention_class": "evidence",
            "state": "AVAILABLE" if exists else "MISSING",
        }
        if existing is not None:
            for key, value in values.items():
                setattr(existing, key, value)
            existing.protected = bool(existing.protected or protected)
            continue
        row = LogFile(
            **values,
            name=f"deploy-{run.id}-step{step.seq}-{step.name}",
            path=step.log_path,
            protected=protected,
        )
        session.add(row)
        by_path[step.log_path] = row
    session.flush()


def _update_artifact_path(spec: dict, remote_path: str) -> None:
    spec["artifact_path"] = remote_path


def _arch_of(session: Session, sandbox: Sandbox) -> str:
    template = session.get(SandboxTemplate, sandbox.template_id) if sandbox.template_id else None
    image = session.get(OSImage, template.os_image_id) if template else None
    return image.arch if image else "x86_64"
