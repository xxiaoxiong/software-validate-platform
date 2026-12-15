"""add knowledge notes (P6-12 常见问题与修复方案)

Revision ID: d4e6f8a1b2c3
Revises: c7d9e1f2a3b4
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d4e6f8a1b2c3"
down_revision = "c7d9e1f2a3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_notes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("symptom", sa.Text(), nullable=False, server_default=""),
        sa.Column("cause", sa.Text(), nullable=False, server_default=""),
        sa.Column("remediation", sa.Text(), nullable=False, server_default=""),
        sa.Column("tags", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("report_id", sa.Integer(), sa.ForeignKey("reports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deployment_run_id", sa.Integer(), sa.ForeignKey("deployment_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_knowledge_notes_project", "knowledge_notes", ["project_id"])
    op.create_index("ix_knowledge_notes_report", "knowledge_notes", ["report_id"])


def downgrade() -> None:
    op.drop_index("ix_knowledge_notes_report", table_name="knowledge_notes")
    op.drop_index("ix_knowledge_notes_project", table_name="knowledge_notes")
    op.drop_table("knowledge_notes")
