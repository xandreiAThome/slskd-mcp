"""Flags, Unavailables and genre overrides.

Revision ID: a22ba0916fc9
Revises: 8576ea721516
Create Date: 2026-12-03 10:20:29.028664
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a22ba0916fc9"
down_revision: str | Sequence[str] | None = "8576ea721516"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "flag",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("raised_at", sa.DateTime(), nullable=False),
        sa.Column("release_id", sa.String(), nullable=True),
        sa.Column("release", sa.JSON(), nullable=True),
        sa.Column("track", sa.JSON(), nullable=True),
        sa.Column("staging_subfolder", sa.String(), nullable=True),
        sa.Column("request", sa.JSON(), nullable=True),
        sa.Column("top_genre", sa.String(), nullable=True),
        sa.Column("genres", sa.JSON(), nullable=False),
        sa.Column("discogs_id", sa.String(), nullable=True),
        sa.Column("discogs_url", sa.String(), nullable=True),
        sa.Column("elsewhere_url", sa.String(), nullable=True),
        sa.Column("last_tried", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flag")),
        sa.UniqueConstraint("subject", "kind", name=op.f("uq_flag_subject")),
    )
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_flag_release_id"), ["release_id"], unique=False)

    op.create_table(
        "genre_override",
        sa.Column("release_group_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("saved_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("release_group_id", name=op.f("pk_genre_override")),
    )
    op.create_table(
        "unavailable",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("release_id", sa.String(), nullable=False),
        sa.Column("release_group_id", sa.String(), nullable=False),
        sa.Column("recording_id", sa.String(), nullable=False),
        sa.Column("release", sa.JSON(), nullable=False),
        sa.Column("track", sa.JSON(), nullable=True),
        sa.Column("top_genre", sa.String(), nullable=False),
        sa.Column("near_miss", sa.JSON(), nullable=True),
        sa.Column("discogs_url", sa.String(), nullable=True),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_tried", sa.DateTime(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_unavailable")),
        sa.UniqueConstraint("release_id", "recording_id", name=op.f("uq_unavailable_release_id")),
    )
    with op.batch_alter_table("unavailable", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_unavailable_release_group_id"), ["release_group_id"], unique=False
        )

    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.add_column(sa.Column("missing_flag_id", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("download", schema=None) as batch_op:
        batch_op.drop_column("missing_flag_id")

    with op.batch_alter_table("unavailable", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_unavailable_release_group_id"))
    op.drop_table("unavailable")
    op.drop_table("genre_override")
    with op.batch_alter_table("flag", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_flag_release_id"))
    op.drop_table("flag")
