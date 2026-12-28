"""V3 交付工作台 API：草稿、预检、一次确认编排、交付包、应用入口、手工会话、工作台聚合。"""
from __future__ import annotations

import posixpath
import shutil
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select

from app.api.deployment import get_deployment_run
from app.api.validation import _attempt_extras, _attempt_out, _task
from app.audit import record_audit
from app.config import get_settings
from app.deps import CurrentUser, DbSession, ensure_project_access, ensure_project_capability
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint,
    Artifact,
    Customer,
    DeliveryBundle,
    EnvironmentProfile,
    EnvironmentSnapshot,
    ExecutionNode,
    Job,
    ManualInstallationSession,
    OSImage,
    Product,
    ProductVersion,
    Report,
    Sandbox,
    SandboxTemplate,
    StageOperation,
    ValidationAttempt,
    ValidationTask,
    utcnow,
)
from app.sandbox.service import sandbox_to_dict
from app.storage.local import storage
from app.validation import current_task_state
from app.workbench import access_session as access_session_service
from app.workbench import actions as action_service
from app.workbench import bundles as bundle_service
from app.workbench import endpoints as endpoint_service
from app.workbench import manual as manual_service
from app.workbench.drafts import task_out, validate_draft_references
from app.workbench.orchestrator import orchestrate_task
from app.workbench.planning import build_preflight, validate_draft
from app.workbench.state_contract import compute_workspace_state, refresh_attempt_aggregate

router = APIRouter(tags=["workbench"])
ACTIVE_JOB = {"QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED"}
FAILED_STAGES = {"FAILED": "查看失败", "BLOCKED": "查看阻断", "NEEDS_MANUAL_RECOVERY": "人工恢复"}
DONE_STATUSES = {"SIGNED", "PASS_IN_SCOPE", "CONDITIONAL"}


# --- 请求模型 --------------------------------------------------------------
class DraftPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_revision: int = Field(ge=0)
    draft: dict[str, Any]
    title: str | None = Field(default=None, max_length=160)


class PreflightBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_revision: int | None = None


class OrchestrateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_revision: int = Field(ge=0)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    confirm_note: str = Field(default="", max_length=2000)
    acknowledge_risks: bool = False
    template_id: int | None = Field(default=None, gt=0)
    node_id: int | None = Field(default=None, gt=0)
    ttl_hours: int | None = Field(default=None, ge=1, le=720)
    diagnostic: bool | None = None


class ResumeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    acknowledge_recovery: bool = False


class TaskActionBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    action: str = Field(min_length=1, max_length=32)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    draft_revision: int | None = None
    expected_state_revision: int | None = None
    acknowledge_risks: bool | None = None
    acknowledge_recovery: bool = False
    ttl_seconds: int | None = None
    endpoint_id: int | None = None


class BundleFileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: int = Field(gt=0)
    logical_path: str = Field(default="", max_length=512)
    role: str = Field(default="", max_length=16)


class BundleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=160)
    notes: str = Field(default="", max_length=4000)
    product_version_id: int | None = Field(default=None, gt=0)
    product_id: int | None = Field(default=None, gt=0)
    product_name: str = Field(default="", max_length=160)
    version_name: str = Field(default="", max_length=64)
    files: list[BundleFileIn] = Field(default_factory=list)


class BundleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    name: str | None = Field(default=None, max_length=160)
    notes: str | None = Field(default=None, max_length=4000)
    product_version_id: int | None = Field(default=None, gt=0)
    files: list[BundleFileIn] | None = None


class EndpointDeclare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=80)
    port: int = Field(ge=1, le=65535)
    protocol: str = Field(default="http", max_length=8)
    path: str = Field(default="/", max_length=256)
    guest_host: str = Field(default="127.0.0.1", max_length=64)
    attempt_id: int | None = Field(default=None, gt=0)
    sandbox_id: int | None = Field(default=None, gt=0)
    deployment_run_id: int | None = Field(default=None, gt=0)
    required: bool = True
    entry_kind: str = Field(default="web", max_length=16)
    expect_status: list[int] = Field(default_factory=list, max_length=20)
    health_path: str = Field(default="", max_length=256)
    tls_server_name: str = Field(default="", max_length=128)


class EndpointAccessBody(BaseModel):
    ttl_seconds: int | None = Field(default=None, ge=60, le=86400)


class ManualUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[dict[str, Any]] | None = None
    notes: str | None = Field(default=None, max_length=4000)


class ManualConvert(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=160)
    steps: list[dict[str, Any]] | None = None
    checks: list[dict[str, Any]] | None = None
    service: str = Field(default="", max_length=120)
    variables: dict[str, Any] | None = None


# --- 草稿与预检 ------------------------------------------------------------
@router.patch("/projects/{project_id}/validation-tasks/{task_id}/draft")
def patch_draft(project_id: int, task_id: int, payload: DraftPatch, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    task = session.get(ValidationTask, task_id, with_for_update=True)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)
    if payload.draft_revision != task.draft_revision:
        raise ApiError("STALE_DRAFT", f"草稿已被更新（当前版本 {task.draft_revision}），请刷新后继续", status_code=409,
                       details={"draft_revision": task.draft_revision})
    draft = validate_draft(payload.draft)
    validate_draft_references(session, project_id, draft)
    if payload.title is not None and payload.title.strip():
        task.title = payload.title.strip()[:160]
    task.draft = draft
    task.draft_revision += 1
    task.draft_updated_at = utcnow()
    record_audit(session, action="validation.draft_save", user=user, project_id=project_id,
                 object_type="validation_task", object_id=task.id,
                 detail={"draft_revision": task.draft_revision,
                         "snapshot_id": draft.get("snapshot_id"), "bundle_id": draft.get("bundle_id")})
    session.commit()
    return task_out(task)


@router.post("/projects/{project_id}/validation-tasks/{task_id}/preflight")
def preflight(project_id: int, task_id: int, payload: PreflightBody, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    if payload.draft_revision is not None and payload.draft_revision != task.draft_revision:
        raise ApiError("STALE_DRAFT", "草稿已更新，请刷新后查看最新就绪检查", status_code=409)
    result = build_preflight(session, project_id, task, user.id)
    session.rollback()
    return result


@router.post("/projects/{project_id}/validation-tasks/{task_id}/orchestrate")
def orchestrate(project_id: int, task_id: int, payload: OrchestrateBody, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    task = _task(session, project_id, task_id)
    result = orchestrate_task(session, project_id, task, user, payload.model_dump())
    attempt = session.get(ValidationAttempt, result["attempt_id"])
    return {**result, "attempt": _attempt_out(session, attempt) if attempt else None}


@router.post("/projects/{project_id}/validation-tasks/{task_id}/orchestrate/resume")
def resume(project_id: int, task_id: int, payload: ResumeBody, request: Request, user: CurrentUser, session: DbSession) -> dict:
    # 旧 resume 路径委托统一动作服务，避免第二套状态机（state-contract §6）
    return action_service.execute_task_action(
        session, project_id, task_id, user,
        {"action": "resume", "request_key": payload.request_key, "acknowledge_recovery": payload.acknowledge_recovery},
        ip=(request.client.host if request.client else "")[:64],
    )


@router.get("/projects/{project_id}/validation-tasks/{task_id}/state")
def task_state(project_id: int, task_id: int, request: Request, response: Response, user: CurrentUser, session: DbSession):
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    state = compute_workspace_state(session, project_id, task)
    etag = f'"state-{state["state_revision"]}"'
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-store"
    inm = (request.headers.get("if-none-match") or "").strip()
    if inm and inm != "*" and (inm == etag or inm.removeprefix("W/") == etag):
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-store"})
    return state


@router.post("/projects/{project_id}/validation-tasks/{task_id}/actions")
def task_action(project_id: int, task_id: int, payload: TaskActionBody, request: Request, response: Response,
                user: CurrentUser, session: DbSession) -> dict:
    result = action_service.execute_task_action(
        session, project_id, task_id, user, payload.model_dump(),
        ip=(request.client.host if request.client else "")[:64],
    )
    if result.get("duplicate"):
        response.headers["Idempotent-Replay"] = "true"
    return result


@router.get("/projects/{project_id}/validation-tasks/{task_id}/workspace")
def task_workspace(project_id: int, task_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    attempts = list(session.scalars(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id).order_by(ValidationAttempt.revision.desc()).limit(50)))
    current = next((row for row in attempts if row.revision == task.revision), None)
    extras = _attempt_extras(session, current)
    deployment = None
    if current is not None and current.deployment_run_id:
        try:
            deployment = get_deployment_run(project_id, current.deployment_run_id, user, session)
        except ApiError:
            deployment = None
    reports = []
    if current is not None and current.deployment_run_id:
        rows = session.scalars(select(Report).where(
            Report.deployment_run_id == current.deployment_run_id, Report.project_id == project_id
        ).order_by(Report.version.desc())).all()
        reports = [{"id": r.id, "version": r.version, "verdict": r.verdict, "title": r.title,
                    "created_at": r.created_at.isoformat(), "sha256": r.sha256} for r in rows]
    sandbox = session.get(Sandbox, current.sandbox_id) if current is not None and current.sandbox_id else None
    ws_state = compute_workspace_state(session, project_id, task, attempt=current)
    return {
        "task": task_out(task),
        "attempt": _attempt_out(session, current) if current else None,
        "attempts": [{"id": a.id, "revision": a.revision, "created_at": a.created_at.isoformat()} for a in attempts],
        **extras,
        "deployment": deployment,
        "sandbox": sandbox_to_dict(sandbox) if sandbox and sandbox.project_id == project_id else None,
        "reports": reports,
        "access_mode": "origin" if get_settings().app_access_domain.strip() else "path",
        "state": ws_state,
        "signoff": ws_state["signoff"],
        "endpoint_summary": ws_state["endpoint_summary"],
        "available_actions": ws_state["allowed_actions"],
    }


# --- 交付包 ----------------------------------------------------------------
@router.get("/projects/{project_id}/delivery-bundles")
def list_bundles(
    project_id: int, user: CurrentUser, session: DbSession, state: str = Query(default="", max_length=16),
    version_id: int | None = Query(default=None, gt=0), q: str = Query(default="", max_length=160),
) -> dict:
    ensure_project_access(session, user, project_id)
    query = select(DeliveryBundle).where(DeliveryBundle.project_id == project_id)
    if state:
        query = query.where(DeliveryBundle.state == state)
    if version_id:
        query = query.where(DeliveryBundle.product_version_id == version_id)
    if q.strip():
        query = query.where(DeliveryBundle.name.icontains(q.strip(), autoescape=True))
    rows = session.scalars(query.order_by(DeliveryBundle.id.desc()).limit(100)).all()
    items = []
    for row in rows:
        data = bundle_service.bundle_to_dict(row)
        if row.product_version_id:
            version = session.get(ProductVersion, row.product_version_id)
            product = session.get(Product, version.product_id) if version else None
            data["product_name"] = product.name if product else ""
            data["version_name"] = version.version if version else ""
        items.append(data)
    return {"items": items, "total": len(items)}


@router.post("/projects/{project_id}/delivery-bundles", status_code=201)
def create_bundle(project_id: int, payload: BundleCreate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    bundle = bundle_service.create_bundle(
        session, project_id=project_id, user=user, name=payload.name,
        files=[item.model_dump() for item in payload.files], version_id=payload.product_version_id,
        product_id=payload.product_id, product_name=payload.product_name, version_name=payload.version_name,
        notes=payload.notes,
    )
    record_audit(session, action="bundle.create", user=user, project_id=project_id, object_type="delivery_bundle",
                 object_id=bundle.id, detail={"files": len(bundle.files or []), "version": bundle.version})
    session.commit()
    return bundle_service.bundle_to_dict(bundle)


@router.get("/projects/{project_id}/delivery-bundles/{bundle_id}")
def get_bundle(project_id: int, bundle_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    bundle = bundle_service.resolve_bundle(session, project_id, bundle_id)
    data = bundle_service.bundle_to_dict(bundle)
    if bundle.product_version_id:
        version = session.get(ProductVersion, bundle.product_version_id)
        product = session.get(Product, version.product_id) if version else None
        data["product_name"] = product.name if product else ""
        data["version_name"] = version.version if version else ""
    files = []
    for item in data["files"]:
        artifact = session.get(Artifact, item["artifact_id"])
        files.append({
            **item,
            "artifact_state": artifact.state if artifact else "MISSING",
            "analysis_status": ((artifact.analysis or {}).get("status") if artifact else "MISSING"),
            "analysis": (artifact.analysis or {}) if artifact and artifact.kind not in {"docker-archive", "oci-image"} else {
                "status": (artifact.analysis or {}).get("status") if artifact else "MISSING",
                "architecture": (artifact.analysis or {}).get("architecture") if artifact else "",
                "architectures": (artifact.analysis or {}).get("architectures", []) if artifact else [],
                "details": {k: v for k, v in ((artifact.analysis or {}).get("details") or {}).items()
                            if k in {"format", "services", "ports", "has_install_script", "has_compose", "entries", "image_config", "package", "version"}},
                "errors": (artifact.analysis or {}).get("errors", []) if artifact else [],
                "warnings": (artifact.analysis or {}).get("warnings", []) if artifact else [],
            },
        })
    data["files"] = files
    return data


@router.put("/projects/{project_id}/delivery-bundles/{bundle_id}")
def update_bundle(project_id: int, bundle_id: int, payload: BundleUpdate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    bundle = bundle_service.resolve_bundle(session, project_id, bundle_id)
    bundle = bundle_service.update_bundle(
        session, bundle, expected_revision=payload.expected_revision, name=payload.name, notes=payload.notes,
        files=[item.model_dump() for item in payload.files] if payload.files is not None else None,
        product_version_id=payload.product_version_id,
    )
    record_audit(session, action="bundle.update", user=user, project_id=project_id, object_type="delivery_bundle",
                 object_id=bundle.id, detail={"revision": bundle.revision})
    session.commit()
    return bundle_service.bundle_to_dict(bundle)


@router.post("/projects/{project_id}/delivery-bundles/{bundle_id}/publish")
def publish_bundle(project_id: int, bundle_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    bundle = bundle_service.resolve_bundle(session, project_id, bundle_id)
    bundle = bundle_service.publish_bundle(session, bundle, user)
    record_audit(session, action="bundle.publish", user=user, project_id=project_id, object_type="delivery_bundle",
                 object_id=bundle.id, detail={"manifest_sha256": bundle.manifest_sha256, "files": len(bundle.files or [])})
    session.commit()
    return bundle_service.bundle_to_dict(bundle)


@router.post("/projects/{project_id}/delivery-bundles/{bundle_id}/revise", status_code=201)
def revise_bundle(project_id: int, bundle_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    bundle = bundle_service.resolve_bundle(session, project_id, bundle_id)
    copy = bundle_service.revise_bundle(session, bundle, user)
    record_audit(session, action="bundle.revise", user=user, project_id=project_id, object_type="delivery_bundle",
                 object_id=copy.id, detail={"source_bundle_id": bundle.id, "version": copy.version})
    session.commit()
    return bundle_service.bundle_to_dict(copy)


@router.delete("/projects/{project_id}/delivery-bundles/{bundle_id}")
def delete_bundle(project_id: int, bundle_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除草稿交付包；已发布交付包作为历史证据不可删除。"""
    ensure_project_access(session, user, project_id, "engineer")
    bundle = bundle_service.resolve_bundle(session, project_id, bundle_id)
    if bundle.state != "draft":
        raise ApiError("BUNDLE_PUBLISHED", "已发布交付包不可删除，仅可删除草稿交付包", status_code=409)
    from app.models import DeploymentRun

    if session.scalar(select(func.count()).select_from(DeploymentRun).where(DeploymentRun.bundle_id == bundle.id)):
        raise ApiError("BUNDLE_REFERENCED", "交付包已被部署运行引用，不能删除", status_code=409)
    record_audit(session, action="bundle.delete", user=user, project_id=project_id, object_type="delivery_bundle",
                 object_id=bundle.id, detail={"name": bundle.name, "version": bundle.version})
    session.delete(bundle)
    session.commit()
    return {"deleted": bundle_id}


@router.get("/projects/{project_id}/artifacts/{artifact_id}/preview")
def preview_artifact_text(project_id: int, artifact_id: int, user: CurrentUser, session: DbSession) -> dict:
    """交付文件有限文本预览；敏感 .env 仅返回安全元数据（键名与大小）。"""
    ensure_project_access(session, user, project_id)
    artifact = session.get(Artifact, artifact_id)
    if artifact is None or artifact.project_id != project_id:
        raise ApiError("NOT_FOUND", "制品不存在", status_code=404)
    path = storage.object_path(artifact.storage_path)
    if not path.is_file():
        raise ApiError("NOT_FOUND", "制品文件缺失", status_code=404)
    name = posixpath.basename(artifact.name)
    lower = name.lower()
    is_env = lower.startswith(".env") or lower.endswith(".env")
    sensitive = is_env and not lower.endswith(".example") and not lower.endswith(".sample")
    with path.open("rb") as fh:
        raw = fh.read(64 * 1024 + 1)
    truncated = len(raw) > 64 * 1024
    text = raw[:64 * 1024].decode("utf-8", errors="replace")
    base = {"artifact_id": artifact.id, "name": artifact.name, "kind": artifact.kind, "sha256": artifact.sha256,
            "size_bytes": artifact.size_bytes, "truncated": truncated, "sensitive": sensitive}
    if sensitive:
        keys = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key = line.split("=", 1)[0].strip()
            if key and key not in keys:
                keys.append(key[:80])
        return {**base, "text": None, "keys": keys[:80],
                "message": "敏感环境变量文件仅显示键名；请使用占位值与受控凭据，不要把真实密钥提交到交付包"}
    if "\x00" in text[:4096]:
        return {**base, "text": None, "keys": [], "message": "二进制文件不提供文本预览"}
    return {**base, "text": text, "keys": []}


# --- 工作台聚合 ------------------------------------------------------------
@router.get("/projects/{project_id}/workbench")
def workbench_summary(project_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    online_nodes = session.scalars(select(ExecutionNode).where(
        ExecutionNode.enabled.is_(True), ExecutionNode.status == "ONLINE")).all()
    images = session.scalars(select(OSImage).where(
        (OSImage.project_id == project_id) | (OSImage.project_id.is_(None)))).all()
    templates = session.scalars(select(SandboxTemplate).where(SandboxTemplate.project_id == project_id)).all()
    verified_images = [image for image in images if image.verified]
    storage_free = shutil.disk_usage(get_settings().storage_path).free
    missing = []
    if not online_nodes:
        missing.append("在线执行节点")
    if not verified_images:
        missing.append("已实测系统镜像")
    if not templates:
        missing.append("环境模板")
    platform = {
        "ready": not missing, "missing": missing, "online_nodes": len(online_nodes),
        "verified_images": len(verified_images), "templates": len(templates),
        "storage_free_bytes": storage_free, "responsible": "平台管理员", "setup_page": "admin",
    }

    projection = current_task_state()
    query = (
        projection.add_columns(Customer.name)
        .outerjoin(EnvironmentSnapshot, and_(EnvironmentSnapshot.id == ValidationAttempt.binding["snapshot_id"].as_integer(),
                                             EnvironmentSnapshot.project_id == project_id))
        .outerjoin(EnvironmentProfile, EnvironmentProfile.id == EnvironmentSnapshot.profile_id)
        .outerjoin(Customer, and_(Customer.id == EnvironmentProfile.customer_id, Customer.project_id == project_id))
        .where(ValidationTask.project_id == project_id)
        .order_by(ValidationTask.id.desc()).limit(120)
    )
    rows = session.execute(query).all()
    task_ids = [task.id for task, *_ in rows]
    attempts = {a.task_id: a for a in session.scalars(
        select(ValidationAttempt).join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id).where(
            ValidationAttempt.task_id.in_(task_ids), ValidationAttempt.revision == ValidationTask.revision))} if task_ids else {}
    stages: dict[int, list[StageOperation]] = {}
    if attempts:
        for row in session.scalars(select(StageOperation).where(
                StageOperation.attempt_id.in_([a.id for a in attempts.values()])).order_by(StageOperation.id)):
            stages.setdefault(row.attempt_id, []).append(row)
    job_ids = set()
    for attempt in attempts.values():
        if attempt.sandbox_job_id:
            job_ids.add(attempt.sandbox_job_id)
        if attempt.deployment_job_id:
            job_ids.add(attempt.deployment_job_id)
        for row in stages.get(attempt.id, []):
            if row.job_id:
                job_ids.add(row.job_id)
    jobs = {job.id: job for job in session.scalars(select(Job).where(Job.id.in_(job_ids)))} if job_ids else {}

    from app.models import PreviewSession
    from app.workbench.endpoints import build_preview_url

    sandbox_ids = {a.sandbox_id for a in attempts.values() if a.sandbox_id}
    app_url_by_sandbox: dict[int, str] = {}
    if sandbox_ids:
        now = utcnow()
        running_ids = set(session.scalars(select(Sandbox.id).where(
            Sandbox.id.in_(sandbox_ids), Sandbox.state == "RUNNING")).all())
        ep_rows = list(session.scalars(select(ApplicationEndpoint).where(
            ApplicationEndpoint.sandbox_id.in_(running_ids),
            ApplicationEndpoint.probe_status == "REACHABLE",
        ).order_by(ApplicationEndpoint.id)).all()) if running_ids else []
        if ep_rows:
            ep_by_id = {ep.id: ep for ep in ep_rows}
            pv_rows = list(session.scalars(select(PreviewSession).where(
                PreviewSession.endpoint_id.in_(ep_by_id.keys()),
                PreviewSession.state == "ACTIVE",
            ).order_by(PreviewSession.created_at.desc())).all())
            best_pv: dict[int, PreviewSession] = {}
            for pv in pv_rows:
                if pv.endpoint_id not in ep_by_id or (pv.expires_at and pv.expires_at <= now):
                    continue
                prev = best_pv.get(pv.endpoint_id)
                if prev is None or (prev.access_mode != "origin" and pv.access_mode == "origin"):
                    best_pv[pv.endpoint_id] = pv
            for ep in ep_rows:
                if ep.sandbox_id in app_url_by_sandbox or ep.id not in best_pv:
                    continue
                url = build_preview_url(best_pv[ep.id], path=ep.path)
                if url:
                    app_url_by_sandbox[ep.sandbox_id] = url

    groups: dict[str, list[dict]] = {"needs_action": [], "in_progress": [], "recent_done": []}
    for task, phase, status, pending, customer_name in rows:
        attempt = attempts.get(task.id)
        attempt_stages = stages.get(attempt.id, []) if attempt else []
        attempt_jobs = [jobs[jid] for jid in ({attempt.sandbox_job_id, attempt.deployment_job_id} |
                                              {row.job_id for row in attempt_stages}) if jid in jobs] if attempt else []
        job_active = any(job.status in ACTIVE_JOB for job in attempt_jobs)
        failed_stage = next((row for row in reversed(attempt_stages) if row.state in FAILED_STAGES), None)
        waiting_manual = next((row for row in attempt_stages if row.stage == "deploy" and row.state == "WAITING_MANUAL"), None)
        binding = (attempt.binding or {}) if attempt else {}
        latest_stage = next((row for row in reversed(attempt_stages) if row.state not in {"PENDING", "SKIPPED"}), None)
        entry = {
            "id": task.id, "title": task.title, "mode": task.mode, "phase": phase, "status": status,
            "pending_acceptance": bool(pending), "customer_name": customer_name or "",
            "product_name": binding.get("product_name", ""), "version_name": binding.get("version_name", ""),
            "snapshot_alias": binding.get("snapshot_alias", ""),
            "attempt_id": attempt.id if attempt else None, "revision": attempt.revision if attempt else None,
            "sandbox_id": attempt.sandbox_id if attempt else None,
            "app_url": app_url_by_sandbox.get(attempt.sandbox_id) if attempt else None,
            "deployment_run_id": attempt.deployment_run_id if attempt else None,
            "report_id": None, "draft_revision": task.draft_revision,
            "has_draft": bool(task.draft), "active_job": job_active,
            "stage": latest_stage.stage if latest_stage else "",
            "stage_state": latest_stage.state if latest_stage else "",
            "stage_progress": latest_stage.progress if latest_stage else 0,
            "hint": (failed_stage.recovery_hint if failed_stage else (waiting_manual.recovery_hint if waiting_manual else "")),
            "created_at": task.created_at.isoformat(),
            "updated_at": (task.draft_updated_at or task.updated_at).isoformat(),
            "binding": {"snapshot_id": binding.get("snapshot_id"), "bundle_id": binding.get("bundle_id"),
                        "product_version_id": binding.get("product_version_id")},
        }
        if attempt and attempt.deployment_run_id:
            report = session.scalar(select(Report).where(
                Report.deployment_run_id == attempt.deployment_run_id, Report.project_id == project_id
            ).order_by(Report.version.desc()).limit(1))
            entry["report_id"] = report.id if report else None
        # 分类与下一步
        if pending:
            entry["action"] = {"kind": "task", "label": "继续验收"}
            groups["needs_action"].append(entry)
        elif failed_stage is not None:
            entry["action"] = {"kind": "task", "label": FAILED_STAGES[failed_stage.state]}
            groups["needs_action"].append(entry)
        elif waiting_manual is not None:
            entry["action"] = {"kind": "manual", "label": "继续安装"}
            groups["needs_action"].append(entry)
        elif attempt is None:
            entry["action"] = {"kind": "draft", "label": "继续完善草稿" if entry["has_draft"] else "开始准备"}
            groups["needs_action"].append(entry)
        elif job_active:
            entry["action"] = {"kind": "progress", "label": "查看进度"}
            groups["in_progress"].append(entry)
        elif status in DONE_STATUSES or entry["report_id"] is not None:
            entry["action"] = {"kind": "task", "label": "查看结果"}
            groups["recent_done"].append(entry)
        elif status in {"BLOCKED", "FAILED", "CHECKS_FAILED", "ERROR", "NEEDS_MANUAL_RECOVERY"}:
            entry["action"] = {"kind": "task", "label": "查看问题"}
            groups["needs_action"].append(entry)
        else:
            entry["action"] = {"kind": "progress", "label": "查看进度"}
            groups["in_progress"].append(entry)
    recent_tasks = [
        {"id": task.id, "title": task.title, "mode": task.mode,
         "customer_name": customer_name or "", "product_name": (attempts.get(task.id).binding or {}).get("product_name", "") if attempts.get(task.id) else "",
         "version_name": (attempts.get(task.id).binding or {}).get("version_name", "") if attempts.get(task.id) else "",
         "snapshot_id": (attempts.get(task.id).binding or {}).get("snapshot_id") if attempts.get(task.id) else None,
         "bundle_id": (attempts.get(task.id).binding or {}).get("bundle_id") if attempts.get(task.id) else None,
         "deploy_mode": (attempts.get(task.id).binding or {}).get("deploy_mode") if attempts.get(task.id) else "",
         "created_at": task.created_at.isoformat()}
        for task, phase, status, pending, customer_name in rows[:30]
        if task.id in attempts
    ]
    return {
        "platform": platform,
        "counts": {key: len(value) for key, value in groups.items()},
        **groups,
        "recent_tasks": recent_tasks,
        "generated_at": utcnow().isoformat(),
    }


# --- 应用入口 --------------------------------------------------------------
def _endpoint_out(session: DbSession, endpoint: ApplicationEndpoint, user=None) -> dict:
    return endpoint_service.endpoint_with_access(session, endpoint, user=user)


@router.get("/projects/{project_id}/application-endpoints")
def list_endpoints(project_id: int, user: CurrentUser, session: DbSession,
                   attempt_id: int | None = Query(default=None, gt=0),
                   sandbox_id: int | None = Query(default=None, gt=0)) -> list[dict]:
    ensure_project_access(session, user, project_id)
    query = select(ApplicationEndpoint).where(ApplicationEndpoint.project_id == project_id)
    if attempt_id:
        query = query.where(ApplicationEndpoint.attempt_id == attempt_id)
    if sandbox_id:
        query = query.where(or_(
            ApplicationEndpoint.sandbox_id == sandbox_id,
            ApplicationEndpoint.attempt_id.in_(select(ValidationAttempt.id).where(ValidationAttempt.sandbox_id == sandbox_id)),
        ))
    return [_endpoint_out(session, row, user) for row in session.scalars(query.order_by(ApplicationEndpoint.id)).all()]


@router.post("/projects/{project_id}/application-endpoints", status_code=201)
def declare_endpoint(project_id: int, payload: EndpointDeclare, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    attempt = None
    if payload.attempt_id:
        attempt = session.get(ValidationAttempt, payload.attempt_id)
        task = session.get(ValidationTask, attempt.task_id) if attempt else None
        if attempt is None or task is None or task.project_id != project_id or attempt.revision != task.revision:
            raise ApiError("NOT_FOUND", "验证尝试不存在或不是当前尝试", status_code=404)
    sandbox_id = payload.sandbox_id or (attempt.sandbox_id if attempt else None)
    if sandbox_id is None:
        raise ApiError("INVALID_REQUEST", "需要指定尝试或运行中的沙箱", status_code=422)
    endpoint = endpoint_service.create_endpoint(
        session, project_id=project_id, user=user, attempt=attempt, sandbox_id=sandbox_id,
        deployment_run_id=payload.deployment_run_id or (attempt.deployment_run_id if attempt else None),
        name=payload.name, port=payload.port, protocol=payload.protocol, path=payload.path,
        guest_host=payload.guest_host, source="declared", required=payload.required,
        entry_kind=payload.entry_kind, expect_status=payload.expect_status,
        health_path=payload.health_path, tls_server_name=payload.tls_server_name,
    )
    record_audit(session, action="endpoint.declare", user=user, project_id=project_id,
                 object_type="application_endpoint", object_id=endpoint.id, detail={"port": endpoint.port, "path": endpoint.path})
    session.commit()
    return _endpoint_out(session, endpoint, user)


@router.post("/projects/{project_id}/application-endpoints/{endpoint_id}/probe")
def probe_endpoint_api(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    endpoint = session.get(ApplicationEndpoint, endpoint_id)
    if endpoint is None or endpoint.project_id != project_id:
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)
    detail = endpoint_service.probe_endpoint(session, endpoint)
    if endpoint.attempt_id:
        att = session.get(ValidationAttempt, endpoint.attempt_id)
        task = session.get(ValidationTask, att.task_id) if att else None
        if att is not None and task is not None and att.revision == task.revision:
            endpoint_service.sync_endpoints_stage(session, att, task, user)
            refresh_attempt_aggregate(session, att, force_bump=False)
    record_audit(session, action="endpoint.probe", user=user, project_id=project_id,
                 object_type="application_endpoint", object_id=endpoint.id, detail={"status": endpoint.probe_status})
    session.commit()
    return {**_endpoint_out(session, endpoint, user), "detail": detail}


@router.post("/projects/{project_id}/application-endpoints/{endpoint_id}/access")
def endpoint_access(project_id: int, endpoint_id: int, user: CurrentUser,
                    session: DbSession, request: Request, payload: EndpointAccessBody | None = None) -> dict:
    ensure_project_capability(session, user, project_id, "endpoint.access")
    endpoint = session.get(ApplicationEndpoint, endpoint_id)
    if endpoint is None or endpoint.project_id != project_id:
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)
    return access_session_service.issue_user_access(
        session, endpoint, user, ttl_seconds=payload.ttl_seconds if payload else None,
        ip=(request.client.host if request.client else "")[:64],
    )


@router.delete("/projects/{project_id}/application-endpoints/{endpoint_id}/access")
def endpoint_access_revoke(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession,
                           scope: str = Query(default="all")) -> dict:
    if scope not in {"all", "mine"}:
        raise ApiError("INVALID_REQUEST", "scope 仅支持 all 或 mine", status_code=422)
    if scope == "mine":
        ensure_project_capability(session, user, project_id, "endpoint.access")
    else:
        ensure_project_access(session, user, project_id, "delivery")
    endpoint = session.get(ApplicationEndpoint, endpoint_id)
    if endpoint is None or endpoint.project_id != project_id:
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)
    revoked = endpoint_service.revoke_endpoint_access(session, endpoint, user, scope=scope)
    endpoint = session.get(ApplicationEndpoint, endpoint_id, populate_existing=True)
    return {"endpoint_id": endpoint_id, "revoked": revoked,
            "access_state": endpoint.access_state if endpoint else "revoked", "scope": scope}


@router.delete("/projects/{project_id}/application-endpoints/{endpoint_id}")
def delete_endpoint(project_id: int, endpoint_id: int, user: CurrentUser, session: DbSession) -> dict:
    """删除应用入口：先撤销全部会话并释放中继，标记入口配置变更使签验需复核，再移除入口记录。"""
    ensure_project_access(session, user, project_id, "engineer")
    endpoint = session.scalar(select(ApplicationEndpoint).where(
        ApplicationEndpoint.id == endpoint_id, ApplicationEndpoint.project_id == project_id).with_for_update())
    if endpoint is None:
        raise ApiError("NOT_FOUND", "应用入口不存在", status_code=404)
    dep_run_id = endpoint.deployment_run_id
    endpoint_service.revoke_endpoint_access(session, endpoint, user, commit=False)
    endpoint_service.mark_entry_config_changed(session, endpoint, user, run_id=dep_run_id)
    record_audit(session, action="endpoint.delete", user=user, project_id=project_id,
                 object_type="application_endpoint", object_id=endpoint_id, detail={"name": endpoint.name, "port": endpoint.port})
    session.delete(endpoint)
    session.commit()
    return {"deleted": endpoint_id}


@router.post("/projects/{project_id}/application-endpoints/suggest")
def suggest_endpoints_api(project_id: int, user: CurrentUser, session: DbSession,
                          attempt_id: int | None = Query(default=None, gt=0),
                          sandbox_id: int | None = Query(default=None, gt=0)) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    if attempt_id:
        attempt = session.get(ValidationAttempt, attempt_id)
        if attempt is None or (attempt.binding or {}).get("product_version_id") is None:
            pass
        task = session.get(ValidationTask, attempt.task_id) if attempt else None
        if attempt is None or task is None or task.project_id != project_id:
            raise ApiError("NOT_FOUND", "验证尝试不存在", status_code=404)
        sandbox_id = attempt.sandbox_id
    sandbox = session.get(Sandbox, sandbox_id) if sandbox_id else None
    if sandbox is None or sandbox.project_id != project_id:
        raise ApiError("NOT_FOUND", "沙箱不存在", status_code=404)
    if sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，无法发现监听端口", status_code=409)
    candidates = endpoint_service.suggest_endpoints(session, sandbox)
    existing = {row.port for row in session.scalars(select(ApplicationEndpoint).where(
        ApplicationEndpoint.sandbox_id == sandbox.id))}
    return {"sandbox_id": sandbox.id, "candidates": [row for row in candidates if row["port"] not in existing],
            "note": "仅推荐真实监听到的业务端口，不自动暴露；请选择后声明为应用入口"}


# --- 手工安装会话 ----------------------------------------------------------
@router.get("/projects/{project_id}/validation-tasks/{task_id}/manual-session")
def get_manual_session(project_id: int, task_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id)
    task = _task(session, project_id, task_id)
    attempt = session.scalar(select(ValidationAttempt).where(
        ValidationAttempt.task_id == task.id, ValidationAttempt.revision == task.revision))
    row = session.scalar(select(ManualInstallationSession).where(
        ManualInstallationSession.attempt_id == attempt.id).order_by(ManualInstallationSession.id.desc()).limit(1)) if attempt else None
    return {"session": manual_service.session_to_dict(row) if row else None}


@router.patch("/projects/{project_id}/manual-sessions/{session_id}")
def patch_manual_session(project_id: int, session_id: int, payload: ManualUpdate, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    row = session.get(ManualInstallationSession, session_id, with_for_update=True)
    if row is None or row.project_id != project_id:
        raise ApiError("NOT_FOUND", "手工会话不存在", status_code=404)
    if row.operator_id != user.id and user.role != "admin":
        raise ApiError("FORBIDDEN", "只有会话操作人或管理员可以修改手工会话记录", status_code=403)
    manual_service.update_manual_session(session, row, steps=payload.steps, notes=payload.notes, user=user)
    record_audit(session, action="manual.session_update", user=user, project_id=project_id,
                 object_type="manual_session", object_id=row.id, detail={"steps": len(row.steps or [])})
    session.commit()
    return manual_service.session_to_dict(row)


@router.post("/projects/{project_id}/manual-sessions/{session_id}/verify")
def verify_manual_session(project_id: int, session_id: int, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    row = session.get(ManualInstallationSession, session_id, with_for_update=True)
    if row is None or row.project_id != project_id:
        raise ApiError("NOT_FOUND", "手工会话不存在", status_code=404)
    return manual_service.verify_manual_session(session, row, user)


@router.post("/projects/{project_id}/manual-sessions/{session_id}/convert")
def convert_manual_session(project_id: int, session_id: int, payload: ManualConvert, user: CurrentUser, session: DbSession) -> dict:
    ensure_project_access(session, user, project_id, "engineer")
    row = session.get(ManualInstallationSession, session_id, with_for_update=True)
    if row is None or row.project_id != project_id:
        raise ApiError("NOT_FOUND", "手工会话不存在", status_code=404)
    recipe = manual_service.convert_manual_to_recipe(session, row, user, payload.model_dump())
    return {"recipe_id": recipe.id, "name": recipe.name, "mode": recipe.mode, "version": recipe.version, "state": recipe.state}
