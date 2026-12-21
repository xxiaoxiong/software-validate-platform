"""结构化日志（P7-05）：所有日志为 JSON 行，带 trace_id / job_id / sandbox_id。

约束：
- 不引入额外依赖，直接用标准库 logging + JSON formatter；
- trace_id 来自请求头 x-request-id 或为新生成值，随响应头返回；
- Worker 处理任务期间把 job_id/sandbox_id 绑定到 contextvar，后续该线程所有日志自动带上；
- 可选 VVP_LOG_FILE 同时写文件，便于离线部署收集与证据留存。
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import time
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

trace_id_var: ContextVar[str] = ContextVar("vvp_trace_id", default="")
job_id_var: ContextVar[int | None] = ContextVar("vvp_job_id", default=None)
sandbox_id_var: ContextVar[int | None] = ContextVar("vvp_sandbox_id", default=None)

_EXTRA_FIELDS = (
    "method",
    "path",
    "status",
    "duration_ms",
    "stage",
    "job_type",
    "worker_id",
    "event",
    "action",
    "node_id",
    "free_bytes",
    "threshold_bytes",
)


class StorageObjectMetrics:
    """Sample stored file lengths without making a scrape wait for a directory walk."""

    def __init__(self, interval: float = 60) -> None:
        self.interval = interval
        self.sample: tuple[int, float] | None = None
        self._next_sample = 0.0
        self._sampling = Lock()

    def due(self) -> bool:
        return time.monotonic() >= self._next_sample and not self._sampling.locked()

    def collect(self, root: Path) -> None:
        if not self._sampling.acquire(blocking=False):
            return
        try:
            if time.monotonic() < self._next_sample:
                return
            self._next_sample = time.monotonic() + self.interval
            total = 0
            for path in root.rglob("*"):
                try:
                    if path.is_file():
                        total += path.stat().st_size
                except FileNotFoundError:
                    continue
            self.sample = total, time.time()
        except OSError:
            logging.getLogger(__name__).warning("storage.object_sample_failed", exc_info=True)
        finally:
            self._sampling.release()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record_job = getattr(record, "job_id", None)
        record_sandbox = getattr(record, "sandbox_id", None)
        payload: dict[str, object] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": trace_id_var.get() or "",
            "job_id": record_job if record_job is not None else job_id_var.get(),
            "sandbox_id": record_sandbox if record_sandbox is not None else sandbox_id_var.get(),
        }
        for key in _EXTRA_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)[-4000:]
        return json.dumps(payload, ensure_ascii=False)


def bind_trace(trace_id: str) -> None:
    trace_id_var.set(trace_id)


def bind_job(job_id: int | None, sandbox_id: int | None = None) -> None:
    job_id_var.set(job_id)
    sandbox_id_var.set(sandbox_id)


def clear_job() -> None:
    job_id_var.set(None)
    sandbox_id_var.set(None)


def setup_logging() -> None:
    """幂等配置：root 使用 JSON handler；uvicorn 默认 access 日志关闭，改由中间件输出结构化请求日志。"""
    level = os.environ.get("VVP_LOG_LEVEL", "INFO").upper()
    root = logging.getLogger()
    if getattr(root, "_vvp_json_configured", False):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.setLevel(level)
    log_file = os.environ.get("VVP_LOG_FILE", "")
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        max_bytes = int(os.environ.get("VVP_LOG_MAX_BYTES", str(32 * 1024 * 1024)))
        file_handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(JsonFormatter())
        root.addHandler(file_handler)
    for name in ("uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).propagate = False
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root._vvp_json_configured = True  # type: ignore[attr-defined]
