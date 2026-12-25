"""系统管理、执行节点、审计、资源、预览授权与兼容性矩阵。"""
from __future__ import annotations

import re
import secrets
from typing import Any

from fastapi import Header
from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.audit import record_audit
from app.config import get_settings
from app.deps import ADMIN_ONLY_JOBS, CurrentUser, DbSession, ensure_project_access, require_admin
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    Artifact,
    AuditLog,
    CompatibilityRun,
    Customer,
    DeploymentRecipe,
    DeploymentRun,
    EnvironmentProfile,
    EnvironmentSnapshot,
    ExecutionNode,
    Job,
    PreviewSession,
    Product,
    ProductVersion,
    Project,
    ProjectMember,
    Report,
    ReproductionPlan,
    Reservation,
    Sandbox,
    User,
    ValidationTask,
    utcnow,
)
from app.security import seal_secret, token_hash
from app.validation import current_task_state

router = APIRouter(tags=["admin"])


class NodeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    endpoint: str = Field(min_length=1, max_length=256, description="unix:///run/vvp/agent.sock 或 tcp://host:port")
    kind: str = "host-agent"
    relay_host: str = Field(default="", max_length=253, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9.-]*)?$")
    agent_token: str = Field(default="", max_length=256, description="节点侧 Agent Bearer token（tcp:// 必填）")
    notes: str = ""


class NodeAdmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class ProjectSandboxQuota(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    count: int | None = Field(default=None, ge=0, le=10000)
    vcpu: int | None = Field(default=None, ge=0, le=1_000_000)
    memory_mb: int | None = Field(default=None, ge=0, le=1_000_000_000)
    disk_gb: int | None = Field(default=None, ge=0, le=1_000_000_000)


@router.get("/dashboard")
def dashboard(user: CurrentUser, session: DbSession, project_id: int | None = None) -> dict[str, Any]:
    project_quota = None
    if project_id is not None:
        project = ensure_project_access(session, user, project_id)
        project_quota = project.sandbox_quota or {}
        visible_projects = [project_id]
    else:
        visible_projects = select(Project.id).where(Project.archived.is_(False))
        if user.role != "admin":
            visible_projects = visible_projects.join(ProjectMember).where(ProjectMember.user_id == user.id)

    def count(model, **filters):
        stmt = select(func.count()).select_from(model).where(model.project_id.in_(visible_projects))
        for key, value in filters.items():
            stmt = stmt.where(getattr(model, key) == value)
        return session.scalar(stmt) or 0

    recent_reports = session.scalars(
        select(Report).where(Report.project_id.in_(visible_projects)).order_by(Report.id.desc()).limit(5)
    ).all()
    failed_states = ("FAILED", "TIMED_OUT", "NEEDS_MANUAL_RECOVERY")
    visible_jobs = [Job.project_id.in_(visible_projects)]
    if user.role != "admin":
        visible_jobs.append(Job.type.not_in(ADMIN_ONLY_JOBS))
    failed_jobs = session.scalars(
        select(Job)
        .where(*visible_jobs, Job.status.in_(failed_states))
        .order_by(Job.id.desc())
        .limit(5)
    ).all()
    job_counts = dict(session.execute(
        select(Job.status, func.count(Job.id)).where(*visible_jobs).group_by(Job.status)
    ).all())
    active_states = ("QUEUED", "CLAIMED", "RUNNING", "CANCEL_REQUESTED")
    reservations = session.execute(
        select(
            func.coalesce(func.sum(Reservation.vcpu), 0),
            func.coalesce(func.sum(Reservation.memory_mb), 0),
            func.coalesce(func.sum(Reservation.disk_gb), 0),
            func.count(Reservation.id),
        )
        .where(Reservation.state == "RESERVED", Reservation.project_id.in_(visible_projects))
    ).one()
    tasks = current_task_state().where(ValidationTask.project_id.in_(visible_projects)).subquery()
    task_counts = session.execute(select(
        func.count().filter(tasks.c.pending_acceptance), func.count().filter(tasks.c.status == "BLOCKED"),
    )).one()
    return {
        "counts": {
            "customers": count(Customer),
            "environment_profiles": count(EnvironmentProfile),
            "snapshots": count(EnvironmentSnapshot),
            "products": count(Product),
            "artifacts": count(Artifact),
            "published_recipes": count(DeploymentRecipe, state="published"),
            "sandboxes": count(Sandbox),
            "deployment_runs": count(DeploymentRun),
            "reports": count(Report),
        },
        "sandbox_states": {
            state: count(Sandbox, state=state)
            for state in ("CREATING", "RUNNING", "STOPPED", "ERROR", "DELETED")
        },
        "reservations": {
            "vcpu": reservations[0],
            "memory_mb": reservations[1],
            "disk_gb": reservations[2],
        },
        "reserved_sandboxes": reservations[3],
        "queue_depth": sum(job_counts.get(status, 0) for status in active_states),
        "job_counts": job_counts,
        "validation_counts": {"pending_acceptance": task_counts[0], "blocked": task_counts[1]},
        "project_quota": project_quota,
        "updated_at": utcnow().isoformat(),
        "recent_reports": [
            {"id": r.id, "title": r.title, "verdict": r.verdict, "created_at": r.created_at.isoformat()}
            for r in recent_reports
        ],
        "recent_failures": [
            {
                "id": j.id, "type": j.type, "status": j.status, "stage": j.stage,
                "created_at": j.created_at.isoformat(), "error": {
                    key: j.error[key] for key in ("message", "error_code") if key in (j.error or {})
                },
            }
            for j in failed_jobs
        ],
    }


@router.get("/execution-nodes")
def list_nodes(user: CurrentUser, session: DbSession) -> list[dict]:
    require_admin(user)
    rows = session.scalars(select(ExecutionNode).order_by(ExecutionNode.id)).all()
    return [_node_to_dict(node) for node in rows]


def _node_to_dict(node: ExecutionNode) -> dict:
    caps = dict(node.capabilities or {})
    caps.pop("agent_token", None)
    caps.pop("agent_token_sealed", None)
    return {
        "id": node.id,
        "name": node.name,
        "kind": node.kind,
        "endpoint": node.endpoint,
        "arch": node.arch,
        "status": node.status,
        "enabled": node.enabled,
        "capabilities": caps,
        "last_seen_at": node.last_seen_at.isoformat() if node.last_seen_at else None,
        "notes": node.notes,
    }


@router.post("/execution-nodes", status_code=201)
def create_node(payload: NodeCreate, user: CurrentUser, session: DbSession) -> dict:
    require_admin(user)
    if payload.endpoint.startswith("tcp://") and len(payload.agent_token) < 16:
        raise ApiError("AGENT_TOKEN_REQUIRED", "tcp:// 节点必须提供至少 16 字符的 Agent Bearer token", status_code=400)
    token = secrets.token_urlsafe(32)
    capabilities: dict[str, Any] = {"arch": "", "kvm": False, "tcg_arches": []}
    if payload.relay_host:
        capabilities["relay_host"] = payload.relay_host
    if payload.agent_token:
        capabilities["agent_token_sealed"] = seal_secret(payload.agent_token)
    node = ExecutionNode(
        name=payload.name,
        kind=payload.kind,
        endpoint=payload.endpoint,
        token_hash=token_hash(token),
        capabilities=capabilities,
        status="UNKNOWN",
        notes=payload.notes,
    )
    session.add(node)
    session.flush()
    record_audit(session, action="node.create", user=user, object_type="execution_node", object_id=node.id)
    session.commit()
    data = _node_to_dict(node)
    data["node_token"] = token  # 平台签发给该节点的心跳/回调令牌，仅此一次返回明文
    return data


@router.post("/execution-nodes/{node_id}/sync")
def sync_node(node_id: int, user: CurrentUser, session: DbSession) -> dict:
    require_admin(user)
    node = session.get(ExecutionNode, node_id)
    if node is None:
        raise ApiError("NOT_FOUND", "执行节点不存在", status_code=404)
    from app.sandbox.agent_client import HostAgentClient

    client = HostAgentClient(node)
    info = client.node_info()
    caps = dict(node.capabilities or {})
    for key, value in info.items():
        if key in {"domains", "networks", "collected_at"}:
            continue
        caps[key] = value
    caps["arch"] = str(info.get("arch", ""))
    caps["kvm"] = bool(info.get("kvm_available"))
    # 允许清单来自 Agent /v1/capabilities（真实查询宿主/QEMU 能力），
    # 用于兼容性引擎与复现计划，禁止在前端或计划里写死可用基线与型号。
    report = client.capabilities()
    caps["allowed_arch"] = [str(a) for a in report.get("allowed_arch", [])]
    caps["allowed_virt"] = [str(v) for v in report.get("allowed_virt", [])]
    caps["allowed_cpu_baselines"] = sorted(str(b) for b in report.get("allowed_cpu_baselines", []))
    caps["allowed_cpu_models"] = sorted(str(m) for m in report.get("allowed_cpu_models", []))
    caps["allowed_images"] = [str(i) for i in report.get("allowed_images", [])]
    caps["max_domains"] = int(report.get("max_domains") or info.get("max_domains") or 6)
    caps["max_vcpu"] = int(report.get("max_vcpu") or info.get("logical_cpus") or 4)
    caps["max_memory_mib"] = int(report.get("max_memory_mib") or info.get("mem_total_mib") or 8192)
    caps["max_disk_gib"] = int(report.get("max_disk_gib") or 0)
    caps["relay_port_range"] = [int(p) for p in report.get("relay_port_range", [])]
    caps["max_relays_per_domain"] = int(report.get("max_relays_per_domain") or 0)
    caps["guest_ssh_port"] = int(report.get("guest_ssh_port") or 22)
    caps["tcg_isolated"] = report.get("tcg_isolated") is True
    caps["tcg_arches"] = ["arm64"] if (
        caps["tcg_isolated"] and "tcg" in caps["allowed_virt"] and "arm64" in caps["allowed_arch"]
        and info.get("arm64_emulator_available")
    ) else []
    caps["limits"] = {
        "max_vcpu": caps["max_vcpu"],
        "max_memory_mb": caps["max_memory_mib"],
        "max_domains": caps["max_domains"],
    }
    caps["capabilities_synced_at"] = utcnow().isoformat()
    node.capabilities = caps
    node.arch = caps.get("arch", node.arch)
    node.status = "ONLINE"
    node.last_seen_at = utcnow()
    record_audit(session, action="node.sync", user=user, object_type="execution_node", object_id=node.id, detail={"kvm": caps.get("kvm"), "arch": caps["arch"]})
    session.commit()
    return _node_to_dict(node)


@router.patch("/execution-nodes/{node_id}/admission")
def update_node_admission(node_id: int, payload: NodeAdmission, user: CurrentUser, session: DbSession) -> dict:
    require_admin(user)
    node = session.get(ExecutionNode, node_id, with_for_update=True)
    if node is None:
        raise ApiError("NOT_FOUND", "执行节点不存在", status_code=404)
    if node.enabled != payload.enabled:
        node.enabled = payload.enabled
        record_audit(session, action="node.admission", user=user, object_type="execution_node", object_id=node.id,
                     detail={"enabled": node.enabled})
    session.commit()
    return _node_to_dict(node)


@router.post("/execution-nodes/{node_id}/reconcile", status_code=202)
def reconcile(node_id: int, user: CurrentUser, session: DbSession, project_id: int | None = Query(default=None, gt=0)) -> dict:
    require_admin(user)
    node = session.get(ExecutionNode, node_id)
    if node is None:
        raise ApiError("NOT_FOUND", "执行节点不存在", status_code=404)
    if project_id is None:
        project_id = session.scalar(select(func.min(Project.id)).where(Project.archived.is_(False)))
        if project_id is None:
            raise ApiError("NO_PROJECT", "尚无活动项目，无法记录对账任务", status_code=409)
    ensure_project_access(session, user, project_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="node.reconcile",
        payload={"node_id": node.id},
        created_by=user.id,
        idempotency_key=f"node.reconcile:{node.id}:{utcnow().timestamp():.0f}",
        timeout_seconds=600,
        priority=150,
    )
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


@router.get("/projects/{project_id}/resources")
def project_resources(project_id: int, user: CurrentUser, session: DbSession) -> dict:
    project = ensure_project_access(session, user, project_id)
    rows = session.execute(
        select(Reservation.state, func.count(Reservation.id), func.coalesce(func.sum(Reservation.vcpu), 0), func.coalesce(func.sum(Reservation.memory_mb), 0), func.coalesce(func.sum(Reservation.disk_gb), 0))
        .where(Reservation.project_id == project_id)
        .group_by(Reservation.state)
    ).all()
    nodes = session.scalars(select(ExecutionNode).where(ExecutionNode.enabled.is_(True))).all()
    return {
        "sandbox_quota": project.sandbox_quota,
        "reservations": [
            {"state": r[0], "count": r[1], "vcpu": r[2], "memory_mb": r[3], "disk_gb": r[4]} for r in rows
        ],
        "nodes": [
            {
                "id": n.id,
                "name": n.name,
                "status": n.status,
                "arch": n.arch,
                "capabilities": {k: v for k, v in (n.capabilities or {}).items() if k not in {"agent_token", "agent_token_sealed"}},
            }
            for n in nodes
        ],
    }


@router.put("/projects/{project_id}/sandbox-quota")
def update_sandbox_quota(project_id: int, payload: ProjectSandboxQuota, user: CurrentUser, session: DbSession) -> dict:
    require_admin(user)
    ensure_project_access(session, user, project_id)
    project = session.get(Project, project_id, with_for_update=True, populate_existing=True)
    values = payload.model_dump(exclude_none=True)
    if project.sandbox_quota != values:
        record_audit(session, action="project.sandbox_quota", user=user, project_id=project_id, object_type="project",
                     object_id=project_id, detail={"previous": project.sandbox_quota, "current": values})
        project.sandbox_quota = values
    session.commit()
    return {"sandbox_quota": values}


@router.get("/projects/{project_id}/audit-logs")
def audit_logs(
    project_id: int,
    user: CurrentUser,
    session: DbSession,
    action: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> dict:
    ensure_project_access(session, user, project_id, "delivery")
    scope = AuditLog.project_id == project_id
    if user.role == "admin":
        scope = scope | AuditLog.project_id.is_(None)
    stmt = select(AuditLog).where(scope)
    count_stmt = select(func.count(AuditLog.id)).where(scope)
    if action:
        stmt = stmt.where(AuditLog.action == action)
        count_stmt = count_stmt.where(AuditLog.action == action)
    total = session.scalar(count_stmt) or 0
    rows = session.scalars(
        stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {
        "items": [
            {
                "id": a.id,
                "username": a.username,
                "action": a.action,
                "object_type": a.object_type,
                "object_id": a.object_id,
                "detail": a.detail,
                "created_at": a.created_at.isoformat(),
            }
            for a in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/system/settings")
def platform_settings(user: CurrentUser) -> dict:
    require_admin(user)
    settings = get_settings()
    return {
        "storage": {
            "max_upload_bytes": settings.max_upload_bytes,
            "project_upload_pending_bytes": settings.project_upload_pending_bytes,
            "chunk_size": settings.chunk_size,
            "upload_session_ttl_seconds": settings.upload_session_ttl_seconds,
            "disk_alert_free_bytes": settings.disk_alert_free_bytes,
        },
        "execution": {
            "job_max_attempts": settings.job_max_attempts,
            "job_lease_seconds": settings.job_lease_seconds,
            "job_heartbeat_seconds": settings.job_heartbeat_seconds,
            "job_log_max_bytes": settings.job_log_max_bytes,
            "agent_timeout_seconds": settings.agent_timeout_seconds,
            "agent_create_timeout_seconds": settings.agent_create_timeout_seconds,
            "reap_interval_seconds": settings.reap_interval_seconds,
            "node_reconcile_interval_seconds": settings.node_reconcile_interval_seconds,
        },
        "access": {
            "access_token_ttl_seconds": settings.access_token_ttl_seconds,
            "preview_token_ttl_seconds": settings.preview_token_ttl_seconds,
            "min_password_length": settings.min_password_length,
        },
    }


@router.post("/system/reap", status_code=202)
def trigger_reap(user: CurrentUser, session: DbSession, project_id: int | None = Query(default=None, gt=0)) -> dict:
    require_admin(user)
    if project_id is None:
        project_id = session.scalar(select(func.min(Project.id)).where(Project.archived.is_(False)))
        if project_id is None:
            raise ApiError("NO_PROJECT", "尚无活动项目，无法创建清理任务", status_code=409)
    ensure_project_access(session, user, project_id)
    job, created = enqueue(
        session,
        project_id=project_id,
        type="sandbox.reap",
        payload={},
        created_by=user.id,
        idempotency_key=f"sandbox.reap:{project_id}:{utcnow().timestamp():.0f}",
        timeout_seconds=1800,
        priority=150,
    )
    session.commit()
    return {"job_id": job.id, "duplicate": not created}


@router.get("/preview/authorize")
def preview_authorize(session: DbSession, x_preview_token: str = Header(default=""), host: str = Header(default="")) -> Response:
    """Nginx auth_request 子请求：校验预览令牌并返回上游 relay 地址。

    - 路径模式（/p/<token>/）：X-Preview-Token 为路径令牌；
    - 独立站点域模式（<label>.<app_access_domain>）：Host 首标签为令牌，且 Host 必须与签发记录一致。
    """
    settings = get_settings()
    if x_preview_token:
        preview = session.scalar(select(PreviewSession).where(PreviewSession.token_hash == token_hash(x_preview_token)))
        if preview is not None and preview.access_mode != "path":
            preview = None
    else:
        host_value = host.strip().lower().rstrip(".")
        label = host_value.split(":", 1)[0].split(".", 1)[0] if host_value else ""
        preview = None
        if label and re.fullmatch(r"[a-f0-9]{16,64}", label):
            candidate = session.scalar(select(PreviewSession).where(PreviewSession.token_hash == token_hash(label)))
            if candidate is not None and candidate.access_mode == "origin" and candidate.app_host.lower() == host_value:
                preview = candidate
    if preview is None or preview.state != "ACTIVE":
        raise ApiError("PREVIEW_DENIED", "预览链接无效或已撤销", status_code=403)
    if preview.expires_at and preview.expires_at < utcnow():
        raise ApiError("PREVIEW_EXPIRED", "预览链接已过期", status_code=403)
    sandbox = session.get(Sandbox, preview.sandbox_id)
    if sandbox is None or sandbox.state != "RUNNING":
        raise ApiError("SANDBOX_NOT_RUNNING", "沙箱未运行，预览已关闭", status_code=403)
    # 授权用户必须仍然有效且保有项目访问权限（移除角色/停用账号后旧链接立即拒绝）。
    if preview.created_by:
        from app.deps import project_role

        owner = session.get(User, preview.created_by)
        if owner is None or not owner.is_active or project_role(session, owner, preview.project_id) is None:
            raise ApiError("PREVIEW_DENIED", "授权用户已失效或已无项目访问权限", status_code=403)
    preview.last_access_at = utcnow()
    session.commit()
    host_address = (sandbox.gateway_config or {}).get("preview_host") or settings.preview_backend_host
    upstream = f"{host_address}:{preview.relay_port}"
    return Response(
        status_code=200,
        headers={
            "X-Preview-Upstream": upstream,
            "X-Preview-Sandbox": str(preview.sandbox_id),
            "X-Preview-Mode": preview.access_mode or "path",
        },
    )


@router.get("/projects/{project_id}/compatibility-matrix")
def compatibility_matrix(project_id: int, user: CurrentUser, session: DbSession) -> dict:
    """兼容性矩阵：按产品版本/制品/环境组合/后端显示已验证、未验证、失败、条件通过。"""
    ensure_project_access(session, user, project_id)
    rows = session.execute(
        select(CompatibilityRun, EnvironmentSnapshot, Artifact)
        .join(EnvironmentSnapshot, EnvironmentSnapshot.id == CompatibilityRun.snapshot_id)
        .outerjoin(Artifact, Artifact.id == CompatibilityRun.artifact_id)
        .where(CompatibilityRun.project_id == project_id)
        .order_by(CompatibilityRun.id.desc())
    ).all()
    entries = _compatibility_matrix_entries(session, project_id, rows)
    return {"entries": entries, "note": "预检和最新部署报告分别列示。未归档的成功部署仍为 INCOMPLETE。"}


def _compatibility_matrix_entries(session, project_id, rows, backend_filter=""):
    if not rows:
        return []
    statement = (
        select(ReproductionPlan.run_id, DeploymentRun, Sandbox.backend, Report)
        .join(DeploymentRun, DeploymentRun.plan_id == ReproductionPlan.id)
        .join(Sandbox, DeploymentRun.sandbox_id == Sandbox.id)
        .outerjoin(Report, Report.deployment_run_id == DeploymentRun.id)
        .where(ReproductionPlan.project_id == project_id, DeploymentRun.project_id == project_id,
               Sandbox.project_id == project_id, ReproductionPlan.run_id.in_([run.id for run, _, _ in rows]))
        .order_by(DeploymentRun.id.desc(), Report.version.desc())
    )
    if backend_filter:
        statement = statement.where(Sandbox.backend == backend_filter)
    history = session.execute(statement).all()
    deployments = {}
    for run_id, deploy, backend, report in history:
        deployments.setdefault(run_id, {
            "backend": backend, "deployment_id": deploy.id, "deployment_state": deploy.state,
            "reproduction": (deploy.result or {}).get("repro_status"), "signed": bool(deploy.acceptance_signed_at),
            "report_id": report.id if report else None,
            "verdict": report.verdict if report else ("FAILED" if deploy.state in {"FAILED", "CHECKS_FAILED"} else "INCOMPLETE"),
        })
    entries = []
    for run, snapshot, artifact in rows:
        summary = run.summary or {}
        entries.append(
            {
                "compatibility_run_id": run.id,
                "snapshot_id": snapshot.id,
                "artifact_id": run.artifact_id,
                "artifact_sha256": artifact.sha256 if artifact else "",
                **deployments.get(run.id, {"backend": "", "verdict": "UNVERIFIED"}),
                "product_version_id": run.product_version_id,
                "artifact": artifact.name if artifact else "",
                "artifact_arch": artifact.arch if artifact else "",
                "environment": snapshot.anonymous_host_alias,
                "target_arch": (snapshot.summary or {}).get("key_facts", {}).get("cpu.arch", {}).get("value", ""),
                "conclusion": summary.get("conclusion", "UNKNOWN"),
                "counts": summary.get("counts", {}),
                "created_at": run.created_at.isoformat(),
            }
        )
    return entries


@router.get("/projects/{project_id}/compatibility-matrix/grid")
def compatibility_grid(
    project_id: int, user: CurrentUser, session: DbSession,
    snapshot_page: int = Query(default=1, ge=1), asset_page: int = Query(default=1, ge=1),
    snapshot_size: int = Query(default=8, ge=1, le=100), asset_size: int = Query(default=6, ge=1, le=30),
    os_id: str = Query(default="", max_length=40), arch: str = Query(default="", max_length=40),
    backend: str = Query(default="", pattern=r"^(kvm|tcg|)$"), version_id: int | None = Query(default=None, ge=1),
    only_recorded: bool = Query(default=False),
) -> dict:
    ensure_project_access(session, user, project_id)
    facts = EnvironmentSnapshot.summary["key_facts"]
    os_column = facts["os.id"]["value"].astext
    arch_column = facts["cpu.arch"]["value"].astext
    environment_scope = (EnvironmentSnapshot.project_id == project_id, EnvironmentSnapshot.origin == "customer")
    environments = select(EnvironmentSnapshot.id, EnvironmentSnapshot.anonymous_host_alias, os_column.label("os"),
                          arch_column.label("arch")).where(*environment_scope)
    if os_id:
        environments = environments.where(os_column == os_id)
    if arch:
        environments = environments.where(arch_column == arch)
    artifacts = (
        select(Artifact.id, Artifact.name, Artifact.sha256, Artifact.arch, ProductVersion.id.label("version_id"),
               ProductVersion.version, Product.name.label("product"))
        .join(ProductVersion, ProductVersion.id == Artifact.product_version_id)
        .join(Product, Product.id == ProductVersion.product_id)
        .where(Artifact.project_id == project_id, Product.project_id == project_id)
    )
    if version_id:
        artifacts = artifacts.where(ProductVersion.id == version_id)

    def plan_backend_filter():
        return select(ReproductionPlan.id).where(
            ReproductionPlan.run_id == CompatibilityRun.id, ReproductionPlan.project_id == project_id,
            ReproductionPlan.plan["backend"].astext == backend,
        ).exists()

    matched_snapshots = select(CompatibilityRun.snapshot_id).where(CompatibilityRun.project_id == project_id)
    matched_assets = select(CompatibilityRun.artifact_id).where(
        CompatibilityRun.project_id == project_id, CompatibilityRun.artifact_id.is_not(None))
    if backend:
        matched_snapshots = matched_snapshots.where(plan_backend_filter())
        matched_assets = matched_assets.where(plan_backend_filter())
    if only_recorded or backend:
        environments = environments.where(EnvironmentSnapshot.id.in_(matched_snapshots))
        artifacts = artifacts.where(Artifact.id.in_(matched_assets))

    latest_snap_run = func.coalesce(select(func.max(CompatibilityRun.id)).where(
        CompatibilityRun.project_id == project_id, CompatibilityRun.snapshot_id == EnvironmentSnapshot.id,
    ).correlate(EnvironmentSnapshot).scalar_subquery(), 0)
    latest_asset_run = func.coalesce(select(func.max(CompatibilityRun.id)).where(
        CompatibilityRun.project_id == project_id, CompatibilityRun.artifact_id == Artifact.id,
    ).correlate(Artifact).scalar_subquery(), 0)

    snapshots_total = session.scalar(select(func.count()).select_from(environments.subquery())) or 0
    assets_total = session.scalar(select(func.count()).select_from(artifacts.subquery())) or 0
    snapshots = session.execute(environments.order_by(latest_snap_run.desc(), EnvironmentSnapshot.id.desc())
                                .limit(snapshot_size).offset((snapshot_page - 1) * snapshot_size)).mappings().all()
    assets = session.execute(artifacts.order_by(latest_asset_run.desc(), Artifact.id.desc())
                             .limit(asset_size).offset((asset_page - 1) * asset_size)).mappings().all()

    entries = []
    if snapshots and assets:
        ranked = select(CompatibilityRun.id, func.row_number().over(
            partition_by=(CompatibilityRun.snapshot_id, CompatibilityRun.artifact_id), order_by=CompatibilityRun.id.desc(),
        ).label("position")).where(CompatibilityRun.project_id == project_id,
                                   CompatibilityRun.snapshot_id.in_([row["id"] for row in snapshots]),
                                   CompatibilityRun.artifact_id.in_([row["id"] for row in assets]))
        if backend:
            ranked = ranked.where(select(ReproductionPlan.id).where(
                ReproductionPlan.run_id == CompatibilityRun.id, ReproductionPlan.project_id == project_id,
                ReproductionPlan.plan["backend"].astext == backend,
            ).exists())
        ranked = ranked.subquery()
        rows = session.execute(
            select(CompatibilityRun, EnvironmentSnapshot, Artifact)
            .join(ranked, ranked.c.id == CompatibilityRun.id)
            .join(EnvironmentSnapshot, EnvironmentSnapshot.id == CompatibilityRun.snapshot_id)
            .join(Artifact, Artifact.id == CompatibilityRun.artifact_id)
            .where(ranked.c.position <= 5)
            .order_by(CompatibilityRun.id.desc())
        ).all()
        entries = _compatibility_matrix_entries(session, project_id, rows, backend)
    versions = session.execute(select(ProductVersion.id, ProductVersion.version, Product.name.label("product"))
                               .join(Product, Product.id == ProductVersion.product_id).where(Product.project_id == project_id)
                               .order_by(Product.name, ProductVersion.id.desc())).mappings().all()
    values = session.execute(select(os_column, arch_column).where(*environment_scope).distinct()).all()
    return {
        "snapshots": [dict(row) for row in snapshots], "assets": [dict(row) for row in assets], "entries": entries,
        "snapshot_total": snapshots_total, "snapshot_size": snapshot_size, "asset_total": assets_total, "asset_size": asset_size,
        "filters": {"os": sorted({row[0] for row in values if row[0]}), "arch": sorted({row[1] for row in values if row[1]}),
                    "versions": [dict(row) for row in versions]},
    }
