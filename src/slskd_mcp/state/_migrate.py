"""Alembic at server start: refuse a newer state.db, back up an older one, then upgrade."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

from slskd_mcp.errors import ConfigError, StateTooNew

MIGRATIONS = Path(__file__).parent / "migrations"
BACKUP_PREFIX = ".bak-"


def _config(migrations: Path) -> AlembicConfig:
    config = AlembicConfig()
    config.set_main_option("script_location", str(migrations))
    return config


def _scripts(migrations: Path) -> ScriptDirectory:
    return ScriptDirectory.from_config(_config(migrations))


def _known_revisions(scripts: ScriptDirectory) -> set[str]:
    return {s.revision for s in scripts.walk_revisions()}


def cant_open(db: Path, detail: str, fix: str) -> ConfigError:
    return ConfigError(
        f"state.db in the data folder {db.parent} can't be opened ({detail}); {fix}",
        key="data_dir",
    )


def check_openable(db: Path, migrations: Path = MIGRATIONS) -> None:
    """Check that `Store.open` would accept `db`, without creating or changing it.

    Raises StateTooNew when a newer slskd-mcp wrote it, and ConfigError when it isn't a SQLite
    database. A missing or empty database passes: opening creates its tables.
    """
    if not db.is_file():
        return
    try:
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
            has_version = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
            ).fetchone()
            rows: list[tuple[str]] = (
                conn.execute("SELECT version_num FROM alembic_version").fetchall()
                if has_version
                else []
            )
    except sqlite3.DatabaseError as e:
        raise cant_open(
            db, str(e), "restore a state.db.bak-* backup there, or move state.db aside"
        ) from e
    known = _known_revisions(_scripts(migrations))
    for (revision,) in rows:
        if revision not in known:
            raise StateTooNew(revision)


def migrate(engine: Engine, db: Path, migrations: Path = MIGRATIONS) -> None:
    """Bring `db` to this build's head revision.

    Raises StateTooNew, touching nothing, when `db` is at a revision this build doesn't know.
    Before applying a pending migration to an existing database, copies it to
    `state.db.bak-<old revision>`, keeping only that latest backup.
    """
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    scripts = _scripts(migrations)
    if current is not None and current not in _known_revisions(scripts):
        raise StateTooNew(current)
    if current == scripts.get_current_head():
        return
    if current is not None:
        _back_up(db, current)
    with engine.begin() as conn:
        config = _config(migrations)
        config.attributes["connection"] = conn
        command.upgrade(config, "head")


def _back_up(db: Path, revision: str) -> None:
    backup = db.with_name(f"{db.name}{BACKUP_PREFIX}{revision}")
    shutil.copy2(db, backup)
    for old in db.parent.glob(f"{db.name}{BACKUP_PREFIX}*"):
        if old != backup:
            old.unlink(missing_ok=True)
