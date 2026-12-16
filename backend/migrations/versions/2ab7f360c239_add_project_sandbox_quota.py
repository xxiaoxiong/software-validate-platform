"""Add optional per-project sandbox admission limits.

Revision ID: 2ab7f360c239
Revises: f1a84ce30d7b
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "2ab7f360c239"
down_revision = "f1a84ce30d7b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("sandbox_quota", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))


def downgrade():
    op.drop_column("projects", "sandbox_quota")
