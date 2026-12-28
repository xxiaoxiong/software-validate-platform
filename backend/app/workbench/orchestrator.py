"""V3 一次确认后的持久化后台编排：预检 → 计划 → 沙箱/复采 → 部署 → 检查 → 入口探测。

复用 V2 的兼容性引擎、复现计划、沙箱创建流水线、部署执行器和验收门禁；
阶段状态持久化在 StageOperation，Worker 重启后按实际持久状态继续或明确停止，
绝不凭 UI 超时重建 Guest 或重放安装。
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import shlex
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.acceptance import ChecklistCreate, validate_checklist
from app.audit import record_audit
from app.db import SessionLocal
from app.errors import ApiError
from app.jobs.queue import append_event, enqueue
from app.models import (
    AcceptanceChecklist,
    ApplicationEndpoint,
    CompatibilityRun,
    DeploymentContractVersion,
    DeploymentRecipe,
    DeploymentRun,
    Job,
    ManualInstallationSession,
    Product,
    ProductVersion,
    ReproductionPlan,
    Sandbox,
    SandboxTemplate,
    StageOperation,
    User,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.workbench.bundles import bundle_artifacts, publish_bundle, resolve_bundle
from app.workbench.planning import (
    build_preflight,
    build_recipe_spec,
    primary_artifact,
    validate_draft,
    validate_generated_spec,
)
from app.workbench.state_contract import (
    STAGE_ORDER,
    active_jobs_for_attempt,
    aggregate_endpoint_stage,
    refresh_attempt_aggregate,
    transition_stage_row,
)

TERMINAL_STATES = {"SUCCEEDED", "FAILED", "BLOCKED", "SKIPPED", "WAITING_MANUAL", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}
ACTIVE_JOB_STATES = {"QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"}


def _stage_row(session: Session, attempt_id: int, project_id: int, stage: str) -> StageOperation:
    row = session.scalar(select(StageOperation).where(
        StageOperation.attempt_id == attempt_id, StageOperation.stage == stage).with_for_update())
    if row is None:
        row = StageOperation(project_id=project_id, attempt_id=attempt_id, stage=stage, state="PENDING",
                             progress=0, counters={}, error={}, recovery_hint="")
        session.add(row)
        session.flush()
    return row


def ensure_stages(session: Session, project_id: int, attempt_id: int) -> list[StageOperation]:
    rows = {row.stage: row for row in session.scalars(select(StageOperation).where(
        StageOperation.attempt_id == attempt_id))}
    for stage in STAGE_ORDER:
        if stage not in rows:
            row = StageOperation(project_id=project_id, attempt_id=attempt_id, stage=stage, state="PENDING",
                                 progress=0, counters={}, error={}, recovery_hint="")
            session.add(row)
            rows[stage] = row
    session.flush()
    return [rows[stage] for stage in STAGE_ORDER]


def stage_to_dict(row: StageOperation) -> dict[str, Any]:
    return {
        "id": row.id, "stage": row.stage, "state": row.state, "job_id": row.job_id, "progress": row.progress,
        "counters": row.counters or {}, "error": row.error or {}, "recovery_hint": row.recovery_hint,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def _active_attempt_jobs(session: Session, attempt: ValidationAttempt) -> list[int]:
    if attempt is None:
        return []
    return [int(j.id) for j in active_jobs_for_attempt(session, attempt)]


def _create_contract(session: Session, *, project_id: int, version_id: int, rules: list[dict[str, Any]], user: User) -> DeploymentContractVersion:
    from app.compatibility.engine import validate_rules

    errors = validate_rules(rules)
    if errors:
        raise ApiError("INVALID_CONTRACT", "候选契约规则校验失败", status_code=422, details={"errors": errors})
    latest = session.scalar(select(DeploymentContractVersion.version).where(
        DeploymentContractVersion.product_version_id == version_id).order_by(DeploymentContractVersion.version.desc()).limit(1))
    version = int(latest or 0) + 1
    canonical = json.dumps(rules, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    contract = DeploymentContractVersion(
        project_id=project_id, product_version_id=version_id, version=version, state="published", rules=rules,
        content_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(), created_by=user.id,
        published_by=user.id, published_at=utcnow(),
    )
    session.add(contract)
    session.flush()
    record_audit(session, action="contract.publish", user=user, project_id=project_id, object_type="contract",
                 object_id=contract.id, detail={"sha256": contract.content_sha256, "version": version, "source": "candidate"})
    return contract


def _create_recipe(session: Session, *, project_id: int, version_id: int, name: str, mode: str, spec: dict[str, Any], user: User) -> DeploymentRecipe:
    validate_generated_spec(mode, spec)
    latest = session.scalar(select(DeploymentRecipe.version).where(
        DeploymentRecipe.product_version_id == version_id).order_by(DeploymentRecipe.version.desc()).limit(1))
    recipe = DeploymentRecipe(
        project_id=project_id, product_version_id=version_id, name=name[:160], mode=mode,
        version=int(latest or 0) + 1, state="published", spec=spec, created_by=user.id,
    )
    session.add(recipe)
    session.flush()
    record_audit(session, action="recipe.create", user=user, project_id=project_id, object_type="deployment_recipe",
                 object_id=recipe.id, detail={"version": recipe.version, "source": "workbench_plan"})
    return recipe


def _checklist_mode_key(items: list[dict[str, Any]] | None) -> str:
    """同一产品版本可能分别以 Docker 与原生方式验证，清单需按安装方式区分版本。"""
    ids = {str(item.get("id")) for item in (items or []) if isinstance(item, dict)}
    if "containers" in ids:
        return "docker_compose"
    if "install-step" in ids:
        return "script"
    return "manual"


def _ensure_checklist(session: Session, *, project_id: int, version_id: int, items: list[dict[str, Any]], user: User) -> AcceptanceChecklist:
    wanted_key = _checklist_mode_key(items)
    rows = session.scalars(select(AcceptanceChecklist).where(
        AcceptanceChecklist.project_id == project_id, AcceptanceChecklist.product_version_id == version_id,
    ).order_by(AcceptanceChecklist.version.desc())).all()
    for row in rows:
        if _checklist_mode_key(row.items) == wanted_key:
            return row
    request = ChecklistCreate(items=items)
    clean, digest = validate_checklist(request)
    version = (rows[0].version + 1) if rows else 1
    record = AcceptanceChecklist(
        project_id=project_id, product_version_id=version_id, items=clean, version=version, content_sha256=digest, created_by=user.id,
    )
    session.add(record)
    session.flush()
    record_audit(session, action="acceptance.checklist_publish", user=user, project_id=project_id,
                 object_type="acceptance_checklist", object_id=record.id,
                 detail={"sha256": digest, "source": "workbench_candidate", "version": version, "mode_key": wanted_key})
    return record


def _resolve_template_id(preflight: dict[str, Any], draft: dict[str, Any], plan_id: int | None, session: Session, project_id: int) -> int | None:
    estimate = preflight.get("estimate") or {}
    chosen = draft.get("template_id") or estimate.get("selected_template_id")
    if chosen:
        return int(chosen)
    plan = session.get(ReproductionPlan, plan_id) if plan_id else None
    if plan is not None:
        selected = (plan.plan or {}).get("selected_template_id")
        if selected:
            return int(selected)
        for row in (plan.plan or {}).get("template_candidates") or []:
            if row.get("node_ids"):
                return int(row["id"])
    return None


def orchestrate_task(
    session: Session, project_id: int, task: ValidationTask, user: User, payload: dict[str, Any], *, commit: bool = True
) -> dict[str, Any]:
    # 串行化同一任务的并发确认（多标签/重复点击）：同一 request_key 幂等返回，不同 request_key 见到活动尝试即明确拒绝。
    task = session.get(ValidationTask, task.id, with_for_update=True)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)
    draft = validate_draft(task.draft or {})
    if payload.get("draft_revision") is not None and payload["draft_revision"] != task.draft_revision:
        raise ApiError("STALE_DRAFT", "草稿已更新，请刷新后确认最新方案", status_code=409)
    request_key = str(payload.get("request_key") or "")
    if len(request_key) < 8 or len(request_key) > 64:
        raise ApiError("INVALID_REQUEST", "需要 8–64 位请求标识", status_code=422)
    repeat = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.request_key == request_key))
    if repeat is not None:
        job_id = session.scalar(select(Job.id).where(Job.type == "validation.orchestrate", Job.project_id == project_id,
                                                    Job.payload["attempt_id"].as_integer() == repeat.id).order_by(Job.id.desc()).limit(1))
        return {"attempt_id": repeat.id, "revision": repeat.revision, "job_id": job_id, "duplicate": True,
                "binding": repeat.binding}

    for field in ("template_id", "node_id", "ttl_hours"):
        if payload.get(field) is not None:
            draft[field] = payload[field]
    if payload.get("diagnostic") is not None:
        draft["diagnostic"] = bool(payload["diagnostic"])
    draft = validate_draft(draft)
    diagnostic = bool(draft.get("diagnostic")) or task.mode == "explore"
    if diagnostic:
        draft["diagnostic"] = True
        if payload.get("template_id") is not None:
            draft["template_id"] = payload["template_id"]
    confirm_note = str(payload.get("confirm_note") or "")[:2000]
    acknowledge = bool(payload.get("acknowledge_risks"))

    preflight = build_preflight(session, project_id, task, user.id)
    if not preflight["ready"]:
        messages = "；".join(item["message"] for item in preflight["blockers"][:4]) or "预检尚未就绪"
        raise ApiError("NOT_READY", f"预检仍有阻断项：{messages}", status_code=409,
                       details={"blockers": preflight["blockers"]})
    # build_preflight 的保存点回滚会让对象过期；重新读取任务与草稿
    task = session.get(ValidationTask, task.id, populate_existing=True)
    draft = validate_draft(task.draft or {})
    if payload.get("template_id") is not None:
        draft["template_id"] = payload["template_id"]
    if payload.get("node_id") is not None:
        draft["node_id"] = payload["node_id"]
    if payload.get("ttl_hours") is not None:
        draft["ttl_hours"] = payload["ttl_hours"]
    diagnostic = bool(draft.get("diagnostic")) or task.mode == "explore"
    if task.mode == "explore":
        draft["diagnostic"] = True

    current = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision))
    if current is not None:
        active = _active_attempt_jobs(session, current)
        if active:
            raise ApiError("ATTEMPT_RUNNING", "当前尝试仍有后台任务在执行，请等待完成或取消", status_code=409,
                           details={"job_ids": active})

    bundle_id = draft.get("bundle_id")
    if not bundle_id:
        raise ApiError("BUNDLE_REQUIRED", "请选择或导入交付包", status_code=409)
    bundle = resolve_bundle(session, project_id, bundle_id)
    if bundle.product_version_id is None:
        raise ApiError("BUNDLE_PRODUCT_REQUIRED", "交付包尚未绑定产品与版本，请补充产品名称和版本后重试", status_code=409)
    # 锁产品版本行：同一产品版本的并发确认串行发布交付包并分配契约/部署方案/清单版本号，避免唯一约束竞争。
    version = session.get(ProductVersion, bundle.product_version_id, with_for_update=True)
    if version is None:
        raise ApiError("NOT_FOUND", "交付包绑定的产品版本不存在", status_code=404)
    product = session.get(Product, version.product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "交付包绑定的产品版本不存在", status_code=404)
    bundle = publish_bundle(session, bundle, user)
    pairs = bundle_artifacts(session, bundle)

    snapshot_id = draft.get("snapshot_id")
    if not diagnostic:
        if not snapshot_id:
            raise ApiError("SNAPSHOT_REQUIRED", "正式验证需要客户环境画像", status_code=409)
    chosen_recipe: DeploymentRecipe | None = None
    if draft.get("recipe_id"):
        chosen_recipe = session.get(DeploymentRecipe, int(draft["recipe_id"]))
        if chosen_recipe is None or chosen_recipe.project_id != project_id:
            raise ApiError("RECIPE_NOT_FOUND", "所选部署方案不存在或不属于当前项目", status_code=404)
        if chosen_recipe.state != "published":
            raise ApiError("RECIPE_NOT_PUBLISHED", "所选部署方案仍是草稿，需要工程师审阅并发布后才能重放", status_code=409)
        if chosen_recipe.product_version_id != version.id:
            raise ApiError("RECIPE_MISMATCH", "所选部署方案与交付包的产品版本不一致", status_code=409)
    deploy_mode = draft.get("deploy_mode") or ""
    if chosen_recipe is not None:
        strategy_hint = str((chosen_recipe.spec or {}).get("install_strategy") or "")
        derived = ("docker_compose" if chosen_recipe.mode == "docker"
                   else "script" if strategy_hint == "script" else "commands")
        if not deploy_mode:
            deploy_mode = derived
            draft["deploy_mode"] = deploy_mode
        allowed_modes = {"docker_compose"} if chosen_recipe.mode == "docker" else {"script", "commands"}
        if deploy_mode not in allowed_modes:
            raise ApiError("RECIPE_MODE_MISMATCH", "所选部署方案与当前安装方式不一致", status_code=409)
    if not deploy_mode:
        raise ApiError("DEPLOY_MODE_REQUIRED", "请选择安装方式", status_code=409)

    # 依赖关系确定后再计算一次模板与安全集合
    if diagnostic:
        template_id = draft.get("template_id") or preflight.get("estimate", {}).get("selected_template_id")
        if not template_id:
            templates = session.scalars(select(SandboxTemplate).where(SandboxTemplate.project_id == project_id).order_by(SandboxTemplate.id)).all()
            kvm = next((t for t in templates if t.backend == "kvm"), None) or (templates[0] if templates else None)
            template_id = kvm.id if kvm else None
            if template_id is None:
                raise ApiError("TEMPLATE_REQUIRED", "没有可用环境模板，请联系管理员准备", status_code=409)
        template_id = int(template_id)
        existing_template = session.get(SandboxTemplate, template_id)
        if existing_template is None or existing_template.project_id != project_id:
            raise ApiError("NOT_FOUND", "环境模板不存在", status_code=404)
        # 诊断模式不创建正式契约与复现计划
        contract_id = None
        recipe_spec = None
        recipe_mode = ""
        checks = preflight.get("deploy", {}).get("checks") or []
        if chosen_recipe is not None:
            recipe_mode = chosen_recipe.mode
            recipe_spec = json.loads(json.dumps(chosen_recipe.spec or {}))
        elif deploy_mode != "manual":
            built_checks = checks or [{"name": "Guest 磁盘余量", "type": "disk", "min_free_mb": 128, "required": True}]
            recipe_mode, recipe_spec = build_recipe_spec({**draft, "deploy_mode": deploy_mode}, pairs, built_checks)
            checks = built_checks
    else:
        # 冻结契约
        if draft.get("contract_version_id"):
            contract = session.get(DeploymentContractVersion, draft["contract_version_id"])
            if contract is None or contract.project_id != project_id or contract.state != "published":
                raise ApiError("CONTRACT_NOT_PUBLISHED", "所选契约不可用", status_code=409)
            if contract.product_version_id != version.id:
                raise ApiError("CONTRACT_MISMATCH", "契约与交付版本不匹配", status_code=409)
            contract_id = contract.id
        else:
            rules = (preflight.get("contract") or {}).get("rules") or []
            if not rules:
                raise ApiError("CONTRACT_MISSING", "缺少候选兼容性规则", status_code=409)
            contract = _create_contract(session, project_id=project_id, version_id=version.id, rules=rules, user=user)
            contract_id = contract.id
        checks = preflight.get("deploy", {}).get("checks") or []
        if chosen_recipe is not None:
            recipe_mode = chosen_recipe.mode
            recipe_spec = json.loads(json.dumps(chosen_recipe.spec or {}))
        elif deploy_mode != "manual":
            recipe_mode, recipe_spec = build_recipe_spec(
                {**draft, "deploy_mode": deploy_mode}, pairs, checks)
        else:
            recipe_mode, recipe_spec = "", None
        # 复用真实兼容性引擎与复现计划推荐模板（预检已完成同源计算；重新读取以取得 plan/template）
        plan_candidates = (preflight.get("plan") or {}).get("template_candidates") or []
        template_id = draft.get("template_id") or (preflight.get("estimate") or {}).get("selected_template_id")
        if not template_id:
            eligible = next((row for row in plan_candidates if row.get("node_ids")), None)
            template_id = eligible["id"] if eligible else None
        if not template_id:
            raise ApiError("TEMPLATE_REQUIRED", "没有同时满足镜像实测、架构与容量的环境模板", status_code=409)
        template_id = int(template_id)

    # 内部生成的部署方案与清单（复用已发布方案时不新增版本）
    if chosen_recipe is not None and deploy_mode != "manual":
        recipe_id = chosen_recipe.id
    elif deploy_mode != "manual" and recipe_spec is not None:
        recipe = _create_recipe(
            session, project_id=project_id, version_id=version.id,
            name=f"{product.name} {version.version} · {deploy_mode} 部署方案", mode=recipe_mode, spec=recipe_spec, user=user,
        )
        recipe_id = recipe.id
    else:
        recipe_id = None
    checklist = _ensure_checklist(
        session, project_id=project_id, version_id=version.id, items=preflight.get("checklist") or [], user=user)
    checklist_id = checklist.id

    endpoints_final: list[dict[str, Any]] = []
    declared = draft.get("entrypoints") or []
    if declared:
        endpoints_final = [{**ep, "source": "declared"} for ep in declared]
    else:
        compose_ports = (preflight.get("endpoints") or {}).get("suggested") or []
        endpoints_final = [ep for ep in compose_ports if ep.get("port")]

    primary = primary_artifact(deploy_mode, draft, pairs)
    if primary is None:
        raise ApiError("BUNDLE_EMPTY", "交付包中没有可用主文件", status_code=409)

    binding: dict[str, Any] = {
        "snapshot_id": snapshot_id,
        "product_id": product.id,
        "product_name": product.name,
        "version_name": version.version,
        "product_version_id": version.id,
        "artifact_id": primary.id,
        "artifact_sha256": primary.sha256,
        "contract_version_id": contract_id,
        "recipe_id": recipe_id,
        "checklist_id": checklist_id,
        "bundle_id": bundle.id,
        "bundle_manifest_sha256": bundle.manifest_sha256,
        "deploy_mode": deploy_mode,
        "install_strategy": (recipe_spec or {}).get("install_strategy", "manual" if deploy_mode == "manual" else ""),
        "endpoints": endpoints_final,
        "diagnostic_mode": diagnostic,
        "template_id": template_id,
        "ttl_hours": draft.get("ttl_hours") or 12,
        "confirm_note": confirm_note,
        "acknowledge_risks": acknowledge,
        "recipe_generated": True,
        "snapshot_alias": "",
        "non_web": bool(draft.get("non_web")),
        "endpoint_policy": "none" if draft.get("non_web") else (draft.get("endpoint_policy") or "required"),
    }
    if snapshot_id:
        from app.models import EnvironmentSnapshot

        snapshot = session.get(EnvironmentSnapshot, snapshot_id)
        binding["snapshot_alias"] = snapshot.anonymous_host_alias if snapshot else ""

    task.revision += 1
    attempt = ValidationAttempt(
        task_id=task.id, revision=task.revision, request_key=request_key, binding=binding,
        aggregate_state="QUEUED", current_stage="precheck", last_transition_at=utcnow(),
    )
    session.add(attempt)
    session.flush()
    ensure_stages(session, project_id, attempt.id)
    job, created = enqueue(
        session, project_id=project_id, type="validation.orchestrate",
        payload={"attempt_id": attempt.id, "project_id": project_id, "user_id": user.id},
        created_by=user.id, idempotency_key=f"validation.orchestrate:{attempt.id}:g{attempt.run_generation or 1}",
        timeout_seconds=14400,
    )
    # 立即关联编排任务，工作台在 Worker 领取前即可显示排队状态并正确轮询。
    attempt.sandbox_job_id = job.id
    record_audit(
        session, action="validation.orchestrate", user=user, project_id=project_id,
        object_type="validation_attempt", object_id=attempt.id,
        detail={"revision": attempt.revision, "job_id": job.id, "deploy_mode": deploy_mode,
                "bundle_id": bundle.id, "template_id": template_id, "diagnostic": diagnostic},
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return {"attempt_id": attempt.id, "revision": attempt.revision, "job_id": job.id, "duplicate": False,
            "idempotent_replay": not created, "binding": binding}


def enqueue_resume_orchestration(
    session: Session,
    project_id: int,
    task: ValidationTask,
    user: User,
    request_key: str,
    *,
    acknowledge_recovery: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """统一 resume 语义：任务行锁内校验互斥与人工确认，按 run_generation 幂等入队，不重放已完成安装。"""
    task = session.get(ValidationTask, task.id, with_for_update=True, populate_existing=True)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)
    attempt = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision).with_for_update())
    if attempt is None:
        raise ApiError("NOTHING_TO_RESUME", "当前任务没有可恢复的验证尝试", status_code=409)
    if attempt.aggregate_state in {"CANCELLED", "SIGNED", "COMPLETED"}:
        raise ApiError("NOTHING_TO_RESUME", f"当前尝试状态为 {attempt.aggregate_state}，不能直接恢复；请新建尝试", status_code=409)
    active = active_jobs_for_attempt(session, attempt)
    if active:
        raise ApiError("ATTEMPT_RUNNING", "当前尝试仍有后台任务在执行", status_code=409,
                       details={"job_ids": [j.id for j in active], "active_job_ids": [j.id for j in active]})
    stages = list(session.scalars(select(StageOperation).where(StageOperation.attempt_id == attempt.id)).all())
    states = {r.stage: r.state for r in stages}
    non_recoverable_terminal = bool(stages) and all(r.state in {"SUCCEEDED", "SKIPPED"} for r in stages)
    manual_waiting_only = states.get("deploy") == "WAITING_MANUAL" and not any(
        r.state in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"} for r in stages
    )
    if non_recoverable_terminal or manual_waiting_only or (not stages and attempt.deployment_run_id):
        raise ApiError("NOTHING_TO_RESUME", "当前尝试已完成或处于手工安装等待中，无需恢复（复检请使用手工复检/重新检查）", status_code=409)

    needs_ack = [
        r.stage for r in stages
        if r.state == "NEEDS_MANUAL_RECOVERY"
        or (r.stage == "deploy" and r.error and str((r.error or {}).get("error_code") or "") == "DEPLOYMENT_RECOVERY_REQUIRED")
    ]
    if needs_ack and not acknowledge_recovery:
        raise ApiError(
            "ACKNOWLEDGE_RECOVERY_REQUIRED",
            f"阶段 {', '.join(needs_ack)} 执行结果不确定，请核对 Guest 现场后以 acknowledge_recovery=true 显式确认",
            status_code=409,
            details={"stages": needs_ack, "action": "resume"},
        )

    deploy_row = next((r for r in stages if r.stage == "deploy"), None)
    run = session.get(DeploymentRun, attempt.deployment_run_id) if attempt.deployment_run_id else None
    if deploy_row is not None and deploy_row.state == "FAILED" and run is not None and run.state == "FAILED":
        raise ApiError(
            "RERUN_INSTALL_REQUIRES_NEW_ATTEMPT",
            "安装步骤已执行并失败，不能在原环境盲目重放安装；请修复配置/脚本后新建尝试（new-attempt）",
            status_code=409,
            details={"suggested_action": "new-attempt"},
        )

    attempt.run_generation = int(attempt.run_generation or 1) + 1
    job, created = enqueue(
        session, project_id=project_id, type="validation.orchestrate",
        payload={"attempt_id": attempt.id, "project_id": project_id, "user_id": user.id, "resume": True,
                 "acknowledge_recovery": bool(acknowledge_recovery), "run_generation": attempt.run_generation},
        created_by=user.id, idempotency_key=f"validation.orchestrate:{attempt.id}:g{attempt.run_generation}",
        timeout_seconds=14400,
    )
    attempt.sandbox_job_id = job.id
    attempt.aggregate_state = "QUEUED"
    for row in stages:
        if row.state in {"FAILED", "BLOCKED", "NEEDS_MANUAL_RECOVERY"}:
            transition_stage_row(
                session, row, "RUNNING", message="已显式受理恢复动作，等待 Worker 按持久状态继续（不重复已完成安装）",
                progress=min(int(row.progress or 0), 95), error={}, task_id=task.id,
            )
        if row.state in {"RUNNING", "PENDING"}:
            row.job_id = job.id
    attempt.state_revision = int(attempt.state_revision or 1) + 1
    attempt.last_transition_at = utcnow()
    record_audit(session, action="validation.orchestrate_resume", user=user, project_id=project_id,
                 object_type="validation_attempt", object_id=attempt.id,
                 detail={"job_id": job.id, "run_generation": attempt.run_generation, "acknowledge_recovery": bool(acknowledge_recovery)})
    session.flush()
    refresh_attempt_aggregate(session, attempt, force_bump=True)
    if commit:
        session.commit()
    else:
        session.flush()
    return {"attempt_id": attempt.id, "job_id": job.id, "run_generation": attempt.run_generation, "duplicate": not created}


def resume_orchestration(
    session: Session, project_id: int, task: ValidationTask, user: User, request_key: str,
    *, acknowledge_recovery: bool = False,
) -> dict[str, Any]:
    return enqueue_resume_orchestration(
        session, project_id, task, user, request_key, acknowledge_recovery=acknowledge_recovery, commit=True
    )


# --- Worker 处理器 ----------------------------------------------------------
class OrchestrationContext:
    def __init__(self, attempt_id: int, project_id: int, user_id: int, job: Job) -> None:
        self.attempt_id = attempt_id
        self.project_id = project_id
        self.user_id = user_id
        self.job = job
        self.resume_mode = bool((job.payload or {}).get("resume"))

    def mark(self, stage: str, state: str, message: str = "", *, progress: int | None = None,
             counters: dict | None = None, error: dict | None = None, hint: str | None = None,
             allow_cancelled: bool = False) -> None:
        with SessionLocal() as session:
            current = session.get(Job, self.job.id, with_for_update=True)
            if (current is None or current.fencing_token != self.job.fencing_token
                    or current.status not in {"RUNNING", "CANCEL_REQUESTED"}
                    or not current.lease_expires_at or current.lease_expires_at <= utcnow()):
                raise ApiError("FENCED", "编排任务租约失效，需核对实际状态", status_code=409)
            if current.cancel_requested and not allow_cancelled:
                raise ApiError("CANCELLED", "收到取消请求，停止后续阶段", status_code=409)
            row = _stage_row(session, self.attempt_id, self.project_id, stage)
            old_state = row.state
            row.job_id = self.job.id
            transition_stage_row(
                session, row, state, message=message, progress=progress, counters=counters,
                error=error, hint=hint, allow_recheck=(self.resume_mode or stage in {"checks", "endpoints"}),
                emit=True,
            )
            if state == "RUNNING" and row.started_at is None:
                row.started_at = utcnow()
            if state in TERMINAL_STATES:
                row.finished_at = utcnow()
            if progress is not None:
                current.progress = row.progress
            if error is not None and error:
                current.error = error
            current.stage = stage
            attempt_row = session.get(ValidationAttempt, self.attempt_id, with_for_update=True)
            if attempt_row is not None:
                attempt_row.current_stage = stage
                attempt_row.last_transition_at = utcnow()
                refresh_attempt_aggregate(session, attempt_row, force_bump=(old_state != state))
            append_event(session, current, "stage", message[:2000],
                         {"stage": stage, "state": state, "previous_state": old_state, "attempt_id": self.attempt_id, **(counters or {})})
            session.commit()

    def actor(self, session: Session) -> User:
        user = session.get(User, self.user_id)
        if user is None or not user.is_active:
            raise ApiError("UNAUTHORIZED", "触发编排的账号不可用", status_code=401)
        return user

    def reload_attempt(self) -> ValidationAttempt:
        with SessionLocal() as session:
            attempt = session.get(ValidationAttempt, self.attempt_id)
            if attempt is None:
                raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
            session.expunge(attempt)
            return attempt


def handle_validation_orchestrate(payload: dict[str, Any], job: Job) -> dict[str, Any]:
    attempt_id = int(payload["attempt_id"])
    project_id = int(payload["project_id"])
    user_id = int(payload["user_id"])
    ctx = OrchestrationContext(attempt_id, project_id, user_id, job)
    with SessionLocal() as session:
        attempt = session.get(ValidationAttempt, attempt_id)
        if attempt is None:
            raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
        binding = dict(attempt.binding or {})
    diagnostic = bool(binding.get("diagnostic_mode"))
    deploy_mode = binding.get("deploy_mode") or "manual"
    manual = deploy_mode == "manual"
    snapshot_id = binding.get("snapshot_id")
    version_id = int(binding["product_version_id"])
    artifact_id = int(binding["artifact_id"])
    contract_id = binding.get("contract_version_id")
    recipe_id = binding.get("recipe_id")
    checklist_id = binding.get("checklist_id")
    template_id = binding.get("template_id")
    ttl_hours = int(binding.get("ttl_hours") or 12)
    confirm_note = binding.get("confirm_note") or ""

    # 1. 静态预检
    if diagnostic:
        ctx.mark("precheck", "SKIPPED", "诊断模式不执行正式合约预检")
        ctx.mark("plan", "SKIPPED", "诊断模式不生成正式复现计划")
        plan_id = None
    else:
        from app.api.compatibility import PlanConfirm, PlanCreate, RunCreate, confirm_plan, create_compatibility_run, create_plan

        with SessionLocal() as session:
            attempt = session.get(ValidationAttempt, attempt_id)
            run_id = attempt.compatibility_run_id
        if run_id is None:
            ctx.mark("precheck", "RUNNING", "正在执行静态兼容性预检", progress=5)
            with SessionLocal() as session:
                user = ctx.actor(session)
                run = create_compatibility_run(
                    project_id,
                    RunCreate(snapshot_id=snapshot_id, contract_version_id=contract_id, product_version_id=version_id,
                              artifact_id=artifact_id, validation_attempt_id=attempt_id),
                    user, session,
                )
            conclusion = (run.get("summary") or {}).get("conclusion")
            run_id = run.get("id")
        else:
            with SessionLocal() as session:
                compat = session.get(CompatibilityRun, run_id)
                conclusion = (compat.summary or {}).get("conclusion") if compat else "UNKNOWN"
        if conclusion == "BLOCKED":
            message = "静态预检存在阻断项，不能进入正式部署"
            ctx.mark("precheck", "BLOCKED", message, error={"error_code": "PRECHECK_BLOCKED", "message": message},
                     hint="回到任务查看预检阻断项；准备目标环境/交付物后重新确认")
            raise ApiError("PRECHECK_BLOCKED", message, status_code=409)
        ctx.mark("precheck", "SUCCEEDED", f"静态预检结论 {conclusion}", progress=15,
                 counters={"compatibility_run_id": run_id, "conclusion": conclusion})

        with SessionLocal() as session:
            attempt = session.get(ValidationAttempt, attempt_id)
            plan_id = attempt.plan_id
        if plan_id is None:
            ctx.mark("plan", "RUNNING", "正在生成复现计划", progress=18)
            with SessionLocal() as session:
                user = ctx.actor(session)
                plan = create_plan(project_id, PlanCreate(run_id=run_id, validation_attempt_id=attempt_id), user, session)
            blocking = (plan.get("plan") or {}).get("blocking_reasons") or []
            if blocking or plan.get("state") == "DRAFT_MANUAL_REVIEW":
                message = "复现计划存在阻断/未验证项：" + "、".join(str(x) for x in blocking[:5])
                ctx.mark("plan", "BLOCKED", message, error={"error_code": "PLAN_REVIEW_REQUIRED", "message": message},
                         hint="处理预检/计划阻断后重新确认；诊断场景请选择探索安装模式")
                raise ApiError("PLAN_REVIEW_REQUIRED", message, status_code=409)
            plan_id = plan["id"]
        with SessionLocal() as session:
            current_plan = session.get(ReproductionPlan, plan_id)
            plan_state = current_plan.state if current_plan else None
        if plan_state in {"DRAFT", "DRAFT_MANUAL_REVIEW"}:
            ctx.mark("plan", "RUNNING", "正在确认复现计划", progress=22)
            with SessionLocal() as session:
                user = ctx.actor(session)
                confirmed = confirm_plan(project_id, plan_id, PlanConfirm(note=confirm_note, validation_attempt_id=attempt_id),
                                         user, session)
            plan_state = confirmed.get("state")
        if plan_state not in {"CONFIRMED"}:
            message = f"复现计划状态 {plan_state} 不可继续"
            ctx.mark("plan", "BLOCKED", message, error={"error_code": "PLAN_NOT_CONFIRMED", "message": message})
            raise ApiError("PLAN_NOT_CONFIRMED", message, status_code=409)
        with SessionLocal() as session:
            current_plan = session.get(ReproductionPlan, plan_id)
            template_id = template_id or (current_plan.plan or {}).get("selected_template_id")
        ctx.mark("plan", "SUCCEEDED", f"复现计划 #{plan_id} 已确认", progress=25,
                 counters={"plan_id": plan_id, "route": current_plan.route})

    # 2. 创建验证环境（Guest）
    from app.api.sandbox import SandboxCreate, create_sandbox_record
    from app.jobs.handlers import handle_sandbox_create

    with SessionLocal() as session:
        attempt = session.get(ValidationAttempt, attempt_id)
        sandbox_id = attempt.sandbox_id
    if sandbox_id is None:
        ctx.mark("sandbox", "RUNNING", "正在创建验证环境并启动 Guest", progress=28)
        if not template_id:
            raise ApiError("TEMPLATE_REQUIRED", "未解析出可用环境模板", status_code=409)
        try:
            with SessionLocal() as session:
                user = ctx.actor(session)
                from app.validation import lock_attempt

                attempt_row = lock_attempt(session, project_id, attempt_id)
                task = session.get(ValidationTask, attempt_row.task_id)
                name = (f"{task.title[:80]} · 第{attempt_row.revision}次")[:160]
                sandbox = create_sandbox_record(
                    session, project_id,
                    SandboxCreate(name=name, template_id=int(template_id), plan_id=plan_id, ttl_hours=ttl_hours,
                                  validation_attempt_id=attempt_id),
                    user, attempt_row,
                )
                attempt_row.sandbox_id = sandbox.id
                attempt_row.sandbox_job_id = job.id
                sandbox_id = sandbox.id
                session.commit()
            created = handle_sandbox_create({"sandbox_id": sandbox_id}, job)
            if isinstance(created, dict) and created.get("state") == "DELETED":
                raise ApiError("CANCELLED", "验证环境创建已取消，已清理沙箱与资源预留", status_code=409)
        except Exception as exc:
            code = getattr(exc, "error_code", type(exc).__name__)
            message = getattr(exc, "message", None) or str(exc)
            if code == "CANCELLED":
                ctx.mark("sandbox", "CANCELLED", "验证环境创建已取消，已停止并清理沙箱与资源预留",
                         error={"error_code": "CANCELLED", "message": message},
                         hint="需要继续验证时请新建尝试重新执行", allow_cancelled=True)
                for later_stage in ("repro", "deploy", "checks", "endpoints"):
                    ctx.mark(later_stage, "CANCELLED", "创建已取消，后续阶段未执行", allow_cancelled=True)
            else:
                ctx.mark("sandbox", "FAILED", f"创建验证环境失败：{message}",
                         error={"error_code": code, "message": message},
                         hint="查看任务事件或节点对账；修复资源后新建尝试，避免重复创建 Guest")
            raise
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sandbox_id)
            if sandbox is None or sandbox.state != "RUNNING":
                state = sandbox.state if sandbox else "MISSING"
                message = f"Guest 未进入运行状态（{state}）"
                ctx.mark("sandbox", "FAILED", message, error={"error_code": "SANDBOX_CREATE_FAILED", "message": message})
                raise ApiError("SANDBOX_CREATE_FAILED", message, status_code=409)
            backend = sandbox.backend
        ctx.mark("sandbox", "SUCCEEDED", f"Guest #{sandbox_id} 已启动（{backend}）", progress=45,
                 counters={"sandbox_id": sandbox_id, "backend": backend})
    else:
        with SessionLocal() as session:
            sandbox = session.get(Sandbox, sandbox_id)
            if sandbox is None or sandbox.state != "RUNNING":
                state = sandbox.state if sandbox else "MISSING"
                message = f"原沙箱状态 {state}，无法安全自动继续；请核对节点对账或新建尝试"
                ctx.mark("sandbox", "NEEDS_MANUAL_RECOVERY", message,
                         error={"error_code": "NEEDS_MANUAL_RECOVERY", "message": message},
                         hint="核对节点对账后新建尝试；不会自动重建 Guest")
                raise ApiError("NEEDS_MANUAL_RECOVERY", message, status_code=409)
            backend = sandbox.backend
        ctx.mark("sandbox", "SUCCEEDED", f"复用已运行 Guest #{sandbox_id}（{backend}）", progress=45,
                 counters={"sandbox_id": sandbox_id, "backend": backend, "resumed": True})

    # 3. 复现门禁
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        repro_status = sandbox.repro_status if sandbox else "UNVERIFIED"
        backend = sandbox.backend if sandbox else ""
    if backend == "tcg" and not diagnostic:
        message = "TCG 隔离节点只允许诊断运行，不能签发正式结论"
        ctx.mark("repro", "BLOCKED", message, error={"error_code": "TCG_DIAGNOSTIC_REQUIRED", "message": message})
        raise ApiError("TCG_DIAGNOSTIC_REQUIRED", message, status_code=409)
    if repro_status not in {"VERIFIED", "DEGRADED"} and not diagnostic:
        message = f"Guest 复现门禁为 {repro_status}，不能进入正式部署"
        ctx.mark("repro", "BLOCKED", message, error={"error_code": "REPRO_GATE_BLOCKED", "message": message},
                 hint="查看环境影响差异；修正模板/镜像后新建尝试")
        raise ApiError("REPRO_GATE_BLOCKED", message, status_code=409)
    ctx.mark("repro", "SUCCEEDED",
             f"复现结论 {repro_status}" + ("（诊断模式，不用于正式结论）" if diagnostic else ""),
             progress=50, counters={"repro_status": repro_status, "backend": backend})

    # 4. 应用入口登记（候选声明）
    from app.workbench.endpoints import create_endpoint, issue_access, probe_endpoint

    with SessionLocal() as session:
        attempt = session.get(ValidationAttempt, attempt_id)
        user = ctx.actor(session)
        for ep in binding.get("endpoints") or []:
            create_endpoint(
                session, project_id=project_id, user=user, attempt=attempt, sandbox_id=sandbox_id,
                deployment_run_id=None, name=str(ep.get("name") or f"应用 {ep['port']}"), port=int(ep["port"]),
                protocol=str(ep.get("protocol") or "http"), path=str(ep.get("path") or "/"),
                guest_host=str(ep.get("guest_host") or "127.0.0.1"), source=str(ep.get("source") or "declared"),
                required=bool(ep.get("required", True)),
                entry_kind=str(ep.get("entry_kind") or ("non_web" if binding.get("non_web") else "web")),
                expect_status=list(ep.get("expect_status") or []),
                health_path=str(ep.get("health_path") or ""),
            )
        session.commit()

    # 5. 部署（手工模式：先把交付文件按相对目录传输到 Guest 并校验，再转入工作区）
    if manual:
        ctx.mark("deploy", "RUNNING", "正在把交付文件传输到 Guest 并校验 SHA-256", progress=52)
        staged: list[dict[str, Any]] = []
        try:
            with SessionLocal() as session:
                from app.models import DeliveryBundle
                from app.sandbox.service import _ssh_connector
                from app.storage.local import storage
                from app.workbench.bundles import bundle_artifacts, compute_manifest

                bundle = session.get(DeliveryBundle, int(binding["bundle_id"]))
                if bundle is None or bundle.project_id != project_id or bundle.state != "published":
                    raise ApiError("BUNDLE_INVALID", "交付包不可用", status_code=409)
                if compute_manifest(bundle.files or []) != binding.get("bundle_manifest_sha256"):
                    raise ApiError("BUNDLE_MANIFEST_MISMATCH", "交付包清单摘要与绑定时不一致", status_code=409)
                pairs = bundle_artifacts(session, bundle)
                sandbox = session.get(Sandbox, sandbox_id)
                connector = _ssh_connector(session, sandbox)

                def checkpoint() -> None:
                    with SessionLocal() as check:
                        current = check.get(Job, job.id)
                        if (current is None or current.fencing_token != job.fencing_token
                                or current.status not in {"RUNNING", "CANCEL_REQUESTED"} or current.cancel_requested):
                            raise ApiError("FENCED", "编排任务租约失效或已取消，停止传输", status_code=409)

                try:
                    root = "/opt/vvp-app"
                    directories = sorted({posixpath.dirname(f"{root}/{item['logical_path']}") or root for _, item in pairs})
                    setup = connector.exec(
                        "sudo mkdir -p " + " ".join(shlex.quote(path) for path in directories)
                        + f" && sudo chown -R $(id -u):$(id -g) {shlex.quote(root)}", timeout=120)
                    if setup.exit_code != 0:
                        raise ApiError("BUNDLE_TRANSFER_FAILED", "Guest 交付目录准备失败", status_code=502)
                    for index, (artifact, item) in enumerate(pairs, start=1):
                        ctx.mark("deploy", "RUNNING", f"正在传输交付文件 {index}/{len(pairs)}：{item['logical_path']}",
                                 progress=52 + int(6 * index / max(1, len(pairs))))
                        local_path = storage.object_path(artifact.storage_path)
                        if not local_path.is_file():
                            raise ApiError("ARTIFACT_MISSING", f"交付文件 {item['logical_path']} 存储缺失", status_code=409)
                        hashing = hashlib.sha256()
                        measured = 0
                        with local_path.open("rb") as handle:
                            for block in iter(lambda: handle.read(1024 * 1024), b""):
                                checkpoint()
                                hashing.update(block)
                                measured += len(block)
                        digest = hashing.hexdigest()
                        if artifact.sha256 and digest != artifact.sha256:
                            raise ApiError("ARTIFACT_CORRUPTED", f"交付文件 {item['logical_path']} 摘要与清单不一致", status_code=409)
                        target = f"{root}/{item['logical_path']}"
                        mode = 0o755 if item.get("role") == "script" or item["logical_path"].lower().endswith(".sh") else 0o644
                        with local_path.open("rb") as source:
                            remote_sha = connector.publish_file(
                                source, target, measured, digest, overwrite=True, mode=mode, checkpoint=checkpoint)
                        if remote_sha != digest:
                            raise ApiError("ARTIFACT_TRANSFER_CORRUPTED", f"交付文件 {item['logical_path']} 上传后校验失败", status_code=502)
                        staged.append({"logical_path": item["logical_path"], "sha256": digest,
                                       "size_bytes": measured, "remote_path": target})
                finally:
                    connector.close()
        except Exception as exc:
            code = getattr(exc, "error_code", type(exc).__name__)
            message = getattr(exc, "message", None) or str(exc)
            ctx.mark("deploy", "FAILED", f"交付文件传输失败：{message}", error={"error_code": code, "message": message},
                     hint="检查 Guest 磁盘与 SSH 后新建尝试；不会重复安装")
            raise
        with SessionLocal() as session:
            attempt = session.get(ValidationAttempt, attempt_id)
            existing = session.scalar(select(ManualInstallationSession).where(
                ManualInstallationSession.attempt_id == attempt_id, ManualInstallationSession.state.in_(("ACTIVE",))).limit(1))
            if existing is None:
                sandbox = session.get(Sandbox, sandbox_id)
                fingerprint = f"guest-snapshot:{((sandbox.detail or {}).get('guest_snapshot_id'))}|os:{sandbox.os_description}|backend:{sandbox.backend}"
                session.add(ManualInstallationSession(
                    project_id=project_id, attempt_id=attempt_id, sandbox_id=sandbox_id, operator_id=user_id,
                    operator_name=(session.get(User, user_id).username if session.get(User, user_id) else ""),
                    environment_fingerprint=fingerprint[:160], state="ACTIVE", steps=[], notes="",
                    conclusion={}, started_at=utcnow(),
                ))
                session.commit()
        ctx.mark("deploy", "WAITING_MANUAL",
                 f"交付文件已传输到 Guest /opt/vvp-app（{len(staged)} 个，已校验 SHA-256）；请在同一工作区打开终端与文件完成安装",
                 progress=60, counters={"staged_files": staged, "staged_dir": "/opt/vvp-app"},
                 hint="安装完成后点击“安装完成，检查当前应用”；手工记录不直接签正式结论")
        ctx.mark("checks", "SKIPPED", "手工模式通过复检与复采验证")
        ctx.mark("endpoints", "PENDING", "手工安装完成后执行应用检查")
        return {"attempt_id": attempt_id, "sandbox_id": sandbox_id, "manual": True, "state": "WAITING_MANUAL",
                "staged_files": len(staged)}

    # 5.1 正式/诊断自动部署
    from app.api.deployment import DeploymentRunCreate, create_deployment_record
    from app.execution.runner import execute_deployment, mark_deployment_failed
    from app.validation import lock_attempt

    with SessionLocal() as session:
        attempt = session.get(ValidationAttempt, attempt_id)
        run_id = attempt.deployment_run_id
        plan_id = attempt.plan_id
    if run_id is None:
        ctx.mark("deploy", "RUNNING", "正在执行部署（传输、加载/安装、启动）", progress=55)
        with SessionLocal() as session:
            user = ctx.actor(session)
            attempt_row = lock_attempt(session, project_id, attempt_id, parent=("sandbox_id", sandbox_id))
            payload_model = DeploymentRunCreate(
                sandbox_id=sandbox_id, artifact_id=artifact_id, recipe_id=int(recipe_id),
                plan_id=plan_id if not diagnostic else None,
                contract_version_id=contract_id if not diagnostic else None,
                diagnostic_mode=diagnostic, checklist_id=checklist_id, validation_attempt_id=attempt_id,
            )
            run, duplicate, existing_job = create_deployment_record(session, project_id, payload_model, user, attempt_row)
            run_id = run.id
            if not duplicate:
                run.job_id = job.id
                attempt_row.deployment_job_id = job.id
                record_audit(session, action="deployment.create", user=user, project_id=project_id,
                             object_type="deployment_run", object_id=run.id,
                             detail={"mode": run.mode, "artifact": run.artifact_id, "diagnostic": diagnostic,
                                     "source": "validation.orchestrate"})
                session.commit()
            else:
                session.rollback()
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        state = run.state if run else "MISSING"
    if state == "QUEUED":
        try:
            execute_deployment(run_id, job)
        except Exception as exc:
            code = getattr(exc, "error_code", type(exc).__name__)
            message = getattr(exc, "message", None) or str(exc)
            if code != "FENCED":
                mark_deployment_failed(run_id, f"{type(exc).__name__}: {exc}")
            with SessionLocal() as session:
                run_row = session.get(DeploymentRun, run_id)
                run_state = run_row.state if run_row else "UNKNOWN"
            if code == "CANCELLED":
                if run_state == "CANCELLED":
                    ctx.mark("deploy", "CANCELLED",
                             "部署已取消：已停止后续步骤并清理 Guest 未完成暂存文件；已上传文件与原始交付制品保留",
                             progress=55, error={"error_code": "CANCELLED", "message": message},
                             hint="需要继续验证时请新建尝试重新执行；当前验证环境保留供核对，可在环境页清理",
                             allow_cancelled=True)
                else:
                    ctx.mark("deploy", "NEEDS_MANUAL_RECOVERY",
                             f"部署已取消（安装阶段已开始）：{message}",
                             error={"error_code": "DEPLOYMENT_RECOVERY_REQUIRED", "message": message, "cause": code},
                             hint="核对 Guest 内实际进程/安装产物后新建尝试；或使用部署详情的人工恢复核验",
                             allow_cancelled=True)
                ctx.mark("checks", "CANCELLED", "部署已取消，自动检查未执行", allow_cancelled=True)
                ctx.mark("endpoints", "CANCELLED", "部署已取消，入口探测未执行", allow_cancelled=True)
            elif run_state == "FAILED":
                ctx.mark("deploy", "FAILED", f"部署未完成：{message}", error={"error_code": code, "message": message},
                         hint="查看安装与日志标签中的失败步骤/日志；已上传文件保留，修复后新建尝试（保留现场）")
                ctx.mark("checks", "SKIPPED", "部署未完成，未执行自动检查")
                ctx.mark("endpoints", "SKIPPED", "部署未完成，入口探测未执行")
            else:
                ctx.mark("deploy", "FAILED" if code not in {"FENCED", "TIMED_OUT"} else "NEEDS_MANUAL_RECOVERY",
                         f"部署执行失败：{message}", error={"error_code": code, "message": message},
                         hint="查看安装与日志标签；已上传文件保留，修复后新建尝试或重新检查")
                ctx.mark("checks", "SKIPPED", "部署未成功，未执行自动检查")
                ctx.mark("endpoints", "SKIPPED", "部署未成功，入口探测未执行")
            raise
    elif state in {"RUNNING", "UNKNOWN"}:
        message = f"检测到上次部署运行状态 {state}，禁止盲目重放安装"
        ctx.mark("deploy", "NEEDS_MANUAL_RECOVERY", message,
                 error={"error_code": "DEPLOYMENT_RECOVERY_REQUIRED", "message": message},
                 hint="核对 Guest 内实际进程/安装产物后新建尝试；或使用部署详情的人工恢复核验")
        raise ApiError("DEPLOYMENT_RECOVERY_REQUIRED", message, status_code=409)
    with SessionLocal() as session:
        run = session.get(DeploymentRun, run_id)
        run_state = run.state
        result = dict(run.result or {})
        checks_summary = result.get("checks_summary") or {}
        failed_step = result.get("failed_step") or ""
    if run_state in {"SUCCEEDED", "CHECKS_FAILED"}:
        from app.execution.runner import rerun_checks

        with SessionLocal() as session:
            checks_st = session.scalar(select(StageOperation.state).where(
                StageOperation.attempt_id == attempt_id, StageOperation.stage == "checks"))
        if payload.get("resume") and (run_state == "CHECKS_FAILED" or checks_st == "FAILED"):
            ctx.mark("checks", "RUNNING", "恢复动作触发：仅重新执行自动检查，不重跑部署", progress=82)
            rerun_checks(run_id, job)
            with SessionLocal() as session:
                fresh_run = session.get(DeploymentRun, run_id, populate_existing=True)
                run_state = fresh_run.state if fresh_run else run_state
                result = dict(fresh_run.result or {}) if fresh_run else result
                checks_summary = result.get("checks_summary") or {}
        ctx.mark("deploy", "SUCCEEDED", f"部署运行 #{run_id} 完成（{run_state}）", progress=80,
                 counters={"deployment_run_id": run_id, "deployment_state": run_state})
        if run_state == "SUCCEEDED":
            ctx.mark("checks", "SUCCEEDED", "自动检查全部通过", progress=88, counters={"checks_summary": checks_summary})
        else:
            ctx.mark("checks", "FAILED", "自动检查存在失败项", progress=88,
                     error={"error_code": "CHECKS_FAILED", "message": f"自动检查存在失败项：{checks_summary}"},
                     counters={"checks_summary": checks_summary},
                     hint="查看检查明细；修复后仅重新执行检查，不会重复安装")
    elif run_state == "FAILED":
        message = result.get("error") or "部署步骤失败"
        ctx.mark("deploy", "FAILED", f"部署未完成：{message}", error={"error_code": "DEPLOYMENT_FAILED", "message": message},
                 counters={"deployment_run_id": run_id, "failed_step": failed_step},
                 hint=f"失败步骤 {failed_step}；查看日志，修复后新建尝试（保留现场）" if failed_step else "查看日志后处理")
        ctx.mark("checks", "SKIPPED", "部署未完成，未执行自动检查")
        ctx.mark("endpoints", "SKIPPED", "部署未完成，入口探测未执行")
        raise ApiError("DEPLOYMENT_FAILED", message, status_code=409)
    else:
        message = f"部署运行状态 {run_state} 未完成"
        ctx.mark("deploy", "FAILED", message, error={"error_code": "DEPLOYMENT_FAILED", "message": message})
        ctx.mark("checks", "SKIPPED", "部署未完成")
        ctx.mark("endpoints", "SKIPPED", "部署未完成，入口探测未执行")
        raise ApiError("DEPLOYMENT_FAILED", message, status_code=409)

    # 6. 应用入口探测（严格按必选/可选/非 Web 策略聚合，HTTP 500/404、访问签发失败绝不报 SUCCEEDED）
    non_web = bool(binding.get("non_web")) or str(binding.get("endpoint_policy") or "") == "none"
    policy = "none" if non_web else str(binding.get("endpoint_policy") or "required")
    if policy == "none":
        ctx.mark("endpoints", "SUCCEEDED", "非 Web 入口策略：无需暴露 HTTP 应用入口", progress=100,
                 counters={"endpoint_outcome": "NOT_APPLICABLE", "no_web": True, "can_access": False})
        return {"attempt_id": attempt_id, "sandbox_id": sandbox_id, "deployment_run_id": run_id,
                "deployment_state": run_state, "endpoints": [], "endpoints_stage": "SUCCEEDED",
                "can_access": False, "manual": False}

    ctx.mark("endpoints", "RUNNING", "正在探测应用入口（Guest 监听 → Guest HTTP 健康 → 中继与访问授权）", progress=92)
    summaries = []
    with SessionLocal() as session:
        actor = ctx.actor(session)
        endpoints = list(session.scalars(select(ApplicationEndpoint).where(
            ApplicationEndpoint.attempt_id == attempt_id, ApplicationEndpoint.entry_kind != "non_web"
        ).order_by(ApplicationEndpoint.id)))
        for endpoint in endpoints:
            detail = probe_endpoint(session, endpoint)
            endpoint.deployment_run_id = run_id
            access_ready = False
            access_err = ""
            if endpoint.probe_status == "REACHABLE" and actor is not None:
                try:
                    issue_access(session, endpoint, actor)
                    access_ready = True
                except Exception as exc:
                    access_err = str(getattr(exc, "message", exc))[:300]
                    endpoint.probe_detail = {**detail, "access_error": access_err}
            summaries.append({
                "endpoint_id": endpoint.id, "name": endpoint.name, "port": endpoint.port, "path": endpoint.path,
                "probe_status": endpoint.probe_status, "required": bool(endpoint.required),
                "access_ready": access_ready, "entry_ready": endpoint.probe_status == "REACHABLE" and access_ready,
                "next_step": detail.get("next_step", ""),
            })
        ep_rows_for_agg = endpoints
        stage_state, counters, error, hint = aggregate_endpoint_stage(
            ep_rows_for_agg, policy=policy, non_web=False, probe_summaries=summaries
        )
        emit_endpoint_diag(stage_state, len(summaries), project_id, attempt_id, run_id)
        session.commit()
    ctx.mark("endpoints", stage_state,
             f"已探测 {len(summaries)} 个应用入口：" + ("全部必选入口就绪" if stage_state == "SUCCEEDED" else (hint or "入口未就绪"))[:200],
             progress=100, counters=counters, error=error, hint=hint)
    return {"attempt_id": attempt_id, "sandbox_id": sandbox_id, "deployment_run_id": run_id,
            "deployment_state": run_state, "endpoints": summaries, "endpoints_stage": stage_state,
            "can_access": counters.get("can_access", False), "manual": False}


def emit_endpoint_diag(stage_state: str, count: int, project_id: int, attempt_id: int, run_id: int | None) -> None:
    from app.diagnostics.emit import emit_event

    emit_event(
        "endpoint.probe.finished",
        f"编排入口探测完成：{count} 个入口，阶段 {stage_state}",
        category="timeline", source="orchestrator", origin="domain",
        outcome="SUCCEEDED" if stage_state == "SUCCEEDED" else ("BLOCKED" if stage_state == "BLOCKED" else "FAILED"),
        error_code="" if stage_state == "SUCCEEDED" else "ENDPOINT_NOT_READY",
        project_id=project_id, attempt_id=attempt_id, deployment_run_id=run_id, stage="endpoints",
        attributes={"endpoint_stage": stage_state, "total": count},
    )
