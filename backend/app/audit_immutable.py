"""audit_logs append-only 守卫（ORM 事件 + PostgreSQL 触发器 DDL）。

保留清理路径必须显式在受控事务设置 `SET LOCAL app.allow_audit_retention = 'on'`
并设置 session.info['allow_audit_retention'] = True；触发器仍只允许 project_id 的 FK SET NULL 外键动作。
"""
from __future__ import annotations

from sqlalchemy import event, text
from sqlalchemy.orm import Session

TRIGGER_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION audit_logs_immutable_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF current_setting('app.allow_audit_retention', true) = 'on' THEN
            RETURN NEW;
        END IF;
        IF (to_jsonb(NEW) - 'project_id') IS DISTINCT FROM (to_jsonb(OLD) - 'project_id') THEN
            RAISE EXCEPTION 'audit_logs are append-only (column mutation forbidden)';
        END IF;
        IF NOT (OLD.project_id IS NOT NULL AND NEW.project_id IS NULL) THEN
            IF NEW.project_id IS DISTINCT FROM OLD.project_id THEN
                RAISE EXCEPTION 'audit_logs project_id may only change via FK SET NULL';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF current_setting('app.allow_audit_retention', true) = 'on' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'audit_logs are append-only (DELETE forbidden outside retention)';
    END IF;
    RAISE EXCEPTION 'audit_logs TRUNCATE is forbidden';
END;
$$ LANGUAGE plpgsql
"""

TRIGGER_DDL_STATEMENTS = (
    TRIGGER_FUNCTION_SQL,
    "DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs",
    "CREATE TRIGGER trg_audit_logs_immutable BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable_guard()",
    "DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs",
    "CREATE TRIGGER trg_audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_immutable_guard()",
)

DROP_TRIGGER_STATEMENTS = (
    "DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs",
    "DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs",
    "DROP FUNCTION IF EXISTS audit_logs_immutable_guard()",
)


def _before_flush(session, flush_context, instances) -> None:  # noqa: ANN001
    if session.info.get("allow_audit_retention"):
        return
    for obj in session.dirty:
        if obj.__class__.__tablename__ == "audit_logs" and session.is_modified(obj, include_collections=False):
            # 外键 SET NULL 由数据库触发器处理，不经过 ORM dirty；ORM 层一律禁止修改审计行
            raise RuntimeError("AuditLog is append-only: ORM update is forbidden")
    for obj in session.deleted:
        if obj.__class__.__tablename__ == "audit_logs":
            raise RuntimeError("AuditLog is append-only: ORM delete is forbidden")


def install_audit_model_guards(audit_cls, base) -> None:
    event.listen(Session, "before_flush", _before_flush)
    table = audit_cls.__table__

    @event.listens_for(table, "after_create")
    def _create_trigger(target, connection, **kw):  # noqa: ANN001
        if connection.dialect.name == "postgresql":
            for stmt in TRIGGER_DDL_STATEMENTS:
                connection.execute(text(stmt))

    @event.listens_for(table, "before_drop")
    def _drop_trigger(target, connection, **kw):  # noqa: ANN001
        if connection.dialect.name == "postgresql":
            for stmt in DROP_TRIGGER_STATEMENTS:
                connection.execute(text(stmt))
