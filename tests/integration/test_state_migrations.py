"""Migrating state.db at server start: backups, a newer database, and the migrations themselves.

An older or newer build is stood in for by a copy of the migrations with an extra revision.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from slskd_mcp.errors import StateTooNew
from slskd_mcp.state import MIGRATIONS, Store, newer_revision
from slskd_mcp.state._models import Base
from tests.integration.test_state import a_download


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


def backups(db: Path) -> list[str]:
    return sorted(p.name for p in db.parent.glob("state.db.bak-*"))


def test_a_new_state_db_needs_no_backup(tmp_path: Path):
    db = tmp_path / "state.db"

    Store.open(db).close()
    Store.open(db).close()

    assert backups(db) == []


def test_a_pending_migration_backs_up_state_db_first(tmp_path: Path):
    db = tmp_path / "state.db"
    store = Store.open(db)
    store.save_download(a_download())
    store.close()
    old = head(MIGRATIONS)
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "aaaa00000001")

    Store.open(db, migrations=newer).close()

    assert backups(db) == [f"state.db.bak-{old}"]
    assert Store.open(tmp_path / f"state.db.bak-{old}").downloads() == [a_download()]
    assert Store.open(db, migrations=newer).downloads() == [a_download()], "data survives"


def test_only_the_latest_backup_is_kept(tmp_path: Path):
    db = tmp_path / "state.db"
    Store.open(db).close()
    migrations = copy_of_migrations(tmp_path)
    add_revision(migrations, "aaaa00000001")
    Store.open(db, migrations=migrations).close()
    add_revision(migrations, "aaaa00000002")

    Store.open(db, migrations=migrations).close()

    assert backups(db) == ["state.db.bak-aaaa00000001"]


def test_a_state_db_from_a_newer_build_is_refused_and_left_alone(tmp_path: Path):
    db = tmp_path / "state.db"
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(db, migrations=newer).close()
    before = db.read_bytes()

    with pytest.raises(StateTooNew) as raised:
        Store.open(db)

    assert raised.value.revision == "ffff00000009"
    assert str(raised.value) == (
        "state.db was written by a newer slskd-mcp (revision ffff00000009); "
        "upgrade, or restore a backup"
    )
    assert db.read_bytes() == before
    assert backups(db) == []


def test_newer_revision_names_a_revision_this_build_does_not_know(tmp_path: Path):
    db = tmp_path / "state.db"
    assert newer_revision(db) is None, "no state.db yet"
    assert not db.exists(), "checking doesn't create it"
    Store.open(db).close()
    assert newer_revision(db) is None
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(db, migrations=newer).close()

    assert newer_revision(db) == "ffff00000009"


# --- The migrations themselves (also run by CI's Alembic check) ------------------------


def alembic_config(db: Path) -> AlembicConfig:
    config = AlembicConfig()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    return config


def schema_drift(db: Path) -> list[object]:
    with create_engine(f"sqlite:///{db}").connect() as conn:
        return list(compare_metadata(MigrationContext.configure(conn), Base.metadata))


def test_upgrading_from_empty_matches_the_models(tmp_path: Path):
    db = tmp_path / "state.db"
    command.upgrade(alembic_config(db), "head")

    assert schema_drift(db) == []


def test_each_revision_upgrades_from_the_previous_one(tmp_path: Path):
    db = tmp_path / "state.db"
    config = alembic_config(db)
    command.upgrade(config, "head")
    scripts = ScriptDirectory.from_config(config)
    for script in scripts.walk_revisions():
        command.downgrade(config, script.down_revision or "base")  # pyright: ignore[reportArgumentType]
        command.upgrade(config, script.revision)
    command.upgrade(config, "head")

    assert schema_drift(db) == []
