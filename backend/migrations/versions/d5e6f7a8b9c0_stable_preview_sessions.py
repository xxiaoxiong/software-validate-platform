"""Add sealed token storage for stable preview URLs.

Revision ID: d5e6f7a8b9c0
Revises: c3d4e5f6a7b8
"""
import sqlalchemy as sa
from alembic import op

revision = "d5e6f7a8b9c0"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("preview_sessions", sa.Column("token_sealed", sa.String(512), nullable=False, server_default=""))


def downgrade():
    op.drop_column("preview_sessions", "token_sealed")
