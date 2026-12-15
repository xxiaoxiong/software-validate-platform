"""widen reproduction plan state

复现计划存在 `DRAFT_MANUAL_REVIEW`（19 字符），原 VARCHAR(16) 无法写入，
该状态在“存在阻断原因、需要人工复核”时触发，属于真实缺陷修复。

Revision ID: a1f2c3d4e5f6
Revises: b4864077e8ce
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "a1f2c3d4e5f6"
down_revision = "b4864077e8ce"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "reproduction_plans",
        "state",
        type_=sa.String(length=32),
        existing_type=sa.String(length=16),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "reproduction_plans",
        "state",
        type_=sa.String(length=16),
        existing_type=sa.String(length=32),
        existing_nullable=False,
    )
