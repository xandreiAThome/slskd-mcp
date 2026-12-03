"""A missing-release override download has no Top-level genre until its Release resolves.

Revision ID: d7f2a91c3e55
Revises: c41d7e2b9a10
Create Date: 2026-12-03 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7f2a91c3e55"
down_revision: str | Sequence[str] | None = "c41d7e2b9a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.alter_column("top_genre", existing_type=sa.String(), nullable=True)
    op.execute("UPDATE download SET top_genre = NULL WHERE top_genre = ''")


def downgrade() -> None:
    op.execute("UPDATE download SET top_genre = '' WHERE top_genre IS NULL")
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.alter_column("top_genre", existing_type=sa.String(), nullable=False)
