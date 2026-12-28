"""手工安装/探索会话：记录真实操作线索、复检、生成可重放配方草稿。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.errors import ApiError
from app.execution.checks import CHECK_TYPES
from app.models import (
    ApplicationEndpoint,
    DeploymentRecipe,
    ManualInstallationSession,
    Sandbox,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)

MAX_STEPS = 100


def session_to_dict(row: ManualInstallationSession) -> dict[str, Any]:
    return {
        "id": row.id, "project_id": row.project_id, "attempt_id": row.attempt_id, "sandbox_id": row.sandbox_id,
        "operator": row.operator_name or str(row.operator_id), "environment_fingerprint": row.environment_fingerprint,
        "state": row.state, "steps": row.steps or [], "notes": row.notes, "conclusion": row.conclusion or {},
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def ensure_manual_session(session: Session, *, project_id: int, attempt: ValidationAttempt, sandbox: Sandbox, user: User) -> ManualInstallationSession:
    existing = session.scalar(select(ManualInstallationSession).where(
        ManualInstallationSession.attempt_id == attempt.id,
        ManualInstallationSession.state.in_(("ACTIVE", "VERIFIED", "CHECK_FAILED", "CLOSED")),
    ).order_by(ManualInstallationSession.id.desc()).limit(1))
    if existing is not None:
        return existing
    fingerprint = f"guest-snapshot:{((sandbox.detail or {}).get('guest_snapshot_id'))}|os:{sandbox.os_description}|backend:{sandbox.backend}"
    row = ManualInstallationSession(
        project_id=project_id, attempt_id=attempt.id, sandbox_id=sandbox.id, operator_id=user.id,
        operator_name=user.username, environment_fingerprint=fingerprint[:160], state="ACTIVE",
        steps=[], notes="", conclusion={}, started_at=utcnow(),
    )
    session.add(row)
    session.flush()
    record_audit(session, action="manual.session_start", user=user, project_id=project_id,
                 object_type="manual_session", object_id=row.id,
                 detail={"attempt_id": attempt.id, "sandbox_id": sandbox.id, "fingerprint": row.environment_fingerprint})
    return row


def clean_steps(raw: list[Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > MAX_STEPS:
        raise ApiError("INVALID_STEPS", f"步骤记录必须是最多 {MAX_STEPS} 项的数组", status_code=422)
    result = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ApiError("INVALID_STEPS", f"步骤 [{index}] 需要对象", status_code=422)
        name = str(item.get("name") or "").strip()[:160]
        command = str(item.get("command") or "").strip()[:4000]
        if not name and not command:
            raise ApiError("INVALID_STEPS", f"步骤 [{index}] 需要名称或命令", status_code=422)
        result.append({
            "seq": index + 1, "name": name or f"步骤 {index + 1}", "command": command,
            "note": str(item.get("note") or "")[:1000], "at": str(item.get("at") or "")[:64],
            "result": str(item.get("result") or "")[:300],
        })
    return result


def update_manual_session(session: Session, row: ManualInstallationSession, *, steps: list | None, notes: str | None, user: User) -> ManualInstallationSession:
    if row.state == "CONVERTED":
        raise ApiError("SESSION_CONVERTED", "该手工会话已转为配方，不能再修改记录", status_code=409)
    if steps is not None:
        row.steps = clean_steps(steps)
    if notes is not None:
        row.notes = notes[:4000]
    row.updated_at = utcnow()
    session.flush()
    return row


def verify_manual_session(session: Session, row: ManualInstallationSession, user: User) -> dict[str, Any]:
    """“安装完成，检查当前应用”：真实复采 + 端点探测 + 监听发现，结果仅作诊断/探索记录。"""
    from app.sandbox.service import collect_guest_facts
    from app.workbench.endpoints import issue_access, probe_endpoint, suggest_endpoints

    sandbox = session.get(Sandbox, row.sandbox_id)
    if sandbox is None or sandbox.project_id != row.project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    if sandbox.state != "RUNNING":
        row.state = "CHECK_FAILED"
        row.conclusion = {"checked_at": utcnow().isoformat(), "error": f"沙箱状态 {sandbox.state}，无法复检"}
        row.ended_at = utcnow()
        session.commit()
        return session_to_dict(row)
    endpoints = list(session.scalars(select(ApplicationEndpoint).where(
        ApplicationEndpoint.attempt_id == row.attempt_id, ApplicationEndpoint.sandbox_id == sandbox.id).order_by(ApplicationEndpoint.id)))
    endpoint_results = []
    for endpoint in endpoints:
        detail = probe_endpoint(session, endpoint)
        access_ready = False
        access_error = ""
        if endpoint.probe_status == "REACHABLE":
            try:
                issue_access(session, endpoint, user)
                access_ready = True
            except Exception as exc:
                access_error = str(getattr(exc, "message", exc))[:300]
        endpoint_results.append({
            "endpoint_id": endpoint.id, "name": endpoint.name, "port": endpoint.port,
            "probe_status": endpoint.probe_status, "layers": detail.get("layers", []),
            "next_step": detail.get("next_step", ""), "access_ready": access_ready, "access_error": access_error,
        })
    try:
        listening = suggest_endpoints(session, sandbox)
        discover_error = ""
    except ApiError as exc:
        listening, discover_error = [], exc.message
    snapshot_id = None
    collect_error = ""
    try:
        measured = collect_guest_facts(sandbox.id)
        snapshot_id = measured.get("snapshot_id")
    except Exception as exc:  # 复采失败必须如实记录，不伪造成功
        collect_error = f"{type(exc).__name__}: {exc}"[:500]
    sandbox = session.get(Sandbox, row.sandbox_id, populate_existing=True)
    attempt = session.get(ValidationAttempt, row.attempt_id) if row.attempt_id else None
    task = session.get(ValidationTask, attempt.task_id) if attempt and attempt.task_id else None
    ep_stage_state = "SUCCEEDED"
    if attempt is not None and task is not None:
        from app.workbench.endpoints import sync_endpoints_stage

        ep_stage_state = sync_endpoints_stage(session, attempt, task, user)
    reachable = ep_stage_state == "SUCCEEDED"
    ok = sandbox.state == "RUNNING" and reachable and not collect_error
    row.state = "VERIFIED" if ok else "CHECK_FAILED"
    row.conclusion = {
        "checked_at": utcnow().isoformat(), "sandbox_id": sandbox.id, "sandbox_state": sandbox.state,
        "repro_status": sandbox.repro_status, "guest_snapshot_id": snapshot_id,
        "endpoints": endpoint_results, "listening_ports": listening,
        "collect_error": collect_error, "discover_error": discover_error,
        "checked_by": user.username,
        "exploratory": True,
        "endpoints_stage": ep_stage_state,
        "scope_note": "手工安装结果仅作为探索/诊断记录；正式签验需经人工审阅后在干净 Guest 自动重放配方",
    }
    row.ended_at = utcnow()
    if attempt is not None and task is not None:
        from app.models import StageOperation
        from app.workbench.state_contract import refresh_attempt_aggregate, transition_stage_row

        if attempt.revision == task.revision:
            checks_st = session.scalar(select(StageOperation).where(
                StageOperation.attempt_id == attempt.id, StageOperation.stage == "checks").with_for_update())
            if checks_st is not None and checks_st.state != "CANCELLED":
                transition_stage_row(
                    session, checks_st, "SUCCEEDED" if ok else "FAILED", allow_recheck=True,
                    progress=100,
                    counters={"manual_session_id": row.id, "manual_state": row.state},
                    error={} if ok else {"error_code": "MANUAL_CHECK_FAILED", "message": "手工探索复检存在未通过项"},
                    hint="手工探索复检通过（仅探索记录，正式结论需转配方在干净 Guest 重放）" if ok else "查看复检分层结论并修复应用后重新复检",
                    task_id=task.id,
                )
            deploy_st = session.scalar(select(StageOperation).where(
                StageOperation.attempt_id == attempt.id, StageOperation.stage == "deploy").with_for_update())
            if ok and deploy_st is not None and deploy_st.state in {"WAITING_MANUAL", "PENDING", "RUNNING", "FAILED"}:
                transition_stage_row(
                    session, deploy_st, "SUCCEEDED", progress=100,
                    counters={"manual_session_id": row.id, "manual_exploratory": True},
                    error={}, task_id=task.id,
                    hint="手工探索安装与复检完成；需转为配方并在干净 Guest 重放后才能形成正式签验结论",
                )
            refresh_attempt_aggregate(session, attempt, force_bump=True)
    record_audit(session, action="manual.session_verify", user=user, project_id=row.project_id,
                 object_type="manual_session", object_id=row.id, detail={"state": row.state, "snapshot_id": snapshot_id})
    session.commit()
    return session_to_dict(row)


def convert_manual_to_recipe(session: Session, row: ManualInstallationSession, user: User, payload: dict[str, Any]) -> DeploymentRecipe:
    if row.state == "CONVERTED":
        existing_id = (row.conclusion or {}).get("recipe_id")
        existing = session.get(DeploymentRecipe, existing_id) if existing_id else None
        if existing is not None:
            return existing
    attempt = session.get(ValidationAttempt, row.attempt_id) if row.attempt_id else None
    if attempt is None:
        raise ApiError("NO_ATTEMPT", "手工会话未绑定验证尝试", status_code=409)
    version_id = (attempt.binding or {}).get("product_version_id")
    if not version_id:
        raise ApiError("NO_VERSION", "验证尝试未绑定产品版本", status_code=409)
    raw_steps = payload.get("steps") if payload.get("steps") is not None else (row.steps or [])
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ApiError("STEPS_REQUIRED", "需要至少一条可重放步骤", status_code=422)
    steps = []
    for index, item in enumerate(raw_steps):
        if not isinstance(item, dict) or not str(item.get("command") or "").strip():
            raise ApiError("STEPS_REQUIRED", f"步骤 [{index}] 缺少可执行命令", status_code=422)
        run_as = str(item.get("run_as") or "guest")
        if run_as not in {"guest", "root"}:
            raise ApiError("INVALID_RECIPE", f"步骤 [{index}] 执行身份无效", status_code=422)
        timeout = item.get("timeout_seconds", 600)
        if type(timeout) is not int or not 1 <= timeout <= 7200:
            raise ApiError("INVALID_RECIPE", f"步骤 [{index}] 超时无效", status_code=422)
        expected = item.get("expected_exit_code", 0)
        if type(expected) is not int or not 0 <= expected <= 255:
            raise ApiError("INVALID_RECIPE", f"步骤 [{index}] 预期退出码无效", status_code=422)
        steps.append({
            "name": str(item.get("name") or f"手工步骤 {index + 1}").strip()[:128],
            "command": str(item["command"]).strip()[:8000], "timeout_seconds": timeout, "run_as": run_as,
            "expected_exit_code": expected, "required": bool(item.get("required", True)),
        })
    checks = payload.get("checks") or []
    if not isinstance(checks, list) or any(not isinstance(c, dict) or c.get("type") not in CHECK_TYPES for c in checks):
        raise ApiError("INVALID_RECIPE", "检查项必须是受支持类型的数组", status_code=422)
    service = str(payload.get("service") or "").strip()[:120]
    if service:
        checks = [*checks, {"name": f"系统服务 {service}", "type": "systemd", "service": service, "required": True}]
    latest = session.scalar(select(DeploymentRecipe.version).where(
        DeploymentRecipe.product_version_id == version_id).order_by(DeploymentRecipe.version.desc()).limit(1))
    spec = {
        "install_strategy": "commands", "offline_only": True, "bundle_layout": True,
        "remote_dir": "/opt/vvp-app", "variables": payload.get("variables") or {},
        "steps": steps, "checks": checks, "settle_seconds": 5, "observe_seconds": 5,
        "ready_timeout_seconds": 60, "check_interval_seconds": 2,
    }
    from app.workbench.planning import validate_generated_spec

    validate_generated_spec("native", spec)
    recipe = DeploymentRecipe(
        project_id=row.project_id, product_version_id=version_id,
        name=str(payload.get("name") or f"手工探索整理配方 #{row.id}")[:160], mode="native",
        version=int(latest or 0) + 1, state="draft", spec=spec, created_by=user.id,
    )
    session.add(recipe)
    session.flush()
    row.state = "CONVERTED"
    row.conclusion = {**(row.conclusion or {}), "recipe_id": recipe.id, "converted_at": utcnow().isoformat()}
    record_audit(session, action="manual.session_convert", user=user, project_id=row.project_id,
                 object_type="manual_session", object_id=row.id, detail={"recipe_id": recipe.id})
    session.commit()
    return recipe
