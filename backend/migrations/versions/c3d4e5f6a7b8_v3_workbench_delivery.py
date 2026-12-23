"""V3 workbench: task drafts, delivery bundles, stage operations, endpoints, manual sessions.

Revision ID: c3d4e5f6a7b8
Revises: e1b72af937c4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "c3d4e5f6a7b8"
down_revision = "e1b72af937c4"
branch_labels = None
depends_on = None


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade():
    op.add_column("validation_tasks", sa.Column("mode", sa.String(16), nullable=False, server_default="standard"))
    op.add_column("validation_tasks", sa.Column("draft", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("validation_tasks", sa.Column("draft_revision", sa.Integer, nullable=False, server_default="0"))
    op.add_column("validation_tasks", sa.Column("draft_updated_at", sa.DateTime(timezone=True)))

    op.create_table(
        "delivery_bundles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_version_id", sa.Integer, sa.ForeignKey("product_versions.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("state", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.Column("files", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("manifest_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("published_by", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        *_timestamps(),
        sa.Index("ix_delivery_bundle_project_version", "project_id", "product_version_id"),
    )

    op.add_column("deployment_runs", sa.Column("bundle_id", sa.Integer, sa.ForeignKey("delivery_bundles.id")))
    op.add_column("deployment_runs", sa.Column("bundle_manifest_sha256", sa.String(64), nullable=False, server_default=""))

    op.create_table(
        "stage_operations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", sa.Integer, sa.ForeignKey("validation_attempts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("job_id", sa.BigInteger, sa.ForeignKey("jobs.id")),
        sa.Column("progress", sa.Integer, nullable=False, server_default="0"),
        sa.Column("counters", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("recovery_hint", sa.Text, nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        *_timestamps(),
        sa.UniqueConstraint("attempt_id", "stage", name="uq_stage_operation_attempt_stage"),
        sa.Index("ix_stage_operation_attempt", "attempt_id", "id"),
    )

    op.create_table(
        "application_endpoints",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", sa.Integer, sa.ForeignKey("validation_attempts.id", ondelete="CASCADE")),
        sa.Column("sandbox_id", sa.Integer, sa.ForeignKey("sandboxes.id", ondelete="CASCADE")),
        sa.Column("deployment_run_id", sa.Integer, sa.ForeignKey("deployment_runs.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("protocol", sa.String(8), nullable=False, server_default="http"),
        sa.Column("guest_host", sa.String(64), nullable=False, server_default="127.0.0.1"),
        sa.Column("port", sa.Integer, nullable=False),
        sa.Column("path", sa.String(256), nullable=False, server_default="/"),
        sa.Column("source", sa.String(16), nullable=False, server_default="declared"),
        sa.Column("probe_status", sa.String(24), nullable=False, server_default="UNKNOWN"),
        sa.Column("probe_detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("access_state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id")),
        *_timestamps(),
        sa.Index("ix_application_endpoint_attempt", "attempt_id", "id"),
        sa.Index("ix_application_endpoint_sandbox", "sandbox_id", "id"),
    )

    op.add_column("preview_sessions", sa.Column("access_mode", sa.String(16), nullable=False, server_default="path"))
    op.add_column("preview_sessions", sa.Column("endpoint_id", sa.Integer, sa.ForeignKey("application_endpoints.id", ondelete="SET NULL")))
    op.add_column("preview_sessions", sa.Column("app_host", sa.String(200), nullable=False, server_default=""))

    op.create_table(
        "manual_installation_sessions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("attempt_id", sa.Integer, sa.ForeignKey("validation_attempts.id", ondelete="CASCADE")),
        sa.Column("sandbox_id", sa.Integer, sa.ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operator_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("operator_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("environment_fingerprint", sa.String(160), nullable=False, server_default=""),
        sa.Column("state", sa.String(20), nullable=False, server_default="ACTIVE"),
        sa.Column("steps", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("conclusion", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        *_timestamps(),
        sa.Index("ix_manual_session_attempt", "attempt_id", "id"),
    )


def downgrade():
    op.drop_table("manual_installation_sessions")
    op.drop_column("preview_sessions", "app_host")
    op.drop_column("preview_sessions", "endpoint_id")
    op.drop_column("preview_sessions", "access_mode")
    op.drop_table("application_endpoints")
    op.drop_table("stage_operations")
    op.drop_column("deployment_runs", "bundle_manifest_sha256")
    op.drop_column("deployment_runs", "bundle_id")
    op.drop_table("delivery_bundles")
    op.drop_column("validation_tasks", "draft_updated_at")
    op.drop_column("validation_tasks", "draft_revision")
    op.drop_column("validation_tasks", "draft")
    op.drop_column("validation_tasks", "mode")
