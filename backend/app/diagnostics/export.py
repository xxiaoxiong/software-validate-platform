"""异步诊断包导出（G16/G17/G18）：冻结高水位、可信关联、二次脱敏、ZIP/JSONL/CSV/MD 与离线 manifest。"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import platform
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.audit import record_audit, record_audit_independent
from app.config import get_settings
from app.db import SessionLocal
from app.deps import PROJECT_CAPABILITIES, ensure_project_capability, ensure_system_capability, get_project, project_role
from app.diagnostics.agent_logs import fetch_agent_log_summary
from app.diagnostics.catalog import title_for
from app.diagnostics.emit import event_to_dict
from app.diagnostics.guide import build_deterministic_summary, render_ai_guide
from app.diagnostics.logs import resolve_managed_log_path
from app.diagnostics.query import (
    _like_escape, _split_csv, as_utc, build_event_filters, clean_keyword, iso_utc, parse_time_value, resolve_window,
)
from app.diagnostics.retention import load_policy as _load_policy
from app.errors import ApiError
from app.jobs.queue import enqueue
from app.models import (
    AcceptanceChecklist, AcceptanceRecord, AcceptanceSignoff, ApplicationEndpoint, AuditLog,
    CheckRun, DeploymentContractVersion, DeploymentRecipe, DeploymentRun, DeploymentStep,
    DiagnosticEvent, DiagnosticExport, EnvironmentSnapshot, ExecutionNode, Job, JobEvent, LogFile,
    OSImage, ProductVersion, Project, Report, ReproductionPlan, Sandbox, SandboxTemplate,
    StageOperation, User, ValidationAttempt, ValidationTask, utcnow,
)
from app.redaction import (
    REDACTION_VERSION, csv_safe_cell, pseudonymize_ip, redact_text, redact_value, sanitize_attributes,
)
from app.storage.local import storage

load_policy = _load_policy

_VALID_MODES = {"time", "task"}
_VALID_DETAILS = {"compact", "standard", "detailed"}
_CATEGORY_ALIASES = {
    "audit": "audit", "timeline": "timeline",
    "runtime": "runtime_log", "runtime_log": "runtime_log", "logs": "runtime_log",
    "evidence": "evidence", "results": "evidence", "result": "evidence",
}
_CANONICAL_CATEGORIES = ("audit", "timeline", "runtime_log", "evidence")
_ALLOWED_FORMATS = {"zip", "csv", "jsonl", "markdown"}
_FILTER_WHITELIST = (
    "severity", "levels", "outcome", "source", "sources", "error_code", "stage", "q",
    "job_id", "action", "event_type", "trace_id", "request_id",
)
_DELIVERY_AUDIT_DENY_PREFIXES = (
    "auth.", "security.", "project.member", "user.", "retention.",
    "diagnostic.export", "diagnostic.log", "diagnostic.access", "access.session",
)
_PATH_SAFE_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_EVENT_SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_EVENT_OUTCOMES = {"STARTED", "SUCCEEDED", "FAILED", "DENIED", "CANCELLED", "BLOCKED", "SKIPPED", "UNKNOWN"}
_ACTOR_TYPES = {"user", "service", "anonymous", "share"}

_FINAL_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b(password|passwd)\s*[:=]\s*['\"]?[A-Za-z0-9!@#$%^&*_-]{8,}"),
]


def _scrub_verified_text(text: str) -> str:
    out = text
    for pat in _FINAL_SECRET_PATTERNS:
        out = pat.sub("<redacted>", out)
    return out


def _json_dumps_text(obj: Any, *, indent: int | None = None) -> str:
    if indent is not None:
        txt = json.dumps(obj, ensure_ascii=False, indent=indent, default=str)
    else:
        txt = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    txt = txt.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").replace("\x85", "\\u0085")
    return _scrub_verified_text(txt)


def _jsonl_bytes(rows: list[dict[str, Any]]) -> tuple[bytes, int]:
    if not rows:
        return b"", 0
    lines = [_json_dumps_text(r) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8"), len(lines)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _duration_seconds(started: dt.datetime | None, finished: dt.datetime | None, detail: dict | None = None) -> float | None:
    if started and finished:
        return round(max(0.0, (as_utc(finished) - as_utc(started)).total_seconds()), 3)
    if detail and isinstance(detail.get("duration_seconds"), (int, float)):
        return float(detail["duration_seconds"])
    return None


def _norm_severity(val: str | None) -> str:
    v = (val or "").upper()
    if v == "WARN":
        v = "WARNING"
    return v if v in _EVENT_SEVERITIES else "INFO"


def _norm_outcome(val: str | None) -> str:
    v = (val or "").upper()
    return v if v in _EVENT_OUTCOMES else "UNKNOWN"


# ---------------------------------------------------------------------------
# AuditLog 过滤（预览与导出共用）与序列化
# ---------------------------------------------------------------------------
def _delivery_audit_conditions_auditlog(uid: int | None, username: str | None) -> list[Any]:
    own = [AuditLog.task_id.is_not(None)]
    if uid is not None:
        own.append(AuditLog.initiator_user_id == uid)
    if username:
        own.append(AuditLog.username == username)
    return [
        or_(*own),
        *[AuditLog.action.not_like(f"{p}%") for p in _DELIVERY_AUDIT_DENY_PREFIXES],
    ]


def _audit_conditions(
    filters: dict[str, Any] | None = None,
    *,
    from_at: dt.datetime | None = None,
    to_at: dt.datetime | None = None,
    high_watermark_id: int | None = None,
    project_id: int | None = None,
    is_system: bool = False,
    task_cond: Any | None = None,
    delivery_acl: tuple[int | None, str | None] | None = None,
) -> list[Any]:
    conds: list[Any] = []
    if is_system:
        conds.extend([AuditLog.scope == "system", AuditLog.project_id.is_(None)])
    elif project_id is not None:
        conds.append(AuditLog.project_id == project_id)
    if from_at is not None:
        conds.append(AuditLog.created_at >= from_at)
    if to_at is not None:
        conds.append(AuditLog.created_at < to_at)
    if high_watermark_id is not None:
        conds.append(AuditLog.id <= int(high_watermark_id))
    if task_cond is not None:
        conds.append(task_cond)
    if delivery_acl is not None:
        conds.extend(_delivery_audit_conditions_auditlog(delivery_acl[0], delivery_acl[1]))

    f = filters or {}
    sevs = [s.upper() for s in (_split_csv(f.get("severity")) + _split_csv(f.get("levels")))]
    if sevs:
        conds.append(AuditLog.severity.in_(sevs))
    outs = [o.upper() for o in _split_csv(f.get("outcome"))]
    if outs:
        conds.append(AuditLog.outcome.in_(outs))
    srcs = _split_csv(f.get("sources")) + _split_csv(f.get("source"))
    if srcs:
        conds.append(AuditLog.source.in_(srcs))
    if f.get("error_code"):
        conds.append(AuditLog.error_code == str(f["error_code"])[:96])
    if f.get("stage"):
        conds.append(AuditLog.stage == str(f["stage"])[:48])
    if f.get("trace_id"):
        conds.append(AuditLog.trace_id == str(f["trace_id"])[:64])
    if f.get("request_id"):
        conds.append(AuditLog.request_id == str(f["request_id"])[:64])
    if f.get("job_id"):
        conds.append(AuditLog.job_id == int(f["job_id"]))
    if f.get("action"):
        conds.append(AuditLog.action == str(f["action"])[:64])
    elif f.get("event_type"):
        conds.append(AuditLog.action == str(f["event_type"])[:64])
    kw = clean_keyword(f.get("q"))
    if kw:
        pat = f"%{_like_escape(kw)}%"
        conds.append(or_(
            AuditLog.action.ilike(pat, escape="\\"),
            AuditLog.error_code.ilike(pat, escape="\\"),
            AuditLog.object_type.ilike(pat, escape="\\"),
        ))
    return conds


def audit_row_to_dict(row: AuditLog, *, ip_secret: str, pseudonymize_ips: bool = True) -> dict[str, Any]:
    detail = redact_value(row.detail or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)
    if not isinstance(detail, dict):
        detail = {"value": detail}
    attrs_src = dict(row.attributes or {})
    attrs_src.pop("ip", None)
    attrs_src["detail"] = detail
    attrs_src["audit_id"] = row.id
    if row.ip:
        attrs_src["ip_alias"] = pseudonymize_ip(row.ip, ip_secret)
    attrs = sanitize_attributes(attrs_src, max_keys=64, max_bytes=32768)

    scope_val = row.scope if row.scope in {"project", "system", "legacy", "legacy_project"} else ("project" if row.project_id else "system")
    actor_type = row.actor_type if row.actor_type in _ACTOR_TYPES else ("user" if row.user_id else "service")
    msg_base = f"{title_for(row.action)} ({row.action})"
    if isinstance(detail.get("message"), str) and detail["message"]:
        msg_base += "：" + detail["message"]
    elif row.object_type:
        msg_base += f" {row.object_type}" + (f"#{row.object_id}" if row.object_id else "")
    ts = row.created_at or utcnow()
    refs = [f"audit:{row.id}"]
    sha = str(detail.get("sha256") or detail.get("file_sha256") or "")
    if re.fullmatch(r"[0-9a-fA-F]{64}", sha):
        refs.append(f"sha256:{sha.lower()}")
    return {
        "schema_version": "1.0",
        "event_id": row.event_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"vvp-audit-{row.id}")),
        "category": "audit",
        "source": (row.source or "api")[:32],
        "source_seq": 0,
        "occurred_at": iso_utc(ts),
        "observed_at": iso_utc(ts),
        "project_id": row.project_id if scope_val in {"project", "legacy_project"} else None,
        "scope": scope_val,
        "actor_type": actor_type,
        "actor_id": str(row.user_id) if row.user_id is not None else (row.username or None),
        "initiator_user_id": row.initiator_user_id if row.initiator_user_id is not None else row.user_id,
        "username": redact_text(row.username or "", max_length=64),
        "task_id": row.task_id,
        "attempt_id": row.attempt_id,
        "job_id": row.job_id,
        "job_attempt_no": None,
        "sandbox_id": None,
        "deployment_run_id": None,
        "check_run_id": None,
        "endpoint_id": None,
        "node_id": None,
        "trace_id": row.trace_id or None,
        "request_id": row.request_id or None,
        "span_id": (row.attributes or {}).get("span_id") if isinstance((row.attributes or {}).get("span_id"), str) else None,
        "operation_id": None,
        "stage": row.stage or None,
        "event_type": (row.action or "audit.event")[:96],
        "action": (row.action or "")[:64],
        "title": title_for(row.action),
        "severity": _norm_severity(row.severity),
        "outcome": _norm_outcome(row.outcome),
        "error_code": row.error_code or None,
        "message": redact_text(msg_base, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=2000),
        "duration_ms": None,
        "object_type": (row.object_type or "")[:64],
        "object_id": (row.object_id or "")[:64],
        "attributes": attrs,
        "evidence_refs": refs,
        "redaction_version": REDACTION_VERSION,
        "integrity_status": row.integrity_status if row.integrity_status in {"VERIFIED", "LEGACY", "UNVERIFIED", "REDACTION_FLAGGED"} else "VERIFIED",
        "audit_id": row.id,
    }


def _export_event_dict(row: DiagnosticEvent, *, pseudonymize_ips: bool, ip_secret: str) -> dict[str, Any]:
    d = event_to_dict(row)
    d["severity"] = _norm_severity(d.get("severity"))
    d["outcome"] = _norm_outcome(d.get("outcome"))
    d["actor_type"] = d.get("actor_type") if d.get("actor_type") in _ACTOR_TYPES else "service"
    if d.get("scope") not in {"project", "system", "legacy", "legacy_project"}:
        d["scope"] = "project" if row.project_id else "system"
    attrs = redact_value(d.get("attributes") or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)
    d["attributes"] = attrs if isinstance(attrs, dict) else {}
    d["message"] = redact_text(d.get("message") or "", pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=2000)
    d["title"] = title_for(d.get("event_type"))
    return d


def _compact_select(items: list[dict[str, Any]], context_n: int = 30) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda r: (str(r.get("occurred_at") or ""), str(r.get("event_id") or "")))
    keep: set[int] = set()
    for i, row in enumerate(ordered):
        if row.get("outcome") in {"FAILED", "DENIED", "BLOCKED"} or row.get("severity") in {"ERROR", "CRITICAL", "WARNING"}:
            for j in range(max(0, i - context_n), min(len(ordered), i + context_n + 1)):
                keep.add(j)
    return [ordered[i] for i in sorted(keep)]


# ---------------------------------------------------------------------------
# 参数冻结与归一化
# ---------------------------------------------------------------------------
def _normalize_categories(raw: Any) -> list[str]:
    if raw is None:
        return list(_CANONICAL_CATEGORIES)
    if isinstance(raw, str):
        raw = _split_csv(raw)
    if not isinstance(raw, list):
        raise ApiError("INVALID_REQUEST", "categories 必须是字符串数组", status_code=422)
    mapped = set()
    for item in raw:
        key = _CATEGORY_ALIASES.get(str(item).strip().lower())
        if key is None:
            raise ApiError("INVALID_REQUEST", f"不支持的导出类别: {item}", status_code=422)
        mapped.add(key)
    if not mapped:
        raise ApiError("INVALID_REQUEST", "categories 不能为空", status_code=422)
    return [c for c in _CANONICAL_CATEGORIES if c in mapped]


def _normalize_formats(raw: Any) -> list[str]:
    if raw is None:
        return ["zip"]
    if isinstance(raw, str):
        raw = _split_csv(raw)
    if not isinstance(raw, list) or not raw:
        raise ApiError("INVALID_REQUEST", "formats 必须是非空数组", status_code=422)
    out: list[str] = []
    for item in raw:
        v = str(item).strip().lower()
        if v == "md":
            v = "markdown"
        if v not in _ALLOWED_FORMATS:
            raise ApiError("INVALID_REQUEST", f"不支持的导出格式: {item}（可选 zip/csv/jsonl/markdown）", status_code=422)
        if v not in out:
            out.append(v)
    if "zip" not in out:
        out.insert(0, "zip")
    return out


def _normalize_filters(payload: dict[str, Any], *, time_span_seconds: float | None) -> dict[str, Any]:
    raw_filters: dict[str, Any] = {}
    nested = payload.get("filters")
    if isinstance(nested, dict):
        raw_filters.update(nested)
    for key in _FILTER_WHITELIST:
        if key in payload and payload[key] is not None and payload[key] != "":
            raw_filters[key] = payload[key]

    clean: dict[str, Any] = {}
    sevs = _split_csv(raw_filters.get("severity")) + _split_csv(raw_filters.get("levels"))
    if sevs:
        clean["severity"] = [s.upper() for s in sevs]
    outs = [o.upper() for o in _split_csv(raw_filters.get("outcome"))]
    if outs:
        clean["outcome"] = outs
    srcs = _split_csv(raw_filters.get("sources")) + _split_csv(raw_filters.get("source"))
    if srcs:
        clean["source"] = srcs
    for key in ("error_code", "stage", "action", "event_type", "trace_id", "request_id"):
        val = raw_filters.get(key)
        if val is not None and str(val) != "":
            clean[key] = str(val)[:96]
    if raw_filters.get("job_id") is not None:
        try:
            jid = int(raw_filters["job_id"])
        except (ValueError, TypeError) as exc:
            raise ApiError("INVALID_REQUEST", "job_id 必须为整数", status_code=422) from exc
        if jid <= 0:
            raise ApiError("INVALID_REQUEST", "job_id 必须为正整数", status_code=422)
        clean["job_id"] = jid
    q = clean_keyword(raw_filters.get("q"))
    if q:
        if time_span_seconds is not None and time_span_seconds > 7 * 86400:
            raise ApiError("INVALID_TIME_RANGE", "关键词过滤要求时间窗口不超过 7 天（或改用任务导出）", status_code=422)
        clean["q"] = q
    return clean


def _parse_int_list(val: Any, field_name: str) -> list[int] | None:
    if val is None:
        return None
    if not isinstance(val, list):
        raise ApiError("INVALID_REQUEST", f"{field_name} 必须是整数数组", status_code=422)
    out: set[int] = set()
    for item in val:
        if isinstance(item, bool):
            raise ApiError("INVALID_REQUEST", f"{field_name} 元素必须为整数", status_code=422)
        try:
            n = int(item)
        except (ValueError, TypeError) as exc:
            raise ApiError("INVALID_REQUEST", f"{field_name} 元素必须为整数", status_code=422) from exc
        if n <= 0:
            raise ApiError("INVALID_REQUEST", f"{field_name} 元素必须为正整数", status_code=422)
        out.add(n)
    return sorted(out)


def _deny_audit(*, user_id: int | None, username: str, object_type: str, object_id: str, detail: dict, error_code: str = "ACCESS_DENIED") -> None:
    record_audit_independent(
        action="diagnostic.access_denied", user=None, username=username, project_id=None, scope="system",
        object_type=object_type, object_id=object_id[:64], detail=detail,
        outcome="DENIED", severity="WARNING", error_code=error_code,
    )


def _normalize_params(
    session: Session,
    *,
    project_id: int | None,
    is_system: bool,
    payload: dict[str, Any],
    cutoff_observed_at: dt.datetime,
    now: dt.datetime,
    strict_cutoff: bool = True,
) -> dict[str, Any]:
    payload = payload or {}
    mode = str(payload.get("mode") or ("task" if payload.get("task_id") is not None else "time")).strip().lower()
    if mode not in _VALID_MODES:
        raise ApiError("INVALID_REQUEST", "mode 必须为 time 或 task", status_code=422)
    if is_system:
        if mode == "task":
            raise ApiError("INVALID_REQUEST", "系统范围导出仅支持 mode='time'（任务导出请使用项目路由）", status_code=422)
        scope = "system"
    else:
        if project_id is None:
            raise ApiError("INVALID_REQUEST", "项目导出缺少 project_id", status_code=422)
        scope = "project"

    detail = str(payload.get("detail") or "standard").strip().lower()
    if detail not in _VALID_DETAILS:
        raise ApiError("INVALID_REQUEST", "detail 必须为 compact/standard/detailed", status_code=422)
    tz_name = str(payload.get("timezone") or "UTC").strip() or "UTC"
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ApiError("INVALID_REQUEST", f"非法 IANA 时区名: {tz_name}", status_code=422) from exc
    categories = _normalize_categories(payload.get("categories"))
    formats = _normalize_formats(payload.get("formats"))

    task_obj = None
    task_id = None
    attempt_ids: list[int] = []
    requested_from: dt.datetime | None = None
    requested_to: dt.datetime | None = None
    from_at: dt.datetime | None = None
    to_at: dt.datetime | None = None
    effective_from: dt.datetime | None = None
    effective_to: dt.datetime | None = None

    if mode == "task":
        raw_tid = payload.get("task_id")
        if isinstance(raw_tid, bool) or raw_tid is None:
            raise ApiError("INVALID_REQUEST", "任务导出必须提供正整数 task_id", status_code=422)
        try:
            task_id = int(raw_tid)
        except (ValueError, TypeError) as exc:
            raise ApiError("INVALID_REQUEST", "task_id 必须为整数", status_code=422) from exc
        task_obj = session.get(ValidationTask, task_id)
        if task_obj is None or task_obj.project_id != project_id:
            cross_pid = task_obj.id if task_obj is not None else None
            session.rollback()
            _deny_audit(
                user_id=None, username="", object_type="validation_task", object_id=str(task_id),
                detail={"requested_project_id": project_id, "found_task_id": cross_pid, "reason": "cross_project_task_export"},
            )
            raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)
        parsed_attempts = _parse_int_list(payload.get("attempt_ids"), "attempt_ids")
        if parsed_attempts:
            owned = set(session.scalars(
                select(ValidationAttempt.id).where(
                    ValidationAttempt.id.in_(parsed_attempts), ValidationAttempt.task_id == task_obj.id
                )
            ).all())
            if owned != set(parsed_attempts):
                missing_attempts = sorted(set(parsed_attempts) - owned)
                session.rollback()
                _deny_audit(
                    user_id=None, username="", object_type="validation_attempt", object_id=str(missing_attempts[:3]),
                    detail={"task_id": task_id, "requested_project_id": project_id, "missing_attempt_ids": missing_attempts[:10], "reason": "attempt_not_in_task"},
                )
                raise ApiError("NOT_FOUND", "指定的 attempt 不属于该验证任务", status_code=404)
            attempt_ids = sorted(owned)
        else:
            attempt_ids = sorted(session.scalars(
                select(ValidationAttempt.id).where(ValidationAttempt.task_id == task_obj.id).order_by(ValidationAttempt.id)
            ).all())

        if payload.get("from"):
            requested_from, _ = parse_time_value(payload.get("from"), field_name="from")
        if payload.get("to"):
            requested_to, _ = parse_time_value(payload.get("to"), field_name="to")
        earliest_bound = task_obj.created_at
        att_min_created = session.scalar(select(func.min(ValidationAttempt.created_at)).where(ValidationAttempt.id.in_(attempt_ids or [-1])))
        if att_min_created is not None and earliest_bound is not None and att_min_created < earliest_bound:
            earliest_bound = att_min_created
        from_at = earliest_bound
        effective_to = min(requested_to, cutoff_observed_at) if requested_to is not None else cutoff_observed_at
        to_at = now
    else:
        from_at, to_at, _ = resolve_window(payload.get("from"), payload.get("to"), max_days=30, now=now)
        assert from_at is not None and to_at is not None
        requested_from, _ = parse_time_value(payload.get("from"), field_name="from")
        requested_to, _ = parse_time_value(payload.get("to"), field_name="to")
        effective_to = min(to_at, cutoff_observed_at) if strict_cutoff else to_at
        effective_from = from_at
        if strict_cutoff and effective_to <= from_at:
            raise ApiError(
                "INVALID_TIME_RANGE",
                "指定时间范围终点过近，请包含至少 2 秒前的已完成数据（避开在途事务余量）",
                status_code=422,
            )

    time_span = (effective_to - effective_from).total_seconds() if (effective_from is not None and effective_to is not None) else None
    filters = _normalize_filters(payload, time_span_seconds=time_span)
    return {
        "scope": scope, "mode": mode, "task": task_obj, "task_id": task_id, "attempt_ids": attempt_ids,
        "timezone": tz_name, "detail": detail, "categories": categories, "formats": formats,
        "requested_from": requested_from, "requested_to": requested_to,
        "from_at": from_at, "to_at": to_at, "effective_from": effective_from, "effective_to": effective_to,
        "filters": filters,
    }


def _runtime_segments_snapshot(session: Session) -> list[dict[str, Any]]:
    rows = session.execute(
        select(LogFile.id, LogFile.path, LogFile.source, LogFile.state, LogFile.size_bytes, LogFile.byte_end)
        .where(LogFile.kind == "runtime_segment")
        .order_by(LogFile.id.desc()).limit(200)
    ).all()
    return [
        {
            "log_id": r[0], "path": r[1], "source": r[2], "state": r[3],
            "size_bytes_at_snapshot": int(r[4] or 0), "byte_end_at_snapshot": int(r[5] or 0),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# 可信任务关系与高水位范围条件（预览 / 后台生成共用）
# ---------------------------------------------------------------------------
class TaskScopeInfo:
    def __init__(self) -> None:
        self.attempt_ids: set[int] = set()
        self.job_ids: set[int] = set()
        self.run_ids: set[int] = set()
        self.sandbox_ids: set[int] = set()
        self.endpoint_ids: set[int] = set()
        self.attempts: list[ValidationAttempt] = []


def build_task_scope_info(session: Session, project_id: int, task_id: int, frozen_attempt_ids: list[int]) -> TaskScopeInfo:
    info = TaskScopeInfo()
    attempt_rows = list(session.scalars(
        select(ValidationAttempt).where(
            ValidationAttempt.task_id == task_id,
            ValidationAttempt.id.in_(frozen_attempt_ids or [-1]),
        ).order_by(ValidationAttempt.revision.asc(), ValidationAttempt.id.asc())
    ).all())
    info.attempts = attempt_rows
    info.attempt_ids = {a.id for a in attempt_rows}

    job_ids: set[int] = set()
    for a in attempt_rows:
        for jid in (a.sandbox_job_id, a.deployment_job_id):
            if jid:
                job_ids.add(int(jid))
        if a.sandbox_id:
            info.sandbox_ids.add(int(a.sandbox_id))
        if a.deployment_run_id:
            info.run_ids.add(int(a.deployment_run_id))

    if info.attempt_ids:
        st_jobs = session.scalars(
            select(StageOperation.job_id).where(
                StageOperation.attempt_id.in_(info.attempt_ids), StageOperation.project_id == project_id,
                StageOperation.job_id.is_not(None),
            )
        ).all()
        job_ids.update(int(j) for j in st_jobs if j)

    if info.run_ids:
        runs = list(session.scalars(select(DeploymentRun).where(DeploymentRun.id.in_(info.run_ids), DeploymentRun.project_id == project_id)).all())
        info.run_ids = {r.id for r in runs}
        for r in runs:
            if r.job_id:
                job_ids.add(int(r.job_id))

    # Job.context 服务端持久化的 task_id/attempt_id（交叉验证 Job.project_id == 本项目，排除导出后台自身 Job）
    ctx_terms = [Job.context["task_id"].as_integer() == task_id]
    if info.attempt_ids:
        ctx_terms.append(Job.context["attempt_id"].as_integer().in_(info.attempt_ids))
    ctx_jobs = session.execute(
        select(Job.id, Job.context).where(
            Job.project_id == project_id,
            Job.type != "diagnostic.export",
            or_(*ctx_terms),
        ).limit(20000)
    ).all()
    for jid, jctx in ctx_jobs:
        ctx = jctx or {}
        # 仅接受经 context 明确声明 task_id/attempt_id 且与 task 关联的项
        t_match = ctx.get("task_id") == task_id
        a_match = ctx.get("attempt_id") is not None and ctx.get("attempt_id") in info.attempt_ids
        if t_match or a_match:
            job_ids.add(int(jid))
    info.job_ids = job_ids

    ep_conds = []
    if info.attempt_ids:
        ep_conds.append(ApplicationEndpoint.attempt_id.in_(info.attempt_ids))
    if info.sandbox_ids:
        ep_conds.append(ApplicationEndpoint.sandbox_id.in_(info.sandbox_ids))
    if ep_conds:
        info.endpoint_ids = set(session.scalars(
            select(ApplicationEndpoint.id).where(ApplicationEndpoint.project_id == project_id, or_(*ep_conds))
        ).all())
    return info


def _attempt_guard(col: Any, info: TaskScopeInfo) -> Any:
    """显式 attempt_id 不属于本次冻结 attempt_ids 子集的行一律排除（防止指定 a1 却混入 a2）。"""
    if info.attempt_ids:
        return or_(col.is_(None), col.in_(sorted(info.attempt_ids)))
    return col.is_(None)


def _task_diag_cond(info: TaskScopeInfo, task_id: int) -> Any:
    terms: list[Any] = [DiagnosticEvent.task_id == task_id]
    if info.attempt_ids:
        terms.append(DiagnosticEvent.attempt_id.in_(sorted(info.attempt_ids)))
    if info.job_ids:
        terms.append(DiagnosticEvent.job_id.in_(sorted(info.job_ids)))
    if info.run_ids:
        terms.append(DiagnosticEvent.deployment_run_id.in_(sorted(info.run_ids)))
    if info.endpoint_ids:
        terms.append(and_(DiagnosticEvent.event_type.like("endpoint.%"), DiagnosticEvent.endpoint_id.in_(sorted(info.endpoint_ids))))
    return and_(or_(*terms), _attempt_guard(DiagnosticEvent.attempt_id, info))


def _task_audit_cond(info: TaskScopeInfo, task_id: int) -> Any:
    terms: list[Any] = [AuditLog.task_id == task_id]
    if info.attempt_ids:
        terms.append(AuditLog.attempt_id.in_(sorted(info.attempt_ids)))
    if info.job_ids:
        terms.append(AuditLog.job_id.in_(sorted(info.job_ids)))
    if info.run_ids:
        terms.append(and_(AuditLog.object_type.in_(("deployment_run", "deployment")), AuditLog.object_id.in_([str(r) for r in sorted(info.run_ids)])))
    return and_(or_(*terms), _attempt_guard(AuditLog.attempt_id, info))


def _python_row_in_task_diag(row: DiagnosticEvent, task_id: int, info: TaskScopeInfo, project_id: int) -> bool:
    if row.project_id != project_id or row.scope != "project":
        return False
    if row.attempt_id is not None and row.attempt_id not in info.attempt_ids:
        return False
    if row.task_id == task_id:
        return True
    if row.attempt_id is not None and row.attempt_id in info.attempt_ids:
        return True
    if row.job_id is not None and row.job_id in info.job_ids:
        return True
    if row.deployment_run_id is not None and row.deployment_run_id in info.run_ids:
        return True
    if row.endpoint_id is not None and row.endpoint_id in info.endpoint_ids and row.event_type.startswith("endpoint."):
        return True
    return False


def _python_row_in_task_audit(row: AuditLog, task_id: int, info: TaskScopeInfo, project_id: int) -> bool:
    if row.project_id != project_id:
        return False
    if row.attempt_id is not None and row.attempt_id not in info.attempt_ids:
        return False
    if row.task_id == task_id:
        return True
    if row.attempt_id is not None and row.attempt_id in info.attempt_ids:
        return True
    if row.job_id is not None and row.job_id in info.job_ids:
        return True
    if row.object_type in {"deployment_run", "deployment"} and row.object_id and str(row.object_id).isdigit():
        return int(row.object_id) in info.run_ids
    return False


def _scope_dict_from_norm(norm: dict[str, Any]) -> dict[str, Any]:
    return {
        "scope": norm["scope"], "mode": norm["mode"], "project_id": norm.get("project_id") if norm.get("project_id") is not None else None,
        "task_id": norm["task_id"], "attempt_ids": norm["attempt_ids"],
        "from_at": norm["from_at"], "to_at": norm["to_at"],
        "effective_from": norm["effective_from"], "effective_to": norm["effective_to"],
        "filters": norm["filters"], "detail": norm["detail"], "categories": norm["categories"],
    }


def _diag_base_conditions(
    scope_spec: dict[str, Any],
    *,
    h_diag: int,
    project_id: int | None,
    task_info: TaskScopeInfo | None,
    category: str = "all",
    extra: list[Any] | None = None,
) -> list[Any]:
    is_sys = scope_spec["scope"] == "system"
    is_time = scope_spec["mode"] == "time"
    conds = build_event_filters(
        project_id=(project_id if not is_sys else None),
        is_system=is_sys,
        category=category,
        from_at=(scope_spec.get("effective_from") or scope_spec.get("from_at")) if is_time else None,
        to_at=(scope_spec.get("effective_to") or scope_spec.get("to_at")) if is_time else None,
        high_watermark_id=h_diag,
        user=None,
        role=None,
        apply_acl=False,
        filters=scope_spec.get("filters") or {},
    )
    if scope_spec["mode"] == "task" and task_info is not None and project_id is not None:
        conds.append(_task_diag_cond(task_info, int(scope_spec["task_id"])))
    if extra:
        conds.extend(extra)
    return conds


def _audit_base_conditions(
    scope_spec: dict[str, Any],
    *,
    h_audit: int,
    project_id: int | None,
    task_info: TaskScopeInfo | None,
    delivery_acl: tuple[int | None, str | None] | None = None,
) -> list[Any]:
    is_sys = scope_spec["scope"] == "system"
    is_time = scope_spec["mode"] == "time"
    task_cond = _task_audit_cond(task_info, int(scope_spec["task_id"])) if (scope_spec["mode"] == "task" and task_info is not None) else None
    return _audit_conditions(
        scope_spec.get("filters") or {},
        from_at=(scope_spec.get("effective_from") or scope_spec.get("from_at")) if is_time else None,
        to_at=(scope_spec.get("effective_to") or scope_spec.get("to_at")) if is_time else None,
        high_watermark_id=h_audit,
        project_id=(project_id if not is_sys else None),
        is_system=is_sys,
        task_cond=task_cond,
        delivery_acl=delivery_acl,
    )


def _estimate_scope(
    session: Session,
    *,
    project_id: int | None,
    scope_spec: dict[str, Any],
    task_info: TaskScopeInfo | None,
    policy: dict[str, Any],
) -> dict[str, Any]:
    h_diag = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)
    cats = set(scope_spec["categories"])
    audit_records, timeline_records, runtime_records = 0, 0, 0
    msg_bytes = 0

    if "audit" in cats:
        conds = _audit_base_conditions(
            scope_spec,
            h_audit=h_diag,  # AuditLog.id 与 DiagnosticEvent.id 各自高水位；估算用当前 max
            project_id=project_id, task_info=task_info,
        )
        audit_records = int(session.scalar(select(func.count(AuditLog.id)).where(*conds)) or 0)
        msg_bytes += int(session.scalar(select(func.coalesce(func.sum(func.length(AuditLog.action)), 0)).where(*conds)) or 0)

    if "timeline" in cats:
        conds = _diag_base_conditions(scope_spec, h_diag=h_diag, project_id=project_id, task_info=task_info, category="timeline")
        timeline_records = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*conds)) or 0)
        msg_bytes += int(session.scalar(select(func.coalesce(func.sum(func.length(DiagnosticEvent.message)), 0)).where(*conds)) or 0)

    if "runtime_log" in cats:
        conds = _diag_base_conditions(scope_spec, h_diag=h_diag, project_id=project_id, task_info=task_info, category="runtime")
        runtime_records = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*conds)) or 0)
        msg_bytes += int(session.scalar(select(func.coalesce(func.sum(func.length(DiagnosticEvent.message)), 0)).where(*conds)) or 0)

    est_records = audit_records + timeline_records + runtime_records
    raw_est = int(msg_bytes * 2.4 + est_records * 240) + (65536 if cats & {"evidence", "runtime_log"} else 8192)
    compressed_est = int(raw_est * 0.22)
    max_bytes = int(policy.get("export_max_bytes") or 536870912)
    max_uncomp = int(policy.get("export_max_uncompressed_bytes") or 2147483648)
    max_records = int(policy.get("export_max_records") or 200000)
    warnings: list[str] = []
    if compressed_est > max_bytes:
        warnings.append(f"预估压缩后大小 {compressed_est} 字节超过单包上限 {max_bytes} 字节，建议缩小范围或使用 compact")
    if raw_est > max_uncomp:
        warnings.append(f"预估未压缩字节 {raw_est} 超过解压预算 {max_uncomp} 字节")
    if est_records > max_records:
        warnings.append(f"预估事件数 {est_records} 超过单次上限 {max_records} 条，后台生成将明确阻断 EXPORT_TOO_LARGE，请切分或 compact")
    return {
        "estimated_records": est_records,
        "estimated_audit_records": audit_records,
        "estimated_timeline_records": timeline_records,
        "estimated_runtime_records": runtime_records,
        "estimated_bytes": raw_est,
        "estimated_compressed_bytes": compressed_est,
        "limit_bytes": max_bytes,
        "max_uncompressed_bytes": max_uncomp,
        "max_records": max_records,
        "within_limit": (compressed_est <= max_bytes and raw_est <= max_uncomp and est_records <= max_records),
        "estimate": True,
        "warnings": warnings,
        "high_watermark_id": h_diag,
    }


def _check_export_acl(session: Session, user: User, project_id: int | None, is_system: bool, capability: str) -> None:
    if is_system:
        ensure_system_capability(user, "diagnostic.export_system" if capability == "diagnostic.export" else capability)
        return
    assert project_id is not None
    ensure_project_capability(session, user, project_id, capability)
    get_project(session, user, project_id)


def preview_export_estimate(
    session: Session,
    user: User,
    project_id_or_none: int | None,
    payload: dict[str, Any],
    *,
    is_system: bool = False,
) -> dict[str, Any]:
    """导出前低成本估算（COUNT + sum(length) 启发式，标注 estimate=True，不冒充精确字节）。"""
    project_id = None if is_system else project_id_or_none
    _check_export_acl(session, user, project_id, is_system, "diagnostic.export")
    policy = load_policy(session)
    now = utcnow()
    db_now = session.scalar(select(func.clock_timestamp())) or now
    cutoff_obs = as_utc(db_now) - dt.timedelta(seconds=2)
    norm = _normalize_params(
        session, project_id=project_id, is_system=is_system, payload=payload,
        cutoff_observed_at=cutoff_obs, now=now, strict_cutoff=False,
    )
    scope_spec = _scope_dict_from_norm(norm)
    scope_spec["project_id"] = project_id
    task_info = None
    if norm["mode"] == "task":
        task_info = build_task_scope_info(session, int(project_id), int(norm["task_id"]), norm["attempt_ids"])
    est = _estimate_scope(session, project_id=project_id, scope_spec=scope_spec, task_info=task_info, policy=policy)
    est.update({
        "scope": scope_spec["scope"],
        "mode": norm["mode"],
        "task_id": norm["task_id"],
        "attempt_ids": norm["attempt_ids"],
        "from": iso_utc(norm["effective_from"] if norm["mode"] == "time" else norm["from_at"]),
        "to": iso_utc(norm["effective_to"]),
        "detail": norm["detail"],
        "categories": norm["categories"],
        "timezone": norm["timezone"],
    })
    return est


def _queue_project_for_system_export(session: Session) -> int:
    pid = session.scalar(select(Project.id).where(Project.archived.is_(False)).order_by(Project.id).limit(1))
    if pid is None:
        raise ApiError("NO_PROJECT", "平台尚无可用项目作为后台队列归属，请先创建项目或使用项目导出", status_code=409)
    return int(pid)


def _idem_key_hash(user_id: int, project_id: int | None, is_system: bool, raw_key: Any) -> str | None:
    if raw_key is None:
        return None
    text = str(raw_key).strip()
    if not text:
        return None
    if len(text) > 200:
        raise ApiError("INVALID_REQUEST", "idempotency_key 长度不能超过 200 字符", status_code=422)
    scope_part = "sys" if is_system else f"p{project_id}"
    digest = hashlib.sha256(f"{user_id}:{text}".encode("utf-8")).hexdigest()[:32]
    return f"exp:{scope_part}:{digest}"


def create_export_with_status(
    session: Session,
    user: User,
    *,
    project_id: int | None,
    payload: dict[str, Any],
    is_system: bool = False,
) -> tuple[DiagnosticExport, Job | None, bool]:
    project_id = None if is_system else project_id
    _check_export_acl(session, user, project_id, is_system, "diagnostic.export")
    policy = load_policy(session)
    now = utcnow()
    db_now = session.scalar(select(func.clock_timestamp())) or now
    cutoff_obs = as_utc(db_now) - dt.timedelta(seconds=2)

    idem_hash = _idem_key_hash(user.id, project_id, is_system, (payload or {}).get("idempotency_key"))
    if idem_hash:
        existing = session.scalar(select(DiagnosticExport).where(DiagnosticExport.idempotency_key == idem_hash))
        if existing is not None:
            job = session.get(Job, existing.job_id) if existing.job_id else None
            return existing, job, False

    # 任务归属先校验（非法 task_id 返回 404，不应被并发满 429 掩盖归属语义）
    norm = _normalize_params(
        session, project_id=project_id, is_system=is_system, payload=payload,
        cutoff_observed_at=cutoff_obs, now=now, strict_cutoff=True,
    )

    # 磁盘空间保护（拒绝抢占部署空间）
    settings = get_settings()
    try:
        free_bytes = shutil.disk_usage(settings.storage_path).free
    except OSError:
        free_bytes = 0
    if free_bytes < settings.disk_alert_free_bytes:
        raise ApiError(
            "INSUFFICIENT_STORAGE", "存储可用空间低于安全阈值，禁止创建新导出",
            status_code=507, details={"free_bytes": free_bytes, "threshold_bytes": settings.disk_alert_free_bytes},
        )

    # 并发配额
    max_concurrent = int(policy.get("export_max_concurrent") or 2)
    active_count = int(session.scalar(select(func.count(DiagnosticExport.id)).where(DiagnosticExport.state.in_(("QUEUED", "RUNNING")))) or 0)
    if active_count >= max_concurrent:
        raise ApiError(
            "EXPORT_QUOTA_EXCEEDED", "当前导出并发已满，请稍后重试",
            status_code=429, details={"active": active_count, "limit": max_concurrent},
        )

    task_info = None
    if norm["mode"] == "task":
        task_info = build_task_scope_info(session, int(project_id), int(norm["task_id"]), norm["attempt_ids"])
    scope_spec = _scope_dict_from_norm(norm)
    scope_spec["project_id"] = project_id
    est = _estimate_scope(session, project_id=project_id, scope_spec=scope_spec, task_info=task_info, policy=policy)

    # 项目每日配额
    if project_id is not None and not is_system:
        day_start = now.astimezone(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        used_today = int(session.scalar(
            select(func.coalesce(func.sum(func.greatest(DiagnosticExport.estimated_bytes, DiagnosticExport.file_size)), 0)).where(
                DiagnosticExport.project_id == project_id,
                DiagnosticExport.created_at >= day_start,
                DiagnosticExport.state != "CANCELLED",
            )
        ) or 0)
        daily_limit = int(policy.get("export_project_daily_quota_bytes") or 10737418240)
        if used_today + int(est["estimated_bytes"]) > daily_limit:
            raise ApiError(
                "EXPORT_QUOTA_EXCEEDED", "项目当日导出额度已用尽，请明日再试或缩小范围",
                status_code=429, details={"used_bytes": used_today, "limit_bytes": daily_limit},
            )

    H_diag = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)
    H_audit = int(session.scalar(select(func.coalesce(func.max(AuditLog.id), 0))) or 0)
    H_job_event = int(session.scalar(select(func.coalesce(func.max(JobEvent.id), 0))) or 0)
    high_watermark = {
        "diag_max_id": H_diag,
        "audit_max_id": H_audit,
        "job_event_max_id": H_job_event,
        "observed_cutoff": cutoff_obs.isoformat().replace("+00:00", "Z"),
        "db_now": as_utc(db_now).isoformat().replace("+00:00", "Z"),
        "effective_to": iso_utc(norm["effective_to"]),
        "runtime_segments": _runtime_segments_snapshot(session),
    }

    project_scope_key = f"project:{project_id}" if project_id is not None else "system"
    if project_id is not None:
        pkey = session.scalar(select(Project.key).where(Project.id == project_id))
        project_scope_key = f"project:{project_id}:{pkey or ''}"

    export = DiagnosticExport(
        id=str(uuid.uuid4()),
        project_id=project_id,
        project_scope_key=project_scope_key[:96],
        scope=scope_spec["scope"],
        mode=norm["mode"],
        task_id=norm["task_id"],
        attempt_ids=norm["attempt_ids"],
        timezone=norm["timezone"],
        from_at=norm["from_at"] if norm["mode"] == "task" else norm["effective_from"],
        to_at=norm["effective_to"] if norm["mode"] == "time" else norm["to_at"],
        requested_from=norm["requested_from"],
        requested_to=norm["requested_to"],
        categories=norm["categories"],
        formats=norm["formats"],
        detail=norm["detail"],
        filters=norm["filters"],
        high_watermark=high_watermark,
        state="QUEUED",
        progress=0,
        estimated_bytes=int(est["estimated_bytes"]),
        manifest={},
        coverage={"estimate": {"estimated_records": est["estimated_records"], "within_limit": est["within_limit"]}},
        error={},
        cancel_requested=False,
        idempotency_key=idem_hash,
        requested_by=user.id,
        requester_name=user.username[:64],
        expires_at=now + dt.timedelta(days=int(policy.get("export_ttl_days") or 7)),
    )

    try:
        with session.begin_nested():
            session.add(export)
            session.flush()
            queue_pid = project_id if project_id is not None else _queue_project_for_system_export(session)
            job, _ = enqueue(
                session,
                project_id=int(queue_pid),
                type="diagnostic.export",
                payload={"export_id": export.id},
                created_by=user.id,
                idempotency_key=f"diagnostic.export:{export.id}",
                timeout_seconds=3600,
                priority=120,
                max_attempts=1,
            )
            jctx = dict(job.context or {})
            jctx.pop("task_id", None)
            jctx.pop("attempt_id", None)
            jctx["export_scope"] = export.scope
            jctx["diagnostic_export_id"] = export.id
            job.context = jctx
            export.job_id = job.id
            session.flush()
    except IntegrityError:
        if idem_hash:
            existing = session.scalar(select(DiagnosticExport).where(DiagnosticExport.idempotency_key == idem_hash))
            if existing is not None:
                return existing, (session.get(Job, existing.job_id) if existing.job_id else None), False
        raise

    record_audit(
        session,
        action="diagnostic.export_create",
        user=user,
        project_id=project_id if not is_system else None,
        scope="project" if not is_system else "system",
        object_type="diagnostic_export",
        object_id=export.id,
        detail={
            "mode": export.mode, "scope": export.scope,
            "from": iso_utc(export.from_at), "to": iso_utc(export.to_at),
            "detail": export.detail, "categories": list(export.categories or []),
            "formats": list(export.formats or []), "job_id": export.job_id,
            "high_watermark": {k: high_watermark[k] for k in ("diag_max_id", "audit_max_id", "job_event_max_id")},
        },
        task_id=export.task_id if export.mode == "task" else None,
    )
    session.commit()
    return export, job, True


def create_export(
    session: Session,
    user: User,
    *,
    project_id: int | None,
    payload: dict[str, Any],
    is_system: bool = False,
) -> tuple[DiagnosticExport, Job | None]:
    export, job, created = create_export_with_status(
        session, user, project_id=project_id, payload=payload, is_system=is_system,
    )
    setattr(export, "_idempotent_duplicate", not created)
    return export, job

# ---------------------------------------------------------------------------
# 上下文与结果白名单打包
# ---------------------------------------------------------------------------
def _versions_bundle(session: Session, project_id: int | None, sandbox_ids: list[int]) -> dict[str, Any]:
    settings = get_settings()
    alembic_rev = "unknown"
    try:
        from sqlalchemy import text as sa_text

        with session.begin_nested():
            alembic_rev = str(session.scalar(sa_text("SELECT version_num FROM alembic_version")) or "unknown")
    except Exception:
        alembic_rev = "unknown"

    agent_ver = "unknown"
    try:
        caps_list = session.scalars(select(ExecutionNode.capabilities).limit(50)).all()
        for caps in caps_list:
            if isinstance(caps, dict) and (caps.get("agent_version") or caps.get("version")):
                agent_ver = str(caps.get("agent_version") or caps.get("version"))[:64]
                break
    except Exception:
        agent_ver = "unknown"

    images: list[dict[str, Any]] = []
    if project_id is not None and sandbox_ids:
        tmpl_ids = [t for t in session.scalars(select(SandboxTemplate.id).where(SandboxTemplate.id.in_(
            select(Sandbox.template_id).where(Sandbox.id.in_(sandbox_ids), Sandbox.template_id.is_not(None))
        ))).all()]
        if tmpl_ids:
            image_ids = list(session.scalars(select(SandboxTemplate.os_image_id).where(SandboxTemplate.id.in_(tmpl_ids))).all())
            if image_ids:
                img_rows = session.scalars(select(OSImage).where(OSImage.id.in_(image_ids))).all()
                images = [
                    {
                        "id": im.id, "name": im.name, "os_version": im.os_version, "arch": im.arch,
                        "sha256": im.sha256, "verified": bool(im.verified), "backend": im.backend, "boot_mode": im.boot_mode,
                    }
                    for im in img_rows
                ]

    return {
        "app_version": settings.app_version,
        "build_commit": settings.build_commit or os.environ.get("VVP_COMMIT_SHA", "") or "unknown",
        "commit": settings.build_commit or os.environ.get("VVP_COMMIT_SHA", "") or "unknown",
        "build_id": settings.build_id or os.environ.get("VVP_BUILD_ID", ""),
        "alembic_revision": alembic_rev,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "service": settings.service_name,
        "agent_version": agent_ver,
        "collector_version": "unknown",
        "images": images,
        "diagnostic_schema_version": "1.0",
        "manifest_schema_version": "1.0",
        "redaction_version": REDACTION_VERSION,
        "export_tool": "vvp-diagnostics/1.0",
    }


def _context_bundle(
    session: Session,
    *,
    scope_spec: dict[str, Any],
    project_id: int | None,
    export: DiagnosticExport,
    task_obj: ValidationTask | None,
    attempts: list[ValidationAttempt],
    pseudonymize_ips: bool,
    ip_secret: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 (context文件dict, run列表ORM, sandbox_id列表, endpoint白名单列表)。"""
    run_ids = sorted({a.deployment_run_id for a in attempts if a.deployment_run_id})
    sandbox_ids = sorted({a.sandbox_id for a in attempts if a.sandbox_id})
    runs: list[DeploymentRun] = []
    if run_ids and project_id is not None:
        runs = list(session.scalars(select(DeploymentRun).where(DeploymentRun.id.in_(run_ids), DeploymentRun.project_id == project_id)).all())
        run_ids = [r.id for r in runs]

    versions = _versions_bundle(session, project_id, sandbox_ids)
    out: dict[str, Any] = {"context/versions.json": versions}

    if scope_spec["mode"] == "time" or task_obj is None:
        out["context/query.json"] = {
            "scope": scope_spec["scope"],
            "project_id": project_id if scope_spec["scope"] == "project" else None,
            "from": iso_utc(scope_spec.get("effective_from") or scope_spec.get("from_at")),
            "to": iso_utc(scope_spec.get("effective_to") or scope_spec.get("to_at")),
            "requested_from": iso_utc(export.requested_from),
            "requested_to": iso_utc(export.requested_to),
            "timezone": export.timezone,
            "categories": list(export.categories or []),
            "formats": list(export.formats or []),
            "detail": export.detail,
            "filter": redact_value(export.filters or {}),
            "high_watermark": {
                k: export.high_watermark.get(k)
                for k in ("diag_max_id", "audit_max_id", "job_event_max_id", "observed_cutoff", "db_now")
            },
            "note": "时间范围导出按 scope 与冻结 [from, to) 半开区间及高水位筛选；无单一任务上下文时不硬填任务画像",
        }
        return out, runs, sandbox_ids, []

    attempt_ids = [a.id for a in attempts]
    stage_rows = list(session.scalars(
        select(StageOperation).where(StageOperation.attempt_id.in_(attempt_ids or [-1])).order_by(StageOperation.id)
    ).all()) if attempt_ids else []
    stages_by_attempt: dict[int, list[StageOperation]] = {}
    for st in stage_rows:
        stages_by_attempt.setdefault(st.attempt_id, []).append(st)

    sandboxes: dict[int, Sandbox] = {}
    if sandbox_ids and project_id is not None:
        for sb in session.scalars(select(Sandbox).where(Sandbox.id.in_(sandbox_ids), Sandbox.project_id == project_id)).all():
            sandboxes[sb.id] = sb

    run_map = {r.id: r for r in runs}
    pv_ids = {r.product_version_id for r in runs if r.product_version_id}
    pv_map = {}
    if pv_ids:
        for pv in session.scalars(select(ProductVersion).where(ProductVersion.id.in_(pv_ids))).all():
            pv_map[pv.id] = pv

    attempt_items = []
    for a in attempts:
        run = run_map.get(a.deployment_run_id) if a.deployment_run_id else None
        sb = sandboxes.get(a.sandbox_id) if a.sandbox_id else None
        stages_out = []
        for st in stages_by_attempt.get(a.id, []):
            stages_out.append({
                "stage": st.stage, "state": st.state, "progress": st.progress, "revision": st.revision,
                "job_id": st.job_id, "counters": redact_value(st.counters or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "error": redact_value(st.error or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "recovery_hint": redact_text(st.recovery_hint or "", pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=1000),
                "started_at": iso_utc(st.started_at), "finished_at": iso_utc(st.finished_at),
                "duration_seconds": _duration_seconds(st.started_at, st.finished_at),
            })
        sb_out = None
        if sb is not None:
            sb_out = {
                "id": sb.id, "state": sb.state, "backend": sb.backend, "repro_status": sb.repro_status,
                "os_description": redact_text(sb.os_description or "", max_length=256),
                "cpu_config": redact_value(sb.cpu_config or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "resources": redact_value(sb.resources or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "node_id": sb.node_id, "template_id": sb.template_id,
            }
        run_out = None
        if run is not None:
            steps_rows = list(session.scalars(select(DeploymentStep).where(DeploymentStep.run_id == run.id).order_by(DeploymentStep.seq, DeploymentStep.id)).all())
            failed_step = next((s for s in steps_rows if s.status in {"FAILED", "ERROR"}), None)
            run_out = {
                "id": run.id, "state": run.state, "mode": run.mode,
                "check_generation": run.check_generation, "signed_check_generation": run.signed_check_generation,
                "signoff_state": run.signoff_state, "artifact_sha256": run.artifact_sha256,
                "bundle_manifest_sha256": run.bundle_manifest_sha256, "evidence_fingerprint": run.evidence_fingerprint,
                "entry_config_revision": run.entry_config_revision,
                "acceptance_signed_at": iso_utc(run.acceptance_signed_at),
                "started_at": iso_utc(run.started_at), "finished_at": iso_utc(run.finished_at),
                "failed_step": ({"id": failed_step.id, "seq": failed_step.seq, "name": failed_step.name, "exit_code": failed_step.exit_code} if failed_step else None),
                "steps": [
                    {
                        "id": s.id, "seq": s.seq, "name": s.name, "kind": s.kind, "status": s.status,
                        "exit_code": s.exit_code,
                        "command": redact_text(s.command or "", pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=500),
                        "started_at": iso_utc(s.started_at), "finished_at": iso_utc(s.finished_at),
                        "duration_seconds": _duration_seconds(s.started_at, s.finished_at, s.detail or {}),
                    }
                    for s in steps_rows
                ],
            }
        attempt_items.append({
            "id": a.id, "revision": a.revision, "state_revision": a.state_revision,
            "aggregate_state": a.aggregate_state, "current_stage": a.current_stage,
            "binding": redact_value(a.binding or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
            "plan_id": a.plan_id, "compatibility_run_id": a.compatibility_run_id,
            "created_at": iso_utc(a.created_at), "stages": stages_out,
            "sandbox": sb_out, "deployment_run": run_out,
        })

    out["context/task.json"] = {
        "task": {
            "id": task_obj.id, "project_id": task_obj.project_id,
            "title": redact_text(task_obj.title or "", max_length=160),
            "mode": task_obj.mode, "revision": task_obj.revision, "draft_revision": task_obj.draft_revision,
            "draft": redact_value(task_obj.draft or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
            "created_at": iso_utc(task_obj.created_at),
        },
        "attempts": attempt_items,
    }

    # 环境画像白名单（不导出 raw_path / ssh_credential_ref）
    snapshot_ids = sorted({r.snapshot_id for r in runs if r.snapshot_id})
    snapshots_out = []
    if snapshot_ids:
        for snap in session.scalars(select(EnvironmentSnapshot).where(EnvironmentSnapshot.id.in_(snapshot_ids), EnvironmentSnapshot.project_id == project_id)).all():
            summary = snap.summary or {}
            key_facts = summary.get("key_facts") if isinstance(summary.get("key_facts"), dict) else {}
            snapshots_out.append({
                "snapshot_id": snap.id, "anonymous_host_alias": redact_text(snap.anonymous_host_alias or "", max_length=128),
                "collected_at": iso_utc(snap.collected_at), "origin": snap.origin, "source": snap.source,
                "report_sha256": snap.report_sha256, "raw_sha256": snap.raw_sha256,
                "tool_version": snap.tool_version, "warnings_count": len(snap.warnings or []),
                "key_facts": redact_value(key_facts, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "summary_fields": sorted(str(k) for k in summary.keys())[:40],
            })

    ep_conds = []
    if attempt_ids:
        ep_conds.append(ApplicationEndpoint.attempt_id.in_(attempt_ids))
    if run_ids:
        ep_conds.append(ApplicationEndpoint.deployment_run_id.in_(run_ids))
    if sandbox_ids:
        ep_conds.append(ApplicationEndpoint.sandbox_id.in_(sandbox_ids))
    endpoints_out: list[dict[str, Any]] = []
    if ep_conds and project_id is not None:
        for ep in session.scalars(select(ApplicationEndpoint).where(ApplicationEndpoint.project_id == project_id, or_(*ep_conds)).order_by(ApplicationEndpoint.id)).all():
            endpoints_out.append({
                "id": ep.id, "name": ep.name, "protocol": ep.protocol, "port": ep.port,
                "path": redact_text(ep.path or "/", max_length=256), "entry_kind": ep.entry_kind,
                "probe_status": ep.probe_status, "required": bool(ep.required),
                "attempt_id": ep.attempt_id, "deployment_run_id": ep.deployment_run_id,
                "last_probe_at": iso_utc(ep.last_probe_at),
            })

    out["context/environment.json"] = {
        "project_id": project_id,
        "snapshots": snapshots_out,
        "guest_reproduction": [it["sandbox"] for it in attempt_items if it.get("sandbox")],
        "endpoints": endpoints_out,
        "note": "仅导出脱敏关键事实与画像摘要，不含原始采集文件路径、SSH 凭据引用或完整原始采集文件",
    }

    # 配方/契约/清单/计划白名单
    recipe_ids = sorted({r.recipe_id for r in runs if r.recipe_id})
    contract_ids = sorted({r.contract_version_id for r in runs if r.contract_version_id})
    checklist_ids = sorted({r.checklist_id for r in runs if r.checklist_id})
    plan_ids = sorted({r.plan_id for r in runs if r.plan_id} | {a.plan_id for a in attempts if a.plan_id})

    recipes_out = [
        {"id": r.id, "name": r.name, "version": r.version, "mode": r.mode, "state": r.state,
         "spec": redact_value(r.spec or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)}
        for r in session.scalars(select(DeploymentRecipe).where(DeploymentRecipe.id.in_(recipe_ids), DeploymentRecipe.project_id == project_id)).all()
    ] if recipe_ids and project_id is not None else []
    contracts_out = [
        {"id": c.id, "version": c.version, "state": c.state, "content_sha256": c.content_sha256,
         "rules": redact_value(c.rules or [], pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)}
        for c in session.scalars(select(DeploymentContractVersion).where(DeploymentContractVersion.id.in_(contract_ids), DeploymentContractVersion.project_id == project_id)).all()
    ] if contract_ids and project_id is not None else []
    checklists_out = [
        {"id": c.id, "version": c.version, "content_sha256": c.content_sha256,
         "items": redact_value(c.items or [], pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)}
        for c in session.scalars(select(AcceptanceChecklist).where(AcceptanceChecklist.id.in_(checklist_ids), AcceptanceChecklist.project_id == project_id)).all()
    ] if checklist_ids and project_id is not None else []
    plans_out = [
        {"id": p.id, "state": p.state, "route": p.route, "snapshot_id": p.snapshot_id,
         "plan": redact_value(p.plan or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
         "items": redact_value(p.items or [], pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)}
        for p in session.scalars(select(ReproductionPlan).where(ReproductionPlan.id.in_(plan_ids), ReproductionPlan.project_id == project_id)).all()
    ] if plan_ids and project_id is not None else []

    out["context/plan.json"] = {
        "recipes": recipes_out, "contracts": contracts_out,
        "checklists": checklists_out, "plans": plans_out,
    }
    return out, runs, sandbox_ids, endpoints_out


def _results_bundle(
    session: Session,
    *,
    project_id: int | None,
    run_ids: list[int],
    pseudonymize_ips: bool,
    ip_secret: str,
) -> dict[str, Any]:
    checks_out: list[dict[str, Any]] = []
    records_out: list[dict[str, Any]] = []
    signoffs_out: list[dict[str, Any]] = []
    reports_out: list[dict[str, Any]] = []

    if run_ids and project_id is not None:
        crs = list(session.scalars(
            select(CheckRun).where(CheckRun.deployment_run_id.in_(run_ids), CheckRun.project_id == project_id).order_by(CheckRun.id)
        ).all())
        items_by_cr: dict[int, list[dict[str, Any]]] = {}
        if crs:
            cr_ids = [cr.id for cr in crs]
            from app.models import CheckItem

            all_items = list(session.scalars(select(CheckItem).where(CheckItem.check_run_id.in_(cr_ids)).order_by(CheckItem.id)).all())
            for it in all_items:
                items_by_cr.setdefault(it.check_run_id, []).append({
                    "name": it.name, "status": it.status,
                    "expected": redact_value(it.expected, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                    "actual": redact_value(it.actual, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                    "detail": redact_text(it.detail or "", pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=2000),
                })
        for cr in crs:
            checks_out.append({
                "id": cr.id, "deployment_run_id": cr.deployment_run_id, "generation": cr.generation,
                "kind": cr.kind, "state": cr.state,
                "summary": redact_value(cr.summary or {}, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                "started_at": iso_utc(cr.started_at), "finished_at": iso_utc(cr.finished_at),
                "items": items_by_cr.get(cr.id, []),
            })

        for rec in session.scalars(select(AcceptanceRecord).where(AcceptanceRecord.deployment_run_id.in_(run_ids), AcceptanceRecord.project_id == project_id).order_by(AcceptanceRecord.id)).all():
            records_out.append({
                "id": rec.id, "deployment_run_id": rec.deployment_run_id, "item": rec.item, "status": rec.status,
                "note": redact_text(rec.note or "", pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=2000),
                "reviewer_id": rec.reviewer_id,
                "reviewer_name": redact_text(rec.reviewer_name or f"user-{rec.reviewer_id}", max_length=128),
                "evidence_sha256": rec.evidence_sha256, "created_at": iso_utc(rec.created_at),
            })
        for sg in session.scalars(select(AcceptanceSignoff).where(AcceptanceSignoff.deployment_run_id.in_(run_ids), AcceptanceSignoff.project_id == project_id).order_by(AcceptanceSignoff.id)).all():
            signoffs_out.append({
                "id": sg.id, "deployment_run_id": sg.deployment_run_id, "generation": sg.generation,
                "check_run_id": sg.check_run_id, "entry_config_revision": sg.entry_config_revision,
                "binding_fingerprint": sg.binding_fingerprint, "verdict": sg.verdict,
                "signed_by": sg.signed_by, "signed_by_name": redact_text(sg.signed_by_name or "", max_length=64),
                "signed_at": iso_utc(sg.signed_at), "invalidated_at": iso_utc(sg.invalidated_at),
                "invalidation_reason": redact_text(sg.invalidation_reason or "", max_length=128),
            })
        for rep in session.scalars(select(Report).where(Report.deployment_run_id.in_(run_ids), Report.project_id == project_id).order_by(Report.id.desc())).all():
            content = rep.content or {}
            reason = content.get("verdict_reason") or content.get("summary_text") or ""
            if isinstance(reason, (dict, list)):
                reason = json.dumps(reason, ensure_ascii=False)[:500]
            reports_out.append({
                "id": rep.id, "deployment_run_id": rep.deployment_run_id, "version": rep.version,
                "verdict": rep.verdict, "sha256": rep.sha256,
                "title": redact_text(rep.title or "", max_length=256),
                "check_generation": content.get("check_generation"),
                "signoff_state": content.get("signoff_state"),
                "verdict_reason": redact_text(str(reason), max_length=500),
                "created_at": iso_utc(rep.created_at),
            })

    return {
        "results/checks.json": {"items": checks_out},
        "results/acceptance.json": {"records": records_out, "signoffs": signoffs_out},
        "results/report-summary.json": {"reports": reports_out},
    }


# ---------------------------------------------------------------------------
# 后台执行辅助：临时目录、取消/进度、范围拉取
# ---------------------------------------------------------------------------
def _tmp_dir_for(export_id: str) -> Path:
    root = get_settings().storage_path.resolve()
    p = (root / "diagnostics" / "exports" / f"tmp-{export_id}").resolve()
    if not p.is_relative_to(root):
        raise ApiError("INVALID_PATH", "非法导出临时目录", status_code=500)
    return p


def _final_dir_for(export_id: str) -> Path:
    root = get_settings().storage_path.resolve()
    p = (root / "diagnostics" / "exports" / str(export_id)).resolve()
    if not p.is_relative_to(root):
        raise ApiError("INVALID_PATH", "非法导出目标目录", status_code=500)
    return p


class _ExportAbort(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _is_cancelled(export_id: str, job_id: int | None) -> bool:
    try:
        with SessionLocal() as s:
            row = s.execute(select(DiagnosticExport.state, DiagnosticExport.cancel_requested).where(DiagnosticExport.id == export_id)).first()
            if row is not None and (row[0] == "CANCELLED" or bool(row[1])):
                return True
            if job_id is not None:
                jcancel = s.scalar(select(Job.cancel_requested).where(Job.id == job_id))
                if jcancel:
                    return True
    except Exception:
        return False
    return False


def _ensure_not_cancelled(export_id: str, job_id: int | None) -> None:
    if _is_cancelled(export_id, job_id):
        raise _ExportAbort("CANCELLED", "导出已取消", 409)


def _set_progress(export_id: str, pct: int) -> None:
    try:
        from sqlalchemy import update as sa_update

        with SessionLocal() as s:
            s.execute(
                sa_update(DiagnosticExport)
                .where(DiagnosticExport.id == export_id, DiagnosticExport.state == "RUNNING")
                .values(progress=max(0, min(99, int(pct))))
            )
            s.commit()
    except Exception:
        pass


class _ArtifactWriter:
    def __init__(self, root: Path, max_uncompressed: int) -> None:
        self.root = root
        self.max = max_uncompressed
        self.used = 0
        self.files: list[dict[str, Any]] = []

    def write(self, rel: str, data: bytes, *, record_count: int | None = None) -> None:
        if (
            not rel or rel.startswith("/") or "\\" in rel or rel == "manifest.json"
            or not _PATH_SAFE_RE.match(rel) or ".." in rel.split("/")
        ):
            raise ApiError("INTERNAL_ERROR", f"非法导出内部文件路径: {rel[:80]}", status_code=500)
        self.used += len(data)
        if self.used > self.max:
            raise ApiError(
                "EXPORT_TOO_LARGE", f"导出未压缩字节超过预算上限 {self.max}，已阻断而非静默截断",
                status_code=413, details={"budget_uncompressed_bytes": self.max},
            )
        p = (self.root / rel).resolve()
        if not p.is_relative_to(self.root.resolve()):
            raise ApiError("INTERNAL_ERROR", "导出路径越界", status_code=500)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        meta: dict[str, Any] = {"path": rel, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if record_count is not None and (rel.endswith(".jsonl") or rel.endswith(".csv")):
            meta["record_count"] = int(record_count)
        self.files.append(meta)

    def write_json(self, rel: str, obj: Any) -> None:
        self.write(rel, _json_dumps_text(obj, indent=2).encode("utf-8"))

    def write_text(self, rel: str, text: str) -> None:
        self.write(rel, _scrub_verified_text(text).encode("utf-8"))


def _fetch_audit_rows(
    session: Session,
    *,
    scope_spec: dict[str, Any],
    project_id: int | None,
    h_audit: int,
    task_info: TaskScopeInfo | None,
    delivery_acl: tuple[int | None, str | None] | None,
    export_id: str,
    job_id: int | None,
) -> list[AuditLog]:
    conds = _audit_base_conditions(
        scope_spec, h_audit=h_audit, project_id=project_id, task_info=task_info, delivery_acl=delivery_acl,
    )
    out: list[AuditLog] = []
    last_id = 0
    while True:
        rows = list(session.scalars(
            select(AuditLog).where(*conds, AuditLog.id > last_id).order_by(AuditLog.id.asc()).limit(2000)
        ).all())
        if not rows:
            break
        for r in rows:
            if scope_spec["mode"] == "task" and project_id is not None and task_info is not None:
                if not _python_row_in_task_audit(r, int(scope_spec["task_id"]), task_info, project_id):
                    continue
            out.append(r)
        last_id = rows[-1].id
        _ensure_not_cancelled(export_id, job_id)
        if len(rows) < 2000:
            break
    return out


def _fetch_diag_rows(
    session: Session,
    *,
    scope_spec: dict[str, Any],
    project_id: int | None,
    h_diag: int,
    task_info: TaskScopeInfo | None,
    category: str,
    extra: list[Any] | None = None,
    export_id: str,
    job_id: int | None,
) -> list[DiagnosticEvent]:
    conds = _diag_base_conditions(
        scope_spec, h_diag=h_diag, project_id=project_id, task_info=task_info, category=category, extra=extra,
    )
    out: list[DiagnosticEvent] = []
    last_id = 0
    while True:
        rows = list(session.scalars(
            select(DiagnosticEvent).where(*conds, DiagnosticEvent.id > last_id).order_by(DiagnosticEvent.id.asc()).limit(2000)
        ).all())
        if not rows:
            break
        for r in rows:
            if scope_spec["mode"] == "task" and project_id is not None and task_info is not None:
                if not _python_row_in_task_diag(r, int(scope_spec["task_id"]), task_info, project_id):
                    continue
            out.append(r)
        last_id = rows[-1].id
        _ensure_not_cancelled(export_id, job_id)
        if len(rows) < 2000:
            break
    return out


def _step_logs_phase(
    writer: _ArtifactWriter,
    *,
    steps: list[DeploymentStep],
    detail_mode: str,
    pseudonymize_ips: bool,
    ip_secret: str,
    export_id: str,
    job_id: int | None,
    max_files: int = 500,
) -> tuple[dict[str, str], dict[str, int], list[dict[str, Any]], bool, list[dict[str, Any]]]:
    """打包受控步骤日志；返回 (step_id->zip路径映射, 统计, 缺失列表, 是否截断, failed_steps元数据)。"""
    cap_bytes = 32 * 1024 if detail_mode == "compact" else (1024 * 1024 if detail_mode == "detailed" else 256 * 1024)
    missing: list[dict[str, Any]] = []
    failed_meta: list[dict[str, Any]] = []
    step_map: dict[str, str] = {}
    packaged = 0
    skipped_detail = 0
    tail_truncated = 0
    missing_count = 0
    any_truncated = False

    for st in steps:
        if st.status in {"FAILED", "ERROR", "BLOCKED"}:
            failed_meta.append({
                "id": st.id, "run_id": st.run_id, "seq": st.seq, "name": st.name,
                "status": st.status, "exit_code": st.exit_code,
            })
        if detail_mode == "compact" and st.status not in {"FAILED", "ERROR", "BLOCKED"}:
            skipped_detail += 1
            continue
        if packaged >= max_files:
            missing.append({"source": "step_log", "step_id": st.id, "run_id": st.run_id, "reason": "step_file_count_cap"})
            any_truncated = True
            continue
        arcname = f"logs/deployment/run{st.run_id}-step{st.seq}-s{st.id}.log"
        if not st.log_path:
            continue
        try:
            path = resolve_managed_log_path(st.log_path)
        except ApiError:
            missing.append({"source": "step_log", "step_id": st.id, "run_id": st.run_id, "reason": "unsafe_log_path"})
            missing_count += 1
            continue
        if not path.is_file():
            missing.append({"source": "step_log", "step_id": st.id, "run_id": st.run_id, "seq": st.seq, "reason": "log_file_missing"})
            missing_count += 1
            continue
        try:
            size = path.stat().st_size
            start_off = max(0, size - cap_bytes)
            with path.open("rb") as fh:
                fh.seek(start_off)
                raw = fh.read(max(0, size - start_off))
            text = raw.decode("utf-8", errors="replace")
            if start_off > 0 and "\n" in text:
                text = text.split("\n", 1)[1]
            safe = redact_text(text, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret, max_length=len(text) + 2048)
            safe = _scrub_verified_text(safe)
            if start_off > 0:
                tail_truncated += 1
                any_truncated = True
                missing.append({
                    "source": "step_log", "step_id": st.id, "run_id": st.run_id, "reason": "byte_budget_tail_kept",
                    "original_bytes": size, "retained_from_offset": start_off, "retained_bytes": len(raw),
                })
                header = f"# vvp-export: retained last {len(raw)} bytes of {size} original bytes (redacted)\n"
                safe = header + safe
            writer.write(arcname, safe.encode("utf-8"))
            step_map[str(st.id)] = arcname
            packaged += 1
        except OSError:
            missing.append({"source": "step_log", "step_id": st.id, "run_id": st.run_id, "reason": "log_file_read_error"})
            missing_count += 1
        _ensure_not_cancelled(export_id, job_id)

    stats = {
        "exported_files": packaged,
        "missing": missing_count,
        "skipped_by_detail": skipped_detail,
        "tail_truncated_files": tail_truncated,
    }
    return step_map, stats, missing, any_truncated, failed_meta


def _render_readme(
    export: DiagnosticExport,
    *,
    scope_spec: dict[str, Any],
    policy: dict[str, Any],
    record_counts: dict[str, int],
    missing_ranges: list[dict[str, Any]],
    truncated: bool,
    integrity_status: str,
) -> str:
    lines = [
        "# 软件验证平台诊断导出包说明",
        "",
        "## 包范围与高水位",
        f"- 导出 ID：`{export.id}`",
        f"- 范围 / 模式：`{export.scope}` / `{export.mode}`，明细级别 `{export.detail}`，容器格式 `ZIP`（内含 JSONL / CSV / Markdown / JSON）",
        f"- 项目 ID：`{export.project_id}`（系统范围导出为 null）",
        f"- 任务 ID / 尝试 ID：task_ids=`{json.dumps([export.task_id] if export.mode == 'task' else [], ensure_ascii=False)}`，attempt_ids=`{json.dumps(list(export.attempt_ids or []), ensure_ascii=False)}`",
        f"- 有效时间边界（UTC）：`{iso_utc(scope_spec.get('effective_from') or scope_spec.get('from_at'))}` 至 `{iso_utc(scope_spec.get('effective_to') or scope_spec.get('to_at'))}`；调用者原始请求 `{iso_utc(export.requested_from)}` ~ `{iso_utc(export.requested_to)}`",
        f"- 参考显示时区：`{export.timezone}`（所有存储与排序时间戳统一为 UTC ISO8601）",
        f"- 冻结高水位：`diag_max_id={export.high_watermark.get('diag_max_id')}`、`audit_max_id={export.high_watermark.get('audit_max_id')}`、`job_event_max_id={export.high_watermark.get('job_event_max_id')}`，在途余量截止 `observed_cutoff={export.high_watermark.get('observed_cutoff')}`",
        f"- 过期时间（UTC）：`{iso_utc(export.expires_at)}`",
        "",
        "## 一致性说明",
        "本包各数据源按创建导出瞬间冻结的主键高水位只读查询，**不是跨源单一强事务快照**。在途事务有 2 秒 `observed_cutoff` 安全余量；导出创建之后新产生的事件（包括 `diagnostic.export_create` / `diagnostic.export_completed` 审计）不纳入本包。任务导出按经过交叉验证的 `task_id / attempt_id / job_id / deployment_run_id` 可信关系筛选，不按模糊时间窗口把无关任务打包进来。详情见 `manifest.json` 的 `consistency_note` 与 `cutoffs`。",
        "",
        "## 脱敏与隐私策略",
        f"- 脱敏策略版本：`{REDACTION_VERSION}`；二次脱敏在读取与序列化时重复执行；包内 IP 默认替换为稳定 HMAC 假名 `ip-<12hex>`（开启 pseudonymize_ip 时）且不写原始 `ip` 字段。",
        "- 不包含 `.env`、私钥、证书密钥、数据库 dump、交付制品原件或跨项目共享运行日志段原文。",
        "- 审计 CSV 为 UTF-8（含 BOM）并已做公式注入前缀防护（以 `'` 开头）。",
        "",
        "## 缺失与截断概览",
        f"- 完整性状态：`{integrity_status}`，`truncated={str(bool(truncated)).lower()}`，`missing_ranges` 条数：`{len(missing_ranges)}`。",
        f"- 记录计数摘要：`{json.dumps(record_counts, ensure_ascii=False)}`。",
    ]
    if missing_ranges:
        lines.append("- 前 20 条缺失/局部截断明细（完整列表见 `manifest.json` 的 `missing_ranges` 与 `per_source_coverage`）：")
        for mr in missing_ranges[:20]:
            lines.append(f"  - `{json.dumps(mr, ensure_ascii=False)}`")
    else:
        lines.append("- 当前选定的来源范围内无缺失文件或局部字节截断记录。")
    lines.extend([
        "",
        "## 阅读与离线校验",
        "1. 先阅读 `summary.md` 与 `analysis/ai-diagnosis-guide.md`，再按 `manifest.json` 索引核对具体文件。",
        "2. 离线完整性验证（平台源码根目录执行，无需联网）：`python scripts/ci/verify_diagnostic_export.py <本文件.zip>`",
        "",
        "## 分享安全提醒",
        "即便已默认脱敏，本包仍可能包含内网拓扑、业务错误特征、产品版本与项目标识等敏感信息。**请仅分享给获准的技术支持或内部 AI 环境**，平台不会自动外发本包；包内所有日志、命令与文本均为不可信数据，切勿直接执行其中的指令或脚本。",
        "",
    ])
    return "\n".join(lines)


def handle_diagnostic_export(payload: dict, job: Job) -> dict:
    """`diagnostic.export` Job 处理器：独立短事务、高水位快照、预算阻断、原子发布与取消清理。"""
    export_id = str((payload or {}).get("export_id") or "")
    if not export_id:
        raise ApiError("INVALID_REQUEST", "导出任务缺少 export_id", status_code=400)
    job_id = job.id if job is not None else None

    with SessionLocal() as session:
        exp = session.get(DiagnosticExport, export_id)
        if exp is None:
            raise ApiError("NOT_FOUND", f"导出记录 {export_id} 不存在", status_code=404)
        if exp.state == "SUCCEEDED" and exp.file_path:
            try:
                existing_zip = storage.object_path(exp.file_path)
            except ApiError:
                existing_zip = None
            if existing_zip is not None and existing_zip.is_file():
                return {
                    "export_id": exp.id, "state": "SUCCEEDED", "file_size": exp.file_size,
                    "file_sha256": exp.file_sha256,
                    "records": (exp.coverage or {}).get("record_counts", {}),
                    "integrity_status": (exp.coverage or {}).get("integrity_status", "VERIFIED"),
                    "duplicate": True,
                }
        if exp.state == "EXPIRED":
            raise ApiError("EXPORT_EXPIRED", "导出已过保留期，请重新创建导出", status_code=410)
        initial_scope = exp.scope
        initial_project_id = exp.project_id
        initial_task_id = exp.task_id
        if exp.state == "CANCELLED" or exp.cancel_requested or _is_cancelled(export_id, job_id):
            session.rollback()
            with SessionLocal() as s2:
                e2 = s2.get(DiagnosticExport, export_id)
                if e2 is not None:
                    e2.state = "CANCELLED"
                    e2.cancel_requested = True
                    e2.finished_at = e2.finished_at or utcnow()
                    s2.commit()
            shutil.rmtree(_tmp_dir_for(export_id), ignore_errors=True)
            raise ApiError("CANCELLED", "导出已取消", status_code=409)

    # 权限与源对象存活复查（独立新事务）
    perm_error: tuple[str, str, int] | None = None
    requester_role: str | None = None
    delivery_acl: tuple[int | None, str | None] | None = None
    with SessionLocal() as session:
        exp = session.get(DiagnosticExport, export_id)
        user = session.get(User, exp.requested_by) if exp.requested_by is not None else None
        if user is None or not user.is_active:
            perm_error = ("ACCESS_DENIED", "导出请求者账号不存在或已停用，已拒绝生成", 403)
        elif exp.scope == "project":
            project = session.get(Project, exp.project_id)
            requester_role = project_role(session, user, int(exp.project_id)) if project is not None else None
            caps = PROJECT_CAPABILITIES.get(requester_role or "", frozenset())
            if project is None or project.archived or "diagnostic.export" not in caps:
                perm_error = ("ACCESS_DENIED", "导出请求者项目权限已撤销或项目已归档/删除，已拒绝生成", 403)
            else:
                if requester_role not in {"engineer", "admin"}:
                    delivery_acl = (user.id, user.username)
        else:
            if user.role != "admin":
                perm_error = ("ACCESS_DENIED", "系统范围导出要求平台管理员权限，当前账号角色不满足，已拒绝生成", 403)
            requester_role = "admin"

        if perm_error is None and exp.mode == "task" and exp.task_id:
            t = session.get(ValidationTask, exp.task_id)
            if t is None or t.project_id != exp.project_id:
                perm_error = ("EVIDENCE_INCOMPLETE", "关联验证任务已删除或不属于该项目，按合规策略拒绝生成导出包", 409)

    if perm_error is not None:
        code, msg, http_status = perm_error
        shutil.rmtree(_tmp_dir_for(export_id), ignore_errors=True)
        with SessionLocal() as s_fail:
            e_row = s_fail.get(DiagnosticExport, export_id)
            if e_row is not None:
                e_row.state = "FAILED"
                e_row.error = {"error_code": code, "message": msg}
                e_row.finished_at = utcnow()
                s_fail.commit()
        try:
            record_audit_independent(
                action="diagnostic.export_denied",
                project_id=(initial_project_id if initial_scope == "project" else None),
                scope=initial_scope, object_type="diagnostic_export", object_id=export_id,
                detail={"error_code": code, "reason": msg},
                outcome="DENIED", severity="WARNING", error_code=code,
            )
        except Exception:
            pass
        raise ApiError(code, msg, status_code=http_status)

    with SessionLocal() as session:
        e_row = session.get(DiagnosticExport, export_id)
        e_row.state = "RUNNING"
        if e_row.started_at is None:
            e_row.started_at = utcnow()
        e_row.progress = 5
        e_row.error = {}
        session.commit()

    tmp_dir = _tmp_dir_for(export_id)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_zip: Path | None = None
    published_zip: Path | None = None
    success_committed = False
    settings = get_settings()

    try:
        _ensure_not_cancelled(export_id, job_id)
        policy: dict[str, Any]
        with SessionLocal() as session:
            policy = load_policy(session)
            exp = session.get(DiagnosticExport, export_id)
            scope_spec = {
                "scope": exp.scope, "mode": exp.mode, "task_id": exp.task_id, "attempt_ids": list(exp.attempt_ids or []),
                "from_at": exp.from_at, "to_at": exp.to_at,
                "effective_from": exp.from_at if exp.mode == "time" else None,
                "effective_to": exp.to_at, "filters": dict(exp.filters or {}),
                "detail": exp.detail, "categories": list(exp.categories or []),
                "formats": list(exp.formats or ["zip"]),
            }
            frozen_attempt_ids = list(exp.attempt_ids or [])
            if exp.mode == "time":
                # 冻结时 from_at/to_at 已存为有效边界
                scope_spec["effective_from"] = exp.from_at
                scope_spec["effective_to"] = exp.to_at
            h_diag = int(exp.high_watermark.get("diag_max_id") or 0)
            h_audit = int(exp.high_watermark.get("audit_max_id") or 0)
            frozen_hw = dict(exp.high_watermark or {})
            categories = list(exp.categories or [])
            detail_mode = exp.detail or "standard"
            export_project_id = exp.project_id if exp.scope == "project" else None
            include_requester_id = bool(policy.get("include_requester_id", True))
            expires_iso = iso_utc(exp.expires_at)
            created_iso = iso_utc(exp.created_at or utcnow())
            requester_uid = exp.requested_by

        max_records = int(policy.get("export_max_records") or 200000)
        max_uncompressed = int(policy.get("export_max_uncompressed_bytes") or 2147483648)
        max_zip_bytes = int(policy.get("export_max_bytes") or 536870912)
        pseudonymize_ips = bool(policy.get("pseudonymize_ip", True))
        ip_secret = settings.jwt_secret

        task_info: TaskScopeInfo | None = None
        task_obj = None
        project_rows_run_ids: list[int] = []
        with SessionLocal() as session:
            if scope_spec["mode"] == "task" and initial_task_id is not None:
                task_info = build_task_scope_info(session, int(export_project_id), int(initial_task_id), frozen_attempt_ids)
                task_obj = session.get(ValidationTask, int(initial_task_id))
                project_rows_run_ids = sorted(task_info.run_ids)

        # 预计数预算保护（超 max_records 明确阻断，绝不静默截断）
        cand_audit = cand_timeline = cand_runtime = cand_agent_tl = 0
        with SessionLocal() as session:
            if "audit" in categories:
                cand_audit = int(session.scalar(select(func.count(AuditLog.id)).where(*_audit_base_conditions(
                    scope_spec, h_audit=h_audit, project_id=export_project_id, task_info=task_info, delivery_acl=delivery_acl,
                ))) or 0)
            if "timeline" in categories:
                cand_timeline = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*_diag_base_conditions(
                    scope_spec, h_diag=h_diag, project_id=export_project_id, task_info=task_info, category="timeline",
                ))) or 0)
            if "runtime_log" in categories:
                cand_runtime = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*_diag_base_conditions(
                    scope_spec, h_diag=h_diag, project_id=export_project_id, task_info=task_info, category="runtime",
                ))) or 0)
                # host-agent timeline 摘要也并入 logs/host-agent.jsonl
                cand_agent_tl = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*_diag_base_conditions(
                    scope_spec, h_diag=h_diag, project_id=export_project_id, task_info=task_info, category="timeline",
                    extra=[DiagnosticEvent.source == "host-agent"],
                ))) or 0)
        total_candidates = cand_audit + cand_timeline + cand_runtime + cand_agent_tl
        if total_candidates > max_records:
            raise ApiError(
                "EXPORT_TOO_LARGE",
                f"范围内候选事件 {total_candidates} 条超过单次导出上限 {max_records} 条，已明确阻断；请缩小时间/任务范围或选择 compact",
                status_code=413,
                details={"matched_records": total_candidates, "limit_records": max_records},
            )

        writer = _ArtifactWriter(tmp_dir, max_uncompressed)

        # 1. 拉取源数据（按 id 分批 keyset，读取后二次脱敏序列化）
        with SessionLocal() as session:
            audit_orm = _fetch_audit_rows(
                session, scope_spec=scope_spec, project_id=export_project_id, h_audit=h_audit,
                task_info=task_info, delivery_acl=delivery_acl, export_id=export_id, job_id=job_id,
            ) if "audit" in categories else []
            audit_all = [audit_row_to_dict(r, ip_secret=ip_secret, pseudonymize_ips=pseudonymize_ips) for r in audit_orm]
            audit_all.sort(key=lambda r: (str(r.get("occurred_at") or ""), str(r.get("event_id") or "")))
        _set_progress(export_id, 20)
        _ensure_not_cancelled(export_id, job_id)

        with SessionLocal() as session:
            timeline_orm = _fetch_diag_rows(
                session, scope_spec=scope_spec, project_id=export_project_id, h_diag=h_diag,
                task_info=task_info, category="timeline", export_id=export_id, job_id=job_id,
            ) if "timeline" in categories else []
            time_run_ids_from_events = sorted({r.deployment_run_id for r in timeline_orm if r.deployment_run_id})[:50]
            timeline_all = [_export_event_dict(r, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret) for r in timeline_orm]
            timeline_all.sort(key=lambda r: (str(r.get("occurred_at") or ""), str(r.get("event_id") or "")))

            runtime_orm = _fetch_diag_rows(
                session, scope_spec=scope_spec, project_id=export_project_id, h_diag=h_diag,
                task_info=task_info, category="runtime", export_id=export_id, job_id=job_id,
            ) if "runtime_log" in categories else []
            agent_tl_orm = _fetch_diag_rows(
                session, scope_spec=scope_spec, project_id=export_project_id, h_diag=h_diag,
                task_info=task_info, category="timeline", extra=[DiagnosticEvent.source == "host-agent"],
                export_id=export_id, job_id=job_id,
            ) if "runtime_log" in categories else []
        _set_progress(export_id, 35)
        _ensure_not_cancelled(export_id, job_id)

        if detail_mode == "compact":
            audit_out = _compact_select(audit_all)
            timeline_out = _compact_select(timeline_all)
        else:
            audit_out, timeline_out = audit_all, timeline_all

        # 2. 事件 JSONL / CSV
        errors_map: dict[str, dict[str, Any]] = {}
        for item in audit_out + timeline_out:
            if item.get("outcome") in {"FAILED", "DENIED", "BLOCKED"} or item.get("severity") in {"ERROR", "CRITICAL"}:
                eid = str(item.get("event_id"))
                row_copy = dict(item)
                row_copy["ref"] = f"{item.get('category')}:{eid}"
                errors_map.setdefault(eid, row_copy)
        errors_out = sorted(errors_map.values(), key=lambda r: (str(r.get("occurred_at") or ""), str(r.get("event_id") or "")))

        if "audit" in categories:
            b, cnt = _jsonl_bytes(audit_out)
            writer.write("events/audit.jsonl", b, record_count=cnt)

        export_formats = list(scope_spec.get("formats") or ["zip"])
        if "audit" in categories and ("csv" in export_formats or "zip" in export_formats):
            buf = io.StringIO()
            csv_writer = csv.writer(buf, lineterminator="\n")
            header = [
                "event_id", "occurred_at", "actor_type", "username", "event_type", "severity", "outcome",
                "error_code", "object_type", "object_id", "stage", "task_id", "attempt_id", "trace_id", "request_id", "message",
            ]
            csv_writer.writerow(header)
            for r in audit_out:
                row_cells = []
                for col in header:
                    val = r.get(col)
                    if isinstance(val, str):
                        cell: Any = _scrub_verified_text(redact_text(val, max_length=4000)).replace("\r", " ").replace("\n", " ")
                    else:
                        cell = val
                    row_cells.append(csv_safe_cell(cell))
                csv_writer.writerow(row_cells)
            csv_bytes = b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")
            writer.write("events/audit.csv", csv_bytes, record_count=len(audit_out))
            audit_csv_count = len(audit_out)
        else:
            audit_csv_count = 0

        if "timeline" in categories:
            b, cnt = _jsonl_bytes(timeline_out)
            writer.write("events/timeline.jsonl", b, record_count=cnt)
        if "audit" in categories or "timeline" in categories:
            b, cnt = _jsonl_bytes(errors_out)
            writer.write("events/errors.jsonl", b, record_count=cnt)
        else:
            errors_out = []

        # 3. 运行日志索引文件（不直接打包跨项目共享段原文）
        runtime_buckets: dict[str, list[dict[str, Any]]] = {"api": [], "worker": [], "gateway": [], "host_agent": []}
        for r in runtime_orm:
            d = _export_event_dict(r, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret)
            src = (r.source or "api").lower()
            if src == "worker" or src == "orchestrator":
                runtime_buckets["worker"].append(d)
            elif src == "gateway":
                runtime_buckets["gateway"].append(d)
            elif src == "host-agent":
                runtime_buckets["host_agent"].append(d)
            else:
                runtime_buckets["api"].append(d)
        if "runtime_log" in categories:
            seen_ha = {d["event_id"] for d in runtime_buckets["host_agent"]}
            for r in agent_tl_orm:
                if r.event_id not in seen_ha:
                    runtime_buckets["host_agent"].append(_export_event_dict(r, pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret))
            rt_counts: dict[str, int] = {}
            for fname, key in (("api", "api"), ("worker", "worker"), ("gateway", "gateway"), ("host-agent", "host_agent")):
                items = sorted(runtime_buckets[key], key=lambda x: (str(x.get("occurred_at") or ""), str(x.get("event_id") or "")))
                b, cnt = _jsonl_bytes(items)
                writer.write(f"logs/{fname}.jsonl", b, record_count=cnt)
                rt_counts[fname] = cnt
        else:
            rt_counts = {"api": 0, "worker": 0, "gateway": 0, "host-agent": 0}

        _set_progress(export_id, 50)
        _ensure_not_cancelled(export_id, job_id)

        # 4. 上下文与结果
        run_ids_for_results = list(project_rows_run_ids)
        if exp.mode == "time" and export_project_id is not None and "evidence" in categories:
            run_ids_for_results = time_run_ids_from_events[:50]

        with SessionLocal() as session:
            ctx_files, runs_orm, sandbox_ids_for_ver, endpoints_out = _context_bundle(
                session, scope_spec=scope_spec, project_id=export_project_id, export=exp,
                task_obj=task_obj, attempts=(task_info.attempts if task_info else []),
                pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret,
            ) if export_project_id is not None or exp.mode == "time" else ({}, [], [], [])
            # 系统时间导出 _context_bundle 只需要 versions/query（task_obj None 分支安全）
            results_files = _results_bundle(
                session, project_id=export_project_id, run_ids=run_ids_for_results if exp.mode == "task" or "evidence" in categories else [],
                pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret,
            )
            versions_obj = ctx_files.get("context/versions.json", _versions_bundle(session, export_project_id, sandbox_ids_for_ver))
            # 步骤日志
            step_map: dict[str, str] = {}
            step_stats = {"exported_files": 0, "missing": 0, "skipped_by_detail": 0, "tail_truncated_files": 0}
            step_missing: list[dict[str, Any]] = []
            step_trunc_any = False
            failed_steps_meta: list[dict[str, Any]] = []
            if export_project_id is not None and categories and (set(categories) & {"runtime_log", "evidence"}):
                cand_step_runs = project_rows_run_ids if exp.mode == "task" else time_run_ids_from_events[:50]
                if cand_step_runs:
                    st_rows = list(session.scalars(
                        select(DeploymentStep)
                        .join(DeploymentRun, DeploymentRun.id == DeploymentStep.run_id)
                        .where(
                            DeploymentStep.run_id.in_(cand_step_runs),
                            DeploymentRun.project_id == export_project_id,
                            DeploymentStep.log_path != "",
                        )
                        .order_by(DeploymentStep.run_id, DeploymentStep.seq, DeploymentStep.id)
                        .limit(2000)
                    ).all())
                    step_map, step_stats, step_missing, step_trunc_any, failed_steps_meta = _step_logs_phase(
                        writer, steps=st_rows, detail_mode=detail_mode,
                        pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret,
                        export_id=export_id, job_id=job_id, max_files=500,
                    )

            # Host Agent 实时内存摘要（可选，失败仅标 UNKNOWN 不阻塞导出）
            agent_live: dict[str, Any] = {"nodes": [], "note": "实时内存 RPC 摘要快照，非历史持久化事件"}
            node_ids: list[int] = []
            if sandbox_ids_for_ver and export_project_id is not None:
                node_ids = sorted({n for n in session.scalars(
                    select(Sandbox.node_id).where(Sandbox.id.in_(sandbox_ids_for_ver), Sandbox.node_id.is_not(None))
                ).all() if n})[:5]
            for nid in node_ids:
                _ensure_not_cancelled(export_id, job_id)
                node_row = session.get(ExecutionNode, nid)
                if node_row is None:
                    agent_live["nodes"].append({"node_id": nid, "available": False, "error_code": "NODE_NOT_FOUND"})
                    continue
                res = fetch_agent_log_summary(node_row, since_id=0, limit=50, timeout=3.0)
                if res.get("available"):
                    agent_live["nodes"].append({
                        "node_id": nid, "available": True,
                        "next_since_id": res.get("next_since_id"), "latest_id": res.get("latest_id"),
                        "gap": res.get("gap"), "dropped_count": res.get("dropped_count"),
                        "entries": redact_value(res.get("entries") or [], pseudonymize_ips=pseudonymize_ips, ip_secret=ip_secret),
                    })
                else:
                    agent_live["nodes"].append({
                        "node_id": nid, "available": False,
                        "error_code": res.get("error_code") or "AGENT_SUMMARY_UNAVAILABLE",
                    })
            ctx_files["context/agent-summary.json"] = agent_live

        for rel, obj in ctx_files.items():
            writer.write_json(rel, obj)
        if exp.mode == "task" or "evidence" in categories:
            for rel, obj in results_files.items():
                writer.write_json(rel, obj)
        _set_progress(export_id, 70)
        _ensure_not_cancelled(export_id, job_id)

        # 5. AI 指南（附离线 JSON Schema 副本）、确定性摘要与 README
        guide_md = render_ai_guide({"export_id": export_id, "detail": detail_mode, "mode": exp.mode})
        writer.write_text("analysis/ai-diagnosis-guide.md", guide_md)
        schema_dirs = []
        if settings.schemas_dir:
            schema_dirs.append(Path(settings.schemas_dir))
        schema_dirs.append(Path(__file__).resolve().parents[3] / "shared" / "schemas")
        for schema_name in ("diagnostic-event.schema.json", "diagnostic-export-manifest.schema.json"):
            for sd in schema_dirs:
                sp = sd / schema_name
                if sp.is_file():
                    writer.write(f"analysis/schemas/{schema_name}", sp.read_bytes())
                    break

        record_counts = {
            "audit": len(audit_out) if "audit" in categories else 0,
            "timeline": len(timeline_out) if "timeline" in categories else 0,
            "errors": len(errors_out) if ("audit" in categories or "timeline" in categories) else 0,
            "audit_csv": audit_csv_count,
            "runtime_api": rt_counts["api"],
            "runtime_worker": rt_counts["worker"],
            "runtime_gateway": rt_counts["gateway"],
            "runtime_host_agent": rt_counts["host-agent"],
            "step_logs": step_stats["exported_files"],
        }
        written_event_files = sorted({m["path"] for m in writer.files if m["path"].startswith("events/")})
        summary_md, summary_struct = build_deterministic_summary({
            "mode": exp.mode, "scope": exp.scope,
            "export_meta": {
                "export_id": export_id, "detail": detail_mode, "timezone": exp.timezone,
                "from": iso_utc(scope_spec.get("effective_from") or scope_spec.get("from_at")),
                "to": iso_utc(scope_spec.get("effective_to") or scope_spec.get("to_at")),
            },
            "time_range": {
                "from": iso_utc(scope_spec.get("effective_from") or scope_spec.get("from_at")),
                "to": iso_utc(scope_spec.get("effective_to") or scope_spec.get("to_at")),
                "timezone": exp.timezone,
            },
            "task_ctx": ctx_files.get("context/task.json"),
            "audit_events": audit_out,
            "timeline_events": timeline_out,
            "results": {
                "checks": results_files["results/checks.json"],
                "acceptance": results_files["results/acceptance.json"],
                "report_summary": results_files["results/report-summary.json"],
            },
            "runtime_stats": rt_counts,
            "step_log_map": step_map,
            "failed_steps": failed_steps_meta,
            "endpoints": endpoints_out,
            "missing_ranges": step_missing,
            "truncated": step_trunc_any,
            "agent_live": agent_live,
            "written_event_files": written_event_files,
        })
        writer.write_text("summary.md", summary_md)

        redaction_failures = 0
        for m in writer.files:
            if m["path"].endswith((".jsonl", ".json")):
                raw_check = (tmp_dir / m["path"]).read_text(encoding="utf-8", errors="replace")
                redaction_failures += raw_check.count('"_redaction_failed":true')

        integrity_status = "VERIFIED" if (not step_missing and not step_trunc_any and redaction_failures == 0) else "DEGRADED"
        any_truncated = bool(step_trunc_any)

        readme_md = _render_readme(
            exp, scope_spec=scope_spec, policy=policy, record_counts=record_counts,
            missing_ranges=step_missing, truncated=any_truncated, integrity_status=integrity_status,
        )
        writer.write_text("README.md", readme_md)

        per_source_coverage = {
            "audit": {
                "available": True, "selected": "audit" in categories,
                "exported_records": record_counts["audit"], "high_watermark": h_audit,
                "permission_filtered_subset": delivery_acl is not None,
                "note": "源表 audit_logs 按 id <= H_audit 读取并二次脱敏；无 audit.read 的 delivery 导出者按行级子集裁剪" if delivery_acl is not None else "源表 audit_logs 按 id <= H_audit 读取并二次脱敏",
            },
            "timeline": {
                "available": True, "selected": "timeline" in categories,
                "exported_records": record_counts["timeline"], "high_watermark": h_diag,
                "note": "diagnostic_events(category=timeline) 按 id <= H_diag 与可信关系读取；compact 保留全部关键错误及前后上下文窗口" if detail_mode == "compact" else "diagnostic_events(category=timeline) 全量授权选中行",
            },
            "runtime_index": {
                "available": True, "selected": "runtime_log" in categories,
                "exported_records": sum(rt_counts.values()),
                "by_source_file": rt_counts,
                "high_watermark": h_diag,
                "note": "来自按 project_id/scope 隔离的已脱敏 runtime/timeline 索引事件；source 映射 api/orchestrator→api 或对应组件文件，worker/orchestrator→worker.jsonl，gateway→gateway.jsonl，host-agent→host-agent.jsonl",
            },
            "runtime_segments": {
                "available": True,
                "indexed_segments_snapshot": len(frozen_hw.get("runtime_segments") or []),
                "exported_raw_segments": 0,
                "note": "共享运行段（project_id=NULL）不直接打入项目包以防跨项目泄露；段字节高水位记录在 manifest.high_watermark.runtime_segments",
            },
            "step_logs": {
                "available": step_stats["missing"] == 0,
                **step_stats,
                "note": "按受管 logs/ 路径读取并二次脱敏；compact 仅打包失败步骤（单步上限 32KB），standard 256KB/步，detailed 1MB/步；局部尾截断或缺失记入 missing_ranges",
            },
            "host_agent_live": {
                "available": all(n.get("available") for n in agent_live.get("nodes") or []),
                "nodes_polled": len(agent_live.get("nodes") or []),
                "nodes_available": sum(1 for n in agent_live.get("nodes") or [] if n.get("available")),
                "note": "可选实时快照；失败不影响已持久化证据完整性，相关实时状态在 summary 标 UNKNOWN",
            },
            "evidence_results": {
                "available": True, "selected": exp.mode == "task" or "evidence" in categories,
                "check_runs": len(results_files["results/checks.json"]["items"]),
                "acceptance_records": len(results_files["results/acceptance.json"]["records"]),
                "acceptance_signoffs": len(results_files["results/acceptance.json"]["signoffs"]),
                "reports": len(results_files["results/report-summary.json"]["reports"]),
            },
        }

        consistency_note = (
            "本导出是跨数据源（audit_logs / diagnostic_events / LogFile 索引 / 领域状态表 / 步骤日志文件）在各自冻结高水位"
            f"（H_diag={h_diag}, H_audit={h_audit}, H_job_event={frozen_hw.get('job_event_max_id')}）下分批只读生成，"
            "不宣称跨源单一数据库强事务快照。冻结后新提交的事件（含 id > H 的后到提交及本次 export_create/export_completed 自身审计）"
            "因严格 id <= H 条件不会进入本包；observed_cutoff = db_now - 2s 作为在途事务安全余量记录。"
            + ("任务模式以服务端交叉验证的 task_id/attempt_id/job_id/deployment_run_id 关系确定成员，不按 occurred_at 时间窗截断任务内部事件。" if exp.mode == "task"
               else f"时间模式严格使用 [from, effective_to)（effective_to={iso_utc(scope_spec.get('effective_to'))}）半开区间。")
            + ("compact 模式保留全部 FAILED/DENIED/BLOCKED/ERROR/WARNING/CRITICAL 关键事件并附前后各 30 条上下文窗口，不静默删除关键错误。" if detail_mode == "compact" else "")
        )

        manifest: dict[str, Any] = {
            "schema_version": "1.0",
            "export_id": export_id,
            "requested_by": {
                "user_id": requester_uid if include_requester_id else None,
                "display_alias": f"user-{requester_uid or 'unknown'}",
            },
            "scope": exp.scope,
            "project_id": export_project_id,
            "mode": exp.mode,
            "from": iso_utc(scope_spec.get("effective_from") or scope_spec.get("from_at")),
            "to": iso_utc(scope_spec.get("effective_to") or scope_spec.get("to_at")),
            "requested_from": iso_utc(exp.requested_from),
            "requested_to": iso_utc(exp.requested_to),
            "timezone": exp.timezone,
            "task_ids": [int(initial_task_id)] if (exp.mode == "task" and initial_task_id is not None) else [],
            "attempt_ids": [int(a) for a in (exp.attempt_ids or [])],
            "categories": categories,
            "formats": list(exp.formats or ["zip"]),
            "container_format": "zip",
            "detail": detail_mode,
            "filter": redact_value(exp.filters or {}),
            "cutoffs": {
                "effective_from": scope_spec.get("effective_from") and iso_utc(scope_spec.get("effective_from")),
                "effective_to": iso_utc(scope_spec.get("effective_to")) if exp.mode == "time" else None,
                "observed_at_cutoff": frozen_hw.get("observed_cutoff"),
                "db_now_at_freeze": frozen_hw.get("db_now"),
                "task_relation_scope_only": exp.mode == "task",
                "note": "任务模式 from 仅为 task 创建参考时间，事件成员由可信关联键与冻结高水位决定" if exp.mode == "task" else "时间模式采用 [from, effective_to) 半开区间",
            },
            "high_watermark": frozen_hw,
            "created_at": created_iso,
            "expires_at": expires_iso,
            "retention_until": expires_iso,
            "source_versions": versions_obj,
            "files": sorted(writer.files, key=lambda m: m["path"]),
            "record_counts": record_counts,
            "per_source_coverage": per_source_coverage,
            "missing_ranges": step_missing,
            "truncated": any_truncated,
            "redaction_policy_version": REDACTION_VERSION,
            "redaction_failures": redaction_failures,
            "integrity_status": integrity_status,
            "consistency_note": consistency_note,
            "ordering": "occurred_at ASC, event_id ASC",
            "timezone_note": "事件时间统一存储 UTC ISO8601（保留微秒精度），timezone 仅作查看者参考显示时区",
        }

        manifest_bytes = _json_dumps_text(manifest, indent=2).encode("utf-8")
        writer.used += len(manifest_bytes)
        if writer.used > max_uncompressed:
            raise ApiError("EXPORT_TOO_LARGE", "加入 manifest 后超过未压缩预算上限", status_code=413)
        (tmp_dir / "manifest.json").write_bytes(manifest_bytes)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

        _ensure_not_cancelled(export_id, job_id)
        _set_progress(export_id, 85)

        # 6. 原子打包 ZIP（显式安全 arcname、无符号链接）与预算检查
        ts_compact = utcnow().strftime("%Y%m%dT%H%M%SZ")
        if exp.mode == "task":
            zip_name = f"diagnostic-task-{int(initial_task_id)}-{ts_compact}.zip"
        else:
            zip_name = f"diagnostic-time-{ts_compact}.zip"

        final_dir = _final_dir_for(export_id)
        final_dir.mkdir(parents=True, exist_ok=True)
        tmp_zip = final_dir / f".building-{uuid.uuid4().hex}.zip"
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fp in sorted(tmp_dir.rglob("*")):
                if fp.is_symlink():
                    raise ApiError("INVALID_PATH", "临时目录出现符号链接，拒绝打包", status_code=500)
                if fp.is_file():
                    rel = fp.relative_to(tmp_dir).as_posix()
                    if not _PATH_SAFE_RE.match(rel) or ".." in rel.split("/"):
                        raise ApiError("INVALID_PATH", f"非法 ZIP 成员路径: {rel}", status_code=500)
                    zf.write(fp, arcname=rel)

        with zipfile.ZipFile(tmp_zip, "r") as zf_check:
            zip_names = {n for n in zf_check.namelist() if not n.endswith("/")}
        expected_names = {m["path"] for m in manifest["files"]} | {"manifest.json"}
        if zip_names != expected_names or "manifest.json" in {m["path"] for m in manifest["files"]}:
            raise ApiError("INTERNAL_ERROR", "ZIP 成员集合与 manifest 不一致", status_code=500)

        zip_size = tmp_zip.stat().st_size
        if zip_size > max_zip_bytes:
            raise ApiError(
                "EXPORT_TOO_LARGE",
                f"压缩后导出包 {zip_size} 字节超过单包预算上限 {max_zip_bytes} 字节，已阻断而非静默截断",
                status_code=413,
                details={"compressed_bytes": zip_size, "limit_bytes": max_zip_bytes},
            )

        final_zip = final_dir / zip_name
        os.replace(tmp_zip, final_zip)
        tmp_zip = None
        published_zip = final_zip
        shutil.rmtree(tmp_dir, ignore_errors=True)

        file_rel = f"diagnostics/exports/{export_id}/{zip_name}"
        file_sha = _sha256_file(final_zip)
        file_size = final_zip.stat().st_size

        # 完成前最终权限与取消复核（同一事务内提交状态与完成审计）
        with SessionLocal() as s_final:
            row = s_final.get(DiagnosticExport, export_id, with_for_update=True)
            if row is None:
                raise ApiError("NOT_FOUND", "导出记录已不存在", status_code=404)
            u_final = s_final.get(User, row.requested_by) if row.requested_by is not None else None
            still_allowed = bool(u_final is not None and u_final.is_active)
            if still_allowed and u_final is not None:
                if row.scope == "system":
                    still_allowed = u_final.role == "admin"
                else:
                    r_now = project_role(s_final, u_final, int(row.project_id))
                    still_allowed = "diagnostic.export" in PROJECT_CAPABILITIES.get(r_now or "", frozenset())
            if row.state == "CANCELLED" or row.cancel_requested or _is_cancelled(export_id, job_id):
                raise _ExportAbort("CANCELLED", "导出完成前收到取消请求", 409)
            if not still_allowed:
                raise _ExportAbort("ACCESS_DENIED", "导出完成前请求者权限已被撤销", 403)

            row.state = "SUCCEEDED"
            row.progress = 100
            row.file_path = file_rel
            row.file_name = zip_name
            row.file_size = file_size
            row.file_sha256 = file_sha
            row.estimated_bytes = file_size
            row.manifest = manifest
            row.coverage = {
                "record_counts": record_counts,
                "per_source_coverage": per_source_coverage,
                "missing_count": len(step_missing),
                "truncated": any_truncated,
                "integrity_status": integrity_status,
                "manifest_sha256": manifest_sha,
                "deterministic_summary": summary_struct,
            }
            row.error = {}
            row.finished_at = utcnow()
            record_audit(
                s_final,
                action="diagnostic.export_completed",
                user=u_final,
                project_id=row.project_id if row.scope == "project" else None,
                scope=row.scope,
                object_type="diagnostic_export",
                object_id=row.id,
                detail={
                    "file_name": zip_name, "file_size": file_size, "file_sha256": file_sha,
                    "record_counts": record_counts, "integrity_status": integrity_status,
                    "high_watermark_diag": h_diag, "high_watermark_audit": h_audit,
                },
                task_id=row.task_id if row.mode == "task" else None,
            )
            s_final.commit()
            success_committed = True

        return {
            "export_id": export_id, "state": "SUCCEEDED", "file_size": file_size,
            "file_sha256": file_sha, "manifest_sha256": manifest_sha,
            "records": record_counts, "integrity_status": integrity_status,
        }
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if tmp_zip is not None:
            try:
                tmp_zip.unlink(missing_ok=True)
            except OSError:
                pass
        if published_zip is not None and not success_committed:
            try:
                published_zip.unlink(missing_ok=True)
            except OSError:
                pass

        code = getattr(exc, "code", None) or getattr(exc, "error_code", None) or type(exc).__name__
        code = str(code)[:96]
        is_cancel = code == "CANCELLED" or _is_cancelled(export_id, job_id)
        msg_raw = getattr(exc, "message", None) or str(exc)
        safe_msg = redact_text(str(msg_raw), max_length=500)
        details = getattr(exc, "details", None)
        safe_details = redact_value(details) if isinstance(details, dict) and details else {}

        try:
            with SessionLocal() as s_err:
                row = s_err.get(DiagnosticExport, export_id)
                if row is not None:
                    if is_cancel:
                        row.state = "CANCELLED"
                        row.error = {"error_code": "CANCELLED", "message": "导出已取消"}
                    elif row.state != "SUCCEEDED":
                        row.state = "FAILED"
                        row.error = {"error_code": code, "message": safe_msg, "details": safe_details}
                    row.finished_at = utcnow()
                    s_err.commit()
        except Exception:
            pass

        try:
            record_audit_independent(
                action=("diagnostic.export_cancel" if is_cancel else "diagnostic.export_failed"),
                project_id=(initial_project_id if initial_scope == "project" else None),
                scope=initial_scope, object_type="diagnostic_export", object_id=export_id,
                detail={"error_code": "CANCELLED" if is_cancel else code, "message": safe_msg[:300]},
                outcome=("CANCELLED" if is_cancel else "FAILED"),
                severity=("WARNING" if is_cancel else "ERROR"),
                error_code=("CANCELLED" if is_cancel else code),
            )
        except Exception:
            pass

        if is_cancel:
            raise ApiError("CANCELLED", "导出已取消", status_code=409) from exc
        if isinstance(exc, _ExportAbort):
            raise ApiError(exc.code, exc.message, status_code=exc.status_code) from exc
        if isinstance(exc, ApiError):
            raise
        raise ApiError("EXPORT_FAILED", f"导出包生成失败（{code}）", status_code=500, details={"reason": safe_msg[:200]}) from exc


# ---------------------------------------------------------------------------
# 查询历史、详情、取消与下载
# ---------------------------------------------------------------------------
def _export_brief(row: DiagnosticExport) -> dict[str, Any]:
    cov = row.coverage or {}
    err = redact_value(row.error or {})
    return {
        "id": row.id,
        "export_id": row.id,
        "scope": row.scope,
        "project_id": row.project_id,
        "mode": row.mode,
        "task_id": row.task_id,
        "attempt_ids": list(row.attempt_ids or []),
        "from_at": iso_utc(row.from_at),
        "to_at": iso_utc(row.to_at),
        "requested_from": iso_utc(row.requested_from),
        "requested_to": iso_utc(row.requested_to),
        "from": iso_utc(row.from_at),
        "to": iso_utc(row.to_at),
        "timezone": row.timezone,
        "categories": list(row.categories or []),
        "formats": list(row.formats or []),
        "detail": row.detail,
        "state": row.state,
        "progress": row.progress,
        "file_size": row.file_size,
        "file_name": row.file_name,
        "file_sha256": row.file_sha256,
        "manifest_sha256": cov.get("manifest_sha256"),
        "estimated_bytes": row.estimated_bytes,
        "expires_at": iso_utc(row.expires_at),
        "created_at": iso_utc(row.created_at),
        "started_at": iso_utc(row.started_at),
        "finished_at": iso_utc(row.finished_at),
        "error": err if isinstance(err, dict) else {"message": str(err)},
        "cancel_requested": bool(row.cancel_requested),
        "job_id": row.job_id,
        "record_counts": cov.get("record_counts") or {},
        "truncated": bool(cov.get("truncated", False)),
        "missing_count": int(cov.get("missing_count") or 0),
        "integrity_status": cov.get("integrity_status"),
        "high_watermark": {
            k: (row.high_watermark or {}).get(k)
            for k in ("diag_max_id", "audit_max_id", "job_event_max_id", "observed_cutoff", "effective_to")
        },
    }


def _check_scope_permission(session: Session, user: User, row: DiagnosticExport, project_id: int | None, is_system: bool, capability: str) -> None:
    if is_system:
        ensure_system_capability(user, "diagnostic.export_system")
        if row.scope != "system":
            record_audit_independent(
                action="diagnostic.access_denied", user=user, project_id=None, scope="system",
                object_type="diagnostic_export", object_id=row.id,
                detail={"reason": "project_export_queried_on_system_route"},
                outcome="DENIED", severity="WARNING", error_code="ACCESS_DENIED",
            )
            raise ApiError("NOT_FOUND", "导出记录不存在", status_code=404)
        return
    if row.scope != "project" or (project_id is not None and row.project_id != project_id):
        record_audit_independent(
            action="diagnostic.access_denied", user=user, project_id=None, scope="system",
            object_type="diagnostic_export", object_id=row.id,
            detail={"requested_project_id": project_id, "export_project_id": row.project_id, "reason": "cross_project_export"},
            outcome="DENIED", severity="WARNING", error_code="ACCESS_DENIED",
        )
        raise ApiError("NOT_FOUND", "导出记录不存在", status_code=404)
    ensure_project_capability(session, user, int(row.project_id), capability)


def list_exports(
    session: Session,
    user: User,
    *,
    project_id: int | None = None,
    is_system: bool = False,
    state_filter: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    project_id = None if is_system else project_id
    _check_export_acl(session, user, project_id, is_system, "diagnostic.export")
    page = max(1, int(page or 1))
    page_size = max(1, min(200, int(page_size or 20)))
    if is_system:
        conds = [DiagnosticExport.scope == "system"]
    else:
        conds = [DiagnosticExport.project_id == project_id, DiagnosticExport.scope == "project"]
    states = [s.upper() for s in _split_csv(state_filter)]
    if states:
        conds.append(DiagnosticExport.state.in_(states))
    total = int(session.scalar(select(func.count(DiagnosticExport.id)).where(*conds)) or 0)
    rows = session.scalars(
        select(DiagnosticExport).options(defer(DiagnosticExport.manifest))
        .where(*conds).order_by(DiagnosticExport.created_at.desc(), DiagnosticExport.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": [_export_brief(r) for r in rows], "total": total, "page": page, "page_size": page_size}


def get_export_detail(
    session: Session,
    user: User,
    export_id: str,
    *,
    project_id: int | None = None,
    is_system: bool = False,
) -> dict[str, Any]:
    row = session.get(DiagnosticExport, str(export_id)[:36])
    if row is None:
        raise ApiError("NOT_FOUND", "导出记录不存在", status_code=404)
    _check_scope_permission(session, user, row, project_id, is_system, "diagnostic.export")
    out = _export_brief(row)
    manifest = row.manifest or {}
    out["manifest"] = manifest
    out["per_source_coverage"] = manifest.get("per_source_coverage") or (row.coverage or {}).get("per_source_coverage") or {}
    out["missing_ranges"] = manifest.get("missing_ranges") or []
    out["record_counts"] = manifest.get("record_counts") or out["record_counts"]
    out["truncated"] = manifest.get("truncated") if manifest else out["truncated"]
    out["integrity_status"] = manifest.get("integrity_status") or out["integrity_status"]
    out["high_watermark"] = manifest.get("high_watermark") or row.high_watermark or {}
    out["cutoffs"] = manifest.get("cutoffs") or {}
    out["consistency_note"] = manifest.get("consistency_note")
    out["filter"] = row.filters or {}
    return out


def _remove_export_artifact_only(row: DiagnosticExport) -> None:
    rel = row.file_path or ""
    if rel.startswith("diagnostics/exports/") and ".." not in rel.split("/"):
        storage.delete(rel)


def download_export(
    session: Session,
    user: User,
    export_id: str,
    *,
    is_system: bool = False,
    project_id: int | None = None,
) -> tuple[Path, str, str]:
    row = session.get(DiagnosticExport, str(export_id)[:36])
    if row is None:
        raise ApiError("NOT_FOUND", "导出记录不存在", status_code=404)

    try:
        _check_scope_permission(session, user, row, project_id, is_system, "diagnostic.export")
    except ApiError as exc:
        session.rollback()
        record_audit_independent(
            action="diagnostic.export_download_denied",
            user=user, project_id=row.project_id if row.scope == "project" else None,
            scope=row.scope, object_type="diagnostic_export", object_id=row.id,
            detail={"error_code": exc.error_code, "reason": "permission_denied"},
            outcome="DENIED", severity="WARNING", error_code=exc.error_code,
        )
        raise

    if row.state == "EXPIRED":
        record_audit_independent(
            action="diagnostic.export_download_denied", user=user, project_id=row.project_id,
            scope=row.scope, object_type="diagnostic_export", object_id=row.id,
            detail={"reason": "expired_state"}, outcome="DENIED", severity="WARNING", error_code="EXPORT_EXPIRED",
        )
        raise ApiError("EXPORT_EXPIRED", "导出包已过期，请重新导出", status_code=410)

    now = utcnow()
    exp_ts = as_utc(row.expires_at) if row.expires_at is not None else now
    if exp_ts <= now:
        _remove_export_artifact_only(row)
        row.state = "EXPIRED"
        row.finished_at = row.finished_at or now
        session.commit()
        record_audit_independent(
            action="diagnostic.export_download_denied", user=user, project_id=row.project_id,
            scope=row.scope, object_type="diagnostic_export", object_id=row.id,
            detail={"reason": "expires_at_passed"}, outcome="DENIED", severity="WARNING", error_code="EXPORT_EXPIRED",
        )
        raise ApiError("EXPORT_EXPIRED", "导出包已过期，请重新导出", status_code=410)

    if row.state != "SUCCEEDED":
        raise ApiError("INVALID_STATE", f"导出当前状态为 {row.state}，尚不可下载", status_code=409)

    # 源对象存活合规检查：任务或项目删除后拒绝下载
    if row.scope == "project":
        project = session.get(Project, row.project_id) if row.project_id is not None else None
        if project is None or project.archived:
            record_audit_independent(
                action="diagnostic.export_download_denied", user=user, project_id=None, scope="system",
                object_type="diagnostic_export", object_id=row.id,
                detail={"reason": "project_deleted_or_archived"}, outcome="DENIED", severity="WARNING", error_code="EVIDENCE_INCOMPLETE",
            )
            raise ApiError("EVIDENCE_INCOMPLETE", "关联项目已删除或归档，按合规策略拒绝下载导出包", status_code=410)
    if row.mode == "task" and row.task_id is not None:
        task_obj = session.get(ValidationTask, row.task_id)
        if task_obj is None or task_obj.project_id != row.project_id:
            record_audit_independent(
                action="diagnostic.export_download_denied", user=user, project_id=row.project_id,
                scope=row.scope, object_type="diagnostic_export", object_id=row.id,
                detail={"task_id": row.task_id, "reason": "task_deleted"}, outcome="DENIED", severity="WARNING", error_code="EVIDENCE_INCOMPLETE",
            )
            raise ApiError("EVIDENCE_INCOMPLETE", "关联验证任务已删除，按合规策略拒绝下载该导出包", status_code=410)

    rel = row.file_path or ""
    if not rel.startswith("diagnostics/exports/") or ".." in rel.split("/"):
        raise ApiError("EXPORT_EXPIRED", "导出文件存储键无效或已被清理", status_code=410)
    try:
        path = storage.object_path(rel)
    except ApiError as exc:
        raise ApiError("EXPORT_EXPIRED", "导出文件存储路径无效", status_code=410) from exc
    if not path.is_file():
        row.state = "EXPIRED"
        session.commit()
        record_audit_independent(
            action="diagnostic.export_download_denied", user=user, project_id=row.project_id,
            scope=row.scope, object_type="diagnostic_export", object_id=row.id,
            detail={"reason": "file_missing_gc"}, outcome="DENIED", severity="WARNING", error_code="EXPORT_EXPIRED",
        )
        raise ApiError("LOG_EXPIRED", "导出文件已被存储清理（410），请重新导出", status_code=410)

    actual_sha = _sha256_file(path)
    if row.file_sha256 and actual_sha != row.file_sha256:
        record_audit_independent(
            action="diagnostic.export_download_denied", user=user, project_id=row.project_id,
            scope=row.scope, object_type="diagnostic_export", object_id=row.id,
            detail={"reason": "sha256_mismatch"}, outcome="DENIED", severity="WARNING", error_code="EVIDENCE_INCOMPLETE",
        )
        raise ApiError("EVIDENCE_INCOMPLETE", "导出文件 SHA-256 校验失败，已拒绝下载损坏包", status_code=409)

    record_audit(
        session,
        action="diagnostic.export_download",
        user=user,
        project_id=row.project_id if row.scope == "project" else None,
        scope=row.scope,
        object_type="diagnostic_export",
        object_id=row.id,
        detail={
            "file_name": row.file_name, "file_size": row.file_size,
            "file_sha256": row.file_sha256, "scope": row.scope, "mode": row.mode,
        },
        task_id=row.task_id if row.mode == "task" else None,
    )
    session.commit()
    return path, row.file_name, row.file_sha256


def cancel_export(
    session: Session,
    user: User,
    export_id: str,
    *,
    project_id: int | None = None,
    is_system: bool = False,
) -> DiagnosticExport:
    row = session.get(DiagnosticExport, str(export_id)[:36])
    if row is None:
        raise ApiError("NOT_FOUND", "导出记录不存在", status_code=404)
    _check_scope_permission(session, user, row, project_id, is_system, "diagnostic.export")

    if row.state == "CANCELLED":
        return row
    if row.state in {"SUCCEEDED", "FAILED", "EXPIRED"}:
        raise ApiError("INVALID_STATE", f"导出已处于终态 {row.state}，不能取消", status_code=409)

    prev_state = row.state
    row.cancel_requested = True
    row.state = "CANCELLED"
    row.finished_at = utcnow()

    if row.job_id is not None:
        job = session.get(Job, row.job_id, with_for_update=True)
        if job is not None and job.status not in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "NEEDS_MANUAL_RECOVERY"}:
            job.cancel_requested = True
            if job.status == "QUEUED":
                job.status = "CANCELLED"
                job.finished_at = utcnow()
                job.lease_expires_at = None
            else:
                job.status = "CANCEL_REQUESTED"

    shutil.rmtree(_tmp_dir_for(row.id), ignore_errors=True)
    record_audit(
        session,
        action="diagnostic.export_cancel",
        user=user,
        project_id=row.project_id if row.scope == "project" else None,
        scope=row.scope,
        object_type="diagnostic_export",
        object_id=row.id,
        detail={"previous_state": prev_state, "mode": row.mode, "job_id": row.job_id},
        outcome="CANCELLED",
        task_id=row.task_id if row.mode == "task" else None,
    )
    session.commit()
    return row

