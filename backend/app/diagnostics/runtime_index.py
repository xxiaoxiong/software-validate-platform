"""运行期 JSONL 旋转段登记到 LogFile 索引（受控对象键、段哈希、覆盖范围）。"""
from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import LogFile, utcnow


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def index_runtime_segments(session: Session) -> dict[str, int]:
    """扫描 storage/logs/runtime/<service>/*.jsonl*，幂等更新 LogFile 索引。"""
    root = Path(get_settings().storage_path) / "logs" / "runtime"
    stats = {"scanned": 0, "created": 0, "updated": 0}
    if not root.is_dir():
        return stats
    for service_dir in sorted(root.iterdir()):
        if not service_dir.is_dir():
            continue
        service = service_dir.name[:32]
        for path in sorted(service_dir.glob("*.jsonl*")):
            if not path.is_file() or ".tmp" in path.name:
                continue
            stats["scanned"] += 1
            # RotatingFileHandler: service-pid.jsonl 为活动段；service-pid.jsonl.N 为封存段
            suffix = path.name.split(".jsonl", 1)[1] if ".jsonl" in path.name else ""
            sealed = bool(suffix.startswith(".")) and suffix[1:].isdigit()
            rel = f"logs/runtime/{service}/{path.name}"
            try:
                st = path.stat()
            except OSError:
                continue
            row = session.scalar(
                select(LogFile).where(LogFile.path == rel, LogFile.kind == "runtime_segment").limit(1)
            )
            if row is None:
                # 跨项目共享运行段不归入任何业务项目；导出项目诊断时只输出已按 project_id 隔离的 runtime 事件索引
                row = LogFile(project_id=None, kind="runtime_segment", source=service[:32], retention_class="runtime")
                row.path = rel
                session.add(row)
                stats["created"] += 1
            else:
                stats["updated"] += 1
            row.name = path.name[:256]
            row.source = service[:32]
            row.size_bytes = st.st_size
            row.byte_end = st.st_size
            row.state = "AVAILABLE" if sealed else "ACTIVE"
            row.retention_class = "runtime"
            if row.started_at is None:
                row.started_at = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc)
            row.ended_at = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc) if sealed else None
            if sealed and st.st_size > 0 and not row.sha256:
                try:
                    row.sha256 = _sha256_file(path)
                except OSError:
                    pass
    session.flush()
    return stats


def cleanup_runtime_segment_index_row(session: Session, log_row: LogFile) -> None:
    log_row.state = "EXPIRED"
    log_row.ended_at = log_row.ended_at or utcnow()
