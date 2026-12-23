from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.audit import record_audit
from app.compatibility.engine import run_compatibility, validate_rules
from app.compatibility.plan import build_plan
from app.deps import CurrentUser, DbSession, ensure_project_access
from app.errors import ApiError
from app.models import (
    Artifact,
    CompatibilityRun,
    DeploymentContractVersion,
    EnvironmentSnapshot,
    Product,
    ProductVersion,
    ReproductionPlan,
    SandboxTemplate,
    utcnow,
)
from app.sandbox.provisioning import SystemProfile
from app.validation import lock_attempt, match_binding

router = APIRouter(tags=["compatibility"])


class ContractCreate(BaseModel):
    rules: list[dict[str, Any]] = Field(min_length=1)


class RunCreate(BaseModel):
    snapshot_id: int
    contract_version_id: int
    product_version_id: int
    artifact_id: int | None = None
    validation_attempt_id: int | None = None


class PlanCreate(BaseModel):
    run_id: int
    validation_attempt_id: int | None = None


class PlanConfirm(BaseModel):
    note: str = Field(default="", max_length=2000)
    validation_attempt_id: int | None = None


class PlanRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validation_attempt_id: int | None = Field(default=None, gt=0)
    node_id: int | None = Field(default=None, gt=0)
    template_id: int | None = Field(default=None, gt=0)
    system_profile: SystemProfile | None = None
    reason: str = Field(default="", max_length=1000)


def contract_to_dict(contract: DeploymentContractVersion) -> dict[str, Any]:
    return {
        "id": contract.id,
        "product_version_id": contract.product_version_id,
        "version": contract.version,
        "state": contract.state,
        "rules": contract.rules,
        "content_sha256": contract.content_sha256,
        "published_at": contract.published_at.isoformat() if contract.published_at else None,
        "created_at": contract.created_at.isoformat() if contract.created_at else None,
    }


@router.get("/projects/{project_id}/product-versions/{version_id}/contracts")
def list_contracts(project_id: int, version_id: int, user: CurrentUser, session: DbSession) -> list[dict]:
    ensure_project_access(session, user, project_id)
    rows = session.scalars(
        select(DeploymentContractVersion)
        .where(DeploymentContractVersion.project_id == project_id, DeploymentContractVersion.product_version_id == version_id)
        .order_by(DeploymentContractVersion.version)
    ).all()
    return [contract_to_dict(c) for c in rows]


@router.post("/projects/{project_id}/product-versions/{version_id}/contracts", status_code=201)
def create_contract(
    project_id: int, version_id: int, payload: ContractCreate, user: CurrentUser, session: DbSession
) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    version = session.get(ProductVersion, version_id)
    if version is None:
        raise ApiError("NOT_FOUND", "产品版本不存在", status_code=404)
    product = session.get(Product, version.product_id)
    if product is None or product.project_id != project_id:
        raise ApiError("NOT_FOUND", "产品版本不属于当前项目", status_code=404)
    errors = validate_rules(payload.rules)
    if errors:
        raise ApiError("INVALID_CONTRACT", "契约规则校验失败", status_code=422, details={"errors": errors})
    latest = session.scalar(
        select(func.max(DeploymentContractVersion.version)).where(
            DeploymentContractVersion.product_version_id == version_id
        )
    )
    contract = DeploymentContractVersion(
        project_id=project_id,
        product_version_id=version_id,
        version=int(latest or 0) + 1,
        state="draft",
        rules=payload.rules,
        created_by=user.id,
    )
    session.add(contract)
    session.flush()
    record_audit(session, action="contract.create", user=user, project_id=project_id, object_type="contract", object_id=contract.id)
    session.commit()
    return contract_to_dict(contract)


@router.get("/projects/{project_id}/contracts/{contract_id}")
def get_contract(project_id: int, contract_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    contract = session.get(DeploymentContractVersion, contract_id)
    if contract is None or contract.project_id != project_id:
        raise ApiError("NOT_FOUND", "契约版本不存在", status_code=404)
    return contract_to_dict(contract)


@router.put("/projects/{project_id}/contracts/{contract_id}")
def update_contract(project_id: int, contract_id: int, payload: ContractCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    contract = session.get(DeploymentContractVersion, contract_id)
    if contract is None or contract.project_id != project_id:
        raise ApiError("NOT_FOUND", "契约版本不存在", status_code=404)
    if contract.state != "draft":
        raise ApiError("IMMUTABLE", "已发布契约不可原位修改，请创建新版本", status_code=409)
    errors = validate_rules(payload.rules)
    if errors:
        raise ApiError("INVALID_CONTRACT", "契约规则校验失败", status_code=422, details={"errors": errors})
    contract.rules = payload.rules
    record_audit(session, action="contract.update", user=user, project_id=project_id, object_type="contract", object_id=contract.id)
    session.commit()
    return contract_to_dict(contract)


@router.post("/projects/{project_id}/contracts/{contract_id}/publish")
def publish_contract(project_id: int, contract_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    contract = session.get(DeploymentContractVersion, contract_id)
    if contract is None or contract.project_id != project_id:
        raise ApiError("NOT_FOUND", "契约版本不存在", status_code=404)
    if contract.state == "published":
        return contract_to_dict(contract)
    errors = validate_rules(contract.rules or [])
    if errors:
        raise ApiError("INVALID_CONTRACT", "契约规则校验失败", status_code=422, details={"errors": errors})
    canonical = json.dumps(contract.rules, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    contract.content_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    contract.state = "published"
    contract.published_at = utcnow()
    contract.published_by = user.id
    record_audit(
        session,
        action="contract.publish",
        user=user,
        project_id=project_id,
        object_type="contract",
        object_id=contract.id,
        detail={"sha256": contract.content_sha256, "version": contract.version},
    )
    session.commit()
    return contract_to_dict(contract)


def run_to_dict(run: CompatibilityRun, *, include_items: bool = True) -> dict[str, Any]:
    payload = {
        "id": run.id,
        "snapshot_id": run.snapshot_id,
        "contract_version_id": run.contract_version_id,
        "product_version_id": run.product_version_id,
        "artifact_id": run.artifact_id,
        "engine_version": run.engine_version,
        "state": run.state,
        "summary": run.summary or {},
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if include_items:
        payload["items"] = [
            {
                "rule_id": item.rule_id,
                "title": item.title,
                "result": item.result,
                "severity": item.severity,
                "actual": item.actual,
                "expected": item.expected,
                "comparator": item.comparator,
                "comparator_version": item.comparator_version,
                "evidence": item.evidence,
                "remediation": item.remediation,
                "reason": item.reason,
            }
            for item in run.items
        ]
    return payload


@router.post("/projects/{project_id}/compatibility-runs", status_code=201)
def create_compatibility_run(project_id: int, payload: RunCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    attempt = lock_attempt(session, project_id, payload.validation_attempt_id)
    match_binding(attempt, snapshot_id=payload.snapshot_id, contract_version_id=payload.contract_version_id,
                  product_version_id=payload.product_version_id, artifact_id=payload.artifact_id)
    if attempt and attempt.compatibility_run_id:
        return run_to_dict(session.get(CompatibilityRun, attempt.compatibility_run_id))
    snapshot = session.get(EnvironmentSnapshot, payload.snapshot_id)
    if snapshot is None or snapshot.project_id != project_id:
        raise ApiError("NOT_FOUND", "环境快照不存在", status_code=404)
    contract = session.get(DeploymentContractVersion, payload.contract_version_id)
    if contract is None or contract.project_id != project_id:
        raise ApiError("NOT_FOUND", "契约版本不存在", status_code=404)
    if contract.state != "published":
        raise ApiError("CONTRACT_NOT_PUBLISHED", "只能使用已发布契约做兼容性分析", status_code=409)
    version = session.get(ProductVersion, payload.product_version_id)
    if version is None or version.id != contract.product_version_id:
        raise ApiError("INVALID_REQUEST", "产品版本与契约不匹配", status_code=400)
    artifact = None
    if payload.artifact_id is not None:
        artifact = session.get(Artifact, payload.artifact_id)
        if artifact is None or artifact.project_id != project_id:
            raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
        if artifact.product_version_id not in (None, version.id):
            raise ApiError("INVALID_REQUEST", "制品与产品版本不匹配", status_code=400)
    run = run_compatibility(
        session,
        project_id=project_id,
        snapshot=snapshot,
        contract=contract,
        artifact=artifact,
        product_version=version,
        created_by=user.id,
    )
    if attempt:
        attempt.compatibility_run_id = run.id
    record_audit(
        session,
        action="compatibility.run",
        user=user,
        project_id=project_id,
        object_type="compatibility_run",
        object_id=run.id,
        detail={"conclusion": run.summary.get("conclusion")},
    )
    session.commit()
    return run_to_dict(run)


@router.get("/projects/{project_id}/compatibility-runs")
def list_runs(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    number: int | None = Query(default=None, gt=0, le=2147483647),
    conclusion: Literal["PASS", "PASS_WITH_RISK", "BLOCKED", "UNVERIFIED", "UNKNOWN"] | None = None,
    sort: Literal["newest", "oldest"] = "newest",
) -> dict:
    ensure_project_access(session, user, project_id)
    rules = [CompatibilityRun.project_id == project_id]
    if number is not None:
        rules.append(CompatibilityRun.id == number)
    if conclusion:
        rules.append(CompatibilityRun.summary["conclusion"].as_string() == conclusion)
    total = session.scalar(
        select(func.count(CompatibilityRun.id)).where(*rules)
    ) or 0
    rows = session.scalars(
        select(CompatibilityRun)
        .where(*rules)
        .order_by(CompatibilityRun.id.asc() if sort == "oldest" else CompatibilityRun.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "items": [run_to_dict(r, include_items=False) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/projects/{project_id}/compatibility-runs/{run_id}")
def get_run(project_id: int, run_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    run = session.get(CompatibilityRun, run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "兼容性分析不存在", status_code=404)
    return run_to_dict(run)


def plan_review_reasons(plan: ReproductionPlan) -> list[str]:
    reasons = set((plan.plan or {}).get("blocking_reasons", []))
    reasons.update(item["rule_id"] for item in (plan.items or [])
                   if item.get("severity") == "blocker" and item.get("result") == "UNVERIFIED" and item.get("rule_id"))
    return sorted(reasons)


def plan_to_dict(plan: ReproductionPlan) -> dict[str, Any]:
    reasons = plan_review_reasons(plan)
    return {
        "id": plan.id,
        "run_id": plan.run_id,
        "snapshot_id": plan.snapshot_id,
        "product_version_id": plan.product_version_id,
        "os_image_id": plan.os_image_id,
        "route": plan.route,
        "state": "DRAFT_MANUAL_REVIEW" if plan.state == "DRAFT" and reasons else plan.state,
        "plan": {**(plan.plan or {}), "blocking_reasons": reasons},
        "items": plan.items,
        "confirm_note": plan.confirm_note,
        "confirmed_at": plan.confirmed_at.isoformat() if plan.confirmed_at else None,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
    }


@router.post("/projects/{project_id}/reproduction-plans", status_code=201)
def create_plan(project_id: int, payload: PlanCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    attempt = lock_attempt(session, project_id, payload.validation_attempt_id, parent=("compatibility_run_id", payload.run_id))
    if attempt and attempt.plan_id:
        return plan_to_dict(session.get(ReproductionPlan, attempt.plan_id))
    run = session.get(CompatibilityRun, payload.run_id)
    if run is None or run.project_id != project_id:
        raise ApiError("NOT_FOUND", "兼容性分析不存在", status_code=404)
    if run.summary.get("conclusion") == "BLOCKED":
        raise ApiError(
            "BLOCKED_BY_PRECHECK",
            "存在 BLOCKER 硬性不满足项，不能生成目标环境复现计划；请另建诊断/整改任务",
            status_code=409,
            details={"items": run.summary.get("blocker_failed", [])},
        )
    snapshot = session.get(EnvironmentSnapshot, run.snapshot_id)
    version = session.get(ProductVersion, run.product_version_id)
    assert snapshot is not None and version is not None
    plan = build_plan(
        session,
        project_id=project_id,
        run=run,
        snapshot=snapshot,
        product_version=version,
        created_by=user.id,
    )
    if attempt:
        attempt.plan_id = plan.id
    record_audit(
        session,
        action="plan.create",
        user=user,
        project_id=project_id,
        object_type="reproduction_plan",
        object_id=plan.id,
        detail={"route": plan.route, "blocking": plan.plan.get("blocking_reasons")},
    )
    session.commit()
    return plan_to_dict(plan)


@router.get("/projects/{project_id}/reproduction-plans")
def list_plans(
    project_id: int, user: CurrentUser, session: DbSession, page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100),
    number: int | None = Query(default=None, gt=0, le=2147483647),
    state: Literal["DRAFT", "CONFIRMED", "SUPERSEDED"] | None = None,
    sort: Literal["newest", "oldest"] = "newest",
) -> dict:
    ensure_project_access(session, user, project_id)
    rules = [ReproductionPlan.project_id == project_id]
    if number is not None:
        rules.append(ReproductionPlan.id == number)
    if state:
        rules.append(ReproductionPlan.state == state)
    total = session.scalar(
        select(func.count(ReproductionPlan.id)).where(*rules)
    ) or 0
    rows = session.scalars(
        select(ReproductionPlan)
        .where(*rules)
        .order_by(ReproductionPlan.id.asc() if sort == "oldest" else ReproductionPlan.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {"items": [plan_to_dict(p) for p in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/projects/{project_id}/reproduction-plans/{plan_id}")
def get_plan(project_id: int, plan_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    plan = session.get(ReproductionPlan, plan_id)
    if plan is None or plan.project_id != project_id:
        raise ApiError("NOT_FOUND", "复现计划不存在", status_code=404)
    return plan_to_dict(plan)


@router.post("/projects/{project_id}/reproduction-plans/{plan_id}/confirm")
def confirm_plan(project_id: int, plan_id: int, payload: PlanConfirm, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    lock_attempt(session, project_id, payload.validation_attempt_id, parent=("plan_id", plan_id))
    plan = session.get(ReproductionPlan, plan_id, with_for_update=True)
    if plan is None or plan.project_id != project_id:
        raise ApiError("NOT_FOUND", "复现计划不存在", status_code=404)
    if plan.state == "CONFIRMED":
        return plan_to_dict(plan)
    if plan.state not in {"DRAFT", "DRAFT_MANUAL_REVIEW"}:
        raise ApiError("PLAN_NOT_CURRENT", "此计划已被替换，请确认当前版本", status_code=409)
    blocking = plan_review_reasons(plan)
    if (blocking or (plan.plan or {}).get("controlled_adjustments")) and not payload.note.strip():
        raise ApiError(
            "PLAN_BLOCKING_REQUIRES_ACK",
            "计划存在阻断项/偏离项，确认时必须填写确认说明（说明为何仍继续以及后续处理）",
            status_code=409,
            details={"blocking_reasons": blocking},
        )
    plan.state = "CONFIRMED"
    plan.confirm_note = payload.note
    plan.confirmed_by = user.id
    plan.confirmed_at = utcnow()
    record_audit(
        session,
        action="plan.confirm",
        user=user,
        project_id=project_id,
        object_type="reproduction_plan",
        object_id=plan.id,
        detail={"blocking": blocking, "note": payload.note[:500]},
    )
    session.commit()
    return plan_to_dict(plan)


@router.post("/projects/{project_id}/reproduction-plans/{plan_id}/revise", status_code=201)
def revise_plan(project_id: int, plan_id: int, payload: PlanRevision, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    attempt = lock_attempt(session, project_id, payload.validation_attempt_id, parent=("plan_id", plan_id))
    previous = session.get(ReproductionPlan, plan_id, with_for_update=True)
    if previous is None or previous.project_id != project_id:
        raise ApiError("NOT_FOUND", "复现计划不存在", status_code=404)
    if previous.state not in {"DRAFT", "DRAFT_MANUAL_REVIEW"}:
        raise ApiError("PLAN_NOT_EDITABLE", "只有当前未确认的复现计划可重新生成", status_code=409)
    template = session.get(SandboxTemplate, payload.template_id) if payload.template_id is not None else None
    if payload.template_id is not None and (template is None or template.project_id != project_id):
        raise ApiError("NOT_FOUND", "当前项目找不到所选环境模板", status_code=404)
    profile = payload.system_profile
    if profile is not None and profile.startup_repairs is not None:
        raise ApiError("PLAN_INVALID_ADJUSTMENT", "复现计划只允许调整时区与 vm.swappiness", status_code=422)
    adjustments = profile.model_dump(exclude_none=True, exclude={"version"}) if profile is not None else {}
    reason = payload.reason.strip()
    if adjustments and not reason:
        raise ApiError("PLAN_ADJUSTMENT_REASON_REQUIRED", "受控参数调整需填写原因和适用范围", status_code=422)
    run = session.get(CompatibilityRun, previous.run_id)
    snapshot = session.get(EnvironmentSnapshot, previous.snapshot_id)
    version = session.get(ProductVersion, previous.product_version_id)
    assert run is not None and snapshot is not None and version is not None
    revised = build_plan(session, project_id=project_id, run=run, snapshot=snapshot, product_version=version,
                         created_by=user.id, preferred_node_id=payload.node_id, template=template,
                         adjustments=adjustments, adjustment_reason=reason)
    revised.plan = {**revised.plan, "supersedes_plan_id": previous.id}
    previous.state = "SUPERSEDED"
    if attempt:
        attempt.plan_id = revised.id
    record_audit(session, action="plan.revise", user=user, project_id=project_id, object_type="reproduction_plan",
                 object_id=revised.id, detail={"previous_plan_id": previous.id, "selected_node_id": revised.plan["selected_node_id"],
                                               "template_id": payload.template_id, "controlled_adjustments": adjustments})
    session.commit()
    return plan_to_dict(revised)
