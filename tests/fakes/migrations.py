"""Copies of the Alembic migrations with extra revisions, standing in for an older or newer
build."""

from __future__ import annotations

import shutil
from pathlib import Path

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from slskd_mcp.state import MIGRATIONS


def copy_of_migrations(tmp_path: Path) -> Path:
    copy = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def head(migrations: Path) -> str:
    config = AlembicConfig()
    config.set_main_option("script_location", str(migrations))
    found = ScriptDirectory.from_config(config).get_current_head()
    assert found is not None
    return found


def add_revision(migrations: Path, revision: str) -> None:
    """A later build's migration: adds an empty table."""
    down = head(migrations)
    (migrations / "versions" / f"{revision}_later.py").write_text(
        f'''
import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("later_{revision}", sa.Column("id", sa.Integer(), primary_key=True))


def downgrade() -> None:
    op.drop_table("later_{revision}")
'''
    )
