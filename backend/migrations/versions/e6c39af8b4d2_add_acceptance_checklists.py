"""Bind deployments to immutable checklist versions and record signatures.

Revision ID: e6c39af8b4d2
Revises: d4e6f8a1b2c3
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e6c39af8b4d2"
down_revision = "d4e6f8a1b2c3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "acceptance_checklists",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_version_id", sa.Integer, sa.ForeignKey("product_versions.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("items", postgresql.JSONB, nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("product_version_id", "version", name="uq_acceptance_checklist_version"),
    )
    op.add_column("deployment_runs", sa.Column("checklist_id", sa.Integer, sa.ForeignKey("acceptance_checklists.id")))
    op.add_column("deployment_runs", sa.Column("acceptance_signed_at", sa.DateTime(timezone=True)))
    op.add_column("deployment_runs", sa.Column("acceptance_signed_by", sa.Integer, sa.ForeignKey("users.id")))
    op.add_column("acceptance_records", sa.Column("evidence_artifact_id", sa.Integer, sa.ForeignKey("artifacts.id")))
    op.add_column("acceptance_records", sa.Column("evidence_sha256", sa.String(64)))


def downgrade():
    op.drop_column("acceptance_records", "evidence_sha256")
    op.drop_column("acceptance_records", "evidence_artifact_id")
    op.drop_column("deployment_runs", "acceptance_signed_by")
    op.drop_column("deployment_runs", "acceptance_signed_at")
    op.drop_column("deployment_runs", "checklist_id")
    op.drop_table("acceptance_checklists")
