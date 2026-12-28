"""统一审计写入（AuditWriter）与可靠独立失败审计 + 本地脱敏 spool。

不变量：
- 成功业务审计使用调用方 session（与业务变更同事务提交/回滚，绝不分裂）；
- 失败/拒绝安全审计使用 `record_audit_independent`（先落 fsync 脱敏 spool，再开独立 Session 提交）；
- AuditLog 追加写：哈希链 `row_hash = sha256(prev_hash + canonical_fields)`，在 PostgreSQL 事务级 advisory lock 下串行生成；
- 所有 detail/attributes 经统一脱敏；action 原值保留以兼容既有 92 处调用与查询。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import ApiError
from app.models import AuditLog, DiagnosticEvent, Project, User, utcnow
from app.observability import context_snapshot
from app.redaction import REDACTION_VERSION, redact_text, redact_value, sanitize_attributes

logger = logging.getLogger("app.audit")
_ADVISORY_KEY = 774411
_SPOOL_REPLAY_LOCK = __import__("threading").Lock()
_SPOOL_REPLAY_ACTIVE = False

SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
OUTCOMES = {"STARTED", "SUCCEEDED", "FAILED", "DENIED", "CANCELLED", "BLOCKED", "SKIPPED", "UNKNOWN"}

# 常见失败/拒绝动作的模式提示（调用方可显式传 outcome 覆盖）
_DENIED_PREFIXES = ("auth.login_failed", "auth.account_disabled", "security.access_denied")


def _default_severity(outcome: str, action: str) -> str:
    if outcome == "DENIED" or outcome == "BLOCKED":
        return "WARNING"
    if outcome in {"FAILED", "CANCELLED"}:
        return "ERROR" if outcome == "FAILED" else "WARNING"
    if "failed" in action.lower():
        return "ERROR"
    return "INFO"


def _project_scope_key(session: Session, project_id: int | None, scope: str) -> str:
    if project_id is None:
        return "system" if scope == "system" else "legacy-null-project"
    try:
        key = session.scalar(select(Project.key).where(Project.id == project_id))
    except Exception:
        key = None
    return f"project:{project_id}:{key or ''}"


def _effective_v1_project_id(entry: AuditLog) -> int | None:
    pid = entry.project_id
    if pid is None and entry.scope == "project" and str(entry.project_scope_key or "").startswith("project:"):
        parts = str(entry.project_scope_key).split(":", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    return pid


def _canonical_audit_fields(entry: AuditLog) -> dict[str, Any]:
    ts = entry.created_at or utcnow()
    is_v2 = str(entry.schema_version or "1.0") == "2.0"
    return {
        "event_id": entry.event_id,
        "action": entry.action,
        # v2 哈希不可变 project_scope_key（内嵌 project:{id}:key），项目删除 FK SET NULL 置空 project_id 后哈希仍稳定；
        # v1 兼容历史行哈希；若旧行已 FK SET NULL 则通过 project_scope_key 恢复原 project_id 验算。
        **({"project_scope_key": entry.project_scope_key or ""} if is_v2 else {"project_id": _effective_v1_project_id(entry)}),
        "scope": entry.scope,
        "user_id": entry.user_id,
        "username": entry.username,
        "object_type": entry.object_type,
        "object_id": entry.object_id,
        "detail": entry.detail or {},
        "request_id": entry.request_id or "",
        "trace_id": entry.trace_id or "",
        "outcome": entry.outcome,
        "severity": entry.severity,
        "error_code": entry.error_code or "",
        "task_id": entry.task_id,
        "attempt_id": entry.attempt_id,
        "created_at": ts.astimezone(dt.timezone.utc).isoformat() if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc).isoformat(),
    }


def compute_row_hash(entry: AuditLog, prev_hash: str) -> str:
    raw = (prev_hash or "GENESIS") + json.dumps(
        _canonical_audit_fields(entry), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _audit_projection(entry: AuditLog, scope: str) -> dict[str, Any]:
    ctx_occurred = entry.created_at or utcnow()
    attrs = dict(entry.attributes or {})
    # 审计关联属性同时保留 detail 键值（已脱敏），便于详情抽屉一次展示完整字段
    if entry.detail:
        attrs["detail"] = entry.detail
    return {
        "event_id": entry.event_id or str(uuid.uuid4()),
        "category": "audit",
        "origin": "audit",
        "source": entry.source or "api",
        "source_seq": 0,
        "occurred_at": ctx_occurred,
        "observed_at": utcnow(),
        "project_id": entry.project_id,
        "project_scope_key": entry.project_scope_key or "",
        "scope": scope,
        "actor_type": entry.actor_type or "user",
        "actor_id": str(entry.user_id) if entry.user_id is not None else ("service" if entry.username == "system" else (entry.username or None) or ""),
        "initiator_user_id": entry.initiator_user_id if entry.initiator_user_id is not None else entry.user_id,
        "username": entry.username or "",
        "task_id": entry.task_id,
        "attempt_id": entry.attempt_id,
        "job_id": entry.job_id,
        "sandbox_id": None,
        "trace_id": entry.trace_id or "",
        "request_id": entry.request_id or "",
        "stage": entry.stage or "",
        "event_type": entry.action,
        "action": entry.action,
        "severity": entry.severity or "INFO",
        "outcome": entry.outcome or "SUCCEEDED",
        "error_code": entry.error_code or "",
        "message": redact_text(f"{entry.action} " + (str(entry.object_type or "") + (f"#{entry.object_id}" if entry.object_id else "")), max_length=500),
        "object_type": entry.object_type or "",
        "object_id": entry.object_id or "",
        "attributes": sanitize_attributes(attrs, max_keys=96, max_bytes=48000),
        "evidence_refs": [],
        "redaction_version": REDACTION_VERSION,
        "integrity_status": entry.integrity_status or "VERIFIED",
        "audit_id": entry.id,
        "job_event_id": None,
    }


def _project_insert_stmt(session: Session, values: dict[str, Any]) -> None:
    if session.get_bind().dialect.name == "postgresql":
        stmt = pg_insert(DiagnosticEvent).values(**values).on_conflict_do_nothing(index_elements=["event_id"])
        session.execute(stmt)
    else:
        exists = session.scalar(select(DiagnosticEvent.id).where(DiagnosticEvent.event_id == values["event_id"]))
        if not exists:
            session.add(DiagnosticEvent(**values))


class AuditWriter:
    def _build_entry(
        self,
        *,
        action: str,
        user: User | None = None,
        project_id: int | None = None,
        object_type: str = "",
        object_id: str | int = "",
        detail: dict[str, Any] | None = None,
        ip: str = "",
        request_id: str = "",
        outcome: str = "SUCCEEDED",
        severity: str = "",
        error_code: str = "",
        scope: str = "",
        trace_id: str = "",
        task_id: int | None = None,
        attempt_id: int | None = None,
        job_id: int | None = None,
        stage: str = "",
        actor_type: str = "",
        initiator_user_id: int | None = None,
        attributes: dict[str, Any] | None = None,
        user_agent: str = "",
        source: str = "",
        sandbox_id: int | None = None,
        username_override: str = "",
        project_scope_key: str = "",
    ) -> tuple[AuditLog, str]:
        ctx = context_snapshot()
        safe_detail = redact_value(detail or {})
        if not isinstance(safe_detail, dict):
            safe_detail = {"value": safe_detail}
        inferred_error = error_code or str(safe_detail.get("error_code") or "")[:96]
        if outcome == "SUCCEEDED" and action in _DENIED_PREFIXES:
            outcome = "DENIED"
        outcome = outcome if outcome in OUTCOMES else "UNKNOWN"
        severity = severity.upper() if severity.upper() in SEVERITIES else _default_severity(outcome, action)

        actor_user_id = user.id if user is not None else ctx.get("user_id")
        uname = username_override or (user.username if user is not None else (ctx.get("username") or "system"))
        if user is None and not actor_type:
            actor_kind = ctx.get("actor_type") or ("user" if actor_user_id else "service")
        else:
            actor_kind = actor_type or ("user" if actor_user_id else "service")
        req_id = (request_id or ctx.get("request_id") or "")[:64]
        tr_id = (trace_id or ctx.get("trace_id") or "")[:64]
        tid = task_id if task_id is not None else ctx.get("task_id")
        aid = attempt_id if attempt_id is not None else ctx.get("attempt_id")
        jid = job_id if job_id is not None else ctx.get("job_id")
        stg = (stage or str(ctx.get("stage") or ""))[:48]
        resolved_scope = scope or ("project" if project_id is not None else "system")

        extra_attrs = dict(attributes or {})
        if sandbox_id is not None or ctx.get("sandbox_id"):
            extra_attrs.setdefault("sandbox_id", sandbox_id or ctx.get("sandbox_id"))
        if ctx.get("client_request_id"):
            extra_attrs.setdefault("client_request_id", ctx["client_request_id"])
        if ctx.get("span_id"):
            extra_attrs.setdefault("span_id", ctx["span_id"])
        if ctx.get("operation_id"):
            extra_attrs.setdefault("operation_id", ctx["operation_id"])
        if ctx.get("root_trace_id"):
            extra_attrs.setdefault("root_trace_id", ctx["root_trace_id"])

        entry = AuditLog(
            project_id=project_id,
            user_id=actor_user_id,
            username=str(uname or "system")[:64],
            action=str(action)[:64],
            object_type=str(object_type or "")[:64],
            object_id=str(object_id if object_id is not None else "")[:64],
            detail=safe_detail,
            ip=(ip or str(ctx.get("ip") or ""))[:64],
            request_id=req_id,
            created_at=utcnow(),
            event_id=str(uuid.uuid4()),
            schema_version="2.0",
            scope=resolved_scope,
            project_scope_key=project_scope_key or "",
            source=(source or str(ctx.get("source") or "api"))[:32],
            severity=severity,
            outcome=outcome,
            error_code=str(inferred_error or "")[:96],
            trace_id=tr_id,
            task_id=int(tid) if tid is not None else None,
            attempt_id=int(aid) if aid is not None else None,
            job_id=int(jid) if jid is not None else None,
            stage=stg,
            actor_type=str(actor_kind or "user")[:16],
            initiator_user_id=(
                initiator_user_id if initiator_user_id is not None
                else (ctx.get("initiator_user_id") or (int(actor_user_id) if actor_user_id and actor_kind == "user" else None))
            ),
            user_agent=redact_text(user_agent or str(ctx.get("user_agent") or ""), max_length=160),
            attributes=sanitize_attributes(extra_attrs),
            redaction_version=REDACTION_VERSION,
            integrity_status="VERIFIED",
        )
        return entry, resolved_scope

    def _persist_in_session(self, session: Session, entry: AuditLog, scope: str, *, force_scope_key: str = "") -> AuditLog:
        is_pg = session.get_bind().dialect.name == "postgresql"
        if is_pg:
            # 事务级 advisory lock（commit/rollback 自动释放）：
            # 必须在事务提交前持续持锁，否则 flush 后立即释放会让并发事务读到未提交 hash 或在回滚时指向不存在的行，导致哈希链分叉/断链。
            # 串行点仅为审计 flush 段，业务方惯例均在提交前最后调用 record_audit，持锁至提交毫秒级完成。
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_KEY})
        prev_row_hash = session.scalar(
            text("SELECT row_hash FROM audit_logs WHERE row_hash <> '' ORDER BY id DESC LIMIT 1")
        ) or ""
        entry.prev_hash = prev_row_hash
        if not entry.project_scope_key or force_scope_key:
            entry.project_scope_key = force_scope_key or _project_scope_key(session, entry.project_id, scope)
        entry.row_hash = compute_row_hash(entry, prev_row_hash)
        session.add(entry)
        session.flush()
        _project_insert_stmt(session, _audit_projection(entry, scope))
        return entry

    def record(
        self,
        session: Session,
        **kwargs: Any,
    ) -> AuditLog:
        entry, scope = self._build_entry(**kwargs)
        return self._persist_in_session(session, entry, scope)

    def record_independent(self, **kwargs: Any) -> AuditLog:
        """失败/拒绝安全审计：先写脱敏 fsync spool，再独立 Session 提交；DB 不可用由后台重放。"""
        from app.db import SessionLocal

        entry, scope = self._build_entry(**kwargs)
        # 先在内存中构造不含 DB 生成字段的快照（project_scope_key 可在重放时补齐，也可先尽力查库）
        payload = self._serialize_entry(entry, scope)
        spool_path = self._write_spool(payload)
        try:
            with SessionLocal() as session:
                session.execute(text("SET LOCAL lock_timeout = '3s'"))
                entry.project_scope_key = payload.get("project_scope_key") or _project_scope_key(session, entry.project_id, scope)
                self._persist_in_session(session, entry, scope, force_scope_key=entry.project_scope_key)
                session.commit()
            self._mark_spool_done(spool_path, entry.event_id or "")
            self._maybe_compact_spool_async()
        except Exception as exc:
            logger.warning(
                "audit.independent_deferred_to_spool",
                extra={"error_code": "AUDIT_SPOOLED", "action": kwargs.get("action", "")[:64], "reason": type(exc).__name__},
            )
            # 若 spool 也未落盘（_write_spool 抛错已在上面抛出），此处 DB 失败但 spool 已有持久副本
        return entry

    @staticmethod
    def _serialize_entry(entry: AuditLog, scope: str) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for col in AuditLog.__table__.columns:
            val = getattr(entry, col.name, None)
            if isinstance(val, dt.datetime):
                val = val.isoformat()
            data[col.name] = val
        data["_scope"] = scope
        return data

    @staticmethod
    def _deserialize_entry(data: dict[str, Any]) -> tuple[AuditLog, str]:
        scope = str(data.get("_scope") or data.get("scope") or ("project" if data.get("project_id") else "system"))
        kwargs: dict[str, Any] = {}
        for col in AuditLog.__table__.columns:
            if col.name == "id":
                continue
            val = data.get(col.name)
            if col.name == "created_at" and isinstance(val, str):
                try:
                    val = dt.datetime.fromisoformat(val)
                except ValueError:
                    val = utcnow()
            kwargs[col.name] = val
        return AuditLog(**kwargs), scope

    def _spool_dir(self) -> Path:
        path = Path(get_settings().storage_path) / "audit-spool"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _write_spool(self, payload: dict[str, Any]) -> Path | None:
        try:
            directory = self._spool_dir()
            self._compact_done_spool(directory)
            # 容量上限保护：保留安全审计不静默丢弃
            max_bytes = get_settings().audit_spool_max_bytes
            existing_bytes = sum(p.stat().st_size for p in directory.glob("pending-*.jsonl") if p.is_file())
            line_data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            line_sha = hashlib.sha256(line_data.encode("utf-8")).hexdigest()
            line = json.dumps({"sha256": line_sha, "payload": payload}, ensure_ascii=False, separators=(",", ":")) + "\n"
            encoded = line.encode("utf-8")
            if existing_bytes + len(encoded) > max_bytes:
                # 再清理超过 10 分钟的已重放临时记录；仍超限则写告警并保留最老 pending 文件不覆盖
                logger.critical("audit.spool_quota_exceeded", extra={"error_code": "AUDIT_SPOOL_FULL"})
                raise ApiError("AUDIT_UNAVAILABLE", "审计安全暂存已达容量上限，拒绝丢失安全审计", status_code=503)
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
            target = directory / f"pending-{stamp}-{os.getpid()}.jsonl"
            with target.open("ab") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            return target
        except ApiError:
            raise
        except OSError as exc:
            if get_settings().audit_fail_closed:
                raise ApiError("AUDIT_UNAVAILABLE", "安全审计落盘失败，操作按失败关闭策略中止", status_code=503) from exc
            return None

    @staticmethod
    def _compact_done_spool(directory: Path) -> None:
        # 清理 10 分钟前标记 .done 的重放确认文件
        cutoff = utcnow().timestamp() - 600
        for done in directory.glob("*.done"):
            try:
                if done.stat().st_mtime < cutoff:
                    done.unlink(missing_ok=True)
            except OSError:
                continue

    @staticmethod
    def _mark_spool_done(path: Path | None, event_id: str) -> None:
        # 多行共用一个文件时不立即删文件；记录 event_id 已由 DB 唯一约束去重，replay 会按 event_id 跳过并在全文件同步后清理
        return None

    def _maybe_compact_spool_async(self) -> None:
        global _SPOOL_REPLAY_ACTIVE
        try:
            directory = self._spool_dir()
            pending_files = list(directory.glob("pending-*.jsonl"))
            if len(pending_files) <= 3 and sum(p.stat().st_size for p in pending_files) < 2 * 1024 * 1024:
                return
        except OSError:
            return
        import threading

        with _SPOOL_REPLAY_LOCK:
            if _SPOOL_REPLAY_ACTIVE:
                return
            _SPOOL_REPLAY_ACTIVE = True

        def _run() -> None:
            global _SPOOL_REPLAY_ACTIVE
            try:
                self.replay_spool(2000)
            except Exception:
                pass
            finally:
                with _SPOOL_REPLAY_LOCK:
                    _SPOOL_REPLAY_ACTIVE = False

        threading.Thread(target=_run, name="vvp-audit-spool-replay", daemon=True).start()

    def replay_spool(self, limit: int = 500) -> dict[str, int]:
        """后台周期重放 spool；按 event_id 去重。返回 processed/replayed/remaining/error 计数。"""
        from app.db import SessionLocal

        result = {"files": 0, "replayed": 0, "skipped_existing": 0, "remaining": 0, "failed": 0}
        try:
            directory = self._spool_dir()
        except OSError:
            return result
        files = sorted(directory.glob("pending-*.jsonl"))
        budget = limit
        for path in files:
            if budget <= 0:
                break
            result["files"] += 1
            try:
                raw_lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                result["failed"] += 1
                continue
            records: list[tuple[int, str, dict[str, Any]]] = []
            for lineno, raw in enumerate(raw_lines):
                if not raw.strip():
                    continue
                try:
                    envelope = json.loads(raw)
                    payload = envelope["payload"]
                    event_id = str(payload.get("event_id") or "")
                    if not event_id:
                        result["failed"] += 1
                        continue
                    records.append((lineno, event_id, payload))
                except (ValueError, KeyError, TypeError):
                    # 崩溃半行只可能在最后一条：保留原文件稍后处理（截断半行交由人工核查计数）
                    result["failed"] += 1
            event_ids = [r[1] for r in records]
            if not event_ids:
                continue
            with SessionLocal() as session:
                existing = set(session.scalars(select(AuditLog.event_id).where(AuditLog.event_id.in_(event_ids[:budget]))).all())
            remaining_lines: list[str] = []
            done_count = 0
            for lineno, event_id, payload in records:
                if event_id in existing:
                    result["skipped_existing"] += 1
                    done_count += 1
                    continue
                if budget <= 0:
                    remaining_lines.append(raw_lines[lineno])
                    continue
                budget -= 1
                try:
                    with SessionLocal() as session:
                        entry, scope = self._deserialize_entry(payload)
                        self._persist_in_session(session, entry, scope)
                        session.commit()
                    result["replayed"] += 1
                    done_count += 1
                except Exception:
                    remaining_lines.append(raw_lines[lineno])
                    result["remaining"] += 1
            # 非记录行或格式错误行保留，避免误删未理解数据
            known_linenos = {r[0] for r in records}
            for idx, raw in enumerate(raw_lines):
                if idx not in known_linenos and raw.strip():
                    remaining_lines.append(raw)
            if not remaining_lines:
                try:
                    path.replace(path.with_suffix(".jsonl.done"))
                except OSError:
                    pass
            elif done_count:
                # 仍有未同步行：原子重写剩余部分（spool 为辅助缓冲，重放幂等）
                tmp = path.with_suffix(".jsonl.tmp")
                try:
                    tmp.write_text("\n".join(remaining_lines) + "\n", encoding="utf-8")
                    os.replace(tmp, path)
                except OSError:
                    result["remaining"] = max(result["remaining"], len(remaining_lines))
        return result

    def verify_chain(self, limit: int = 10000) -> dict[str, Any]:
        """只读校验最近一段审计哈希链连续性。"""
        from app.db import SessionLocal

        with SessionLocal() as session:
            rows = list(session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all())
        rows.reverse()
        checked = 0
        broken_at: list[int] = []
        prev = rows[0].prev_hash if rows else ""
        for row in rows:
            if row.integrity_status == "LEGACY" or not row.row_hash:
                prev = row.row_hash or prev
                continue
            expected = compute_row_hash(row, prev)
            if expected != row.row_hash:
                broken_at.append(row.id)
            prev = row.row_hash
            checked += 1
        return {"checked": checked, "broken_ids": broken_at, "intact": not broken_at}


audit_writer = AuditWriter()


def record_audit(
    session: Session,
    *,
    action: str,
    user: User | None = None,
    project_id: int | None = None,
    object_type: str = "",
    object_id: str | int = "",
    detail: dict[str, Any] | None = None,
    ip: str = "",
    request_id: str = "",
    outcome: str = "SUCCEEDED",
    severity: str = "",
    error_code: str = "",
    scope: str = "",
    trace_id: str = "",
    task_id: int | None = None,
    attempt_id: int | None = None,
    job_id: int | None = None,
    stage: str = "",
    actor_type: str = "",
    initiator_user_id: int | None = None,
    attributes: dict[str, Any] | None = None,
    user_agent: str = "",
    source: str = "",
    sandbox_id: int | None = None,
) -> AuditLog:
    """向后兼容原签名的统一审计写入（自动上下文 + 脱敏 + 哈希链 + 同事务读投影）。"""
    return audit_writer.record(
        session,
        action=action,
        user=user,
        project_id=project_id,
        object_type=object_type,
        object_id=object_id,
        detail=detail,
        ip=ip,
        request_id=request_id,
        outcome=outcome,
        severity=severity,
        error_code=error_code,
        scope=scope,
        trace_id=trace_id,
        task_id=task_id,
        attempt_id=attempt_id,
        job_id=job_id,
        stage=stage,
        actor_type=actor_type,
        initiator_user_id=initiator_user_id,
        attributes=attributes,
        user_agent=user_agent,
        source=source,
        sandbox_id=sandbox_id,
    )


def record_audit_independent(
    *,
    action: str,
    user: User | None = None,
    username: str = "",
    project_id: int | None = None,
    object_type: str = "",
    object_id: str | int = "",
    detail: dict[str, Any] | None = None,
    ip: str = "",
    outcome: str = "DENIED",
    severity: str = "WARNING",
    error_code: str = "",
    scope: str = "",
    task_id: int | None = None,
    attempt_id: int | None = None,
    source: str = "api",
) -> AuditLog:
    """独立事务 + 本地脱敏 spool 记录失败/拒绝安全事实（主事务回滚也不丢失）。"""
    return audit_writer.record_independent(
        action=action,
        user=user,
        username_override=username,
        project_id=project_id,
        object_type=object_type,
        object_id=object_id,
        detail=detail,
        ip=ip,
        outcome=outcome,
        severity=severity,
        error_code=error_code,
        scope=scope or ("project" if project_id is not None else "system"),
        task_id=task_id,
        attempt_id=attempt_id,
        source=source,
    )


def record_access_denied(
    *,
    project_id: int | None,
    user: User | None = None,
    resource: str = "",
    detail: dict[str, Any] | None = None,
    cross_project: bool = False,
) -> None:
    record_audit_independent(
        action="security.access_denied",
        user=user,
        project_id=project_id,
        object_type="project" if project_id is not None else "system",
        object_id=str(project_id or "")[:64],
        detail={**(detail or {}), "resource": resource[:160], "cross_project": cross_project},
        outcome="DENIED",
        severity="WARNING",
        error_code="ACCESS_DENIED",
        scope="project" if project_id is not None else "system",
    )


def replay_audit_spool(limit: int = 500) -> dict[str, int]:
    return audit_writer.replay_spool(limit=limit)
