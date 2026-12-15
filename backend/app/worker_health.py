"""Compose 以实际数据库心跳判定当前 Worker 健康。"""
import socket

from app.config import get_settings
from app.db import SessionLocal
from app.models import WorkerHeartbeat, utcnow


def main() -> int:
    with SessionLocal() as db:
        beat = db.get(WorkerHeartbeat, f"worker-{socket.gethostname()}")
        limit = max(60, get_settings().job_heartbeat_seconds * 3)
        return int(not beat or (utcnow() - beat.last_seen_at).total_seconds() > limit)


if __name__ == "__main__":
    raise SystemExit(main())
