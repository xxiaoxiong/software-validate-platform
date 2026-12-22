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
from app.models import ExecutionNode, Reservation, Sandbox, utcnow
from app.sandbox.service import (
    _fail_sandbox,
    create_sandbox,
    delete_sandbox,
    reap_expired,
    reset_sandbox,
    snapshot_sandbox,
    start_sandbox,
    stop_sandbox,
)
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
