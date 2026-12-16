"""Allow attempts to retain the full manual-recovery terminal state.

Revision ID: a61fb2d539e4
Revises: 2ab7f360c239
"""
import sqlalchemy as sa
from alembic import op

revision = "a61fb2d539e4"
down_revision = "2ab7f360c239"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("job_attempts", "status", existing_type=sa.String(16), type_=sa.String(24))


def downgrade():
    connection = op.get_bind()
    has_recovery = connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM job_attempts WHERE length(status) > 16)"))
    if has_recovery:
        raise RuntimeError("Restore a database backup before the upgrade to preserve manual recovery records")
    op.alter_column("job_attempts", "status", existing_type=sa.String(24), type_=sa.String(16))
