"""Drop top_genre columns from download, flag, and unavailable (ADR 0004).

Revision ID: a7c3e91b4d82
Revises: f4b19c7d2e60
Create Date: 2026-12-04 00:25:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e91b4d82"
down_revision: str | Sequence[str] | None = "f4b19c7d2e60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("top_genre")
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.drop_column("top_genre")
    with op.batch_alter_table("unavailable", schema=None) as batch_op:
        batch_op.drop_column("top_genre")


def downgrade() -> None:
    with op.batch_alter_table("unavailable", schema=None) as batch_op:
        batch_op.add_column(sa.Column("top_genre", sa.String(), server_default="", nullable=False))
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.add_column(sa.Column("top_genre", sa.String(), nullable=True))
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(sa.Column("top_genre", sa.String(), nullable=True))
