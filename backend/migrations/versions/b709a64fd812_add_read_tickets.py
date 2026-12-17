"""Persist single-use tickets for asset downloads and event streams."""
import sqlalchemy as sa
from alembic import op

revision = "b709a64fd812"
down_revision = "a61fb2d539e4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "read_tickets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("object_id", sa.BigInteger, nullable=False),
        sa.Column("target_path", sa.String(512), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_read_tickets_expires_at", "read_tickets", ["expires_at"])
    op.create_index("ix_read_tickets_user_id", "read_tickets", ["user_id"])


def downgrade():
    op.drop_table("read_tickets")
