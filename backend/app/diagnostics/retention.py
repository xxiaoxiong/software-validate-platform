"""审计/诊断保留策略、配额、受控 GC 与系统自诊断（G11/G21/ADR-0004）。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import platform
import shutil
import time
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from app.audit import audit_writer, record_audit
from app.config import get_settings
from app.db import SessionLocal
from app.deps import ensure_system_capability
from app.errors import ApiError
from app.models import (
    AcceptanceSignoff, AuditLog, DeploymentRun, DiagnosticEvent, DiagnosticExport,
    ExecutionNode, LogFile, ResourceSetting, User, WorkerHeartbeat, utcnow,
)
from app.observability import index_metrics
from app.storage.local import storage

logger = logging.getLogger("app.diagnostics.retention")


def _defaults() -> dict[str, Any]:
    s = get_settings()
    return {
        "audit_days": int(s.audit_retention_days),
        "timeline_days": int(s.timeline_retention_days),
        "runtime_days": int(s.runtime_retention_days),
        "debug_days": int(s.debug_retention_days),
        "export_ttl_days": int(s.export_ttl_days),
        "export_max_bytes": int(s.export_max_bytes),
        "export_max_uncompressed_bytes": int(s.export_max_uncompressed_bytes),
        "export_max_records": 200000,
        "export_max_concurrent": int(s.export_max_concurrent),
        "export_project_daily_quota_bytes": int(s.export_project_daily_quota_bytes),
        "pseudonymize_ip": True,
        "audit_fail_closed": bool(s.audit_fail_closed),
        "export_warning_free_bytes": int(s.disk_alert_free_bytes),
        "include_requester_id": True,
    }


POLICY_DEFAULTS: dict[str, Any] = _defaults()

_POLICY_RULES: dict[str, tuple[str, int | None, int | None]] = {
    "audit_days": ("int", 30, 3650),
    "timeline_days": ("int", 7, 365),
    "runtime_days": ("int", 1, 90),
    "debug_days": ("int", 1, 30),
    "export_ttl_days": ("int", 1, 30),
    "export_max_bytes": ("int", 16 * 1024**2, 4 * 1024**3),
    "export_max_uncompressed_bytes": ("int", 16 * 1024**2, 4 * 1024**3),
    "export_max_records": ("int", 1000, 1000000),
    "export_max_concurrent": ("int", 1, 8),
    "export_project_daily_quota_bytes": ("int", 16 * 1024**2, 1024**4),
    "export_warning_free_bytes": ("int", 0, 10**15),
    "pseudonymize_ip": ("bool", None, None),
    "audit_fail_closed": ("bool", None, None),
    "include_requester_id": ("bool", None, None),
}

_ALIASES = {"export_project_daily_quota": "export_project_daily_quota_bytes"}


def load_policy(session: Session) -> dict[str, Any]:
    policy = _defaults()
    row = session.scalar(
        select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global")
    )
    if row is not None and isinstance(row.value, dict):
        for k, v in row.value.items():
            if k in policy:
                policy[k] = v
    return policy


def update_policy(session: Session, user: User, changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """校验并写入策略（不内部 commit，由 API 同事务提交），写 `retention.policy_change` 审计。"""
    if not isinstance(changes, dict):
        raise ApiError("INVALID_REQUEST", "策略变更必须是 JSON 对象", status_code=422)
    normalized: dict[str, Any] = {}
    for key, val in changes.items():
        canonical = _ALIASES.get(key, key)
        if canonical not in _POLICY_RULES:
            raise ApiError("INVALID_REQUEST", f"不支持的策略字段: {key}", status_code=422)
        kind, lo, hi = _POLICY_RULES[canonical]
        if kind == "bool":
            if not isinstance(val, bool):
                raise ApiError("INVALID_REQUEST", f"{canonical} 必须为布尔值", status_code=422)
        else:
            if isinstance(val, bool) or not isinstance(val, int):
                raise ApiError("INVALID_REQUEST", f"{canonical} 必须为整数", status_code=422)
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                raise ApiError("INVALID_REQUEST", f"{canonical} 必须在 {lo}..{hi} 范围内", status_code=422)
        normalized[canonical] = val

    previous = load_policy(session)
    current = {**previous, **normalized}
    row = session.scalar(
        select(ResourceSetting).where(ResourceSetting.scope == "audit_policy", ResourceSetting.name == "global")
    )
    if row is None:
        row = ResourceSetting(scope="audit_policy", name="global", value=current)
        session.add(row)
    else:
        row.value = current
    if normalized:
        record_audit(
            session,
            action="retention.policy_change",
            user=user,
            project_id=None,
            scope="system",
            object_type="resource_setting",
            object_id="audit_policy:global",
            detail={
                "previous": previous,
                "current": current,
                "effective": "next_gc_for_deletion_policy",
                "note": "缩短审计保留期不会立即追溯删除历史审计；需显式受控清理任务生效",
            },
        )
    session.flush()
    return current, previous


def _delete_export_file_safe(export: DiagnosticExport) -> tuple[bool, bool]:
    """返回 (deleted, unsafe_skipped)。仅删除受控 `diagnostics/exports/` 前缀对象键。"""
    rel = export.file_path or ""
    if not rel:
        return False, False
    if not rel.startswith("diagnostics/exports/") or ".." in rel.split("/"):
        logger.warning("retention.unsafe_export_path_skipped", extra={"export_id": export.id, "error_code": "UNSAFE_PATH"})
        return False, True
    try:
        storage.delete(rel)
        return True, False
    except OSError:
        return False, False


def expire_due_exports(session: Session, *, now: dt.datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    stale_queued_cutoff = now - dt.timedelta(hours=24)
    rows = list(session.scalars(
        select(DiagnosticExport)
        .where(
            DiagnosticExport.state.in_(("SUCCEEDED", "FAILED", "QUEUED")),
            or_(
                DiagnosticExport.expires_at <= now,
                (DiagnosticExport.state == "QUEUED") & (DiagnosticExport.created_at <= stale_queued_cutoff),
            ),
        )
        .limit(500)
    ).all())
    deleted_files = 0
    skipped_unsafe = 0
    for row in rows:
        deleted, unsafe = _delete_export_file_safe(row)
        if deleted:
            deleted_files += 1
        if unsafe:
            skipped_unsafe += 1
        row.state = "EXPIRED"
        if row.finished_at is None:
            row.finished_at = now
    if rows:
        record_audit(
            session,
            action="retention.exports_expired",
            user=None,
            project_id=None,
            scope="system",
            object_type="diagnostic_export",
            detail={"expired_count": len(rows), "deleted_files": deleted_files, "unsafe_paths_skipped": skipped_unsafe},
        )
    session.flush()
    return {"expired": len(rows), "files_deleted": deleted_files, "unsafe_paths_skipped": skipped_unsafe}


def run_retention_cycle(
    session: Session | None = None,
    *,
    triggered_by: User | None = None,
    triggered_by_id: int | None = None,
    job_id: int | None = None,
    cleanup_audit: bool = False,
    audit_before_days: int | None = None,
) -> dict[str, int | str | bool]:
    """执行一轮受控 GC。常规周期清理绝不自动物理删除 audit_logs（只统计 deferred）。"""
    own = session is None
    s = session or SessionLocal()
    now = utcnow()
    stats: dict[str, Any] = {
        "ran_at": now.isoformat().replace("+00:00", "Z"),
        "exports_expired": 0,
        "runtime_segments_expired": 0,
        "runtime_files_deleted": 0,
        "runtime_events_deleted": 0,
        "timeline_events_deleted": 0,
        "audit_expired_deferred": 0,
        "audit_rows_deleted": 0,
        "audit_projections_deleted": 0,
        "protected_skipped": 0,
        "low_disk_space": False,
        "cleanup_audit_performed": False,
    }
    try:
        policy = load_policy(s)
        exp = expire_due_exports(s, now=now)
        stats["exports_expired"] = exp["expired"]

        # 1. 过期封存运行段（绝不清理 ACTIVE 当前写入段，绝不清理 protected）
        rt_days = int(policy["runtime_days"])
        dbg_days = int(policy["debug_days"])
        seg_rows = list(s.scalars(
            select(LogFile).where(
                LogFile.kind == "runtime_segment",
                LogFile.protected.is_(False),
                LogFile.state == "AVAILABLE",
                LogFile.ended_at.is_not(None),
            ).limit(2000)
        ).all())
        seg_expired = 0
        seg_files_deleted = 0
        for seg in seg_rows:
            days = dbg_days if seg.retention_class == "debug" else rt_days
            cutoff = now - dt.timedelta(days=days)
            ended = seg.ended_at if seg.ended_at.tzinfo else seg.ended_at.replace(tzinfo=dt.timezone.utc)
            if ended >= cutoff:
                continue
            if seg.path.startswith("logs/runtime/") and ".." not in seg.path.split("/"):
                storage.delete(seg.path)
                seg_files_deleted += 1
            seg.state = "EXPIRED"
            seg_expired += 1
        stats["runtime_segments_expired"] = seg_expired
        stats["runtime_files_deleted"] = seg_files_deleted
        # 检查受保护段计数（用于自诊断说明）
        stats["protected_skipped"] = int(s.scalar(select(func.count(LogFile.id)).where(
            LogFile.protected.is_(True), LogFile.state != "EXPIRED"
        )) or 0)

        # 2. 普通 runtime 投影超期分批删除（每批 5000，单轮上限 10 批防长事务）
        rt_cutoff = now - dt.timedelta(days=rt_days)
        if s.get_bind().dialect.name == "postgresql":
            for _ in range(10):
                res = s.execute(text(
                    "DELETE FROM diagnostic_events WHERE id IN "
                    "(SELECT id FROM diagnostic_events WHERE category = 'runtime' AND occurred_at < :cutoff LIMIT 5000)"
                ), {"cutoff": rt_cutoff})
                n = int(res.rowcount or 0)
                stats["runtime_events_deleted"] += max(0, n)
                if n < 5000:
                    break

        # 3. 普通 timeline 投影超期清理，排除任何关联签验证据的 run/attempt
        tl_cutoff = now - dt.timedelta(days=int(policy["timeline_days"]))
        signoff_runs = select(AcceptanceSignoff.deployment_run_id).distinct()
        signed_runs = select(DeploymentRun.id).where(
            or_(DeploymentRun.signoff_state == "SIGNED", DeploymentRun.acceptance_signed_at.is_not(None))
        )
        protected_runs = select(DeploymentRun.id).where(
            DeploymentRun.id.in_(signoff_runs) | DeploymentRun.id.in_(signed_runs)
        )
        from app.models import ValidationAttempt

        pa_subq = select(ValidationAttempt.id).where(ValidationAttempt.deployment_run_id.in_(protected_runs))
        protected_skip_cond = or_(
            DiagnosticEvent.deployment_run_id.in_(protected_runs),
            DiagnosticEvent.attempt_id.in_(pa_subq),
        )
        stats["protected_skipped"] = int(stats["protected_skipped"]) + int(
            s.scalar(select(func.count(DiagnosticEvent.id)).where(
                DiagnosticEvent.category == "timeline", DiagnosticEvent.occurred_at < tl_cutoff, protected_skip_cond
            )) or 0
        )
        if s.get_bind().dialect.name == "postgresql":
            for _ in range(10):
                res = s.execute(
                    delete(DiagnosticEvent).where(
                        DiagnosticEvent.id.in_(
                            select(DiagnosticEvent.id).where(
                                DiagnosticEvent.category == "timeline",
                                DiagnosticEvent.occurred_at < tl_cutoff,
                                or_(
                                    DiagnosticEvent.deployment_run_id.is_(None),
                                    DiagnosticEvent.deployment_run_id.not_in(protected_runs),
                                ),
                                or_(
                                    DiagnosticEvent.attempt_id.is_(None),
                                    DiagnosticEvent.attempt_id.not_in(pa_subq),
                                ),
                            ).limit(5000)
                        )
                    )
                )
                n = int(res.rowcount or 0)
                stats["timeline_events_deleted"] += max(0, n)
                if n < 5000:
                    break

        # 4. 审计保留：默认只统计 deferred，绝不自动清空；显式 cleanup_audit=True 才受控删除
        audit_days = int(policy["audit_days"]) if audit_before_days is None else int(audit_before_days)
        if audit_days < 1:
            audit_days = 1
        audit_cutoff = now - dt.timedelta(days=audit_days)
        expired_audit_count = int(s.scalar(select(func.count(AuditLog.id)).where(AuditLog.created_at < audit_cutoff)) or 0)
        if not cleanup_audit:
            stats["audit_expired_deferred"] = expired_audit_count
        elif expired_audit_count > 0:
            stats["cleanup_audit_performed"] = True
            max_delete = min(max(expired_audit_count, 1000), 50000)
            deleted_total = 0
            proj_deleted = 0
            s.info["allow_audit_retention"] = True
            if s.get_bind().dialect.name == "postgresql":
                s.execute(text("SET LOCAL app.allow_audit_retention = 'on'"))
            while deleted_total < max_delete:
                batch = s.execute(text(
                    "SELECT id, event_id FROM audit_logs WHERE created_at < :cutoff ORDER BY id ASC LIMIT 1000"
                ), {"cutoff": audit_cutoff}).all()
                if not batch:
                    break
                ids = [r[0] for r in batch]
                event_ids = [r[1] for r in batch if r[1]]
                cond = [DiagnosticEvent.category == "audit", DiagnosticEvent.audit_id.in_(ids)]
                if event_ids:
                    cond = [DiagnosticEvent.category == "audit", or_(DiagnosticEvent.audit_id.in_(ids), DiagnosticEvent.event_id.in_(event_ids))]
                pres = s.execute(delete(DiagnosticEvent).where(*cond))
                proj_deleted += max(0, int(pres.rowcount or 0))
                if s.get_bind().dialect.name == "postgresql":
                    ares = s.execute(text(
                        "DELETE FROM audit_logs WHERE id IN "
                        "(SELECT id FROM audit_logs WHERE created_at < :cutoff ORDER BY id ASC LIMIT 1000)"
                    ), {"cutoff": audit_cutoff})
                    deleted_total += max(0, int(ares.rowcount or 0))
                    if ares.rowcount == 0:
                        break
                else:
                    s.execute(delete(AuditLog).where(AuditLog.id.in_(ids)))
                    deleted_total += len(ids)
            s.info.pop("allow_audit_retention", None)
            stats["audit_rows_deleted"] = deleted_total
            stats["audit_projections_deleted"] = proj_deleted
            remaining_expired = int(s.scalar(select(func.count(AuditLog.id)).where(AuditLog.created_at < audit_cutoff)) or 0)
            stats["audit_expired_deferred"] = remaining_expired
            record_audit(
                s,
                action="retention.cleanup",
                user=triggered_by,
                project_id=None,
                scope="system",
                object_type="audit_policy",
                object_id="retention.cleanup",
                detail={
                    "cutoff": audit_cutoff.isoformat(),
                    "before_days": audit_days,
                    "deleted_audit_rows": deleted_total,
                    "deleted_projections": proj_deleted,
                    "remaining_expired_deferred": remaining_expired,
                    "triggered_by_id": triggered_by_id or (triggered_by.id if triggered_by else None),
                    "job_id": job_id,
                },
            )

        try:
            usage = shutil.disk_usage(get_settings().storage_path)
            stats["low_disk_space"] = usage.free < get_settings().disk_alert_free_bytes
        except OSError:
            stats["low_disk_space"] = True
        s.commit()
        return stats
    except Exception:
        s.rollback()
        s.info.pop("allow_audit_retention", None)
        raise
    finally:
        if own:
            s.close()


def run_retention_job(payload: dict, job: Any) -> dict[str, Any]:
    """`audit.retention` 队列任务入口：仅由具 `retention.manage` 权限的管理员显式入队调用。"""
    payload = payload or {}
    cleanup_audit = payload.get("confirm") is True
    audit_before_days = payload.get("before_days") if isinstance(payload.get("before_days"), int) else None
    return run_retention_cycle(
        triggered_by_id=job.created_by if job is not None else None,
        job_id=job.id if job is not None else None,
        cleanup_audit=cleanup_audit,
        audit_before_days=audit_before_days,
    )


_LAST_EXPIRE_RUN = 0.0
_LAST_FULL_GC_RUN = time.monotonic()


def run_scheduled_retention(worker_id: str = "worker", *, force: bool = False) -> dict[str, Any]:
    """供 Worker 每 30s 调用：节流执行过期导出标记（60s）与完整非破坏 GC（3600s）。"""
    global _LAST_EXPIRE_RUN, _LAST_FULL_GC_RUN
    mono = time.monotonic()
    result: dict[str, Any] = {"worker_id": worker_id, "ran_expire": False, "ran_gc": False}
    if force or mono - _LAST_EXPIRE_RUN >= 60:
        _LAST_EXPIRE_RUN = mono
        try:
            with SessionLocal() as session:
                exp = expire_due_exports(session)
                session.commit()
                result["expire"] = exp
                result["ran_expire"] = True
        except Exception:
            logger.warning("retention.expire_due_failed", exc_info=True)
    if force or mono - _LAST_FULL_GC_RUN >= 3600:
        _LAST_FULL_GC_RUN = mono
        result["gc"] = run_retention_cycle(cleanup_audit=False)
        result["ran_gc"] = True
    return result


# ---------------------------------------------------------------------------
# G21 系统自诊断
# ---------------------------------------------------------------------------
def _spool_status() -> dict[str, Any]:
    settings = get_settings()
    spool_dir = Path(settings.storage_path) / "audit-spool"
    pending_files = sorted(spool_dir.glob("pending-*.jsonl")) if spool_dir.is_dir() else []
    total_bytes = 0
    total_lines = 0
    sample_event_ids: list[str] = []
    for p in pending_files[:50]:
        try:
            total_bytes += p.stat().st_size
            raw = p.read_text(encoding="utf-8", errors="replace")
            if total_bytes < 32 * 1024 * 1024:
                for line in raw.splitlines():
                    if not line.strip():
                        continue
                    total_lines += 1
                    if len(sample_event_ids) < 5000:
                        try:
                            env = json.loads(line)
                            eid = str((env.get("payload") or {}).get("event_id") or "")
                            if eid:
                                sample_event_ids.append(eid)
                        except ValueError:
                            continue
        except OSError:
            continue
    unsynced_estimate = 0
    if sample_event_ids:
        try:
            with SessionLocal() as s:
                existing = set(s.scalars(select(AuditLog.event_id).where(AuditLog.event_id.in_(sample_event_ids))).all())
            unsynced_estimate = len(set(sample_event_ids) - {e for e in existing if e})
        except Exception:
            unsynced_estimate = len(set(sample_event_ids))
    return {
        "pending_files": len(pending_files),
        "pending_bytes": total_bytes,
        "pending_lines": total_lines,
        "pending_unsynced_records": unsynced_estimate,
        "max_bytes": settings.audit_spool_max_bytes,
        "spool_dir": str(spool_dir),
    }


def self_diagnosis(session: Session, user: User) -> dict[str, Any]:
    ensure_system_capability(user, "diagnostic.read_system")
    settings = get_settings()
    now = utcnow()
    warnings: list[str] = []

    try:
        session.execute(text("SET LOCAL statement_timeout = '5000'"))
    except Exception:
        session.rollback()

    # 1. 各来源最近事件与延迟
    sources_rows = session.execute(
        select(
            DiagnosticEvent.category, DiagnosticEvent.source,
            func.max(DiagnosticEvent.occurred_at), func.max(DiagnosticEvent.observed_at),
            func.count(DiagnosticEvent.id).filter(DiagnosticEvent.observed_at >= now - dt.timedelta(hours=1)),
        ).group_by(DiagnosticEvent.category, DiagnosticEvent.source)
    ).all()
    sources_list = []
    by_category: dict[str, Any] = {}
    for cat in ("audit", "timeline", "runtime"):
        by_category[cat] = {"last_event_at": None, "last_observed_at": None, "lag_seconds": None, "events_last_hour": 0}
    for cat, src, max_occ, max_obs, cnt_1h in sources_rows:
        last_obs_utc = max_obs if max_obs and max_obs.tzinfo else (max_obs.replace(tzinfo=dt.timezone.utc) if max_obs else None)
        lag = round(max(0.0, (now - last_obs_utc).total_seconds()), 3) if last_obs_utc else None
        entry = {
            "category": cat, "source": src or "unknown",
            "last_event_at": max_occ.isoformat().replace("+00:00", "Z") if max_occ else None,
            "last_observed_at": last_obs_utc.isoformat().replace("+00:00", "Z") if last_obs_utc else None,
            "lag_seconds": lag,
            "events_last_hour": int(cnt_1h or 0),
        }
        sources_list.append(entry)
        bucket = by_category.get(cat)
        if bucket is not None and (last_obs_utc and (bucket["last_observed_at"] is None or entry["last_observed_at"] > bucket["last_observed_at"])):
            bucket.update({
                "last_event_at": entry["last_event_at"],
                "last_observed_at": entry["last_observed_at"],
                "lag_seconds": lag,
            })
        if bucket is not None:
            bucket["events_last_hour"] += int(cnt_1h or 0)
    for expected_src in ("api", "worker", "gateway", "host-agent", "orchestrator", "audit"):
        if not any(s["source"] == expected_src for s in sources_list):
            sources_list.append({
                "category": "expected", "source": expected_src,
                "last_event_at": None, "last_observed_at": None, "lag_seconds": None, "events_last_hour": 0,
            })

    # 2. 关联完整度与 legacy/orphan 归属
    recent_timeline = select(
        DiagnosticEvent.task_id, DiagnosticEvent.attempt_id, DiagnosticEvent.job_id
    ).where(DiagnosticEvent.category == "timeline").order_by(DiagnosticEvent.id.desc()).limit(10000).subquery()
    link_row = session.execute(
        select(
            func.count(),
            func.count().filter(
                recent_timeline.c.task_id.is_(None),
                recent_timeline.c.attempt_id.is_(None),
                recent_timeline.c.job_id.is_(None),
            ),
        ).select_from(recent_timeline)
    ).one()
    tl_sample = int(link_row[0] or 0)
    tl_unlinked = int(link_row[1] or 0)
    legacy_count = int(session.scalar(select(func.count(DiagnosticEvent.id)).where(DiagnosticEvent.scope == "legacy")) or 0)
    orphan_audit_count = int(session.scalar(
        select(func.count(AuditLog.id)).where(AuditLog.scope == "project", AuditLog.project_id.is_(None))
    ) or 0)

    # 3. 索引队列、spool、哈希链
    idx = index_metrics()
    spool = _spool_status()
    try:
        vc = audit_writer.verify_chain(limit=2000)
        chain = {"checked": vc["checked"], "intact": bool(vc["intact"]), "broken_count": len(vc["broken_ids"]), "broken_ids": vc["broken_ids"][:20]}
    except Exception as exc:
        chain = {"checked": 0, "intact": False, "broken_count": -1, "error": type(exc).__name__}

    # 4. 导出积压
    exp_rows = session.execute(select(DiagnosticExport.state, func.count(DiagnosticExport.id)).group_by(DiagnosticExport.state)).all()
    export_states = {str(k): int(v) for k, v in exp_rows}
    oldest_queued_at = session.scalar(select(func.min(DiagnosticExport.created_at)).where(DiagnosticExport.state == "QUEUED"))
    oldest_wait = 0.0
    if oldest_queued_at is not None:
        oq = oldest_queued_at if oldest_queued_at.tzinfo else oldest_queued_at.replace(tzinfo=dt.timezone.utc)
        oldest_wait = max(0.0, (now - oq).total_seconds())
    failed_1h = int(session.scalar(
        select(func.count(DiagnosticExport.id)).where(DiagnosticExport.state == "FAILED", DiagnosticExport.finished_at >= now - dt.timedelta(hours=1))
    ) or 0)

    # 5. 策略、磁盘、Worker/Agent、版本/时区/时钟偏差
    policy = load_policy(session)
    try:
        usage = shutil.disk_usage(settings.storage_path)
        disk = {
            "total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free,
            "used_ratio": round(usage.used / usage.total, 6) if usage.total else 0.0,
            "free_ratio": round(usage.free / usage.total, 6) if usage.total else 0.0,
            "alert_threshold_bytes": settings.disk_alert_free_bytes,
            "low_space": usage.free < settings.disk_alert_free_bytes,
        }
    except OSError:
        disk = {"total_bytes": 0, "used_bytes": 0, "free_bytes": -1, "used_ratio": -1.0, "low_space": True, "alert_threshold_bytes": settings.disk_alert_free_bytes}

    workers_online = int(session.scalar(select(func.count(WorkerHeartbeat.worker_id)).where(WorkerHeartbeat.last_seen_at >= now - dt.timedelta(seconds=60))) or 0)
    workers_total = int(session.scalar(select(func.count(WorkerHeartbeat.worker_id))) or 0)
    node_rows = session.execute(select(ExecutionNode.status, func.count(ExecutionNode.id)).group_by(ExecutionNode.status)).all()
    nodes_by_status = {str(k or "UNKNOWN"): int(v) for k, v in node_rows}
    agents_online = nodes_by_status.get("ONLINE", 0)

    db_now = session.scalar(select(func.clock_timestamp()))
    skew_ms = None
    if db_now is not None:
        db_now_utc = db_now if db_now.tzinfo else db_now.replace(tzinfo=dt.timezone.utc)
        skew_ms = round((utcnow() - db_now_utc).total_seconds() * 1000, 2)

    alembic_rev = "unknown"
    try:
        with session.begin_nested():
            alembic_rev = str(session.scalar(text("SELECT version_num FROM alembic_version")) or "unknown")
    except Exception:
        alembic_rev = "unknown"

    runtime_root = Path(settings.storage_path) / "logs" / "runtime"
    log_module_error = ""
    log_module_available = True
    try:
        runtime_root.mkdir(parents=True, exist_ok=True)
        log_module_available = os.access(runtime_root, os.W_OK) and bool(getattr(__import__("logging").getLogger(), "_vvp_json_configured", True))
        if not log_module_available:
            log_module_error = "runtime_log_dir_not_writable_or_json_formatter_not_configured"
    except OSError as exc:
        log_module_available = False
        log_module_error = type(exc).__name__

    if idx.get("dropped", 0) > 0:
        warnings.append("diag_index_dropped_nonzero")
    if spool["pending_unsynced_records"] > 0:
        warnings.append("audit_spool_pending_unsynced")
    if not chain["intact"]:
        warnings.append("audit_hash_chain_broken")
    if disk["low_space"]:
        warnings.append("storage_low_space")
    if not log_module_available:
        warnings.append("log_module_unavailable")
    if skew_ms is not None and abs(skew_ms) > 5000:
        warnings.append("db_clock_skew_over_5s")
    if export_states.get("QUEUED", 0) + export_states.get("RUNNING", 0) > 50:
        warnings.append("export_backlog_high")

    local_tz = dt.datetime.now().astimezone().tzinfo
    return {
        "status": "degraded" if warnings else "healthy",
        "checked_at": now.isoformat().replace("+00:00", "Z"),
        "warnings": warnings,
        "sources": sources_list,
        "by_category": by_category,
        "linkage": {
            "timeline_sample_size": tl_sample,
            "unlinked_timeline_events": tl_unlinked,
            "unlinked_ratio": round(tl_unlinked / tl_sample, 6) if tl_sample else 0.0,
            "legacy_count": legacy_count,
            "orphan_project_audit_count": orphan_audit_count,
            "note": "未关联事件含无任务上下文的后台/运行事件；legacy 为迁移历史行，orphan 为项目删除后 FK SET NULL 且 scope 不变的审计",
        },
        "index_metrics": idx,
        "dropped": idx.get("dropped", 0),
        "queue_depth": idx.get("queue_depth", 0),
        "audit_spool": spool,
        "spool": spool,
        "audit_hash_chain": chain,
        "exports": {
            "by_state": export_states,
            "backlog": export_states.get("QUEUED", 0) + export_states.get("RUNNING", 0),
            "failed_last_hour": failed_1h,
            "oldest_queued_wait_seconds": round(oldest_wait, 3),
        },
        "retention_policy": policy,
        "policy": policy,
        "disk": disk,
        "workers": {"online_last_60s": workers_online, "registered_heartbeats": workers_total},
        "agents": {"online_status_count": agents_online, "by_status": nodes_by_status},
        "versions": {
            "app_version": settings.app_version,
            "build_commit": settings.build_commit or os.environ.get("VVP_COMMIT_SHA", ""),
            "alembic_revision": alembic_rev,
            "platform": platform.platform(),
            "python": platform.python_version(),
        },
        "time": {
            "utc_now": now.isoformat().replace("+00:00", "Z"),
            "db_time": db_now.isoformat() if db_now is not None else None,
            "clock_skew_ms": skew_ms,
            "local_timezone": str(local_tz or "unknown"),
            "time_tzname": list(time.tzname),
        },
        "log_module_available": bool(log_module_available),
        "log_module_error": log_module_error,
    }
