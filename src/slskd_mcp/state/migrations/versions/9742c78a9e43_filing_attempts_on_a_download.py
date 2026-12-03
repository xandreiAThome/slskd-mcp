"""How many times in a row a Download has failed to file.

Revision ID: 9742c78a9e43
Revises: a22ba0916fc9
Create Date: 2026-12-03 10:30:44.401623
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9742c78a9e43"
down_revision: str | Sequence[str] | None = "a22ba0916fc9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("filing_attempts", sa.Integer(), server_default="0", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("filing_attempts")
