"""统一状态契约 v1（A03/A05/A06/A09）：阶段迁移表、失败分类、端点聚合与任务状态唯一聚合器。

本模块为纯事实聚合层：不反向依赖 orchestrator / endpoints / actions / access_session，
保证导入图无环（ADR-0001、CG 治理门禁）。
"""
from __future__ import annotations

import datetime as dt
from contextlib import nullcontext
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.diagnostics.emit import emit_event
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint,
    DeploymentRun,
    DiagnosticEvent,
    Job,
    ManualInstallationSession,
    Report,
    Sandbox,
    StageOperation,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)

STAGE_ORDER = ["precheck", "plan", "sandbox", "repro", "deploy", "checks", "endpoints"]

STAGE_TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"RUNNING", "SKIPPED", "BLOCKED", "CANCELLED"},
    "RUNNING": {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED", "NEEDS_MANUAL_RECOVERY", "WAITING_MANUAL", "SKIPPED"},
    "WAITING_MANUAL": {"RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"},
    "FAILED": {"RUNNING", "PENDING"},
    "BLOCKED": {"RUNNING", "PENDING"},
    "NEEDS_MANUAL_RECOVERY": {"RUNNING"},
    "CANCELLED": set(),
    "SUCCEEDED": {"RUNNING"},
    "SKIPPED": {"RUNNING"},
}

TERMINAL_STAGE_STATES = {"SUCCEEDED", "FAILED", "BLOCKED", "SKIPPED", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}
ACTIVE_JOB_STATUSES = ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")

_STATE_LABELS = {
    "DRAFT": "草稿待确认",
    "QUEUED": "排队等待执行",
    "RUNNING": "正在执行验证",
    "WAITING_MANUAL": "等待手工安装",
    "BLOCKED": "验证被阻断",
    "FAILED": "验证未通过",
    "NEEDS_MANUAL_RECOVERY": "需人工核对现场后恢复",
    "WAITING_ACCEPTANCE": "待业务验收与签验",
    "NEEDS_REVIEW": "需复核后重新确认结论",
    "SIGNED": "已完成签验",
    "COMPLETED": "验证完成",
    "CANCELLED": "已取消",
}

_PHASE_BY_STAGE = {
    "precheck": "precheck", "plan": "plan", "sandbox": "sandbox", "repro": "sandbox",
    "deploy": "deployment", "checks": "checks", "endpoints": "endpoint",
}


def can_transition_stage(
    from_state: str, to_state: str, *, stage: str = "", allow_recheck: bool = False
) -> bool:
    if from_state == to_state:
        return True
    if from_state == "SUCCEEDED" and to_state == "RUNNING":
        return bool(allow_recheck and stage in {"checks", "endpoints"})
    return to_state in STAGE_TRANSITIONS.get(from_state, set())


def _outcome_for_stage(state: str) -> str:
    return {
        "SUCCEEDED": "SUCCEEDED", "FAILED": "FAILED", "BLOCKED": "BLOCKED",
        "CANCELLED": "CANCELLED", "SKIPPED": "SKIPPED", "NEEDS_MANUAL_RECOVERY": "UNKNOWN",
    }.get(state, "STARTED")


def transition_stage_row(
    session: Session,
    row: StageOperation,
    to_state: str,
    *,
    message: str = "",
    progress: int | None = None,
    counters: dict | None = None,
    error: dict | None = None,
    hint: str | None = None,
    allow_recheck: bool = False,
    emit: bool = True,
    task_id: int | None = None,
) -> StageOperation:
    """带合法性校验的阶段迁移（同事务递增 revision 并发 stage.transition 事件）。"""
    row = session.get(StageOperation, row.id, with_for_update=True, populate_existing=True) or row
    old_state = row.state
    now = utcnow()
    via = None
    if old_state != to_state and not can_transition_stage(old_state, to_state, stage=row.stage, allow_recheck=allow_recheck):
        if (
            to_state != "RUNNING"
            and can_transition_stage(old_state, "RUNNING", stage=row.stage, allow_recheck=True)
            and can_transition_stage("RUNNING", to_state, stage=row.stage)
        ):
            via = "RUNNING"
        else:
            raise ApiError(
                "INVALID_STAGE_TRANSITION",
                f"阶段 {row.stage} 不允许从 {old_state} 迁移到 {to_state}",
                status_code=409,
                details={"stage": row.stage, "from_state": old_state, "to_state": to_state},
            )
    if old_state != to_state:
        row.state = to_state
        row.revision = int(row.revision or 1) + 1
        if to_state == "RUNNING":
            row.started_at = now
            row.finished_at = None
        elif to_state in TERMINAL_STAGE_STATES or to_state == "WAITING_MANUAL":
            row.finished_at = now if to_state != "WAITING_MANUAL" else None
        row.updated_at = now
    if progress is not None:
        row.progress = max(0, min(100, int(progress)))
    if counters:
        row.counters = {**(row.counters or {}), **counters}
    if error is not None:
        row.error = error
    elif to_state == "SUCCEEDED" and row.error:
        row.error = {}
    if hint is not None:
        row.recovery_hint = hint[:2000]
    elif to_state == "SUCCEEDED" and row.recovery_hint:
        row.recovery_hint = ""
    session.flush()
    if emit:
        emit_event(
            "stage.transition",
            message or f"阶段 {row.stage} 状态 {old_state} → {to_state}",
            session=session,
            category="timeline",
            source="orchestrator",
            origin="domain",
            outcome=_outcome_for_stage(to_state),
            severity="ERROR" if to_state == "FAILED" else ("WARNING" if to_state in {"BLOCKED", "NEEDS_MANUAL_RECOVERY"} else "INFO"),
            error_code=str((row.error or {}).get("error_code") or "") if to_state in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"} else "",
            project_id=row.project_id,
            task_id=task_id,
            attempt_id=row.attempt_id,
            stage=row.stage,
            object_type="stage_operation",
            object_id=str(row.id),
            dedupe_key=f"stage-transition:{row.id}:{row.revision}:{old_state}->{to_state}",
            attributes={
                "from_state": old_state, "to_state": to_state, "stage_revision": int(row.revision or 1),
                **({"via": via} if via else {}),
            },
        )
    return row


# --- 失败分类（state-contract.md §3） ---------------------------------------
_FAILURE_CODE_MAP: list[tuple[str, str]] = [
    ("INSUFFICIENT_STORAGE", "storage"), ("UPLOAD_STORAGE_FULL", "storage"), ("STORAGE", "storage"),
    ("CAPACITY", "capacity"), ("INSUFFICIENT_GUEST_SPACE", "capacity"), ("ENOSPC", "capacity"),
    ("NO_FREE_PORT", "capacity"), ("DISK", "capacity"), ("QUOTA", "capacity"),
    ("BUNDLE_TRANSFER", "transfer"), ("ARTIFACT_TRANSFER", "transfer"), ("ARTIFACT_CORRUPTED", "transfer"),
    ("ARTIFACT_MISSING", "transfer"), ("UPLOAD_", "transfer"), ("TRANSFER", "transfer"), ("CHUNK_", "transfer"),
    ("DEPENDENCY", "dependency"), ("PACKAGE_MISSING", "dependency"), ("DOCKER_DAEMON", "dependency"),
    ("CHECKS_FAILED", "health"), ("CHECK_", "health"), ("HEALTH", "health"),
    ("ENDPOINT", "endpoint"), ("HTTP_UNHEALTHY", "endpoint"), ("ACCESS_ISSUE_FAILED", "endpoint"),
    ("NOT_LISTENING", "endpoint"), ("TLS_UNTRUSTED", "gateway"), ("UPSTREAM_", "gateway"),
    ("GATEWAY", "gateway"), ("SSH_", "gateway"), ("RELAY", "gateway"),
    ("UNAUTHORIZED", "auth"), ("AUTH_", "auth"), ("SESSION", "auth"), ("PREVIEW_DENIED", "auth"),
    ("FORBIDDEN", "permission"), ("ACCESS_DENIED", "permission"), ("PERMISSION", "permission"),
    ("FENCED", "platform"), ("WORKER", "platform"), ("LEASE", "platform"), ("NO_HANDLER", "platform"),
    ("TIMEOUT", "platform"), ("TIMED_OUT", "platform"), ("PLATFORM", "platform"),
    ("PRECHECK", "environment"), ("PLAN_", "environment"), ("REPRO_", "environment"), ("TCG_", "environment"),
    ("ARCH_", "environment"), ("IMAGE_", "environment"), ("SANDBOX_", "environment"), ("ENVIRONMENT", "environment"),
    ("BUNDLE_", "transfer"), ("ARTIFACT_", "transfer"),
    ("DEPLOYMENT", "install"), ("INSTALL", "install"), ("SCRIPT", "install"), ("REPLAY_DENIED", "install"),
    ("BUSINESS", "business"), ("ACCEPTANCE", "business"),
]

_STAGE_CLASS_FALLBACK = {
    "precheck": "environment", "plan": "environment", "sandbox": "environment", "repro": "environment",
    "deploy": "install", "checks": "health", "endpoints": "endpoint", "acceptance": "business",
}


def classify_failure(error_code: str, stage: str, message: str = "") -> tuple[str, bool]:
    code = (error_code or "").upper()
    for prefix, cls in _FAILURE_CODE_MAP:
        if code.startswith(prefix) or (prefix.isupper() and prefix in code and len(prefix) >= 5):
            recoverable = cls in {"capacity", "transfer", "health", "endpoint", "gateway"}
            return cls, recoverable
    cls = _STAGE_CLASS_FALLBACK.get(stage, "platform")
    return cls, cls in {"health", "endpoint"}


# --- 入口健康与聚合（state-contract.md §4、A06） ----------------------------
def _ep_val(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def endpoint_health_flags(ep: Any, sandbox_state: str | None = None) -> dict[str, Any]:
    entry_kind = _ep_val(ep, "entry_kind", "web") or "web"
    non_web = entry_kind == "non_web" or bool(_ep_val(ep, "non_web", False))
    probe_status = str(_ep_val(ep, "probe_status", "UNKNOWN") or "UNKNOWN")
    detail = _ep_val(ep, "probe_detail", {}) or {}
    health_info = detail.get("health") if isinstance(detail.get("health"), dict) else {}
    http_status = detail.get("http_status") if isinstance(detail.get("http_status"), int) else None
    if http_status is None and isinstance(health_info.get("http_status"), int):
        http_status = health_info["http_status"]
    health_state = str(detail.get("health_state") or health_info.get("state") or "").upper()
    expect = [int(x) for x in (_ep_val(ep, "expect_status", []) or []) if isinstance(x, int) or str(x).isdigit()]
    healthy = probe_status == "REACHABLE"
    if health_state in {"FAIL", "FAILED", "UNHEALTHY", "HTTP_UNHEALTHY"}:
        healthy = False
    if http_status is not None and (http_status == 404 or http_status >= 500) and http_status not in expect:
        healthy = False
    if http_status is not None and not expect and http_status not in range(200, 300):
        healthy = False
    sandbox_running = sandbox_state in (None, "", "RUNNING")
    entry_ready = bool(not non_web and healthy and sandbox_running and probe_status == "REACHABLE")
    access_state = str(_ep_val(ep, "access_state", "pending") or "pending")
    can_access = bool(entry_ready and access_state == "active" and not detail.get("access_error"))
    return {
        "non_web": non_web, "probe_status": probe_status, "http_status": http_status,
        "health_state": health_state, "entry_ready": entry_ready, "can_access": can_access,
        "access_state": access_state,
    }


def aggregate_endpoint_stage(
    endpoints: list[Any],
    *,
    policy: str = "required",
    non_web: bool = False,
    probe_summaries: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any], str]:
    """按必选/可选/非 Web 策略聚合 endpoints 阶段结果：(stage_state, counters, error, hint)。"""
    policy = "none" if non_web or policy == "none" else (policy or "required")
    if policy == "none":
        return (
            "SUCCEEDED",
            {"endpoint_outcome": "NOT_APPLICABLE", "no_web": True, "can_access": False,
             "total": 0, "required": 0, "ready": 0, "failed": 0},
            {},
            "非 Web 任务不暴露 HTTP 应用入口；请以命令与自动检查结果、业务验收为准",
        )
    summaries: list[dict[str, Any]] = []
    row_by_id = {
        _ep_val(r, "id"): r for r in (endpoints or []) if _ep_val(r, "id") is not None
    }
    if probe_summaries is not None:
        raw_items: list[Any] = list(probe_summaries)
    else:
        raw_items = list(endpoints or [])
    for item in raw_items:
        iid = (item.get("endpoint_id") or item.get("id")) if isinstance(item, dict) else _ep_val(item, "id")
        row = row_by_id.get(iid)
        merged: dict[str, Any] = {}
        if row is not None and not isinstance(row, dict):
            merged = {
                "name": _ep_val(row, "name", ""), "port": _ep_val(row, "port"),
                "path": _ep_val(row, "path") or "/", "required": bool(_ep_val(row, "required", True)),
                "probe_status": _ep_val(row, "probe_status", "UNKNOWN"),
                "entry_ready": endpoint_health_flags(row)["entry_ready"],
                "access_ready": _ep_val(row, "access_state", "pending") == "active",
            }
        elif isinstance(item, dict):
            merged = dict(item)
        if isinstance(item, dict):
            for k, v in item.items():
                if v is not None or k in {"access_ready", "entry_ready", "required"}:
                    merged[k] = v
        if row is not None and _ep_val(row, "entry_kind", "web") == "non_web":
            continue
        if not isinstance(item, dict) and _ep_val(item, "entry_kind", "web") == "non_web":
            continue
        ps = merged.get("probe_status") or "UNKNOWN"
        entry_ready = merged.get("entry_ready")
        if entry_ready is None:
            entry_ready = ps == "REACHABLE" and not merged.get("access_error")
        summaries.append({
            "endpoint_id": iid,
            "name": merged.get("name") or "",
            "port": merged.get("port"),
            "path": merged.get("path") or "/",
            "probe_status": ps,
            "required": bool(merged.get("required", True)),
            "access_ready": bool(merged.get("access_ready", False)),
            "entry_ready": bool(entry_ready),
        })
    # 按 endpoint_id 去重（优先保留后面的最新 summary 或原始顺序首个）
    dedup: dict[Any, dict[str, Any]] = {}
    for idx, s in enumerate(summaries):
        key = s["endpoint_id"] if s["endpoint_id"] is not None else f"idx-{idx}"
        if key in dedup:
            merged = {**dedup[key], **s}
            dedup[key] = merged
        else:
            dedup[key] = s
    items = list(dedup.values())
    req = [s for s in items if s["required"]]
    opt = [s for s in items if not s["required"]]
    ready_req = [s for s in req if s["probe_status"] == "REACHABLE" and s["access_ready"] and s["entry_ready"]]
    req_failed = [s for s in req if s not in ready_req]
    opt_failed = [s for s in opt if not (s["probe_status"] == "REACHABLE" and s["access_ready"] and s["entry_ready"])]
    ready_any = [s for s in items if s["probe_status"] == "REACHABLE" and s["access_ready"] and s["entry_ready"]]

    counters_base = {
        "total": len(items), "required": len(req), "ready": len(ready_req), "failed": len(req_failed),
        "endpoint_outcome": "EVALUATED", "no_web": False,
        "endpoints": items[:30],
    }
    if not items:
        if policy == "optional":
            return (
                "SUCCEEDED",
                {**counters_base, "can_access": False, "endpoint_outcome": "NO_ENDPOINT_OPTIONAL"},
                {},
                "未声明 Web 入口（可选策略）；如应用应有 Web 入口请在应用访问中添加并探测",
            )
        return (
            "BLOCKED",
            {**counters_base, "can_access": False, "endpoint_outcome": "MISSING"},
            {"error_code": "ENDPOINT_REQUIRED", "message": "入口策略要求至少一个必选应用入口，但当前入口数为 0"},
            "请在「应用访问」声明实际监听的业务端口与路径并重新探测（仅重探入口，不重装环境）",
        )

    if req_failed:
        all_reachable_but_access_failed = all(s["probe_status"] == "REACHABLE" for s in req_failed)
        code = "ACCESS_ISSUE_FAILED" if all_reachable_but_access_failed else "ENDPOINT_NOT_READY"
        err = {
            "error_code": code,
            "message": f"{len(req_failed)} 个必选应用入口未就绪或访问授权未就绪（HTTP 非健康/未监听/连接失败均不算可访问）",
        }
        hint = "在「应用访问」查看各入口分层探测结果；服务恢复后点击「重新探测入口」（retry-endpoint），不会重新安装"
        return (
            "FAILED",
            {**counters_base, "can_access": False, "endpoint_outcome": "REQUIRED_FAILED"},
            err,
            hint,
        )
    can_access = bool(ready_any)
    return (
        "SUCCEEDED",
        {
            **counters_base,
            "can_access": can_access,
            "degraded_optional": len(opt_failed),
            "endpoint_outcome": "DEGRADED_OPTIONAL" if opt_failed else "ALL_REQUIRED_READY",
        },
        {},
        "全部必选入口就绪" + (f"；{len(opt_failed)} 个可选入口未就绪（降级）" if opt_failed else ""),
    )


# --- 任务级动作派生辅助（供路由/服务判断活动 Job） ----------------------------
def active_jobs_for_attempt(session: Session, attempt: ValidationAttempt) -> list[Job]:
    if attempt is None:
        return []
    job_ids = {attempt.sandbox_job_id, attempt.deployment_job_id}
    stage_job_ids = session.scalars(select(StageOperation.job_id).where(
        StageOperation.attempt_id == attempt.id, StageOperation.job_id.is_not(None)))
    job_ids.update(stage_job_ids)
    clean_ids = [j for j in job_ids if j]
    conditions = [Job.id.in_(clean_ids)] if clean_ids else []
    orch_cond = (Job.type == "validation.orchestrate") & (Job.payload["attempt_id"].as_integer() == attempt.id)
    checks_cond = None
    if attempt.deployment_run_id:
        checks_cond = (Job.type.in_(("deployment.checks", "deployment.execute"))) & (
            Job.payload["deployment_run_id"].as_integer() == attempt.deployment_run_id
        )
    or_clauses = [orch_cond] + conditions
    if checks_cond is not None:
        or_clauses.append(checks_cond)
    return list(session.scalars(
        select(Job).where(Job.status.in_(ACTIVE_JOB_STATUSES), or_(*or_clauses)).order_by(Job.id)
    ).all())


def refresh_attempt_aggregate(session: Session, attempt: ValidationAttempt, *, force_bump: bool = False) -> dict[str, Any]:
    """持久化尝试聚合态与当前阶段投影；状态实际变化时递增 state_revision。"""
    task = session.get(ValidationTask, attempt.task_id)
    if task is None:
        return {}
    state = compute_workspace_state(session, task.project_id, task, attempt=attempt)
    new_agg = state["aggregate_state"]
    new_stage = state.get("current_stage") or attempt.current_stage or ""
    changed = attempt.aggregate_state != new_agg or (attempt.current_stage or "") != new_stage
    if changed or force_bump:
        attempt.aggregate_state = new_agg
        attempt.current_stage = new_stage
        attempt.state_revision = int(attempt.state_revision or 1) + 1
        attempt.last_transition_at = utcnow()
        attempt.updated_at = utcnow()
        session.flush()
    state["state_revision"] = int(attempt.state_revision or 1)
    return state


# --- 主聚合函数（GET /state 与 GET /workspace 同源） ---------------------------
def compute_workspace_state(
    session: Session,
    project_id: int,
    task: ValidationTask,
    *,
    attempt: ValidationAttempt | None = None,
    stages: list[StageOperation] | None = None,
    endpoints: list[ApplicationEndpoint] | None = None,
    deployment: DeploymentRun | None = None,
    reports: list[Report] | None = None,
    user: Any | None = None,
) -> dict[str, Any]:
    now = utcnow()
    if attempt is None and task.revision:
        attempt = session.scalar(select(ValidationAttempt).where(
            ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision))

    binding = dict(attempt.binding or {}) if attempt is not None else {}
    draft = dict(task.draft or {}) if task.draft else {}
    non_web = bool(binding.get("non_web", draft.get("non_web", False)))
    policy = "none" if non_web else (binding.get("endpoint_policy") or draft.get("endpoint_policy") or "required")

    if attempt is None:
        return {
            "schema_version": "1.0",
            "state_contract_version": 1,
            "task_id": task.id,
            "attempt_id": None,
            "state_revision": int(task.draft_revision or 0),
            "phase": "prepare",
            "current_stage": "",
            "aggregate_state": "DRAFT",
            "business_outcome": "DRAFT",
            "state_label": _STATE_LABELS["DRAFT"],
            "primary_action": {"id": "orchestrate", "label": "开始执行验证", "reason": "确认方案与预检后启动首次验证"},
            "allowed_actions": ["preflight", "orchestrate"],
            "endpoint_summary": {
                "policy": policy, "total": 0, "required": 0, "ready": 0, "failed": 0,
                "no_web": non_web or policy == "none", "can_access": False,
            },
            "signoff": {"state": "UNSIGNED", "check_generation": None, "signed_check_generation": None,
                        "can_sign": False, "signed_at": None},
            "failure": None,
            "server_time": now.isoformat(),
            "last_transition_at": None,
            "stale": False,
            "progress": {"percent": 0, "measurable": False, "note": "尚未发起验证尝试"},
        }

    if stages is None:
        stages = list(session.scalars(select(StageOperation).where(
            StageOperation.attempt_id == attempt.id).order_by(StageOperation.id)).all())
    states = {r.stage: r.state for r in stages}
    attempt_sandbox = session.get(Sandbox, attempt.sandbox_id) if attempt.sandbox_id else None
    sandbox_state = attempt_sandbox.state if attempt_sandbox else None

    if deployment is None and attempt.deployment_run_id:
        deployment = session.get(DeploymentRun, attempt.deployment_run_id)
    if reports is None:
        reports = list(session.scalars(select(Report).where(
            Report.deployment_run_id == deployment.id, Report.project_id == project_id,
        ).order_by(Report.version.desc(), Report.id.desc())).all()) if deployment else []

    if endpoints is None:
        cond = ApplicationEndpoint.attempt_id == attempt.id
        if attempt.sandbox_id:
            cond = or_(cond, ApplicationEndpoint.sandbox_id == attempt.sandbox_id)
        endpoints = list(session.scalars(select(ApplicationEndpoint).where(cond).order_by(ApplicationEndpoint.id)).all())

    web_eps = [e for e in endpoints if _ep_val(e, "entry_kind", "web") != "non_web"]
    ep_flags = [endpoint_health_flags(e, sandbox_state) for e in web_eps]
    req_eps = [(e, f) for e, f in zip(web_eps, ep_flags) if e.required is not False]
    ready_req = sum(1 for _e, f in req_eps if f["entry_ready"])
    ready_any = any(f["entry_ready"] for f in ep_flags)
    can_access_summary = bool(
        policy != "none" and not (non_web or policy == "none") and web_eps
        and (not req_eps or ready_req == len(req_eps)) and ready_any
        and any(f["can_access"] for _e, f in zip(web_eps, ep_flags))
    )
    endpoint_summary = {
        "policy": policy,
        "total": len(web_eps),
        "required": len(req_eps),
        "ready": sum(1 for f in ep_flags if f["entry_ready"]),
        "failed": sum(1 for f in ep_flags if not f["entry_ready"]),
        "no_web": bool(non_web or policy == "none"),
        "can_access": can_access_summary,
    }

    signoff_state = "UNSIGNED"
    can_sign = False
    if deployment is not None:
        signoff_state = deployment.signoff_state or ("SIGNED" if deployment.acceptance_signed_at else "UNSIGNED")
        run_diag = bool((deployment.result or {}).get("diagnostic_mode")) or task.mode == "explore"
        can_sign = bool(
            signoff_state == "UNSIGNED" and deployment.state == "SUCCEEDED" and not run_diag
            and states.get("checks", "SUCCEEDED") in {"SUCCEEDED", "SKIPPED"}
        )
    signoff = {
        "state": signoff_state,
        "check_generation": deployment.check_generation if deployment else None,
        "signed_check_generation": deployment.signed_check_generation if deployment else None,
        "can_sign": can_sign,
        "signed_at": deployment.acceptance_signed_at.isoformat() if deployment and deployment.acceptance_signed_at else None,
    }

    active_jobs = active_jobs_for_attempt(session, attempt)
    running_job_states = {j.status for j in active_jobs}
    manual_row = session.scalar(select(ManualInstallationSession).where(
        ManualInstallationSession.attempt_id == attempt.id).order_by(ManualInstallationSession.id.desc()).limit(1))
    latest_report = reports[0] if reports else None
    run_diag = bool((deployment.result or {}).get("diagnostic_mode")) if deployment else bool(binding.get("diagnostic_mode"))
    deploy_mode = binding.get("deploy_mode") or draft.get("deploy_mode") or ""
    all_settled = bool(stages) and all(s.state in {"SUCCEEDED", "SKIPPED"} for s in stages)

    if attempt.aggregate_state == "CANCELLED" or ("CANCELLED" in states.values() and not active_jobs):
        agg = "CANCELLED"
        biz = "INCOMPLETE"
    elif active_jobs or ("RUNNING" in states.values() and active_jobs):
        agg = "QUEUED" if running_job_states == {"QUEUED"} and "RUNNING" not in states.values() else "RUNNING"
        biz = "RUNNING"
    elif "NEEDS_MANUAL_RECOVERY" in states.values() or (deployment is not None and deployment.state == "UNKNOWN"):
        agg, biz = "NEEDS_MANUAL_RECOVERY", "INCOMPLETE"
    elif states.get("deploy") == "WAITING_MANUAL":
        agg, biz = "WAITING_MANUAL", "INCOMPLETE"
    elif "BLOCKED" in states.values():
        agg, biz = "BLOCKED", "BLOCKED"
    elif "FAILED" in states.values() or (deployment is not None and deployment.state in {"FAILED", "CHECKS_FAILED"} and states.get("checks") == "FAILED"):
        agg, biz = "FAILED", "FAIL"
    elif any(r.state in {"PENDING", "RUNNING", "WAITING_MANUAL"} for r in stages):
        # 无活动 Job 但仍有未完成阶段：不假装运行中，明确暴露为需恢复/阻断
        agg, biz = ("NEEDS_MANUAL_RECOVERY" if attempt.sandbox_id else "BLOCKED"), "INCOMPLETE"
    elif all_settled or not stages:
        if deploy_mode == "manual" and (manual_row is None or manual_row.state != "VERIFIED") and deployment is None:
            agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
        elif deploy_mode == "manual" and deployment is None:
            agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
        elif run_diag or task.mode == "explore" or (deployment is not None and run_diag):
            agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
        elif deployment is not None:
            if signoff_state == "NEEDS_REVIEW":
                agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
            elif signoff_state == "SIGNED" and deployment.acceptance_signed_at is not None and (
                deployment.signed_check_generation in (None, deployment.check_generation)
            ) and deployment.state == "SUCCEEDED":
                if latest_report is not None and latest_report.verdict != "PASS_IN_SCOPE":
                    verdict_map = {"CONDITIONAL": "CONDITIONAL", "FAILED": "FAIL", "INCOMPLETE": "INCOMPLETE"}
                    agg, biz = "SIGNED", verdict_map.get(latest_report.verdict, "INCOMPLETE")
                else:
                    agg = "COMPLETED" if latest_report is not None else "SIGNED"
                    biz = "PASS"
            elif signoff_state == "SIGNED":
                agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
            else:
                agg, biz = "WAITING_ACCEPTANCE", "WAITING_ACCEPTANCE"
        else:
            agg, biz = "NEEDS_REVIEW", "INCOMPLETE"
    else:
        agg, biz = "QUEUED" if active_jobs else "DRAFT", "RUNNING" if active_jobs else "DRAFT"

    # 主操作与可执行动作
    can_access_flag = endpoint_summary["can_access"]
    sandbox_running = sandbox_state == "RUNNING"
    allowed: list[str] = []
    primary: dict[str, Any] | None = None

    def pa(aid: str, label: str, reason: str = "") -> dict[str, str]:
        return {"id": aid, "label": label, "reason": reason}

    if agg == "DRAFT":
        primary = pa("orchestrate", "开始执行验证")
        allowed = ["preflight", "orchestrate"]
    elif agg in {"QUEUED", "RUNNING"}:
        primary = pa("view-diagnostics", "查看执行进度与诊断")
        allowed = ["cancel", "view-diagnostics", "logs", "open-terminal" if sandbox_running else "view-diagnostics"]
    elif agg == "CANCELLED":
        primary = pa("new-attempt", "新建干净尝试重新验证")
        allowed = ["new-attempt", "view-diagnostics"]
    elif agg == "WAITING_MANUAL":
        primary = pa("manual", "继续手工安装与复检")
        allowed = ["manual", "manual-verify", "convert-recipe", "open-terminal", "view-diagnostics", "cancel"]
    elif agg == "NEEDS_MANUAL_RECOVERY":
        primary = pa("view-diagnostics", "查看现场并确认恢复")
        allowed = ["view-diagnostics", "resume", "new-attempt", "open-terminal", "export-diagnostic"]
    elif agg in {"FAILED", "BLOCKED"}:
        failed_stage = next(
            (r.stage for r in sorted(stages, key=lambda x: STAGE_ORDER.index(x.stage) if x.stage in STAGE_ORDER else 99)
             if r.state in {"FAILED", "BLOCKED"}), None
        )
        if agg == "FAILED" and failed_stage == "checks" and deployment is not None and sandbox_running:
            primary = pa("retry-check", "重新执行检查", "只重跑自动检查，不重复安装部署")
            allowed = ["retry-check", "view-diagnostics", "new-attempt", "open-terminal"]
        elif agg == "FAILED" and failed_stage == "endpoints" and sandbox_running:
            primary = pa("retry-endpoint", "重新探测入口", "只重新探测与检查应用入口，不重装环境")
            allowed = ["retry-endpoint", "view-diagnostics", "open-terminal", "new-attempt"]
        elif failed_stage in {"precheck", "plan"} and agg == "BLOCKED":
            primary = pa("view-diagnostics", "查看阻断原因")
            allowed = ["view-diagnostics", "new-attempt", "preflight"]
        else:
            primary = pa("view-diagnostics", "查看诊断与处理建议")
            allowed = ["view-diagnostics", "new-attempt", "resume", "open-terminal", "export-diagnostic"]
    elif agg == "NEEDS_REVIEW" and deploy_mode == "manual":
        conv_done = bool(manual_row and manual_row.state == "CONVERTED")
        primary = pa("new-attempt" if conv_done else "manual", "在干净环境重放配方" if conv_done else "整理手工步骤并复检")
        allowed = ["convert-recipe", "new-attempt", "manual-verify", "view-diagnostics"]
    elif agg in {"WAITING_ACCEPTANCE", "NEEDS_REVIEW"}:
        label = "重新复核并签验" if agg == "NEEDS_REVIEW" else "业务验收与签验"
        primary = pa("acceptance", label)
        allowed = ["acceptance", "report", "view-diagnostics", "new-attempt"]
        if sandbox_running and deployment is not None:
            allowed.extend(["retry-check", "retry-endpoint"])
        if can_access_flag:
            allowed.insert(0, "open-application")
    elif agg in {"SIGNED", "COMPLETED"}:
        primary = pa("report", "查看或生成验证报告")
        allowed = ["report", "download-report", "acceptance", "view-diagnostics"]
        if can_access_flag:
            allowed.insert(0, "open-application")
    else:
        primary = pa("view-diagnostics", "查看状态详情")
        allowed = ["view-diagnostics"]

    allowed = list(dict.fromkeys(allowed))
    if agg == "FAILED" and not (endpoint_summary["no_web"] or endpoint_summary["can_access"]):
        primary_id = primary["id"]
        if primary_id in {"open-application", "open_application"}:
            primary = pa("view-diagnostics", "查看诊断与处理建议")

    # 当前阶段与失败详情
    ordered_stages = sorted(stages, key=lambda x: STAGE_ORDER.index(x.stage) if x.stage in STAGE_ORDER else 99)
    current_stage_name = next((r.stage for r in ordered_stages if r.state in {"RUNNING", "WAITING_MANUAL", "PENDING"}), "")
    if not current_stage_name and agg in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"}:
        current_stage_name = next((r.stage for r in ordered_stages if r.state in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"}), "")
    if agg in {"WAITING_ACCEPTANCE", "NEEDS_REVIEW"} and not current_stage_name:
        current_stage_name = "endpoints"
    if agg in {"SIGNED", "COMPLETED"} and not current_stage_name:
        current_stage_name = ""

    failure = None
    fail_row = next((r for r in ordered_stages if r.state in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"}), None)
    if fail_row is not None:
        err = fail_row.error or {}
        code = str(err.get("error_code") or ("ENDPOINT_REQUIRED" if fail_row.state == "BLOCKED" and fail_row.stage == "endpoints" else ""))
        msg = str(err.get("message") or fail_row.recovery_hint or f"{fail_row.stage} 阶段{err.get('status') or fail_row.state}")
        fclass, recoverable = classify_failure(code, fail_row.stage, msg)
        err_details = err.get("details") if isinstance(err.get("details"), dict) else {}
        req_id = err.get("request_id") or err_details.get("request_id")
        if not req_id:
            req_id = session.scalar(select(DiagnosticEvent.request_id).where(
                DiagnosticEvent.project_id == project_id, DiagnosticEvent.task_id == task.id,
                DiagnosticEvent.attempt_id == attempt.id, DiagnosticEvent.stage == fail_row.stage,
                DiagnosticEvent.request_id != "",
            ).order_by(DiagnosticEvent.occurred_at.desc()).limit(1))
        failure = {
            "failure_class": fclass,
            "error_code": code,
            "stage": fail_row.stage,
            "layer": fail_row.stage,
            "recoverable": recoverable if fail_row.state != "NEEDS_MANUAL_RECOVERY" else False,
            "message": msg[:1000],
            "request_id": req_id or None,
            "recovery_hint": fail_row.recovery_hint or "",
            "next_action": primary["id"] if primary else "view-diagnostics",
        }
    elif deployment is not None and deployment.state in {"FAILED", "CHECKS_FAILED"} and agg == "FAILED":
        code = "CHECKS_FAILED" if deployment.state == "CHECKS_FAILED" else "DEPLOYMENT_FAILED"
        fclass, recoverable = classify_failure(code, "checks" if deployment.state == "CHECKS_FAILED" else "deploy")
        failure = {
            "failure_class": fclass, "error_code": code,
            "stage": "checks" if deployment.state == "CHECKS_FAILED" else "deploy",
            "layer": "checks" if deployment.state == "CHECKS_FAILED" else "deploy",
            "recoverable": recoverable, "message": (deployment.result or {}).get("error") or code,
            "request_id": None, "recovery_hint": "", "next_action": primary["id"] if primary else "view-diagnostics",
        }

    state_label = _STATE_LABELS.get(agg, agg)
    if agg == "NEEDS_REVIEW" and deploy_mode == "manual":
        state_label = "手工复检已完成（探索记录，需干净重放配方后方可正式签验）"
    elif agg == "NEEDS_REVIEW" and run_diag:
        state_label = "诊断/探索执行完成（不作正式签验结论）"

    phase = _PHASE_BY_STAGE.get(current_stage_name or "endpoints", "acceptance")
    if agg in {"SIGNED", "COMPLETED"}:
        phase = "report"
    elif agg in {"WAITING_ACCEPTANCE", "NEEDS_REVIEW"} and not current_stage_name:
        phase = "acceptance"
    progress_pct = int(round(sum(
        (r.progress if r.progress is not None else (100 if r.state in {"SUCCEEDED", "SKIPPED"} else 0)) for r in stages
    ) / len(STAGE_ORDER))) if stages else 0

    return {
        "schema_version": "1.0",
        "state_contract_version": 1,
        "task_id": task.id,
        "attempt_id": attempt.id,
        "state_revision": int(attempt.state_revision or 1),
        "phase": phase,
        "current_stage": current_stage_name,
        "aggregate_state": agg,
        "business_outcome": biz,
        "state_label": state_label,
        "primary_action": primary,
        "allowed_actions": allowed,
        "endpoint_summary": endpoint_summary,
        "signoff": signoff,
        "failure": failure,
        "server_time": now.isoformat(),
        "last_transition_at": attempt.last_transition_at.isoformat() if attempt.last_transition_at else None,
        "stale": False,
        "progress": {"percent": max(0, min(100, progress_pct)), "measurable": True, "note": ""},
    }


# --- Worker 周期收敛：租约丢失 / Job 终态但阶段卡 RUNNING ---------------------
def reconcile_stuck_attempt_states(
    session: Session | None = None, *, min_age_seconds: float = 15.0, limit: int = 200
) -> dict[str, int]:
    """收敛卡住的阶段与尝试聚合态：绝不新建 Guest、绝不盲目重放不可重入安装。"""
    ctx = SessionLocal() if session is None else nullcontext(session)
    scanned = 0
    reconciled = 0
    cutoff = utcnow() - dt.timedelta(seconds=max(0.0, float(min_age_seconds)))
    with ctx as db:
        candidate_ids = list(db.scalars(
            select(ValidationAttempt.id).where(
                or_(
                    ValidationAttempt.aggregate_state.in_(("QUEUED", "RUNNING", "PENDING")),
                    ValidationAttempt.id.in_(select(StageOperation.attempt_id).where(StageOperation.state == "RUNNING")),
                )
            ).order_by(ValidationAttempt.id).limit(limit)
        ).all())
        for attempt_id in candidate_ids:
            scanned += 1
            try:
                attempt = db.get(ValidationAttempt, attempt_id, with_for_update=True)
                if attempt is None:
                    continue
                active = active_jobs_for_attempt(db, attempt)
                if active:
                    continue
                rows = list(db.scalars(select(StageOperation).where(
                    StageOperation.attempt_id == attempt.id,
                    StageOperation.state.in_(("RUNNING", "PENDING")),
                )).all())
                stuck_changed = False
                task_id = attempt.task_id
                proj_id = db.scalar(select(ValidationTask.project_id).where(ValidationTask.id == task_id)) if task_id else None
                for row in rows:
                    if row.state == "PENDING":
                        # PENDING 未领取且无活动 Job：仅在尝试标记为 RUNNING/QUEUED 且已进入执行阶段时收敛
                        if row.stage not in {"deploy", "checks", "endpoints", "sandbox", "repro"} or attempt.aggregate_state not in {"RUNNING", "QUEUED"}:
                            continue
                    # 检查关联 job 是否新近才终态（避免与刚完成写入的阶段事务竞争）
                    linked_job = db.get(Job, row.job_id) if row.job_id else None
                    if linked_job is not None and linked_job.status in ACTIVE_JOB_STATUSES:
                        continue
                    recent_ref = (linked_job.finished_at if linked_job and linked_job.finished_at else None) or row.started_at or row.updated_at
                    if recent_ref is not None and recent_ref > cutoff:
                        continue
                    non_idempotent_stage = row.stage == "deploy"
                    target_state = "NEEDS_MANUAL_RECOVERY" if non_idempotent_stage else "FAILED"
                    err_code = "WORKER_INTERRUPTED_DEPLOY_UNKNOWN" if non_idempotent_stage else "STAGE_INTERRUPTED_WORKER_LOST"
                    transition_stage_row(
                        db, row, target_state,
                        message=f"后台编排任务已结束或 Worker 租约丢失，{row.stage} 阶段未正常完成",
                        error={
                            "error_code": err_code,
                            "message": "后台执行中断，阶段停在运行态但已无活动 Job；请核对现场后恢复或新建干净尝试",
                        },
                        hint=(
                            "部署副作用可能已发生，请核对 Guest 现场后确认恢复（acknowledge_recovery）或新建干净尝试；绝不自动重装"
                            if non_idempotent_stage else "该阶段可安全重验：请点击恢复/重新检查/重新探测"
                        ),
                        allow_recheck=False,
                        emit=True,
                        task_id=task_id,
                    )
                    stuck_changed = True
                if stuck_changed or attempt.aggregate_state in {"QUEUED", "RUNNING", "PENDING"}:
                    prev_rev = int(attempt.state_revision or 1)
                    refresh_attempt_aggregate(db, attempt, force_bump=stuck_changed)
                    if stuck_changed:
                        reconciled += 1
                        emit_event(
                            "worker.recovery",
                            "已收敛失去活动任务租约的卡住验证阶段",
                            session=db, category="timeline", source="worker", origin="domain",
                            outcome="UNKNOWN", project_id=proj_id,
                            task_id=task_id, attempt_id=attempt.id,
                            object_type="validation_attempt", object_id=str(attempt.id),
                            dedupe_key=f"worker-recovery:{attempt.id}:{prev_rev}->{attempt.state_revision}",
                            attributes={"state_revision": int(attempt.state_revision or 1), "reason": "no_active_job_for_running_stage"},
                        )
                if session is None:
                    db.commit()
                else:
                    db.flush()
            except Exception:
                if session is None:
                    db.rollback()
                else:
                    raise
    return {"scanned": scanned, "reconciled": reconciled}
