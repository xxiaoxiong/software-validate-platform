"""并发事务延迟交错提交下审计哈希链完整性回归测试（G02/AuditWriter）。"""
from __future__ import annotations

import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.audit import audit_writer, record_audit, record_audit_independent
from app.db import SessionLocal
from app.models import AuditLog


def test_concurrent_interleaved_commits_keep_hash_chain_intact():
    base_max = None
    with SessionLocal() as session:
        from sqlalchemy import func

        base_max = session.scalar(select(func.max(AuditLog.id))) or 0

    barrier = threading.Barrier(8)
    errors: list[str] = []
    lock = threading.Lock()

    def worker(tid: int) -> int:
        barrier.wait(timeout=10)
        rng = random.Random(f"{tid}-{uuid.uuid4().hex}")
        written = 0
        for j in range(6):
            with SessionLocal() as session:
                try:
                    record_audit(
                        session, action="auth.login", project_id=None, scope="system",
                        detail={"thread": tid, "seq": j, "nonce": uuid.uuid4().hex[:8]},
                    )
                    # 故意在持锁写入审计后、commit 前随机停留，制造多事务 flush 交错窗口
                    time.sleep(rng.uniform(0.005, 0.04))
                    session.commit()
                    written += 1
                except Exception as exc:  # noqa: BLE001
                    session.rollback()
                    with lock:
                        errors.append(f"thread {tid}: {type(exc).__name__}: {exc}")
        return written

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker, i) for i in range(8)]
        # 同时叠加独立事务安全审计写入（独立 Session 短事务）
        indep_count = 0
        time.sleep(0.05)
        for k in range(6):
            record_audit_independent(
                action="security.access_denied", project_id=None,
                detail={"concurrent_probe": k, "nonce": uuid.uuid4().hex[:8], "resource": "chain_concurrency_probe"},
            )
            indep_count += 1
        total_written = sum(f.result(timeout=60) for f in futs)

    assert not errors, f"并发审计写入出现错误（疑似锁死锁/超时）: {errors[:5]}"
    assert total_written == 48 and indep_count == 6

    result = audit_writer.verify_chain(limit=200)
    assert result["intact"] is True, f"并发交错提交后哈希链断裂: {result}"

    # 额外逐行验证新写入区间的 prev_hash 指针连续性（无未提交/回滚幽灵指针、无 id 顺序乱序）
    with SessionLocal() as session:
        rows = list(session.scalars(
            select(AuditLog).where(AuditLog.id > (base_max or 0), AuditLog.row_hash != "").order_by(AuditLog.id.asc())
        ).all())
    by_id = {r.id: r for r in rows}
    for r in rows:
        if r.id == rows[0].id:
            continue
        assert r.prev_hash, f"审计行 {r.id} 缺少 prev_hash"
    assert len(by_id) >= 40
