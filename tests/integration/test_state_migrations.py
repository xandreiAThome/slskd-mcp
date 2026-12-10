"""Migrating state.db at server start: backups, a newer database, and the migrations themselves.

An older or newer build is stood in for by a copy of the migrations with an extra revision.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from slskd_mcp.errors import ConfigError, StateTooNew
from slskd_mcp.state import MIGRATIONS, Store, check_openable
from tests.fakes.downloads import a_download
from tests.fakes.migrations import add_revision, copy_of_migrations, head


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


def test_check_openable_refuses_a_revision_this_build_does_not_know(tmp_path: Path):
    db = tmp_path / "state.db"
    check_openable(db)  # no state.db yet
    assert not db.exists(), "checking doesn't create it"
    Store.open(db).close()
    check_openable(db)
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(db, migrations=newer).close()

    with pytest.raises(StateTooNew) as raised:
        check_openable(db)

    assert raised.value.revision == "ffff00000009"


def test_check_openable_accepts_an_empty_database(tmp_path: Path):
    db = tmp_path / "state.db"
    db.touch()

    check_openable(db)


def test_a_state_db_that_isnt_a_database_cant_be_opened(tmp_path: Path):
    db = tmp_path / "state.db"
    db.write_bytes(b"not a database, just some bytes" * 100)

    with pytest.raises(ConfigError) as raised:
        check_openable(db)
    with pytest.raises(ConfigError):
        Store.open(db)

    assert "can't be opened" in raised.value.problem


# --- The migrations themselves (also run by CI's Alembic check) ------------------------


def alembic_config(db: Path) -> AlembicConfig:
    config = AlembicConfig()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    return config


def check_matches_the_models(config: AlembicConfig) -> None:
    """Alembic's autogenerate compare, through the migrations' own env.py: raises when the
    upgraded schema differs from the models."""
    command.check(config)


def test_upgrading_from_empty_matches_the_models(tmp_path: Path):
    db = tmp_path / "state.db"
    config = alembic_config(db)
    command.upgrade(config, "head")

    check_matches_the_models(config)


def test_each_revision_upgrades_from_the_previous_one(tmp_path: Path):
    db = tmp_path / "state.db"
    config = alembic_config(db)
    command.upgrade(config, "head")
    scripts = ScriptDirectory.from_config(config)
    for script in scripts.walk_revisions():
        command.downgrade(config, script.down_revision or "base")  # pyright: ignore[reportArgumentType]
        command.upgrade(config, script.revision)
    command.upgrade(config, "head")

    check_matches_the_models(config)


def test_a_flag_saved_before_allow_duplicate_reads_back_false(tmp_path: Path):
    db = tmp_path / "state.db"
    config = alembic_config(db)
    command.upgrade(config, "head")
    command.downgrade(config, "c9e5a13d7f20")  # before allow_duplicate on a Flag
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO flag (id, kind, subject, reason, raised_at, genres, attempts) "
            "VALUES ('fl-old', 'weak-match', 's', 'r', '2026-12-01 12:00:00', '[]', 0)"
        )

    command.upgrade(config, "head")

    [flag] = Store.open(db).flags()
    assert flag.allow_duplicate is False
