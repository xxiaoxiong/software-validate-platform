"""V4.1 audit, diagnostics, state/idempotency, signoff generation and origin session support.

Revision ID: e7f8a9b0c1d2
Revises: d5e6f7a8b9c0
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e7f8a9b0c1d2"
down_revision = "d5e6f7a8b9c0"
branch_labels = None
depends_on = None

JSON_EMPTY = sa.text("'{}'::jsonb")
JSON_LIST_EMPTY = sa.text("'[]'::jsonb")


def _col(name: str, type_, *, nullable: bool = False, default=None):
    kw = {"nullable": nullable}
    if default is not None:
        kw["server_default"] = default
    return sa.Column(name, type_, **kw)


def upgrade():
    # 1. artifacts / upload_sessions
    op.add_column("artifacts", _col("finalize_job_id", sa.BigInteger(), nullable=True))
    op.add_column("artifacts", _col("finalize_error", postgresql.JSONB(), default=JSON_EMPTY))
    op.add_column("upload_sessions", _col("finalize_job_id", sa.BigInteger(), nullable=True))
    op.add_column("upload_sessions", _col("sha256_actual", sa.String(64), default=sa.text("''")))
    op.add_column("upload_sessions", _col("phases", postgresql.JSONB(), default=JSON_EMPTY))
    op.add_column("upload_sessions", _col("finalize_error", postgresql.JSONB(), default=JSON_EMPTY))
    op.add_column("upload_sessions", _col("finalization_generation", sa.Integer(), default=sa.text("0")))

    # 2. jobs / job_events / log_files
    op.add_column("jobs", _col("context", postgresql.JSONB(), default=JSON_EMPTY))
    op.add_column("job_events", _col("event_id", sa.String(64), nullable=True))
    op.add_column("job_events", _col("severity", sa.String(16), default=sa.text("'INFO'")))
    op.add_column("job_events", _col("outcome", sa.String(24), default=sa.text("'UNKNOWN'")))
    op.add_column("job_events", _col("error_code", sa.String(96), default=sa.text("''")))
    op.add_column("job_events", _col("occurred_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE job_events SET occurred_at = created_at WHERE occurred_at IS NULL")
    op.create_unique_constraint("job_events_event_id_key", "job_events", ["event_id"])

    op.drop_constraint("log_files_project_id_fkey", "log_files", type_="foreignkey")
    op.create_foreign_key("log_files_project_id_fkey", "log_files", "projects", ["project_id"], ["id"], ondelete="SET NULL")
    op.alter_column("log_files", "project_id", existing_type=sa.Integer(), nullable=True)
    op.drop_constraint("log_files_job_id_fkey", "log_files", type_="foreignkey")
    op.drop_constraint("log_files_sandbox_id_fkey", "log_files", type_="foreignkey")
    op.create_foreign_key("log_files_job_id_fkey", "log_files", "jobs", ["job_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("log_files_sandbox_id_fkey", "log_files", "sandboxes", ["sandbox_id"], ["id"], ondelete="SET NULL")
    op.add_column("log_files", _col("task_id", sa.Integer(), nullable=True))
    op.add_column("log_files", _col("attempt_id", sa.Integer(), nullable=True))
    op.add_column("log_files", _col("deployment_run_id", sa.Integer(), nullable=True))
    op.add_column("log_files", _col("kind", sa.String(32), default=sa.text("'deployment'")))
    op.add_column("log_files", _col("source", sa.String(32), default=sa.text("'backend'")))
    op.add_column("log_files", _col("segment_seq", sa.Integer(), default=sa.text("0")))
    op.add_column("log_files", _col("byte_end", sa.BigInteger(), default=sa.text("0")))
    op.add_column("log_files", _col("started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("log_files", _col("ended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("log_files", _col("redaction_version", sa.String(16), default=sa.text("'1'")))
    op.add_column("log_files", _col("retention_class", sa.String(24), default=sa.text("'evidence'")))
    op.add_column("log_files", _col("protected", sa.Boolean(), default=sa.false()))
    op.add_column("log_files", _col("state", sa.String(16), default=sa.text("'AVAILABLE'")))
    op.create_index("ix_log_file_project_created", "log_files", ["project_id", "created_at", "id"])
    op.create_index("ix_log_file_attempt", "log_files", ["project_id", "attempt_id"])
    op.create_index("ix_log_file_path", "log_files", ["path"])

    # 3. deployment_runs / check_runs / validation_attempts / stage_operations
    op.add_column("deployment_runs", _col("check_generation", sa.Integer(), default=sa.text("1")))
    op.add_column("deployment_runs", _col("signed_check_generation", sa.Integer(), nullable=True))
    op.add_column("deployment_runs", _col("signoff_state", sa.String(24), default=sa.text("'UNSIGNED'")))
    op.add_column("deployment_runs", _col("entry_config_revision", sa.Integer(), default=sa.text("1")))
    op.add_column("deployment_runs", _col("evidence_fingerprint", sa.String(64), default=sa.text("''")))
    op.execute("UPDATE deployment_runs SET signoff_state = 'SIGNED', signed_check_generation = 1 WHERE acceptance_signed_at IS NOT NULL")
    op.add_column("check_runs", _col("generation", sa.Integer(), default=sa.text("1")))
    op.alter_column("validation_attempts", "sandbox_job_id", type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=True)
    op.alter_column("validation_attempts", "deployment_job_id", type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=True)
    op.add_column("validation_attempts", _col("state_revision", sa.BigInteger(), default=sa.text("1")))
    op.add_column("validation_attempts", _col("run_generation", sa.Integer(), default=sa.text("1")))
    op.add_column("validation_attempts", _col("aggregate_state", sa.String(32), default=sa.text("'PENDING'")))
    op.add_column("validation_attempts", _col("current_stage", sa.String(32), default=sa.text("''")))
    op.add_column("validation_attempts", _col("last_transition_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE validation_attempts SET last_transition_at = updated_at")
    op.add_column("stage_operations", _col("revision", sa.BigInteger(), default=sa.text("1")))

    # 4. endpoints / preview_sessions
    op.alter_column("application_endpoints", "probe_status", type_=sa.String(32), existing_type=sa.String(24), existing_nullable=False)
    op.add_column("application_endpoints", _col("origin_key", sa.String(32), nullable=True))
    op.add_column("application_endpoints", _col("entry_kind", sa.String(16), default=sa.text("'web'")))
    op.add_column("application_endpoints", _col("required", sa.Boolean(), default=sa.true()))
    op.add_column("application_endpoints", _col("expect_status", postgresql.JSONB(), default=JSON_LIST_EMPTY))
    op.add_column("application_endpoints", _col("health_path", sa.String(256), default=sa.text("''")))
    op.add_column("application_endpoints", _col("tls_server_name", sa.String(128), default=sa.text("''")))
    op.add_column("application_endpoints", _col("last_probe_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("application_endpoints", _col("entry_revision", sa.Integer(), default=sa.text("1")))
    op.create_unique_constraint("application_endpoints_origin_key_key", "application_endpoints", ["origin_key"])
    op.execute(
        "UPDATE application_endpoints SET origin_key = substring(md5('vvp-origin:' || id::text || clock_timestamp()::text) from 1 for 20) WHERE origin_key IS NULL"
    )
    op.add_column("preview_sessions", _col("origin_key", sa.String(32), default=sa.text("''")))
    op.execute(
        "UPDATE preview_sessions p SET origin_key = e.origin_key FROM application_endpoints e WHERE p.endpoint_id = e.id AND e.origin_key IS NOT NULL"
    )

    # 5. audit_logs columns + backfill before trigger creation
    for col in [
        _col("event_id", sa.String(64), nullable=True),
        _col("schema_version", sa.String(16), default=sa.text("'1.0'")),
        _col("scope", sa.String(24), default=sa.text("'project'")),
        _col("project_scope_key", sa.String(96), default=sa.text("''")),
        _col("source", sa.String(32), default=sa.text("'api'")),
        _col("severity", sa.String(16), default=sa.text("'INFO'")),
        _col("outcome", sa.String(24), default=sa.text("'SUCCEEDED'")),
        _col("error_code", sa.String(96), default=sa.text("''")),
        _col("trace_id", sa.String(64), default=sa.text("''")),
        _col("task_id", sa.Integer(), nullable=True),
        _col("attempt_id", sa.Integer(), nullable=True),
        _col("job_id", sa.BigInteger(), nullable=True),
        _col("stage", sa.String(48), default=sa.text("''")),
        _col("actor_type", sa.String(16), default=sa.text("'user'")),
        _col("initiator_user_id", sa.Integer(), nullable=True),
        _col("user_agent", sa.String(160), default=sa.text("''")),
        _col("attributes", postgresql.JSONB(), default=JSON_EMPTY),
        _col("redaction_version", sa.String(16), default=sa.text("'1'")),
        _col("integrity_status", sa.String(24), default=sa.text("'VERIFIED'")),
        _col("prev_hash", sa.String(64), default=sa.text("''")),
        _col("row_hash", sa.String(64), default=sa.text("''")),
    ]:
        op.add_column("audit_logs", col)
    op.execute(
        """
        UPDATE audit_logs a SET
            event_id = substring(md5('vvp-legacy-audit:' || a.id::text) from 1 for 8) || '-' ||
                       substring(md5('vvp-legacy-audit:' || a.id::text) from 9 for 4) || '-' ||
                       substring(md5('vvp-legacy-audit:' || a.id::text) from 13 for 4) || '-' ||
                       substring(md5('vvp-legacy-audit:' || a.id::text) from 17 for 4) || '-' ||
                       substring(md5('vvp-legacy-audit:' || a.id::text) from 21 for 12),
            scope = CASE WHEN a.project_id IS NULL THEN 'legacy' ELSE 'project' END,
            project_scope_key = CASE WHEN a.project_id IS NULL THEN 'legacy-null-project' ELSE 'project:' || a.project_id::text || ':' || COALESCE(p.key, '') END,
            actor_type = CASE WHEN a.user_id IS NOT NULL OR a.username <> 'system' THEN 'user' ELSE 'service' END,
            initiator_user_id = a.user_id,
            integrity_status = 'LEGACY'
        FROM (SELECT id, key FROM projects) p
        WHERE (a.project_id IS NULL OR p.id = a.project_id)
        """
    )
    # 上面 FROM projects 对 project_id IS NULL 的行只做有限匹配；补一次全量兜底更新确保所有行都有 event_id 与 scope
    op.execute(
        """
        UPDATE audit_logs a SET
            event_id = COALESCE(a.event_id,
                substring(md5('vvp-legacy-audit:' || a.id::text) from 1 for 8) || '-' ||
                substring(md5('vvp-legacy-audit:' || a.id::text) from 9 for 4) || '-' ||
                substring(md5('vvp-legacy-audit:' || a.id::text) from 13 for 4) || '-' ||
                substring(md5('vvp-legacy-audit:' || a.id::text) from 17 for 4) || '-' ||
                substring(md5('vvp-legacy-audit:' || a.id::text) from 21 for 12)),
            scope = CASE WHEN a.project_id IS NULL THEN 'legacy' ELSE 'project' END,
            project_scope_key = CASE WHEN a.project_id IS NULL THEN 'legacy-null-project' ELSE 'project:' || a.project_id::text END,
            integrity_status = 'LEGACY'
        WHERE a.event_id IS NULL OR a.project_scope_key = ''
        """
    )
    op.create_unique_constraint("audit_logs_event_id_key", "audit_logs", ["event_id"])
    op.create_index("ix_audit_project_task_time", "audit_logs", ["project_id", "task_id", "created_at"])
    op.create_index("ix_audit_project_attempt_time", "audit_logs", ["project_id", "attempt_id", "created_at"])
    op.create_index("ix_audit_scope_created", "audit_logs", ["scope", "created_at"])
    op.create_index("ix_audit_trace", "audit_logs", ["trace_id"], postgresql_where=sa.text("trace_id <> ''"))
    op.create_index("ix_audit_error_code", "audit_logs", ["error_code"], postgresql_where=sa.text("error_code <> ''"))

    # 6. new tables
    op.create_table(
        "task_action_records",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("validation_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("run_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column("response", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("task_id", "action", "request_key", name="uq_task_action_request"),
    )
    op.create_index("ix_task_action_task_created", "task_action_records", ["task_id", "created_at"])

    op.create_table(
        "diagnostic_events",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("origin", sa.String(32), nullable=False, server_default=""),
        sa.Column("source", sa.String(32), nullable=False, server_default=""),
        sa.Column("source_seq", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("project_scope_key", sa.String(96), nullable=False, server_default=""),
        sa.Column("scope", sa.String(24), nullable=False, server_default="project"),
        sa.Column("actor_type", sa.String(16), nullable=False, server_default="service"),
        sa.Column("actor_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("initiator_user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(64), nullable=False, server_default=""),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("attempt_id", sa.Integer(), nullable=True),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column("job_attempt_no", sa.Integer(), nullable=True),
        sa.Column("sandbox_id", sa.Integer(), nullable=True),
        sa.Column("deployment_run_id", sa.Integer(), nullable=True),
        sa.Column("check_run_id", sa.Integer(), nullable=True),
        sa.Column("endpoint_id", sa.Integer(), nullable=True),
        sa.Column("node_id", sa.Integer(), nullable=True),
        sa.Column("trace_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("request_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("span_id", sa.String(16), nullable=False, server_default=""),
        sa.Column("operation_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("stage", sa.String(48), nullable=False, server_default=""),
        sa.Column("event_type", sa.String(96), nullable=False),
        sa.Column("action", sa.String(64), nullable=False, server_default=""),
        sa.Column("severity", sa.String(16), nullable=False, server_default="INFO"),
        sa.Column("outcome", sa.String(24), nullable=False, server_default="UNKNOWN"),
        sa.Column("error_code", sa.String(96), nullable=False, server_default=""),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("object_type", sa.String(64), nullable=False, server_default=""),
        sa.Column("object_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("attributes", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("evidence_refs", postgresql.JSONB(), nullable=False, server_default=JSON_LIST_EMPTY),
        sa.Column("redaction_version", sa.String(16), nullable=False, server_default="1"),
        sa.Column("integrity_status", sa.String(24), nullable=False, server_default="VERIFIED"),
        sa.Column("audit_id", sa.BigInteger(), nullable=True),
        sa.Column("job_event_id", sa.BigInteger(), nullable=True),
    )
    op.create_unique_constraint("diagnostic_events_event_id_key", "diagnostic_events", ["event_id"])
    for name, cols, where in [
        ("ix_diag_proj_time_ev", ["project_id", "occurred_at", "event_id"], None),
        ("ix_diag_proj_cat_time", ["project_id", "category", "occurred_at", "event_id"], None),
        ("ix_diag_proj_task_time", ["project_id", "task_id", "occurred_at", "event_id"], None),
        ("ix_diag_proj_attempt_time", ["project_id", "attempt_id", "occurred_at", "event_id"], None),
        ("ix_diag_scope_time", ["scope", "occurred_at", "event_id"], None),
        ("ix_diag_trace_time", ["trace_id", "occurred_at"], "trace_id <> ''"),
        ("ix_diag_error_time", ["project_id", "error_code", "occurred_at"], "error_code <> ''"),
        ("ix_diag_job_time", ["job_id", "occurred_at"], "job_id IS NOT NULL"),
        ("ix_diag_request_id", ["request_id"], "request_id <> ''"),
        ("ix_diag_operation_id", ["operation_id"], "operation_id <> ''"),
        ("ix_diag_observed_id", ["observed_at", "id"], None),
    ]:
        op.create_index(name, "diagnostic_events", cols, postgresql_where=sa.text(where) if where else None)

    op.create_table(
        "diagnostic_exports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("project_scope_key", sa.String(96), nullable=False, server_default=""),
        sa.Column("scope", sa.String(16), nullable=False, server_default="project"),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("attempt_ids", postgresql.JSONB(), nullable=False, server_default=JSON_LIST_EMPTY),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("from_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("to_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("categories", postgresql.JSONB(), nullable=False, server_default=JSON_LIST_EMPTY),
        sa.Column("formats", postgresql.JSONB(), nullable=False, server_default=JSON_LIST_EMPTY),
        sa.Column("detail", sa.String(16), nullable=False, server_default="standard"),
        sa.Column("filters", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("high_watermark", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("state", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("file_path", sa.String(512), nullable=False, server_default=""),
        sa.Column("file_name", sa.String(256), nullable=False, server_default=""),
        sa.Column("file_size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("file_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("manifest", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("coverage", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("error", postgresql.JSONB(), nullable=False, server_default=JSON_EMPTY),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column("requested_by", sa.Integer(), nullable=True),
        sa.Column("requester_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_unique_constraint("diagnostic_exports_idempotency_key_key", "diagnostic_exports", ["idempotency_key"])
    op.create_index("ix_export_project_created", "diagnostic_exports", ["project_id", "created_at", "id"])
    op.create_index("ix_export_state_created", "diagnostic_exports", ["state", "created_at"])
    op.create_index("ix_export_expires", "diagnostic_exports", ["expires_at"])

    op.create_table(
        "acceptance_signoffs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("deployment_run_id", sa.Integer(), sa.ForeignKey("deployment_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("check_run_id", sa.Integer(), nullable=True),
        sa.Column("entry_config_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("binding_fingerprint", sa.String(64), nullable=False, server_default=""),
        sa.Column("verdict", sa.String(16), nullable=False, server_default=""),
        sa.Column("signed_by", sa.Integer(), nullable=True),
        sa.Column("signed_by_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidation_reason", sa.String(128), nullable=False, server_default=""),
        sa.UniqueConstraint("deployment_run_id", "generation", name="uq_signoff_run_generation"),
    )
    op.create_index("ix_signoff_project_time", "acceptance_signoffs", ["project_id", "signed_at"])
    op.execute(
        """
        INSERT INTO acceptance_signoffs
            (project_id, deployment_run_id, generation, entry_config_revision, binding_fingerprint,
             signed_by, signed_by_name, signed_at)
        SELECT r.project_id, r.id, r.check_generation, r.entry_config_revision, r.evidence_fingerprint,
               r.acceptance_signed_by, COALESCE(u.username, ''), r.acceptance_signed_at
        FROM deployment_runs r LEFT JOIN users u ON u.id = r.acceptance_signed_by
        WHERE r.acceptance_signed_at IS NOT NULL
        ON CONFLICT DO NOTHING
        """
    )

    op.create_table(
        "access_tickets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("endpoint_id", sa.Integer(), sa.ForeignKey("application_endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sandbox_id", sa.Integer(), sa.ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="bootstrap"),
        sa.Column("label", sa.String(80), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_unique_constraint("access_tickets_token_hash_key", "access_tickets", ["token_hash"])
    op.create_index("ix_access_ticket_endpoint_kind", "access_tickets", ["endpoint_id", "kind"])
    op.create_index("ix_access_ticket_expires", "access_tickets", ["expires_at"])

    op.create_table(
        "access_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("endpoint_id", sa.Integer(), sa.ForeignKey("application_endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sandbox_id", sa.Integer(), sa.ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("preview_id", sa.String(36), sa.ForeignKey("preview_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("ticket_id", sa.String(36), sa.ForeignKey("access_tickets.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="user"),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_unique_constraint("access_sessions_token_hash_key", "access_sessions", ["token_hash"])
    op.create_index("ix_access_session_endpoint_user", "access_sessions", ["endpoint_id", "user_id"])
    op.create_index("ix_access_session_user", "access_sessions", ["user_id"])
    op.create_index("ix_access_session_expires", "access_sessions", ["expires_at"])

    # 7. immutability triggers (after backfill)
    op.execute(
        """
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
    )
    op.execute("CREATE TRIGGER trg_audit_logs_immutable BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable_guard()")
    op.execute("CREATE TRIGGER trg_audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_immutable_guard()")


def downgrade():
    for stmt in [
        "DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs",
        "DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs",
        "DROP FUNCTION IF EXISTS audit_logs_immutable_guard()",
    ]:
        op.execute(stmt)

    op.drop_table("access_sessions")
    op.drop_table("access_tickets")
    op.drop_table("acceptance_signoffs")
    op.drop_table("diagnostic_exports")
    op.drop_table("diagnostic_events")
    op.drop_table("task_action_records")

    for name in ["ix_audit_error_code", "ix_audit_trace", "ix_audit_scope_created", "ix_audit_project_attempt_time", "ix_audit_project_task_time"]:
        op.drop_index(name, table_name="audit_logs")
    op.drop_constraint("audit_logs_event_id_key", "audit_logs", type_="unique")
    for col in [
        "row_hash", "prev_hash", "integrity_status", "redaction_version", "attributes", "user_agent",
        "initiator_user_id", "actor_type", "stage", "job_id", "attempt_id", "task_id", "trace_id",
        "error_code", "outcome", "severity", "source", "project_scope_key", "scope", "schema_version", "event_id",
    ]:
        op.drop_column("audit_logs", col)

    op.drop_column("preview_sessions", "origin_key")
    op.drop_constraint("application_endpoints_origin_key_key", "application_endpoints", type_="unique")
    for col in ["entry_revision", "last_probe_at", "tls_server_name", "health_path", "expect_status", "required", "entry_kind", "origin_key"]:
        op.drop_column("application_endpoints", col)
    op.alter_column("application_endpoints", "probe_status", type_=sa.String(24), existing_type=sa.String(32), existing_nullable=False)

    op.alter_column("validation_attempts", "sandbox_job_id", type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=True)
    op.alter_column("validation_attempts", "deployment_job_id", type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=True)
    op.drop_column("stage_operations", "revision")
    for col in ["last_transition_at", "current_stage", "aggregate_state", "run_generation", "state_revision"]:
        op.drop_column("validation_attempts", col)
    op.drop_column("check_runs", "generation")
    for col in ["evidence_fingerprint", "entry_config_revision", "signoff_state", "signed_check_generation", "check_generation"]:
        op.drop_column("deployment_runs", col)

    for name in ["ix_log_file_path", "ix_log_file_attempt", "ix_log_file_project_created"]:
        op.drop_index(name, table_name="log_files")
    for col in ["state", "protected", "retention_class", "redaction_version", "ended_at", "started_at", "byte_end", "segment_seq", "source", "kind", "deployment_run_id", "attempt_id", "task_id"]:
        op.drop_column("log_files", col)
    op.drop_constraint("log_files_sandbox_id_fkey", "log_files", type_="foreignkey")
    op.drop_constraint("log_files_job_id_fkey", "log_files", type_="foreignkey")
    op.execute("DELETE FROM log_files WHERE project_id IS NULL")
    op.alter_column("log_files", "project_id", existing_type=sa.Integer(), nullable=False)
    op.drop_constraint("log_files_project_id_fkey", "log_files", type_="foreignkey")
    op.create_foreign_key("log_files_project_id_fkey", "log_files", "projects", ["project_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("log_files_job_id_fkey", "log_files", "jobs", ["job_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("log_files_sandbox_id_fkey", "log_files", "sandboxes", ["sandbox_id"], ["id"], ondelete="CASCADE")

    op.drop_constraint("job_events_event_id_key", "job_events", type_="unique")
    for col in ["occurred_at", "error_code", "outcome", "severity", "event_id"]:
        op.drop_column("job_events", col)
    op.drop_column("jobs", "context")
    for col in ["finalization_generation", "finalize_error", "phases", "sha256_actual", "finalize_job_id"]:
        op.drop_column("upload_sessions", col)
    for col in ["finalize_error", "finalize_job_id"]:
        op.drop_column("artifacts", col)
