"""A Download can be held as a duplicate at filing, or allowed to be one.

Revision ID: f4b19c7d2e60
Revises: e3a8c5d1f07b
Create Date: 2026-12-03 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4b19c7d2e60"
down_revision: str | Sequence[str] | None = "e3a8c5d1f07b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("allow_duplicate", sa.Boolean(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("duplicate_of", sa.JSON(), server_default="[]", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("duplicate_of")
        batch_op.drop_column("allow_duplicate")
