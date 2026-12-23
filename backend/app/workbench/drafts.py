"""任务草稿持久化与引用校验。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import (
    DeliveryBundle,
    DeploymentContractVersion,
    DeploymentRecipe,
    EnvironmentSnapshot,
    ExecutionNode,
    SandboxTemplate,
    ValidationTask,
)


def task_out(task: ValidationTask) -> dict[str, Any]:
    return {
        "id": task.id, "project_id": task.project_id, "title": task.title, "revision": task.revision,
        "mode": task.mode, "draft": task.draft or {}, "draft_revision": task.draft_revision,
        "draft_updated_at": task.draft_updated_at.isoformat() if task.draft_updated_at else None,
        "created_by": task.created_by, "created_at": task.created_at.isoformat(),
    }


def validate_draft_references(session: Session, project_id: int, draft: dict[str, Any]) -> None:
    snapshot_id = draft.get("snapshot_id")
    if snapshot_id:
        snapshot = session.get(EnvironmentSnapshot, snapshot_id)
        if snapshot is None or snapshot.project_id != project_id:
            raise ApiError("NOT_FOUND", "所选客户环境快照不存在或不属于当前项目", status_code=404)
    bundle_id = draft.get("bundle_id")
    if bundle_id:
        bundle = session.get(DeliveryBundle, bundle_id)
        if bundle is None or bundle.project_id != project_id:
            raise ApiError("NOT_FOUND", "所选交付包不存在或不属于当前项目", status_code=404)
    template_id = draft.get("template_id")
    if template_id:
        template = session.get(SandboxTemplate, template_id)
        if template is None or template.project_id != project_id:
            raise ApiError("NOT_FOUND", "所选环境模板不存在或不属于当前项目", status_code=404)
    node_id = draft.get("node_id")
    if node_id:
        node = session.get(ExecutionNode, node_id)
        if node is None or not node.enabled:
            raise ApiError("NOT_FOUND", "所选执行节点不存在或未启用", status_code=404)
    contract_id = draft.get("contract_version_id")
    if contract_id:
        contract = session.get(DeploymentContractVersion, contract_id)
        if contract is None or contract.project_id != project_id:
            raise ApiError("NOT_FOUND", "所选契约版本不存在或不属于当前项目", status_code=404)
    recipe_id = draft.get("recipe_id")
    if recipe_id:
        recipe = session.get(DeploymentRecipe, recipe_id)
        if recipe is None or recipe.project_id != project_id:
            raise ApiError("NOT_FOUND", "所选部署方案不存在或不属于当前项目", status_code=404)


def default_task_title(draft: dict[str, Any]) -> str:
    return "新建部署验证"
