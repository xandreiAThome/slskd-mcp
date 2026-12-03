"""A Download keeps what fallback and stall detection need: the Candidates tried, the uploaders
that failed, a waiting fallback, and when bytes last moved.

Revision ID: e3a8c5d1f07b
Revises: d7f2a91c3e55
Create Date: 2026-12-03 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e3a8c5d1f07b"
down_revision: str | Sequence[str] | None = "d7f2a91c3e55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(sa.Column("attempts", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(
            sa.Column("excluded_uploaders", sa.JSON(), server_default="[]", nullable=False)
        )
        batch_op.add_column(
            sa.Column("awaiting_fallback", sa.Boolean(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("progress_bytes", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("progress_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("progress_at")
        batch_op.drop_column("progress_bytes")
        batch_op.drop_column("awaiting_fallback")
        batch_op.drop_column("excluded_uploaders")
        batch_op.drop_column("attempts")
