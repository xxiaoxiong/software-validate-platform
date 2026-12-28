"""非审计类诊断事件工厂（timeline / runtime 投影写入，绝不绕过 redaction）。"""
from __future__ import annotations

import datetime as dt
import logging
import uuid
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import DiagnosticEvent, utcnow
from app.observability import context_snapshot
from app.redaction import REDACTION_VERSION, redact_text, sanitize_attributes

logger = logging.getLogger("app.diagnostics.emit")

_NAMESPACE = uuid.UUID("7f6b0f50-4d3f-5b3a-9c62-8a10c0ffee01")

_ALLOWED_OUTCOMES = {"STARTED", "SUCCEEDED", "FAILED", "DENIED", "CANCELLED", "BLOCKED", "SKIPPED", "UNKNOWN"}
_ALLOWED_SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_SEVERITY_FOR_OUTCOME = {
    "SUCCEEDED": "INFO", "STARTED": "INFO", "SKIPPED": "INFO", "UNKNOWN": "INFO",
    "BLOCKED": "WARNING", "DENIED": "WARNING", "CANCELLED": "WARNING", "FAILED": "ERROR",
}


def deterministic_event_id(dedupe_key: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, dedupe_key))


def _none_if_empty(val: str) -> str:
    return (val or "")[:96]


def build_event_row(**kw: Any) -> dict[str, Any]:
    ctx = context_snapshot()
    occurred = kw.get("occurred_at")
    if isinstance(occurred, str):
        occurred = dt.datetime.fromisoformat(occurred.replace("Z", "+00:00"))
    if not isinstance(occurred, dt.datetime):
        occurred = utcnow()
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=dt.timezone.utc)
    outcome = str(kw.get("outcome") or "UNKNOWN").upper()
    if outcome not in _ALLOWED_OUTCOMES:
        outcome = "UNKNOWN"
    severity = str(kw.get("severity") or "").upper()
    if severity not in _ALLOWED_SEVERITIES:
        severity = _SEVERITY_FOR_OUTCOME[outcome]

    event_id = kw.get("event_id")
    if not event_id and kw.get("dedupe_key"):
        event_id = deterministic_event_id(str(kw["dedupe_key"]))
    event_id = str(event_id or uuid.uuid4())[:64]

    pid = kw.get("project_id") if kw.get("project_id") is not None else ctx.get("project_id")
    scope = str(kw.get("scope") or ("project" if pid is not None else "system"))[:24]
    source = str(kw.get("source") or ctx.get("source") or "api")[:32]
    attrs = dict(kw.get("attributes") or {})
    for extra_key in ("client_request_id", "root_trace_id"):
        if ctx.get(extra_key) and extra_key not in attrs:
            attrs[extra_key] = ctx[extra_key]
    if kw.get("job_attempt_no") is None and ctx.get("job_attempt_no") is not None:
        kw["job_attempt_no"] = ctx.get("job_attempt_no")

    refs = [str(r)[:160] for r in (kw.get("evidence_refs") or [])[:50]]
    return {
        "event_id": event_id,
        "schema_version": "1.0",
        "category": str(kw.get("category") or "timeline")[:16],
        "origin": str(kw.get("origin") or "domain")[:32],
        "source": source,
        "source_seq": int(kw.get("source_seq") or 0),
        "occurred_at": occurred,
        "observed_at": utcnow(),
        "project_id": int(pid) if pid is not None else None,
        "project_scope_key": str(kw.get("project_scope_key") or (f"project:{pid}" if pid is not None else "system"))[:96],
        "scope": scope,
        "actor_type": str(kw.get("actor_type") or ctx.get("actor_type") or "service")[:16],
        "actor_id": str(kw.get("actor_id") if kw.get("actor_id") is not None else (ctx.get("user_id") or source))[:64],
        "initiator_user_id": kw.get("initiator_user_id") if kw.get("initiator_user_id") is not None else ctx.get("initiator_user_id"),
        "username": str(kw.get("username") or ctx.get("username") or "")[:64],
        "task_id": kw.get("task_id") if kw.get("task_id") is not None else ctx.get("task_id"),
        "attempt_id": kw.get("attempt_id") if kw.get("attempt_id") is not None else ctx.get("attempt_id"),
        "job_id": kw.get("job_id") if kw.get("job_id") is not None else ctx.get("job_id"),
        "job_attempt_no": kw.get("job_attempt_no"),
        "sandbox_id": kw.get("sandbox_id") if kw.get("sandbox_id") is not None else ctx.get("sandbox_id"),
        "deployment_run_id": kw.get("deployment_run_id"),
        "check_run_id": kw.get("check_run_id"),
        "endpoint_id": kw.get("endpoint_id"),
        "node_id": kw.get("node_id"),
        "trace_id": str(kw.get("trace_id") if kw.get("trace_id") is not None else (ctx.get("trace_id") or ""))[:64],
        "request_id": str(kw.get("request_id") if kw.get("request_id") is not None else (ctx.get("request_id") or ""))[:64],
        "span_id": str(kw.get("span_id") if kw.get("span_id") is not None else (ctx.get("span_id") or ""))[:16],
        "operation_id": str(kw.get("operation_id") if kw.get("operation_id") is not None else (ctx.get("operation_id") or ""))[:64],
        "stage": str(kw.get("stage") if kw.get("stage") is not None else (ctx.get("stage") or ""))[:48],
        "event_type": str(kw.get("event_type") or "domain.event")[:96],
        "action": str(kw.get("action") or "")[:64],
        "severity": severity,
        "outcome": outcome,
        "error_code": _none_if_empty(str(kw.get("error_code") or "")),
        "message": redact_text(str(kw.get("message") or ""), max_length=2000),
        "duration_ms": int(kw["duration_ms"]) if kw.get("duration_ms") is not None and int(kw["duration_ms"]) >= 0 else None,
        "object_type": str(kw.get("object_type") or "")[:64],
        "object_id": str(kw.get("object_id") if kw.get("object_id") is not None else "")[:64],
        "attributes": sanitize_attributes(attrs, max_keys=64, max_bytes=32768),
        "evidence_refs": refs,
        "redaction_version": REDACTION_VERSION,
        "integrity_status": str(kw.get("integrity_status") or "VERIFIED")[:24],
        "audit_id": kw.get("audit_id"),
        "job_event_id": kw.get("job_event_id"),
    }


def _insert_rows(session: Session, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    if session.get_bind().dialect.name == "postgresql":
        stmt = pg_insert(DiagnosticEvent).values(rows).on_conflict_do_nothing(index_elements=["event_id"])
        result = session.execute(stmt)
        return max(0, result.rowcount or 0)
    written = 0
    from sqlalchemy import select

    for row in rows:
        if session.scalar(select(DiagnosticEvent.id).where(DiagnosticEvent.event_id == row["event_id"])):
            continue
        session.add(DiagnosticEvent(**row))
        written += 1
    if written:
        session.flush()
    return written


def emit_event(event_type: str, message: str = "", *, session: Session | None = None, **kwargs: Any) -> dict[str, Any]:
    """写入规范化诊断事件到统一读模型。

    - 传 `session`：加入调用方当前事务（同事务提交/回滚，适合状态迁移点）；
    - 不传 `session`：独立短事务提交并幂等去重；若 DB 暂时不可用则记录本地错误并返回行字典（不阻断主业务，进程事件可靠性由源表保障）。
    """
    kwargs.setdefault("event_type", event_type)
    kwargs.setdefault("message", message)
    row = build_event_row(**kwargs)
    if session is not None:
        _insert_rows(session, [row])
        return row
    from app.db import SessionLocal

    try:
        with SessionLocal() as own:
            _insert_rows(own, [row])
            own.commit()
    except Exception as exc:
        logger.debug("diagnostics.emit_deferred", extra={"error_code": "DIAG_EMIT_DEFERRED", "reason": type(exc).__name__})
    return row


def persist_runtime_log_batch(batch: list[dict[str, Any]]) -> int:
    """将 observability 有界队列中的日志批次投影到 runtime 索引（best-effort，显式统计失败）。"""
    if not batch:
        return 0
    rows: list[dict[str, Any]] = []
    for item in batch:
        ctx = item.get("context") or {}
        level = str(item.get("level") or "INFO").upper()
        logger_name = str(item.get("logger") or "")
        source = str(ctx.get("source") or ("gateway" if logger_name.startswith("app.gateway") else "api"))[:32]
        severity = "ERROR" if level in {"ERROR", "CRITICAL"} else ("WARNING" if level == "WARNING" else "INFO")
        outcome = "FAILED" if severity == "ERROR" else ("UNKNOWN" if severity != "WARNING" else "UNKNOWN")
        attrs: dict[str, Any] = {"logger": logger_name}
        if item.get("exception"):
            attrs["exception"] = item["exception"]
        if item.get("status") is not None:
            raw_status = item["status"]
            is_num_status = isinstance(raw_status, int) or (isinstance(raw_status, str) and raw_status.isdigit())
            if is_num_status:
                attrs["http_status"] = int(raw_status)
                if int(raw_status) >= 400 and not item.get("error_code"):
                    attrs["http_error"] = True
            else:
                attrs["status_label"] = str(raw_status)[:32]
        rows.append(build_event_row(
            event_id=str(uuid.uuid4()),
            category="runtime",
            origin="runtime",
            source=source,
            occurred_at=item.get("occurred_at"),
            severity=severity,
            outcome=outcome,
            error_code=item.get("error_code") or "",
            message=item.get("message") or "",
            duration_ms=item.get("duration_ms"),
            stage=ctx.get("stage") or "",
            project_id=ctx.get("project_id"),
            task_id=ctx.get("task_id"),
            attempt_id=ctx.get("attempt_id"),
            job_id=ctx.get("job_id"),
            job_attempt_no=ctx.get("job_attempt_no"),
            sandbox_id=ctx.get("sandbox_id"),
            trace_id=ctx.get("trace_id"),
            request_id=ctx.get("request_id"),
            span_id=ctx.get("span_id"),
            operation_id=ctx.get("operation_id"),
            user_id=ctx.get("user_id"),
            actor_id=ctx.get("user_id") or source,
            username=ctx.get("username") or "",
            attributes=attrs,
        ))
    from app.db import SessionLocal

    with SessionLocal() as session:
        written = _insert_rows(session, rows)
        session.commit()
    return written


def event_to_dict(row: DiagnosticEvent) -> dict[str, Any]:
    def iso(val: dt.datetime | None) -> str | None:
        if val is None:
            return None
        v = val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
        return v.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")

    def clean(val: Any) -> Any:
        return val if val not in ("", None) else None

    return {
        "id": row.id,
        "event_id": row.event_id,
        "schema_version": row.schema_version or "1.0",
        "category": row.category,
        "origin": row.origin,
        "source": row.source,
        "source_seq": row.source_seq,
        "occurred_at": iso(row.occurred_at),
        "observed_at": iso(row.observed_at),
        "project_id": row.project_id if row.scope in {"project", "legacy_project"} else None,
        "scope": row.scope,
        "actor_type": row.actor_type,
        "actor_id": clean(row.actor_id),
        "initiator_user_id": row.initiator_user_id,
        "username": row.username or "",
        "task_id": row.task_id,
        "attempt_id": row.attempt_id,
        "job_id": row.job_id,
        "job_attempt_no": row.job_attempt_no,
        "sandbox_id": row.sandbox_id,
        "deployment_run_id": row.deployment_run_id,
        "check_run_id": row.check_run_id,
        "endpoint_id": row.endpoint_id,
        "node_id": row.node_id,
        "trace_id": clean(row.trace_id),
        "request_id": clean(row.request_id),
        "span_id": clean(row.span_id),
        "operation_id": clean(row.operation_id),
        "stage": clean(row.stage),
        "event_type": row.event_type,
        "action": row.action or row.event_type,
        "severity": row.severity,
        "outcome": row.outcome,
        "error_code": clean(row.error_code),
        "message": row.message or "",
        "duration_ms": row.duration_ms,
        "object_type": row.object_type or "",
        "object_id": row.object_id or "",
        "attributes": row.attributes or {},
        "evidence_refs": row.evidence_refs or [],
        "redaction_version": row.redaction_version or REDACTION_VERSION,
        "integrity_status": row.integrity_status,
    }
