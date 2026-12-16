"""Persist validation tasks and asset revisions.

Revision ID: f1a84ce30d7b
Revises: e6c39af8b4d2
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f1a84ce30d7b"
down_revision = "e6c39af8b4d2"
branch_labels = None
depends_on = None


def timestamps():
    return [sa.Column(field, sa.DateTime(timezone=True), nullable=False) for field in ("created_at", "updated_at")]


def upgrade():
    op.create_table(
        "validation_tasks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        *timestamps(),
        sa.UniqueConstraint("project_id", "created_by", "request_key", name="uq_validation_task_request"),
    )
    op.create_table(
        "validation_attempts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("validation_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("request_key", sa.String(64), nullable=False),
        sa.Column("binding", postgresql.JSONB, nullable=False),
        sa.Column("compatibility_run_id", sa.Integer, sa.ForeignKey("compatibility_runs.id"), unique=True),
        sa.Column("plan_id", sa.Integer, sa.ForeignKey("reproduction_plans.id"), unique=True),
        sa.Column("sandbox_id", sa.Integer, sa.ForeignKey("sandboxes.id"), unique=True),
        sa.Column("sandbox_job_id", sa.Integer, sa.ForeignKey("jobs.id")),
        sa.Column("deployment_run_id", sa.Integer, sa.ForeignKey("deployment_runs.id"), unique=True),
        sa.Column("deployment_job_id", sa.Integer, sa.ForeignKey("jobs.id")),
        *timestamps(),
        sa.UniqueConstraint("task_id", "revision", name="uq_validation_attempt_revision"),
        sa.UniqueConstraint("task_id", "request_key", name="uq_validation_attempt_request"),
    )


def downgrade():
    op.drop_table("validation_attempts")
    op.drop_table("validation_tasks")
