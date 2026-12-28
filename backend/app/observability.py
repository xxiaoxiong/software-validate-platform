"""结构化日志与跨层上下文（V4.1）。

约束：
- 标准库 logging + JSON formatter，UTC 时间戳，写入前统一脱敏（message / exception / detail 全部覆盖）；
- ContextVar 使用 token 保存/恢复，请求与 Worker 结束时强制 reset，禁止跨请求/跨项目串链；
- 高吞吐运行日志写本地旋转 JSONL；WARNING+ 或带任务关联的事件进入有界内存队列异步投影，
  队列满时丢弃低优先级并累计 dropped 计数（安全审计与 Job 终态不走此队列，绝不因诊断日志拖垮部署）。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import logging.handlers
import os
import queue
import threading
import time
from contextvars import ContextVar, Token
from pathlib import Path
from threading import Lock
from typing import Any

from app.config import get_settings
from app.redaction import REDACTION_VERSION, redact_text

# 兼容既有导入名
trace_id_var: ContextVar[str] = ContextVar("vvp_trace_id", default="")
job_id_var: ContextVar[int | None] = ContextVar("vvp_job_id", default=None)
sandbox_id_var: ContextVar[int | None] = ContextVar("vvp_sandbox_id", default=None)

request_id_var: ContextVar[str] = ContextVar("vvp_request_id", default="")
client_request_id_var: ContextVar[str] = ContextVar("vvp_client_request_id", default="")
span_id_var: ContextVar[str] = ContextVar("vvp_span_id", default="")
root_trace_id_var: ContextVar[str] = ContextVar("vvp_root_trace_id", default="")
operation_id_var: ContextVar[str] = ContextVar("vvp_operation_id", default="")
user_id_var: ContextVar[int | None] = ContextVar("vvp_user_id", default=None)
username_var: ContextVar[str] = ContextVar("vvp_username", default="")
actor_type_var: ContextVar[str] = ContextVar("vvp_actor_type", default="service")
initiator_user_id_var: ContextVar[int | None] = ContextVar("vvp_initiator_user_id", default=None)
project_id_var: ContextVar[int | None] = ContextVar("vvp_project_id", default=None)
task_id_var: ContextVar[int | None] = ContextVar("vvp_task_id", default=None)
attempt_id_var: ContextVar[int | None] = ContextVar("vvp_attempt_id", default=None)
job_attempt_no_var: ContextVar[int | None] = ContextVar("vvp_job_attempt_no", default=None)
deployment_run_id_var: ContextVar[int | None] = ContextVar("vvp_deployment_run_id", default=None)
check_run_id_var: ContextVar[int | None] = ContextVar("vvp_check_run_id", default=None)
endpoint_id_var: ContextVar[int | None] = ContextVar("vvp_endpoint_id", default=None)
node_id_var: ContextVar[int | None] = ContextVar("vvp_node_id", default=None)
stage_var: ContextVar[str] = ContextVar("vvp_stage", default="")
source_var: ContextVar[str] = ContextVar("vvp_source", default="")
ip_var: ContextVar[str] = ContextVar("vvp_client_ip", default="")
user_agent_var: ContextVar[str] = ContextVar("vvp_user_agent", default="")

_ALL_VARS: dict[str, ContextVar] = {
    "trace_id": trace_id_var,
    "request_id": request_id_var,
    "client_request_id": client_request_id_var,
    "span_id": span_id_var,
    "root_trace_id": root_trace_id_var,
    "operation_id": operation_id_var,
    "user_id": user_id_var,
    "username": username_var,
    "actor_type": actor_type_var,
    "initiator_user_id": initiator_user_id_var,
    "project_id": project_id_var,
    "task_id": task_id_var,
    "attempt_id": attempt_id_var,
    "job_id": job_id_var,
    "job_attempt_no": job_attempt_no_var,
    "sandbox_id": sandbox_id_var,
    "deployment_run_id": deployment_run_id_var,
    "check_run_id": check_run_id_var,
    "endpoint_id": endpoint_id_var,
    "node_id": node_id_var,
    "stage": stage_var,
    "source": source_var,
    "ip": ip_var,
    "user_agent": user_agent_var,
}

_CONTEXT_TO_JSON = (
    "request_id", "trace_id", "span_id", "operation_id", "task_id", "attempt_id",
    "job_id", "job_attempt_no", "sandbox_id", "deployment_run_id", "check_run_id",
    "endpoint_id", "node_id", "project_id", "stage", "user_id", "username",
)

_EXTRA_FIELDS = (
    "method", "path", "status", "duration_ms", "stage", "job_type", "worker_id", "event",
    "action", "node_id", "free_bytes", "threshold_bytes", "error_code", "outcome",
    "probe_status", "http_status", "exit_code", "operation_id", "request_id", "trace_id",
    "task_id", "attempt_id", "sandbox_id", "deployment_run_id", "check_run_id", "endpoint_id",
    "job_attempt_no", "span_id", "run_id", "reason", "close_reason",
)

_NOISY_PATHS = ("/healthz", "/readyz", "/metrics")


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


def context_snapshot() -> dict[str, Any]:
    snap: dict[str, Any] = {}
    for key, var in _ALL_VARS.items():
        val = var.get()
        if val is not None and val != "":
            snap[key] = val
    return snap


def bind_context(**fields: Any) -> list[tuple[ContextVar, Token]]:
    tokens: list[tuple[ContextVar, Token]] = []
    for key, value in fields.items():
        var = _ALL_VARS.get(key)
        if var is not None:
            tokens.append((var, var.set(value)))
    return tokens


_DEFAULT_VALUES: dict[ContextVar, Any] = {var: var.get() for var in _ALL_VARS.values()}


def reset_tokens(tokens: list[tuple[ContextVar, Token]] | None) -> None:
    if not tokens:
        return
    for var, token in reversed(tokens):
        try:
            var.reset(token)
        except (ValueError, RuntimeError):
            var.set(_DEFAULT_VALUES.get(var, ""))


def set_actor(user_id: int | None, username: str = "", actor_type: str = "user") -> None:
    user_id_var.set(user_id)
    username_var.set(username or "")
    actor_type_var.set(actor_type)
    if user_id is not None:
        initiator_user_id_var.set(user_id)


def clear_actor() -> None:
    user_id_var.set(None)
    username_var.set("")
    actor_type_var.set("service")
    initiator_user_id_var.set(None)


def bind_trace(trace_id: str) -> None:
    trace_id_var.set(trace_id)


def bind_job(job_id: int | None, sandbox_id: int | None = None) -> None:
    job_id_var.set(job_id)
    sandbox_id_var.set(sandbox_id)


def clear_job() -> None:
    job_id_var.set(None)
    sandbox_id_var.set(None)


def clear_context() -> None:
    for var, default_value in _DEFAULT_VALUES.items():
        var.set(default_value)


def _utc_iso(epoch_seconds: float) -> str:
    return dt.datetime.fromtimestamp(epoch_seconds, tz=dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        try:
            ctx = context_snapshot()
            payload: dict[str, Any] = {
                "ts": _utc_iso(record.created),
                "level": record.levelname,
                "logger": record.name,
                "service": ctx.get("source") or os.environ.get("VVP_SERVICE_NAME", "api"),
                "message": redact_text(record.getMessage(), max_length=8192),
                "trace_id": ctx.get("trace_id") or "",
                "job_id": ctx.get("job_id"),
                "sandbox_id": ctx.get("sandbox_id"),
                "redaction_version": REDACTION_VERSION,
            }
            for field in _CONTEXT_TO_JSON:
                if field in ctx and ctx[field] != "":
                    payload[field] = ctx[field]
            payload.setdefault("trace_id", ctx.get("trace_id") or "")
            for key in _EXTRA_FIELDS:
                value = getattr(record, key, None)
                if value is None:
                    continue
                if isinstance(value, str):
                    payload[key] = redact_text(value, max_length=4096)
                elif isinstance(value, (int, float, bool)):
                    payload[key] = value
            if "job_id" not in payload or payload["job_id"] is None:
                payload["job_id"] = ctx.get("job_id")
            if "sandbox_id" not in payload or payload["sandbox_id"] is None:
                payload["sandbox_id"] = ctx.get("sandbox_id")
            exc_info = record.exc_info
            if isinstance(exc_info, BaseException):
                exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
            if exc_info and isinstance(exc_info, tuple) and len(exc_info) > 1 and exc_info[1] is not None and "error_code" not in payload:
                err_code = getattr(exc_info[1], "error_code", None)
                if err_code:
                    payload["error_code"] = str(err_code)[:96]
            if exc_info:
                payload["exception"] = redact_text(self.formatException(exc_info), max_length=6000)
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            safe_err = str(getattr(record, "error_code", "") or "")[:96]
            err_part = f',"error_code":"{safe_err}"' if safe_err and safe_err.isalnum() else ""
            return '{"level":"ERROR","logger":"observability","message":"log_format_failed"' + err_part + '}'


_INDEX_QUEUE: queue.Queue[dict[str, Any]] | None = None
_INDEX_STATS = {"enqueued": 0, "dropped": 0, "indexed": 0, "failed": 0}
_INDEX_LOCK = threading.Lock()
_INDEX_THREAD: threading.Thread | None = None


def index_metrics() -> dict[str, int]:
    with _INDEX_LOCK:
        out = dict(_INDEX_STATS)
    out["queue_depth"] = _INDEX_QUEUE.qsize() if _INDEX_QUEUE is not None else 0
    return out


class _DiagnosticIndexHandler(logging.Handler):
    """不执行 DB IO：仅把可索引日志放入有界队列。"""

    def emit(self, record: logging.LogRecord) -> None:
        global _INDEX_QUEUE
        try:
            ctx = context_snapshot()
            has_task_ctx = bool(ctx.get("task_id") or ctx.get("attempt_id") or ctx.get("job_id"))
            if record.levelno < logging.WARNING and not has_task_ctx:
                return
            path = str(getattr(record, "path", "") or "")
            if record.name == "app.api" and any(p in path for p in _NOISY_PATHS):
                return
            payload: dict[str, Any] = {
                "event_id": None,
                "occurred_at": _utc_iso(record.created),
                "level": record.levelname,
                "logger": record.name,
                "message": redact_text(record.getMessage(), max_length=2000),
                "error_code": str(getattr(record, "error_code", "") or (getattr(record.exc_info[1], "error_code", "") if record.exc_info and record.exc_info[1] else "") or "")[:96],
                "duration_ms": getattr(record, "duration_ms", None),
                "status": getattr(record, "status", None),
                "context": ctx,
            }
            exc = redact_text(self.formatException(record.exc_info), max_length=1500) if record.exc_info else ""
            if exc:
                payload["exception"] = exc
            if _INDEX_QUEUE is None:
                _INDEX_QUEUE = queue.Queue(maxsize=get_settings().diag_index_queue_maxsize)
            try:
                _INDEX_QUEUE.put_nowait(payload)
                with _INDEX_LOCK:
                    _INDEX_STATS["enqueued"] += 1
            except queue.Full:
                with _INDEX_LOCK:
                    _INDEX_STATS["dropped"] += 1
        except Exception:
            with _INDEX_LOCK:
                _INDEX_STATS["dropped"] += 1


def flush_runtime_index(limit: int = 500) -> int:
    """同步排空一批运行日志索引（供后台线程与 Worker 维护周期调用）。"""
    global _INDEX_QUEUE
    if _INDEX_QUEUE is None or _INDEX_QUEUE.empty():
        return 0
    batch: list[dict[str, Any]] = []
    while len(batch) < limit:
        try:
            batch.append(_INDEX_QUEUE.get_nowait())
        except queue.Empty:
            break
    if not batch:
        return 0
    try:
        from app.diagnostics.emit import persist_runtime_log_batch

        written = persist_runtime_log_batch(batch)
        with _INDEX_LOCK:
            _INDEX_STATS["indexed"] += written
        return written
    except Exception as exc:
        with _INDEX_LOCK:
            _INDEX_STATS["failed"] += len(batch)
        # 注意：这里不能再次触发 root handler 进入自身队列造成递归（直接写 stderr 简化告警）
        try:
            os.write(2, f"vvp.runtime_index_flush_failed count={len(batch)} err={type(exc).__name__}\n".encode("utf-8"))
        except OSError:
            pass
        return 0


def _indexer_loop() -> None:
    while True:
        time.sleep(1.0)
        try:
            flush_runtime_index(500)
        except Exception:
            pass


def _start_indexer_thread() -> None:
    global _INDEX_THREAD
    if _INDEX_THREAD is not None and _INDEX_THREAD.is_alive():
        return
    if os.environ.get("VVP_DISABLE_LOG_INDEXER", "").lower() in {"1", "true", "yes"}:
        return
    _INDEX_THREAD = threading.Thread(target=_indexer_loop, name="vvp-log-indexer", daemon=True)
    _INDEX_THREAD.start()


def setup_logging(service: str | None = None) -> None:
    """幂等配置 root JSON handler、受控 JSONL 文件输出与有界索引队列。"""
    settings = get_settings()
    service_name = service or settings.service_name or os.environ.get("VVP_SERVICE_NAME", "api")
    os.environ.setdefault("VVP_SERVICE_NAME", service_name)
    source_var.set(service_name)
    level = os.environ.get("VVP_LOG_LEVEL", "INFO").upper()
    root = logging.getLogger()
    if getattr(root, "_vvp_json_configured", False):
        return
    formatter = JsonFormatter()
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    root.handlers = [handler]
    root.setLevel(level)

    # 每进程独立文件名，避免多 Worker 同时轮转竞争
    runtime_dir = Path(settings.storage_path) / "logs" / "runtime" / service_name
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
        log_file = os.environ.get("VVP_LOG_FILE", "") or str(runtime_dir / f"{service_name}-{os.getpid()}.jsonl")
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        max_bytes = int(os.environ.get("VVP_LOG_MAX_BYTES", str(settings.runtime_log_max_bytes)))
        file_handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=settings.runtime_log_backup_count, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        # 文件日志不可用不应阻止服务启动，但必须保留 stdout 结构化日志
        pass

    index_handler = _DiagnosticIndexHandler(level=logging.INFO)
    index_handler.setLevel(logging.INFO)
    root.addHandler(index_handler)

    for name in ("uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).propagate = False
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root._vvp_json_configured = True  # type: ignore[attr-defined]
    _start_indexer_thread()
