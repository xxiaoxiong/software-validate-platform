"""沙箱创建失败后的资源清理回归：失败必须进入待清理并由 Reaper 释放预留。

背景：P4-03 负向用例（非法镜像路径/外部 backing chain/符号链接）会让 sandbox.create 在
预留资源之后失败。此前 `_fail_sandbox` 只把状态置 ERROR，预留永久占用配额，累计 3 次后
节点即报 `CAPACITY_EXCEEDED`（真实发生）。本用例锁定修复后的不变量，并覆盖 Worker 周期回收。
"""
from __future__ import annotations

from datetime import timedelta
import uuid

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.errors import ApiError
from app.models import (
    ApplicationEndpoint,
    Artifact,
    DeploymentRecipe,
    DeploymentRun,
    ExecutionNode,
    Product,
    ProductVersion,
    Reservation,
    Sandbox,
    utcnow,
)
from app.sandbox.service import (
    _compose_restore_command,
    _fail_sandbox,
    _restore_runtime_after_start,
    create_sandbox,
    delete_sandbox,
    reap_expired,
    reset_sandbox,
    snapshot_sandbox,
    start_sandbox,
    stop_sandbox,
)
from app.workbench.endpoints import probe_endpoint
from app.worker import run_reaper_once


def _seed_failed_sandbox(project_id: int) -> tuple[int, int]:
    """写入一个“已预留但创建失败”的沙箱，返回 (sandbox_id, node_id)。"""
    with SessionLocal() as session:
        node = ExecutionNode(
            name=f"cleanup-node-{uuid.uuid4().hex[:8]}",
            endpoint="unix:///nonexistent-agent.sock",
            kind="host-agent",
            capabilities={},
        )
        session.add(node)
        session.flush()
        sandbox = Sandbox(
            project_id=project_id,
            name=f"cleanup-{uuid.uuid4().hex[:8]}",
            state="CREATING",
            backend="tcg",
            detail={},
        )
        session.add(sandbox)
        session.flush()
        session.add(
            Reservation(
                project_id=project_id,
                node_id=node.id,
                sandbox_id=sandbox.id,
                vcpu=2,
                memory_mb=2048,
                disk_gb=20,
                state="RESERVED",
            )
        )
        session.commit()
        return sandbox.id, node.id


def _reserved_vcpu(node_id: int) -> int:
    with SessionLocal() as session:
        return int(
            session.scalar(
                select(func.coalesce(func.sum(Reservation.vcpu), 0)).where(
                    Reservation.node_id == node_id, Reservation.state == "RESERVED"
                )
            )
        )


def _assert_released(sandbox_id: int) -> None:
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        assert sandbox is not None
        assert sandbox.state == "DELETED"
        assert sandbox.cleanup_status == "DONE"
        released = session.scalar(
            select(func.count())
            .select_from(Reservation)
            .where(Reservation.sandbox_id == sandbox_id, Reservation.state == "RELEASED")
        )
        assert released == 1


def test_failed_create_is_reaped_and_releases_reservation(project_id: int) -> None:
    sandbox_id, node_id = _seed_failed_sandbox(project_id)

    _fail_sandbox(sandbox_id, "agent create failed: boom")
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        assert sandbox is not None
        assert sandbox.state == "ERROR"
        assert sandbox.cleanup_status == "PENDING"
    assert _reserved_vcpu(node_id) == 2, "清理前预留仍占用（用于证明 Reaper 真的释放了资源）"

    with SessionLocal() as session:
        result = reap_expired(session)
    assert any(item["sandbox_id"] == sandbox_id for item in result["results"])
    _assert_released(sandbox_id)


def test_worker_scheduled_reaper_is_idempotent(project_id: int) -> None:
    """Worker 周期回收：同一批任务只会被一个 Worker 领取（advisory lock），重复调用无副作用。"""
    sandbox_id, node_id = _seed_failed_sandbox(project_id)
    _fail_sandbox(sandbox_id, "agent create failed: boom")

    first = run_reaper_once("test-worker")
    assert any(item["sandbox_id"] == sandbox_id for item in first)
    _assert_released(sandbox_id)
    assert _reserved_vcpu(node_id) == 0

    assert run_reaper_once("test-worker") == []


def test_manual_and_periodic_cleanup_share_an_exclusive_lock() -> None:
    with SessionLocal() as first, SessionLocal() as second:
        assert reap_expired(first)["processed"] == 0
        assert reap_expired(second) == {"processed": 0, "results": [], "busy": True}
        first.rollback()
        assert reap_expired(second) == {"processed": 0, "results": []}


def test_interrupted_creation_retains_reservation_until_ttl(project_id: int) -> None:
    sandbox_id, node_id = _seed_failed_sandbox(project_id)
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        sandbox.state = "ERROR"
        sandbox.detail = {"creation_recovery_job_id": 1}
        sandbox.expires_at = utcnow() + timedelta(hours=1)
        session.commit()
        assert reap_expired(session)["processed"] == 0
        assert _reserved_vcpu(node_id) == 2
        sandbox.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
        assert reap_expired(session)["results"] == [{"sandbox_id": sandbox_id, "result": "DELETED"}]
    _assert_released(sandbox_id)


def test_deleted_guest_rejects_delayed_lifecycle_operations(project_id: int) -> None:
    sandbox_id, node_id = _seed_failed_sandbox(project_id)
    assert delete_sandbox(sandbox_id) == {"state": "DELETED"}

    for action, arguments in (
        (create_sandbox, ()), (start_sandbox, ()), (stop_sandbox, ()), (reset_sandbox, ()),
        (snapshot_sandbox, ("closed-guest",)),
    ):
        with pytest.raises(ApiError) as rejected:
            action(sandbox_id, *arguments)
        assert rejected.value.error_code == "INVALID_STATE"

    _fail_sandbox(sandbox_id, "delayed create failure")
    assert delete_sandbox(sandbox_id) == {"state": "DELETED"}
    _assert_released(sandbox_id)
    assert _reserved_vcpu(node_id) == 0


class _FakeConnector:
    def __init__(self, results: list[int]) -> None:
        self.commands: list[str] = []
        self.results = list(results)
        self.closed = False

    def exec(self, command: str, *, timeout: int = 300, **_kwargs):
        from types import SimpleNamespace

        self.commands.append(command)
        code = self.results.pop(0) if self.results else 0
        return SimpleNamespace(exit_code=code, stdout="", stderr="restore stderr" if code else "")

    def close(self) -> None:
        self.closed = True


def _seed_deployed_sandbox(project_id: int, spec: dict) -> int:
    with SessionLocal() as session:
        product = Product(project_id=project_id, name=f"restore-{uuid.uuid4().hex[:8]}")
        session.add(product)
        session.flush()
        version = ProductVersion(product_id=product.id, version="1.0")
        session.add(version)
        session.flush()
        artifact = Artifact(
            project_id=project_id, product_version_id=version.id, name="compose.yaml", kind="compose",
            sha256="0" * 64, storage_path="artifacts/demo", state="READY",
        )
        session.add(artifact)
        session.flush()
        recipe = DeploymentRecipe(
            project_id=project_id, product_version_id=version.id, name="restore-recipe",
            mode="docker", state="published", spec=spec,
        )
        session.add(recipe)
        session.flush()
        sandbox = Sandbox(project_id=project_id, name=f"restore-sbx-{uuid.uuid4().hex[:8]}", state="STOPPED", backend="kvm")
        session.add(sandbox)
        session.flush()
        session.add(DeploymentRun(
            project_id=project_id, sandbox_id=sandbox.id, product_version_id=version.id,
            artifact_id=artifact.id, recipe_id=recipe.id, mode="docker", state="SUCCEEDED",
        ))
        session.commit()
        return sandbox.id


def test_compose_restore_command_contains_dockerd_and_compose_up() -> None:
    ensure, up = _compose_restore_command({
        "remote_dir": "/opt/vvp-app", "work_dir": "demo", "compose_file": "compose.yaml",
        "env_file": ".env", "project_name": "demoapp", "offline_only": True, "variables": {"A": "b"},
    })
    assert "dockerd" in ensure and "docker info" in ensure and "systemctl start docker" in ensure
    assert "cd /opt/vvp-app/demo" in up
    assert "export A=b" in up
    assert "compose -p demoapp -f compose.yaml --env-file .env up -d --remove-orphans --pull never --no-build" in up


def test_restart_restores_compose_runtime(project_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox_id = _seed_deployed_sandbox(project_id, {
        "install_strategy": "compose", "remote_dir": "/opt/vvp-app", "work_dir": "demo",
        "compose_file": "compose.yaml", "env_file": ".env", "project_name": "demoapp", "offline_only": True,
    })
    connector = _FakeConnector([0, 0])
    monkeypatch.setattr("app.sandbox.service._ssh_connector", lambda session, sandbox: connector)

    result = _restore_runtime_after_start(sandbox_id)

    assert result["status"] == "RESTORED" and result["compose_up_exit"] == 0
    assert len(connector.commands) == 2 and "dockerd" in connector.commands[0]
    assert "compose -p demoapp" in connector.commands[1] and "--pull never --no-build" in connector.commands[1]
    assert connector.closed
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        assert (sandbox.detail or {}).get("app_restore", {}).get("status") == "RESTORED"


def test_restart_reports_failed_app_restore_without_raising(project_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox_id = _seed_deployed_sandbox(project_id, {
        "install_strategy": "compose", "remote_dir": "/opt/vvp-app", "work_dir": "demo", "compose_file": "compose.yaml",
    })
    connector = _FakeConnector([0, 1])
    monkeypatch.setattr("app.sandbox.service._ssh_connector", lambda session, sandbox: connector)

    result = _restore_runtime_after_start(sandbox_id)

    assert result["status"] == "FAILED" and "Compose 应用恢复失败" in result["error"]
    with SessionLocal() as session:
        sandbox = session.get(Sandbox, sandbox_id)
        assert (sandbox.detail or {}).get("app_restore", {}).get("status") == "FAILED"


def test_probe_stopped_sandbox_reports_environment_not_running(project_id: int) -> None:
    with SessionLocal() as session:
        sandbox = Sandbox(project_id=project_id, name=f"stopped-{uuid.uuid4().hex[:8]}", state="STOPPED", backend="kvm")
        session.add(sandbox)
        session.flush()
        endpoint = ApplicationEndpoint(
            project_id=project_id, sandbox_id=sandbox.id, name="app", port=9999, probe_status="REACHABLE",
        )
        session.add(endpoint)
        session.commit()
        detail = probe_endpoint(session, endpoint)
        assert endpoint.probe_status == "SANDBOX_NOT_RUNNING"
        assert detail["layers"][0]["layer"] == "sandbox" and "STOPPED" in detail["layers"][0]["detail"]
        session.commit()
