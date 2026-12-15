"""P4-10 补充：Worker 周期回收（自动 Reaper）实机取证。

场景：沙箱创建失败后 `cleanup_status=PENDING` 且预留未释放。本脚本在真实数据库写入这样一条记录，
然后以 `VVP_REAP_INTERVAL_SECONDS=1` 启动一个只跑一轮的 Worker，验证它自动完成回收：
沙箱 `DELETED/DONE`、预留 `RELEASED`、节点已用配额归零。

用法（仓库根目录，PostgreSQL 在线）：
  ..\\.venv\\Scripts\\python.exe scripts\\p4\\reaper_auto_evidence.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

# 从 backend/.env 读取数据库连接（脚本从仓库根运行，config 的默认 env_file 相对 cwd）。
_env_file = BACKEND / ".env"
if _env_file.is_file():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _value = _line.split("=", 1)
            os.environ.setdefault(_key.strip(), _value.strip())

from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import ExecutionNode, Reservation, Sandbox  # noqa: E402

EVID = ROOT / "artifacts/test-evidence/p4-reaper-auto"
EVID.mkdir(parents=True, exist_ok=True)
NAME = f"reaper-auto-{int(time.time())}"


def reserved_vcpu(session, node_id: int) -> int:
    return int(
        session.scalar(
            select(func.coalesce(func.sum(Reservation.vcpu), 0)).where(
                Reservation.node_id == node_id, Reservation.state == "RESERVED"
            )
        )
    )


def main() -> int:
    with SessionLocal() as session:
        node = session.scalar(select(ExecutionNode).where(ExecutionNode.name == "lab-node-1"))
        if node is None:
            print("找不到执行节点 lab-node-1")
            return 1
        node_id = node.id
        sandbox = Sandbox(
            project_id=1,
            node_id=node_id,
            name=NAME,
            state="ERROR",
            backend="kvm",
            detail={"seeded_by": "reaper_auto_evidence"},
        )
        session.add(sandbox)
        session.flush()
        sandbox.cleanup_status = "PENDING"
        session.add(
            Reservation(
                project_id=1,
                node_id=node_id,
                sandbox_id=sandbox.id,
                vcpu=1,
                memory_mb=512,
                disk_gb=10,
                state="RESERVED",
            )
        )
        session.commit()
        sandbox_id = sandbox.id
        before = reserved_vcpu(session, node_id)
    (EVID / "seed.json").write_text(
        json.dumps({"sandbox_id": sandbox_id, "node_id": node_id, "reserved_vcpu_before": before}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"已写入失败沙箱 id={sandbox_id}，节点 {node_id} 已用 {before} vCPU")

    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": ".",
            "VVP_REAP_INTERVAL_SECONDS": "1",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "app.worker", "reaper-evidence", "--once"],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    (EVID / "worker.log").write_text((proc.stdout or "") + (proc.stderr or ""), encoding="utf-8")

    with SessionLocal() as session:
        after_sandbox = session.get(Sandbox, sandbox_id)
        state = after_sandbox.state if after_sandbox else "MISSING"
        cleanup = after_sandbox.cleanup_status if after_sandbox else "MISSING"
        released = session.scalar(
            select(func.count())
            .select_from(Reservation)
            .where(Reservation.sandbox_id == sandbox_id, Reservation.state == "RELEASED")
        )
        after_used = reserved_vcpu(session, node_id)
    snapshot = {
        "sandbox_state": state,
        "cleanup_status": cleanup,
        "released_reservations": int(released or 0),
        "reserved_vcpu_after": after_used,
        "worker_exit_code": proc.returncode,
    }
    (EVID / "after.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(snapshot, ensure_ascii=False))

    combined = (proc.stdout or "") + (proc.stderr or "")
    checks = {
        "worker_exit_ok": proc.returncode == 0,
        "reaped_in_log": f"sandbox_ids=[{sandbox_id}]" in combined,
        "sandbox_deleted": state == "DELETED",
        "cleanup_done": cleanup == "DONE",
        "reservation_released": int(released or 0) == 1,
        "quota_reclaimed": after_used == before - 1,
    }
    result = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "summary": {"total": len(checks), "passed": sum(checks.values())},
        "checks": checks,
    }
    (EVID / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{result['status']} {result['summary']}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
