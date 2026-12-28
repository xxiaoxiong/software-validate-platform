"""统一诊断查询、稳定高水位游标、多维聚合、SSE 增量与旧审计兼容适配（G12/G13/F20/F22）。"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import uuid
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.audit import _audit_projection, record_access_denied, record_audit_independent
from app.config import get_settings
from app.db import SessionLocal
from app.deps import PROJECT_CAPABILITIES, ensure_project_capability, ensure_system_capability, project_role
from app.diagnostics.catalog import normalize_event_spec, title_for
from app.diagnostics.emit import deterministic_event_id, event_to_dict
from app.errors import ApiError
from app.models import (
    AuditLog, DiagnosticEvent, Job, JobEvent, LogFile,
    StageOperation, User, ValidationAttempt, ValidationTask, utcnow,
)
from app.redaction import REDACTION_VERSION, redact_text, redact_value, sanitize_attributes

_CATEGORIES = {"all", "audit", "timeline", "runtime"}
_SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_OUTCOMES = {"STARTED", "SUCCEEDED", "FAILED", "DENIED", "CANCELLED", "BLOCKED", "SKIPPED", "UNKNOWN"}
_DELIVERY_DENIED_AUDIT_PREFIXES = (
    "auth.", "security.", "project.member", "user.", "retention.",
    "diagnostic.export", "diagnostic.log", "diagnostic.access", "access.session",
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
STAGE_ORDER = ("precheck", "plan", "sandbox", "repro", "deploy", "checks", "endpoints")


def iso_utc(val: dt.datetime | None) -> str | None:
    if val is None:
        return None
    v = val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    return v.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def as_utc(val: dt.datetime) -> dt.datetime:
    if val.tzinfo is None:
        return val.replace(tzinfo=dt.timezone.utc)
    return val.astimezone(dt.timezone.utc)


def parse_time_value(value: str | dt.datetime | None, *, field_name: str = "time") -> tuple[dt.datetime | None, bool]:
    """解析 ISO8601 时间 → (aware UTC datetime, 是否无时区按 UTC 解释)。"""
    if value is None or value == "":
        return None, False
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.timezone.utc), True
        return as_utc(value), False
    raw = str(value).strip()
    if not raw:
        return None, False
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ApiError("INVALID_TIME_RANGE", f"{field_name} 不是合法的 ISO8601 时间", status_code=422) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc), True
    return as_utc(parsed), False


def resolve_window(
    from_raw: str | dt.datetime | None = None,
    to_raw: str | dt.datetime | None = None,
    *,
    task_id: int | None = None,
    attempt_id: int | None = None,
    q: str | None = None,
    default_hours: int = 24,
    max_days: int = 30,
    now: dt.datetime | None = None,
) -> tuple[dt.datetime | None, dt.datetime | None, dict[str, Any]]:
    """统一 `[from, to)` 窗口解析：默认 24h，task/attempt 未传窗口时不强制 24h 下限。"""
    now_utc = as_utc(now or utcnow())
    f, f_naive = parse_time_value(from_raw, field_name="from")
    t, t_naive = parse_time_value(to_raw, field_name="to")
    default_applied = False
    window_default = "explicit"
    if f is None and t is None:
        if task_id is not None or attempt_id is not None:
            from_at, to_at = None, None
            window_default = "task_scope_no_time_limit"
        else:
            to_at = now_utc
            from_at = now_utc - dt.timedelta(hours=default_hours)
            default_applied = True
            window_default = "last_24h"
    elif f is not None and t is None:
        from_at, to_at = f, now_utc
        default_applied = True
        window_default = "to_default_now"
    elif f is None and t is not None:
        to_at = t
        from_at = t - dt.timedelta(hours=default_hours)
        default_applied = True
        window_default = "from_default_minus_24h"
    else:
        from_at, to_at = f, t

    if from_at is not None and to_at is not None:
        if from_at >= to_at:
            raise ApiError("INVALID_TIME_RANGE", "时间范围起点必须早于终点（[from, to)）", status_code=422)
        if to_at - from_at > dt.timedelta(days=max_days):
            raise ApiError("INVALID_TIME_RANGE", f"查询时间跨度不能超过 {max_days} 天，请缩小时间范围", status_code=422)

    clean_q = clean_keyword(q)
    if clean_q and task_id is None and attempt_id is None:
        if from_at is None or to_at is None or (to_at - from_at) > dt.timedelta(days=7):
            raise ApiError(
                "INVALID_TIME_RANGE",
                "关键词搜索须限制在 7 天以内的时间窗口内，或指定 task_id/attempt_id",
                status_code=422,
            )
    return from_at, to_at, {
        "assumed_utc": bool(f_naive or t_naive),
        "default_applied": default_applied,
        "window_default": window_default,
        "timezone": "UTC",
    }


def clean_keyword(q: str | None) -> str:
    if not q:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", str(q)).strip()
    if len(cleaned) > 120:
        raise ApiError("INVALID_REQUEST", "关键词长度不能超过 120 字符", status_code=422)
    return cleaned


def _split_csv(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = [str(v).strip() for v in value if str(v).strip()]
    else:
        items = [v.strip() for v in str(value).split(",") if v.strip()]
    return list(dict.fromkeys(items))


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _delivery_audit_conditions(user_id: int | None, username: str | None) -> list[Any]:
    own_conds: list[Any] = [DiagnosticEvent.task_id.is_not(None)]
    if user_id is not None:
        own_conds.append(DiagnosticEvent.initiator_user_id == user_id)
    if username:
        own_conds.append(DiagnosticEvent.username == username)
    event_excl = [DiagnosticEvent.event_type.not_like(f"{p}%") for p in _DELIVERY_DENIED_AUDIT_PREFIXES]
    action_excl = [
        or_(DiagnosticEvent.action == "", DiagnosticEvent.action.not_like(f"{p}%"))
        for p in _DELIVERY_DENIED_AUDIT_PREFIXES
    ]
    return [or_(*own_conds), *event_excl, *action_excl]


def check_category_acl(role: str | None, category: str, *, project_id: int | None, user: User | None) -> None:
    category = category or "all"
    if category not in _CATEGORIES:
        raise ApiError("INVALID_REQUEST", f"非法日志类别 category={category}", status_code=422)
    if role == "viewer" and category in {"audit", "runtime"}:
        record_access_denied(
            project_id=project_id, user=user, resource="diagnostic_category_acl",
            detail={"category": category, "role": role},
        )
        raise ApiError("FORBIDDEN", "viewer 角色仅可查看任务时间线/业务摘要，不能查看该类日志", status_code=403)


def build_event_filters(
    *,
    project_id: int | None = None,
    is_system: bool = False,
    category: str = "all",
    from_at: dt.datetime | None = None,
    to_at: dt.datetime | None = None,
    task_id: int | None = None,
    attempt_id: int | None = None,
    job_id: int | None = None,
    job_attempt_no: int | None = None,
    stage: str | None = None,
    severity: Any = None,
    levels: Any = None,
    outcome: Any = None,
    actor_id: str | None = None,
    user_id: int | None = None,
    source: Any = None,
    sources: Any = None,
    error_code: str | None = None,
    trace_id: str | None = None,
    request_id: str | None = None,
    operation_id: str | None = None,
    sandbox_id: int | None = None,
    deployment_run_id: int | None = None,
    check_run_id: int | None = None,
    endpoint_id: int | None = None,
    node_id: int | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
    action: str | None = None,
    event_type: str | None = None,
    q: str | None = None,
    only_failures: bool = False,
    scope_filter: str | None = None,
    project_scope_key: str | None = None,
    high_watermark_id: int | None = None,
    user: Any = None,
    role: str | None = None,
    apply_acl: bool = True,
    filters: dict[str, Any] | None = None,
) -> list[Any]:
    """统一 SQL 条件构造（events / summary / stream / export 共用，绝不另写第二套过滤）。"""
    merged: dict[str, Any] = {}
    if filters:
        merged.update({k: v for k, v in filters.items() if v is not None})
    local_map = {
        "category": category, "task_id": task_id, "attempt_id": attempt_id, "job_id": job_id,
        "job_attempt_no": job_attempt_no, "stage": stage, "severity": severity, "levels": levels,
        "outcome": outcome, "actor_id": actor_id, "user_id": user_id, "source": source,
        "sources": sources, "error_code": error_code, "trace_id": trace_id, "request_id": request_id,
        "operation_id": operation_id, "sandbox_id": sandbox_id, "deployment_run_id": deployment_run_id,
        "check_run_id": check_run_id, "endpoint_id": endpoint_id, "node_id": node_id,
        "object_type": object_type, "object_id": object_id, "action": action, "event_type": event_type,
        "q": q, "only_failures": only_failures, "scope_filter": scope_filter,
        "project_scope_key": project_scope_key,
    }
    for key, val in local_map.items():
        if val is not None and val != "" and val != "all":
            merged[key] = val
    effective_category = str(merged.get("category") or "all")
    if effective_category not in _CATEGORIES:
        raise ApiError("INVALID_REQUEST", f"非法日志类别 category={effective_category}", status_code=422)

    conds: list[Any] = []
    if is_system:
        sf = str(merged.get("scope_filter") or "system")
        if sf == "system":
            conds.extend([DiagnosticEvent.scope == "system", DiagnosticEvent.project_id.is_(None)])
        elif sf == "legacy":
            conds.append(DiagnosticEvent.scope == "legacy")
        elif sf == "orphan":
            # 源表 AuditLog 因项目删除 FK SET NULL 后 project_id 变 NULL 但 scope 不变；
            # 投影 audit_id 为软引用（project_id 保留原数值快照），通过 audit_id 子查询与 scope 双口径识别
            orphan_audit_ids = select(AuditLog.id).where(AuditLog.scope == "project", AuditLog.project_id.is_(None))
            conds.append(or_(
                DiagnosticEvent.audit_id.in_(orphan_audit_ids),
                and_(DiagnosticEvent.scope == "project", DiagnosticEvent.project_id.is_(None)),
                DiagnosticEvent.scope == "legacy_project",
            ))
        elif sf == "all":
            conds.append(DiagnosticEvent.scope.in_(("system", "legacy", "legacy_project")))
        else:
            raise ApiError("INVALID_REQUEST", f"非法系统查询 scope={sf}", status_code=422)
    elif project_id is not None:
        conds.extend([DiagnosticEvent.project_id == project_id, DiagnosticEvent.scope == "project"])

    if effective_category != "all":
        conds.append(DiagnosticEvent.category == effective_category)

    # 无 audit.read 角色的行级权限裁剪
    if apply_acl and not is_system and role is not None and role not in {"engineer", "admin"}:
        if role == "viewer":
            conds.append(DiagnosticEvent.category == "timeline")
            for prefix in ("auth.", "security."):
                conds.append(DiagnosticEvent.event_type.not_like(f"{prefix}%"))
        elif role == "delivery":
            uid = getattr(user, "id", None) if user is not None else None
            uname = getattr(user, "username", None) if user is not None else None
            subset = _delivery_audit_conditions(uid, uname)
            if effective_category == "audit":
                conds.extend(subset)
            elif effective_category == "all":
                conds.append(or_(DiagnosticEvent.category != "audit", and_(*subset)))

    if from_at is not None:
        conds.append(DiagnosticEvent.occurred_at >= from_at)
    if to_at is not None:
        conds.append(DiagnosticEvent.occurred_at < to_at)
    if high_watermark_id is not None:
        conds.append(DiagnosticEvent.id <= int(high_watermark_id))

    for col_name in (
        "task_id", "attempt_id", "job_id", "job_attempt_no", "sandbox_id",
        "deployment_run_id", "check_run_id", "endpoint_id", "node_id",
    ):
        val = merged.get(col_name)
        if val is not None:
            conds.append(getattr(DiagnosticEvent, col_name) == int(val))

    sevs = [s.upper() for s in (_split_csv(merged.get("severity")) + _split_csv(merged.get("levels")))]
    if sevs:
        invalid = [s for s in sevs if s not in _SEVERITIES]
        if invalid:
            raise ApiError("INVALID_REQUEST", f"非法 severity: {invalid[0]}", status_code=422)
        conds.append(DiagnosticEvent.severity.in_(list(dict.fromkeys(sevs))))
    outs = [o.upper() for o in _split_csv(merged.get("outcome"))]
    if outs:
        invalid = [o for o in outs if o not in _OUTCOMES]
        if invalid:
            raise ApiError("INVALID_REQUEST", f"非法 outcome: {invalid[0]}", status_code=422)
        conds.append(DiagnosticEvent.outcome.in_(list(dict.fromkeys(outs))))

    srcs = _split_csv(merged.get("sources")) + _split_csv(merged.get("source"))
    if srcs:
        conds.append(DiagnosticEvent.source.in_(list(dict.fromkeys(srcs))))

    for field in ("stage", "error_code", "trace_id", "request_id", "operation_id", "object_type", "object_id"):
        val = merged.get(field)
        if val is not None and str(val) != "":
            conds.append(getattr(DiagnosticEvent, field) == str(val)[:96])

    if merged.get("action"):
        act = str(merged["action"])[:96]
        conds.append(or_(DiagnosticEvent.event_type == act, DiagnosticEvent.action == act))
    if merged.get("event_type"):
        ets = _split_csv(merged.get("event_type"))
        conds.append(DiagnosticEvent.event_type.in_(ets) if len(ets) > 1 else DiagnosticEvent.event_type == ets[0])

    if merged.get("actor_id") is not None and str(merged.get("actor_id")) != "":
        aid = str(merged["actor_id"])[:64]
        if aid.isdigit():
            conds.append(or_(DiagnosticEvent.actor_id == aid, DiagnosticEvent.initiator_user_id == int(aid)))
        else:
            conds.append(DiagnosticEvent.actor_id == aid)
    if merged.get("user_id") is not None:
        uid = int(merged["user_id"])
        conds.append(or_(DiagnosticEvent.actor_id == str(uid), DiagnosticEvent.initiator_user_id == uid))

    if merged.get("project_scope_key"):
        conds.append(DiagnosticEvent.project_scope_key == str(merged["project_scope_key"])[:96])

    if merged.get("only_failures") in (True, "true", "True", 1, "1"):
        conds.append(or_(
            DiagnosticEvent.outcome.in_(("FAILED", "DENIED", "BLOCKED")),
            DiagnosticEvent.severity.in_(("ERROR", "CRITICAL")),
        ))

    kw = clean_keyword(merged.get("q"))
    if kw:
        pattern = f"%{_like_escape(kw)}%"
        conds.append(or_(
            DiagnosticEvent.message.ilike(pattern, escape="\\"),
            DiagnosticEvent.event_type.ilike(pattern, escape="\\"),
            DiagnosticEvent.error_code.ilike(pattern, escape="\\"),
        ))
    return conds


# ---------------------------------------------------------------------------
# 游标（base64url JSON {t, id, h}）
# ---------------------------------------------------------------------------
def encode_cursor(occurred_at: dt.datetime, event_id: str, high_watermark_id: int | None) -> str:
    payload = {"t": iso_utc(occurred_at), "id": str(event_id), "h": int(high_watermark_id or 0)}
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[dt.datetime, str, int | None]:
    try:
        raw = str(cursor).strip()
        if not raw or len(raw) > 512:
            raise ValueError("bad length")
        padded = raw + "=" * (-len(raw) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        data = json.loads(decoded)
        if not isinstance(data, dict):
            raise ValueError("not object")
        t_str = data.get("t")
        last_id = data.get("id")
        if not isinstance(t_str, str) or not isinstance(last_id, str) or not last_id or len(last_id) > 64:
            raise ValueError("bad keys")
        dt_t = dt.datetime.fromisoformat(t_str.replace("Z", "+00:00"))
        t_utc = as_utc(dt_t)
        h_val = data.get("h")
        if h_val is not None:
            if isinstance(h_val, bool) or not isinstance(h_val, int) or h_val < 0:
                raise ValueError("bad h")
        return t_utc, last_id, h_val
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ApiError("INVALID_CURSOR", "分页游标无效或已损坏", status_code=422) from exc


def serialize_event(row: DiagnosticEvent, *, role: str | None = None, is_system: bool = False) -> dict[str, Any]:
    has_audit_read = is_system or role in {"engineer", "admin"}
    secret = get_settings().jwt_secret
    d = event_to_dict(row)
    attrs = redact_value(row.attributes or {}, pseudonymize_ips=not has_audit_read, ip_secret=secret)
    if not isinstance(attrs, dict):
        attrs = {}
    if not has_audit_read:
        for key in ("ip", "user_agent", "client_ip", "remote_ip"):
            attrs.pop(key, None)
        spec = normalize_event_spec(row.event_type)
        if spec["category"] == "audit" and row.event_type.startswith(_DELIVERY_DENIED_AUDIT_PREFIXES):
            attrs.pop("detail", None)
    if role == "viewer":
        attrs.pop("exception", None)
    d["attributes"] = attrs
    d["message"] = redact_text(
        row.message or "", pseudonymize_ips=not has_audit_read, ip_secret=secret, max_length=2000,
    )
    d["title"] = title_for(row.event_type)
    d["domain"] = normalize_event_spec(row.event_type)["domain"]
    d["audit_id"] = row.audit_id
    d["job_event_id"] = row.job_event_id
    d["project_scope_key"] = row.project_scope_key or ""
    return d


def _enforce_read_acl(session: Session, user: Any, project_id: int | None, is_system: bool) -> str | None:
    if is_system:
        ensure_system_capability(user, "diagnostic.read_system")
        return "admin"
    ensure_project_capability(session, user, project_id, "diagnostic.read")
    return project_role(session, user, project_id)


def query_events(
    session: Session,
    user: Any,
    *,
    project_id: int | None = None,
    is_system: bool = False,
    limit: int = 50,
    cursor: str | None = None,
    max_window_days: int = 30,
    **params: Any,
) -> dict[str, Any]:
    role = _enforce_read_acl(session, user, project_id, is_system)
    category = str(params.get("category") or "all")
    check_category_acl(role, category, project_id=project_id, user=user)

    limit = max(1, min(200, int(limit or 50)))
    cursor_t: dt.datetime | None = None
    cursor_last_id: str | None = None
    cursor_hw: int | None = None
    if cursor:
        cursor_t, cursor_last_id, cursor_hw = decode_cursor(cursor)

    scope_filter = params.get("scope_filter") or params.get("scope_param")
    if scope_filter and scope_filter != "system" and is_system and user.role != "admin":
        ensure_system_capability(user, "audit.read_system")

    from_at, to_at, win_info = resolve_window(
        params.get("from_at", params.get("from")),
        params.get("to_at", params.get("to")),
        task_id=params.get("task_id"),
        attempt_id=params.get("attempt_id"),
        q=params.get("q"),
        max_days=max_window_days,
    )

    if cursor_hw is not None:
        hw = cursor_hw
    else:
        hw = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)

    common = dict(params)
    for reserved in ("category", "from", "to", "from_at", "to_at", "limit", "cursor", "scope", "scope_param", "scope_filter"):
        common.pop(reserved, None)

    base_conds = build_event_filters(
        project_id=project_id, is_system=is_system, category=category,
        from_at=from_at, to_at=to_at, high_watermark_id=hw,
        user=user, role=role, apply_acl=True,
        scope_filter=scope_filter, **common,
    )
    conds = list(base_conds)
    if cursor_t is not None and cursor_last_id is not None:
        conds.append(or_(
            DiagnosticEvent.occurred_at < cursor_t,
            and_(DiagnosticEvent.occurred_at == cursor_t, DiagnosticEvent.event_id < cursor_last_id),
        ))

    rows = list(session.scalars(
        select(DiagnosticEvent)
        .where(*conds)
        .order_by(DiagnosticEvent.occurred_at.desc(), DiagnosticEvent.event_id.desc())
        .limit(limit + 1)
    ).all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = encode_cursor(page_rows[-1].occurred_at, page_rows[-1].event_id, hw) if (has_more and page_rows) else None

    # 来源覆盖统计（同权限同过滤基础条件、高水位内；有界 group by source）
    src_rows = session.execute(
        select(DiagnosticEvent.source, func.count(DiagnosticEvent.id))
        .where(*base_conds)
        .group_by(DiagnosticEvent.source)
        .order_by(func.count(DiagnosticEvent.id).desc())
        .limit(32)
    ).all()
    sources_map = {str(src or "unknown"): int(cnt) for src, cnt in src_rows}

    return {
        "items": [serialize_event(r, role=role, is_system=is_system) for r in page_rows],
        "next_cursor": next_cursor,
        "count": len(page_rows),
        "coverage": {
            "sources": sources_map,
            "available_sources": sorted(sources_map.keys()),
            "missing": [],
            "sampled": False,
            "timezone": "UTC",
            "from": iso_utc(from_at),
            "to": iso_utc(to_at),
            "high_watermark": hw,
            "high_watermark_id": hw,
            "window_default": win_info["window_default"],
            "assumed_utc": win_info["assumed_utc"],
            "scope": "system" if is_system else "project",
            "snapshot_consistent": True,
        },
    }


def get_event_detail(
    session: Session,
    user: Any,
    *,
    project_id: int | None = None,
    event_id: str,
    is_system: bool = False,
    scope_filter: str | None = None,
) -> dict[str, Any]:
    role = _enforce_read_acl(session, user, project_id, is_system)
    row = session.scalar(select(DiagnosticEvent).where(DiagnosticEvent.event_id == str(event_id)[:64]))
    if row is None:
        raise ApiError("NOT_FOUND", "诊断事件不存在", status_code=404)

    visible = False
    if is_system:
        scope_conds = build_event_filters(
            is_system=True, category="all", scope_filter=scope_filter or "system", apply_acl=False,
        )
        visible = session.scalar(select(DiagnosticEvent.id).where(DiagnosticEvent.id == row.id, *scope_conds)) is not None
    else:
        if row.project_id == project_id and row.scope == "project":
            acl_conds = build_event_filters(
                project_id=project_id, category="all", user=user, role=role, apply_acl=True,
            )
            visible = session.scalar(
                select(DiagnosticEvent.id).where(DiagnosticEvent.id == row.id, *acl_conds)
            ) is not None

    if not visible:
        cross = (not is_system and row.project_id != project_id) or (is_system and row.scope == "project")
        record_audit_independent(
            action="diagnostic.access_denied",
            user=user,
            project_id=None,
            scope="system",
            object_type="diagnostic_event",
            object_id=str(event_id)[:64],
            detail={
                "requested_project_id": project_id,
                "reason": "cross_project_or_acl_subset" if cross else "acl_subset",
                "cross_project": bool(cross),
            },
            outcome="DENIED",
            severity="WARNING",
            error_code="ACCESS_DENIED",
        )
        raise ApiError("NOT_FOUND", "诊断事件不存在", status_code=404)

    check_category_acl(role, row.category, project_id=project_id, user=user)
    data = serialize_event(row, role=role, is_system=is_system)
    data["related"] = {
        "trace_filter": {"trace_id": row.trace_id} if row.trace_id else None,
        "task_filter": {"task_id": row.task_id} if row.task_id else None,
        "attempt_filter": {"attempt_id": row.attempt_id} if row.attempt_id else None,
        "job_filter": {"job_id": row.job_id} if row.job_id else None,
    }
    return data


# ---------------------------------------------------------------------------
# 聚合 summary（与列表共用 build_event_filters）
# ---------------------------------------------------------------------------
def _choose_bucket_seconds(span_seconds: float) -> int:
    for b in (60, 300, 3600):
        if span_seconds / b <= 200:
            return b
    for b in (7200, 21600, 43200, 86400):
        if span_seconds / b <= 200:
            return b
    return max(86400, int((span_seconds / 200) // 60 + 1) * 60)


def query_summary(
    session: Session,
    user: Any,
    *,
    project_id: int | None = None,
    is_system: bool = False,
    **params: Any,
) -> dict[str, Any]:
    role = _enforce_read_acl(session, user, project_id, is_system)
    category = str(params.get("category") or "all")
    check_category_acl(role, category, project_id=project_id, user=user)

    from_at, to_at, win_info = resolve_window(
        params.get("from_at", params.get("from")),
        params.get("to_at", params.get("to")),
        task_id=params.get("task_id"),
        attempt_id=params.get("attempt_id"),
        q=params.get("q"),
        max_days=30,
    )
    hw = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)
    common = dict(params)
    for reserved in ("category", "from", "to", "from_at", "to_at", "limit", "cursor", "scope", "scope_param", "scope_filter"):
        common.pop(reserved, None)
    conds = build_event_filters(
        project_id=project_id, is_system=is_system, category=category,
        from_at=from_at, to_at=to_at, high_watermark_id=hw,
        user=user, role=role, apply_acl=True,
        scope_filter=params.get("scope_filter") or params.get("scope_param"), **common,
    )

    def count_where(extra: list[Any] | None = None) -> int:
        return int(session.scalar(select(func.count(DiagnosticEvent.id)).where(*conds, *(extra or []))) or 0)

    total = count_where()

    def grouped(col, *, top: int | None = None, extra: list[Any] | None = None, non_empty: bool = False):
        stmt = select(col, func.count(DiagnosticEvent.id)).where(*conds, *(extra or []))
        if non_empty:
            stmt = stmt.where(col != "")
        stmt = stmt.group_by(col).order_by(func.count(DiagnosticEvent.id).desc())
        if top:
            stmt = stmt.limit(top)
        return session.execute(stmt).all()

    by_severity = {str(k): int(v) for k, v in grouped(DiagnosticEvent.severity) if k}
    by_outcome = {str(k): int(v) for k, v in grouped(DiagnosticEvent.outcome) if k}
    by_category = {str(k): int(v) for k, v in grouped(DiagnosticEvent.category) if k}
    by_source = {str(k or "unknown"): int(v) for k, v in grouped(DiagnosticEvent.source)}
    by_stage = [{"stage": str(k), "count": int(v)} for k, v in grouped(DiagnosticEvent.stage, top=20, non_empty=True)]
    by_node = [{"node_id": int(k), "count": int(v)} for k, v in grouped(DiagnosticEvent.node_id, top=20) if k is not None]

    top_error_codes = [
        {"error_code": str(k), "count": int(v)}
        for k, v in grouped(DiagnosticEvent.error_code, top=10, extra=[DiagnosticEvent.error_code != ""], non_empty=True)
    ]
    failed_stages = [
        {"stage": str(k), "count": int(v), "failed_count": int(v)}
        for k, v in grouped(
            DiagnosticEvent.stage, top=10,
            extra=[DiagnosticEvent.outcome.in_(("FAILED", "BLOCKED"))], non_empty=True,
        )
    ]

    # 时间桶（SQL epoch floor 聚合 + 连续补零桶，≤200 桶）
    eff_from, eff_to = from_at, to_at
    if eff_from is None or eff_to is None:
        min_max = session.execute(select(func.min(DiagnosticEvent.occurred_at), func.max(DiagnosticEvent.occurred_at)).where(*conds)).first()
        min_occ = min_max[0] if min_max else None
        max_occ = min_max[1] if min_max else None
        eff_from = as_utc(min_occ) if min_occ is not None else (utcnow() - dt.timedelta(hours=24))
        eff_to = as_utc(max_occ) + dt.timedelta(seconds=1) if max_occ is not None else utcnow()
        if eff_to <= eff_from:
            eff_to = eff_from + dt.timedelta(minutes=1)
    span_seconds = max(60.0, (eff_to - eff_from).total_seconds())
    bucket_seconds = _choose_bucket_seconds(span_seconds)

    bucket_expr = func.floor(func.extract("epoch", DiagnosticEvent.occurred_at) / bucket_seconds) * bucket_seconds
    error_filter = or_(
        DiagnosticEvent.outcome.in_(("FAILED", "DENIED", "BLOCKED")),
        DiagnosticEvent.severity.in_(("ERROR", "CRITICAL")),
    )
    b_rows = session.execute(
        select(
            bucket_expr,
            func.count(DiagnosticEvent.id),
            func.count(DiagnosticEvent.id).filter(error_filter),
        )
        .where(*conds)
        .group_by(bucket_expr)
    ).all()
    b_map = {int(float(r[0])): (int(r[1]), int(r[2])) for r in b_rows}
    start_b = int(eff_from.timestamp() // bucket_seconds) * bucket_seconds
    end_b = int((eff_to.timestamp() - 1e-6) // bucket_seconds) * bucket_seconds
    buckets: list[dict[str, Any]] = []
    cur_b = start_b
    while cur_b <= end_b and len(buckets) < 200:
        cnt, ecnt = b_map.get(cur_b, (0, 0))
        buckets.append({
            "t": iso_utc(dt.datetime.fromtimestamp(cur_b, tz=dt.timezone.utc)),
            "count": cnt,
            "error_count": ecnt,
        })
        cur_b += bucket_seconds

    # 任务与尝试终态统计（分母来自业务终态表而非事件条数）
    distinct_tasks = int(session.scalar(select(func.count(func.distinct(DiagnosticEvent.task_id))).where(*conds, DiagnosticEvent.task_id.is_not(None))) or 0)
    distinct_attempts = int(session.scalar(select(func.count(func.distinct(DiagnosticEvent.attempt_id))).where(*conds, DiagnosticEvent.attempt_id.is_not(None))) or 0)
    attempt_state_rows = session.execute(
        select(ValidationAttempt.aggregate_state, func.count(func.distinct(ValidationAttempt.id)))
        .join(ValidationTask, ValidationTask.id == ValidationAttempt.task_id)
        .where(
            ValidationAttempt.id.in_(select(DiagnosticEvent.attempt_id).where(*conds, DiagnosticEvent.attempt_id.is_not(None))),
            *([ValidationTask.project_id == project_id] if (project_id is not None and not is_system) else []),
        )
        .group_by(ValidationAttempt.aggregate_state)
    ).all()
    attempt_states = {str(k): int(v) for k, v in attempt_state_rows}
    succeeded_attempts = attempt_states.get("SUCCEEDED", 0)
    failed_attempts = sum(attempt_states.get(s, 0) for s in ("FAILED", "BLOCKED"))
    running_attempts = sum(attempt_states.get(s, 0) for s in ("RUNNING", "PENDING", "QUEUED", "PREPARING", "DEPLOYING", "WAITING_MANUAL"))

    duration_row = session.execute(
        select(
            func.count(DiagnosticEvent.duration_ms),
            func.min(DiagnosticEvent.duration_ms),
            func.avg(DiagnosticEvent.duration_ms),
            func.max(DiagnosticEvent.duration_ms),
        ).where(*conds, DiagnosticEvent.duration_ms.is_not(None))
    ).one()
    dur_count = int(duration_row[0] or 0)
    duration_stats: dict[str, Any] = {
        "count": dur_count,
        "min": int(duration_row[1]) if dur_count and duration_row[1] is not None else None,
        "avg": round(float(duration_row[2]), 2) if dur_count and duration_row[2] is not None else None,
        "max": int(duration_row[3]) if dur_count and duration_row[3] is not None else None,
        "p50": None,
        "p95": None,
    }
    if dur_count and session.get_bind().dialect.name == "postgresql":
        p_row = session.execute(
            select(
                func.percentile_cont(0.5).within_group(DiagnosticEvent.duration_ms),
                func.percentile_cont(0.95).within_group(DiagnosticEvent.duration_ms),
            ).where(*conds, DiagnosticEvent.duration_ms.is_not(None))
        ).one()
        duration_stats["p50"] = round(float(p_row[0]), 2) if p_row[0] is not None else None
        duration_stats["p95"] = round(float(p_row[1]), 2) if p_row[1] is not None else None

    coverage = {
        "sources": by_source,
        "available_sources": sorted(by_source.keys()),
        "missing": [],
        "sampled": False,
        "timezone": "UTC",
        "from": iso_utc(from_at),
        "to": iso_utc(to_at),
        "high_watermark": hw,
        "high_watermark_id": hw,
        "window_default": win_info["window_default"],
        "assumed_utc": win_info["assumed_utc"],
        "scope": "system" if is_system else "project",
    }
    return {
        "window": {
            "from": iso_utc(from_at), "to": iso_utc(to_at), "timezone": "UTC",
            "bucket_seconds": bucket_seconds, "default_applied": win_info["default_applied"],
            "window_default": win_info["window_default"],
        },
        "total_events": total,
        "event_count": total,
        "denominators": {
            "events": total,
            "event_count": total,
            "distinct_task_ids": distinct_tasks,
            "distinct_attempt_ids": distinct_attempts,
            "note": "事件计数不等于任务失败率；任务结果分母来自任务/尝试终态统计",
        },
        "by_severity": by_severity,
        "by_outcome": by_outcome,
        "by_category": by_category,
        "by_source": by_source,
        "by_stage": by_stage,
        "by_node": by_node,
        "top_error_codes": top_error_codes,
        "failed_stages": failed_stages,
        "buckets": buckets,
        "bucket_seconds": bucket_seconds,
        "task_outcomes": {
            "distinct_task_ids": distinct_tasks,
            "distinct_attempt_ids": distinct_attempts,
            "attempt_states": attempt_states,
            "attempt_results": {
                "succeeded_attempts": succeeded_attempts,
                "failed_attempts": failed_attempts,
                "running_attempts": running_attempts,
                "total_attempts": sum(attempt_states.values()),
            },
            "denominator_note": "attempt_results 统计窗口内关联尝试的当前 aggregate_state，非事件条数",
        },
        "duration_ms": duration_stats,
        "sampled": False,
        "truncated": False,
        "coverage": coverage,
    }


# ---------------------------------------------------------------------------
# SSE 增量拉取（同步批次函数，由 async 路由用 threadpool 调用）
# ---------------------------------------------------------------------------
def _user_can_stream(session: Session, user_id: int, project_id: int | None, is_system: bool) -> tuple[bool, Any, str | None]:
    from app.models import Project, User

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return False, None, None
    if is_system:
        return (user.role == "admin"), user, ("admin" if user.role == "admin" else None)
    role = project_role(session, user, project_id) if project_id is not None else None
    if role is None or "diagnostic.read" not in PROJECT_CAPABILITIES.get(role, frozenset()):
        return False, user, role
    project = session.get(Project, project_id)
    if project is None or project.archived:
        return False, user, role
    return True, user, role


def stream_initial_batch(
    user_id: int,
    project_id: int | None,
    is_system: bool,
    params: dict[str, Any],
) -> dict[str, Any]:
    with SessionLocal() as session:
        ok, user, role = _user_can_stream(session, user_id, project_id, is_system)
        if not ok:
            return {"stop": True}
        category = str(params.get("category") or "all")
        try:
            check_category_acl(role, category, project_id=project_id, user=user)
            hw = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0))) or 0)
            limit = max(1, min(100, int(params.get("limit") or 50)))
            common = {k: v for k, v in params.items() if k not in {"category", "cursor", "limit", "max_ticks", "from", "to", "from_at", "to_at", "scope", "scope_filter", "scope_param"}}
            conds = build_event_filters(
                project_id=project_id, is_system=is_system, category=category,
                high_watermark_id=hw, user=user, role=role, apply_acl=True, **common,
            )
            rows = list(session.scalars(
                select(DiagnosticEvent).where(*conds)
                .order_by(DiagnosticEvent.id.desc()).limit(limit)
            ).all())
            # live tail 起点：以 h0 内最新 observed_at/id 为基线（包含已拉取的初始批）
            latest_obs = session.execute(
                select(func.max(DiagnosticEvent.observed_at)).where(DiagnosticEvent.id <= hw)
            ).scalar()
            rows_desc = sorted(rows, key=lambda r: (r.observed_at, r.id), reverse=True)
            last_obs = rows_desc[0].observed_at if rows_desc else latest_obs
            last_id = max((r.id for r in rows if r.observed_at == last_obs), default=None)
            if last_id is None and rows_desc:
                last_obs = rows_desc[0].observed_at
                last_id = rows_desc[0].id
            if last_id is None:
                last_id = int(session.scalar(select(func.coalesce(func.max(DiagnosticEvent.id), 0)).where(DiagnosticEvent.id <= hw)) or 0)
            return {
                "stop": False,
                "items": [serialize_event(r, role=role, is_system=is_system) for r in rows],
                "last_observed_at": iso_utc(last_obs),
                "last_id": int(last_id or 0),
                "sent_event_ids": [r.event_id for r in rows],
            }
        except ApiError as exc:
            return {"stop": True, "error_code": exc.error_code}


def stream_poll_batch(
    user_id: int,
    project_id: int | None,
    is_system: bool,
    params: dict[str, Any],
    *,
    last_observed_at: str | None,
    last_id: int,
    sent_event_ids: list[str],
    h0: int,
) -> dict[str, Any]:
    with SessionLocal() as session:
        ok, user, role = _user_can_stream(session, user_id, project_id, is_system)
        if not ok:
            return {"stop": True}
        try:
            last_obs_dt = dt.datetime.fromisoformat(last_observed_at.replace("Z", "+00:00")) if last_observed_at else None
        except ValueError:
            last_obs_dt = None
        category = str(params.get("category") or "all")
        try:
            check_category_acl(role, category, project_id=project_id, user=user)
            common = {k: v for k, v in params.items() if k not in {"category", "cursor", "limit", "max_ticks", "from", "to", "from_at", "to_at", "scope", "scope_filter", "scope_param"}}
            conds = build_event_filters(
                project_id=project_id, is_system=is_system, category=category,
                user=user, role=role, apply_acl=True, **common,
            )
            if last_obs_dt is not None:
                # observed_at + id 增量游标，5 秒重叠容忍跨进程时钟/提交抖动，并用 event_id 去重
                conds.append(or_(
                    DiagnosticEvent.observed_at > last_obs_dt,
                    and_(
                        DiagnosticEvent.observed_at >= last_obs_dt - dt.timedelta(seconds=5),
                        DiagnosticEvent.id > last_id,
                    ),
                ))
            else:
                conds.append(DiagnosticEvent.id > max(last_id, h0))
            rows = list(session.scalars(
                select(DiagnosticEvent).where(*conds)
                .order_by(DiagnosticEvent.observed_at.asc(), DiagnosticEvent.id.asc()).limit(200)
            ).all())
            seen = set(sent_event_ids)
            fresh = [r for r in rows if r.event_id not in seen]
            new_last_obs = last_obs_dt
            new_last_id = last_id
            if rows:
                max_pair = max((r.observed_at, r.id) for r in rows)
                new_last_obs, new_last_id = max_pair
            new_sent = (sent_event_ids + [r.event_id for r in rows])[-500:]
            return {
                "stop": False,
                "items": [serialize_event(r, role=role, is_system=is_system) for r in fresh],
                "last_observed_at": iso_utc(new_last_obs) if new_last_obs else None,
                "last_id": int(new_last_id or 0),
                "sent_event_ids": new_sent,
            }
        except ApiError as exc:
            return {"stop": True, "error_code": exc.error_code}


def legacy_audit_logs(
    session: Session,
    *,
    project_id: int,
    action: str | None = None,
    page: int = 1,
    page_size: int = 50,
    task_id: int | None = None,
    attempt_id: int | None = None,
    outcome: str | None = None,
) -> dict[str, Any]:
    """兼容 `GET /projects/{id}/audit-logs` 的轻量分页（严格 project_id，不含 NULL/系统审计）。"""
    page = max(1, int(page or 1))
    page_size = max(1, min(200, int(page_size or 50)))
    conds = [AuditLog.project_id == project_id]
    if action:
        conds.append(AuditLog.action == action)
    if task_id is not None:
        conds.append(AuditLog.task_id == task_id)
    if attempt_id is not None:
        conds.append(AuditLog.attempt_id == attempt_id)
    if outcome:
        conds.append(AuditLog.outcome == outcome)
    total = int(session.scalar(select(func.count(AuditLog.id)).where(*conds)) or 0)
    rows = session.scalars(
        select(AuditLog).where(*conds).order_by(AuditLog.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    items = []
    for r in rows:
        detail = redact_value(r.detail or {})
        items.append({
            "id": r.id,
            "username": r.username,
            "action": r.action,
            "object_type": r.object_type,
            "object_id": r.object_id,
            "detail": detail if isinstance(detail, dict) else {"value": detail},
            "created_at": iso_utc(r.created_at),
            "user_id": r.user_id,
            "outcome": r.outcome or "SUCCEEDED",
            "severity": r.severity or "INFO",
            "error_code": r.error_code or "",
            "task_id": r.task_id,
            "attempt_id": r.attempt_id,
            "job_id": r.job_id,
            "stage": r.stage or "",
            "request_id": r.request_id or "",
            "trace_id": r.trace_id or "",
            "scope": r.scope or "project",
            "integrity_status": r.integrity_status or "VERIFIED",
            "event_id": r.event_id,
        })
    return {"items": items, "total": total, "page": page, "page_size": page_size}


# ---------------------------------------------------------------------------
# 任务诊断聚合视图（G15 后端数据基础）
# ---------------------------------------------------------------------------
def task_diagnostics(
    session: Session,
    user: Any,
    *,
    project_id: int,
    task_id: int,
    attempt_id: int | None = None,
) -> dict[str, Any]:
    ensure_project_capability(session, user, project_id, "diagnostic.read")
    role = project_role(session, user, project_id)
    task = session.get(ValidationTask, task_id)
    if task is None or task.project_id != project_id:
        raise ApiError("NOT_FOUND", "验证任务不存在", status_code=404)

    attempts = list(session.scalars(
        select(ValidationAttempt).where(ValidationAttempt.task_id == task_id).order_by(ValidationAttempt.revision.desc(), ValidationAttempt.id.desc())
    ).all())
    selected: ValidationAttempt | None = None
    if attempt_id is not None:
        selected = next((a for a in attempts if a.id == attempt_id), None)
        if selected is None:
            raise ApiError("NOT_FOUND", "该尝试不属于此任务", status_code=404)
    elif attempts:
        selected = next((a for a in attempts if a.revision == task.revision), attempts[0])

    attempt_ids = [a.id for a in attempts]
    run_ids = sorted({a.deployment_run_id for a in attempts if a.deployment_run_id})
    job_ids = sorted({
        jid for a in attempts for jid in (a.sandbox_job_id, a.deployment_job_id) if jid
    } | {
        int(j) for j in session.scalars(
            select(StageOperation.job_id).where(StageOperation.attempt_id.in_(attempt_ids or [-1]), StageOperation.job_id.is_not(None))
        ).all() if j
    })

    log_conds = [LogFile.project_id == project_id]
    rels = []
    if attempt_ids:
        rels.append(LogFile.attempt_id.in_(attempt_ids))
    rels.append(LogFile.task_id == task_id)
    if run_ids:
        rels.append(LogFile.deployment_run_id.in_(run_ids))
    if job_ids:
        rels.append(LogFile.job_id.in_(job_ids))
    log_rows = list(session.scalars(
        select(LogFile).where(*log_conds, or_(*rels)).order_by(LogFile.id.desc()).limit(200)
    ).all()) if role != "viewer" else []

    stages = []
    if selected is not None:
        st_rows = list(session.scalars(select(StageOperation).where(StageOperation.attempt_id == selected.id)).all())
        st_map = {s.stage: s for s in st_rows}
        ordered = [st_map[s] for s in STAGE_ORDER if s in st_map] + [s for s in st_rows if s.stage not in STAGE_ORDER]
        for s in ordered:
            dur_ms = None
            if s.started_at and s.finished_at:
                dur_ms = max(0, int((as_utc(s.finished_at) - as_utc(s.started_at)).total_seconds() * 1000))
            stages.append({
                "stage": s.stage, "state": s.state, "progress": s.progress, "revision": s.revision,
                "job_id": s.job_id, "counters": redact_value(s.counters or {}),
                "error": redact_value(s.error or {}), "recovery_hint": redact_text(s.recovery_hint or "", max_length=1000),
                "started_at": iso_utc(s.started_at), "finished_at": iso_utc(s.finished_at), "duration_ms": dur_ms,
            })

    events_resp = query_events(
        session, user, project_id=project_id, is_system=False,
        task_id=task_id, attempt_id=(selected.id if selected and attempt_id is not None else None),
        limit=50,
    )
    summary_resp = query_summary(
        session, user, project_id=project_id, is_system=False,
        task_id=task_id, **({"attempt_id": attempt_id} if attempt_id is not None else {}),
    )
    trace_ids = sorted({i["trace_id"] for i in events_resp["items"] if i.get("trace_id")})
    return {
        "task": {
            "id": task.id, "project_id": task.project_id, "title": redact_text(task.title, max_length=160),
            "mode": task.mode, "revision": task.revision, "draft_revision": task.draft_revision,
        },
        "selected_attempt_id": selected.id if selected else None,
        "attempts": [
            {
                "id": a.id, "revision": a.revision, "aggregate_state": a.aggregate_state,
                "current_stage": a.current_stage, "deployment_run_id": a.deployment_run_id,
                "sandbox_id": a.sandbox_id, "created_at": iso_utc(a.created_at),
            }
            for a in attempts
        ],
        "stages": stages,
        "timeline": events_resp["items"],
        "next_cursor": events_resp["next_cursor"],
        "trace_ids": trace_ids[:50],
        "logs": [
            {
                "id": lg.id, "name": lg.name, "kind": lg.kind, "source": lg.source,
                "size_bytes": lg.size_bytes, "sha256": lg.sha256, "state": lg.state,
                "created_at": iso_utc(lg.created_at), "deployment_run_id": lg.deployment_run_id,
                "attempt_id": lg.attempt_id, "task_id": lg.task_id,
            }
            for lg in log_rows
        ],
        "summary": summary_resp,
        "source_coverage": {
            **events_resp["coverage"],
            "logs_visible": role != "viewer",
            "logs_returned": len(log_rows),
            "step_logs_truncated_in_list": len(log_rows) >= 200,
        },
    }


# ---------------------------------------------------------------------------
# 投影重建（ADR-0003：从存活的 audit_logs 与 job_events 幂等补齐 diagnostic_events）
# ---------------------------------------------------------------------------
def rebuild_projection(
    session: Session | None = None,
    *,
    from_id: int | None = None,
    to_id: int | None = None,
    batch_size: int = 1000,
) -> dict[str, int]:
    batch_size = max(1, min(5000, int(batch_size or 1000)))
    own = session is None
    sess = session or SessionLocal()
    stats = {"audit_scanned": 0, "audit_inserted": 0, "job_event_scanned": 0, "job_event_inserted": 0}
    ns = uuid.UUID("7f6b0f50-4d3f-5b3a-9c62-8a10c0ffee01")
    try:
        last_audit_id = 0
        while True:
            conds = [AuditLog.id > last_audit_id]
            if from_id is not None:
                conds.append(AuditLog.id >= from_id)
            if to_id is not None:
                conds.append(AuditLog.id <= to_id)
            rows = list(sess.scalars(select(AuditLog).where(*conds).order_by(AuditLog.id.asc()).limit(batch_size)).all())
            if not rows:
                break
            values = []
            for r in rows:
                eid = r.event_id or str(uuid.uuid5(ns, f"vvp-audit-{r.id}"))
                row_dict = _audit_projection(r, r.scope or ("project" if r.project_id else "system"))
                row_dict["event_id"] = eid
                values.append(row_dict)
            stats["audit_inserted"] += _insert_projection_rows(sess, values)
            stats["audit_scanned"] += len(rows)
            last_audit_id = rows[-1].id
            if own:
                sess.commit()
            if len(rows) < batch_size:
                break

        last_je_id = 0
        while True:
            conds = [JobEvent.id > last_je_id]
            if from_id is not None:
                conds.append(JobEvent.id >= from_id)
            if to_id is not None:
                conds.append(JobEvent.id <= to_id)
            rows = list(sess.execute(
                select(JobEvent, Job).join(Job, Job.id == JobEvent.job_id)
                .where(*conds).order_by(JobEvent.id.asc()).limit(batch_size)
            ).all())
            if not rows:
                break
            values = []
            for ev, job in rows:
                ctx = job.context or {}
                eid = ev.event_id or deterministic_event_id(f"job_event:{ev.id}")
                out = ev.outcome or "UNKNOWN"
                sev = ev.severity or "INFO"
                occurred = ev.occurred_at or ev.created_at or utcnow()
                values.append({
                    "event_id": eid,
                    "schema_version": "1.0",
                    "category": "timeline",
                    "origin": "job_event",
                    "source": "worker",
                    "source_seq": int(ev.seq or 0),
                    "occurred_at": as_utc(occurred),
                    "observed_at": utcnow(),
                    "project_id": job.project_id,
                    "project_scope_key": f"project:{job.project_id}",
                    "scope": "project",
                    "actor_type": "service",
                    "actor_id": "worker",
                    "initiator_user_id": job.created_by,
                    "username": "",
                    "task_id": ctx.get("task_id"),
                    "attempt_id": ctx.get("attempt_id"),
                    "job_id": job.id,
                    "job_attempt_no": ctx.get("job_attempt_no"),
                    "sandbox_id": ctx.get("sandbox_id"),
                    "deployment_run_id": ctx.get("deployment_run_id"),
                    "check_run_id": None,
                    "endpoint_id": None,
                    "node_id": None,
                    "trace_id": str(ctx.get("trace_id") or ""),
                    "request_id": str(ctx.get("request_id") or ""),
                    "span_id": "",
                    "operation_id": str(ctx.get("operation_id") or ""),
                    "stage": str(ctx.get("stage") or job.stage or "")[:48],
                    "event_type": str(ev.type or "job.event")[:96],
                    "action": "",
                    "severity": sev,
                    "outcome": out,
                    "error_code": ev.error_code or "",
                    "message": redact_text(ev.message or "", max_length=2000),
                    "duration_ms": None,
                    "object_type": "job",
                    "object_id": str(job.id),
                    "attributes": sanitize_attributes({"payload": redact_value(ev.payload or {}), "origin": "job_event"}),
                    "evidence_refs": [f"job:{job.id}"],
                    "redaction_version": REDACTION_VERSION,
                    "integrity_status": "VERIFIED",
                    "audit_id": None,
                    "job_event_id": ev.id,
                })
            stats["job_event_inserted"] += _insert_projection_rows(sess, values)
            stats["job_event_scanned"] += len(rows)
            last_je_id = rows[-1][0].id
            if own:
                sess.commit()
            if len(rows) < batch_size:
                break
        if own:
            sess.commit()
        return stats
    except Exception:
        if own:
            sess.rollback()
        raise
    finally:
        if own:
            sess.close()


def _insert_projection_rows(session: Session, values: list[dict[str, Any]]) -> int:
    if not values:
        return 0
    if session.get_bind().dialect.name == "postgresql":
        stmt = pg_insert(DiagnosticEvent).values(values).on_conflict_do_nothing(index_elements=["event_id"]).returning(DiagnosticEvent.id)
        return len(session.execute(stmt).all())
    eids = [v["event_id"] for v in values]
    existing = set(session.scalars(select(DiagnosticEvent.event_id).where(DiagnosticEvent.event_id.in_(eids))).all())
    fresh = [v for v in values if v["event_id"] not in existing]
    for v in fresh:
        session.add(DiagnosticEvent(**v))
    session.flush()
    return len(fresh)
