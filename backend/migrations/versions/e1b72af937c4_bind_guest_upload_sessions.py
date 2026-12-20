"""Bind resumable upload sessions to a Guest file destination."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "e1b72af937c4"
down_revision = "b709a64fd812"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("upload_sessions", sa.Column("guest_target", JSONB(), nullable=True))
    op.add_column("upload_sessions", sa.Column("guest_receipt", JSONB(), nullable=True))


def downgrade():
    # Older releases may only resume sessions intended for the project artifact library.
    op.execute("UPDATE upload_sessions SET state = 'ABORTED' WHERE jsonb_typeof(guest_target) = 'object' AND state IN ('INIT', 'UPLOADING')")
    op.drop_column("upload_sessions", "guest_receipt")
    op.drop_column("upload_sessions", "guest_target")
