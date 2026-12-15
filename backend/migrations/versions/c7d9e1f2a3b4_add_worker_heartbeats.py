"""add worker heartbeats for observability

P7-05：Worker 周期写入心跳，/metrics 输出 vvp_worker_up 与心跳年龄；
没有该表时只能依赖任务心跳，Worker 空闲时无法判断存活。

Revision ID: c7d9e1f2a3b4
Revises: a1f2c3d4e5f6
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "c7d9e1f2a3b4"
down_revision = "a1f2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=64), primary_key=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_job_id", sa.Integer(), nullable=True),
        sa.Column("current_stage", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("pid", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
