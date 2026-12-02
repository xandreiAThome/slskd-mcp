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

from slskd_mcp.errors import StateTooNew

MIGRATIONS = Path(__file__).parent / "migrations"
BACKUP_PREFIX = ".bak-"


def _config(migrations: Path) -> AlembicConfig:
    config = AlembicConfig()
    config.set_main_option("script_location", str(migrations))
    return config


def _scripts(migrations: Path) -> ScriptDirectory:
    return ScriptDirectory.from_config(_config(migrations))


def newer_revision(db: Path, migrations: Path = MIGRATIONS) -> str | None:
    """The revision of `db` when this build doesn't know it; None otherwise. Read-only: a
    missing file is not created."""
    if not db.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
            rows: list[tuple[str]] = conn.execute(
                "SELECT version_num FROM alembic_version"
            ).fetchall()
    except sqlite3.DatabaseError:
        return None  # no alembic_version table yet (an empty database), or not SQLite at all
    known = {s.revision for s in _scripts(migrations).walk_revisions()}
    unknown = [r for (r,) in rows if r not in known]
    return unknown[0] if unknown else None


def migrate(engine: Engine, db: Path, migrations: Path = MIGRATIONS) -> None:
    """Bring `db` to this build's head revision.

    Raises StateTooNew, touching nothing, when `db` is at a revision this build doesn't know.
    Before applying a pending migration to an existing database, copies it to
    `state.db.bak-<old revision>`, keeping only that latest backup.
    """
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    scripts = _scripts(migrations)
    if current is not None and current not in {s.revision for s in scripts.walk_revisions()}:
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
