"""A single Track on a Download.

Revision ID: 8576ea721516
Revises: 6a3bcf0a16d3
Create Date: 2026-12-02 21:48:00.785945
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8576ea721516"
down_revision: str | Sequence[str] | None = "6a3bcf0a16d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(sa.Column("track", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("track")
