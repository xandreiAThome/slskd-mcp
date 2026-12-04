"""Track pinned_edition on download and flag.

Revision ID: b8d4f02c6e19
Revises: a7c3e91b4d82
Create Date: 2026-12-04 19:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8d4f02c6e19"
down_revision: str | Sequence[str] | None = "a7c3e91b4d82"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("pinned_edition", sa.Boolean(), server_default="0", nullable=False)
        )
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("pinned_edition", sa.Boolean(), server_default="0", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.drop_column("pinned_edition")
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("pinned_edition")
