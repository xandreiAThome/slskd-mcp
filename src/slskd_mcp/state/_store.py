"""`Store`: every read and write of state.db, in domain types."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from slskd_mcp.domain import (
    Candidate,
    Download,
    EnqueueFailure,
    Release,
    Track,
    TransferStatus,
)
from slskd_mcp.state._migrate import MIGRATIONS, cant_open, migrate
from slskd_mcp.state._models import DownloadRow

_release = TypeAdapter(Release)
_candidate = TypeAdapter(Candidate)
_enqueue_failures = TypeAdapter(list[EnqueueFailure])
_transfers = TypeAdapter(list[TransferStatus])
_track = TypeAdapter(Track)


class Store:
    """state.db in the data folder. Local SQLite calls are short, so they are synchronous."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @classmethod
    def open(cls, db: Path, *, migrations: Path = MIGRATIONS) -> Store:
        """Open `db`, creating it and its folder if needed, and migrate it to this build's
        schema (backing it up first). Raises StateTooNew if a newer slskd-mcp wrote it.

        `migrations` is the Alembic script folder; tests point it at a copy with an extra
        revision to stand in for an older or newer build."""
        engine = create_engine(f"sqlite:///{db}")
        try:
            db.parent.mkdir(parents=True, exist_ok=True)
            migrate(engine, db, migrations)
        except (OSError, SQLAlchemyError) as e:
            engine.dispose()
            detail = e.strerror if isinstance(e, OSError) and e.strerror else str(e)
            raise cant_open(db, detail, "set data_dir to a writable folder") from e
        except BaseException:
            engine.dispose()
            raise
        return cls(engine)

    def close(self) -> None:
        self._engine.dispose()

    # --- Downloads -----------------------------------------------------------------

    def save_download(self, d: Download) -> None:
        """Add `d`, or replace the saved Download with its ID."""
        with Session(self._engine) as session, session.begin():
            session.merge(_to_row(d))

    def download(self, download_id: str) -> Download | None:
        with Session(self._engine) as session:
            row = session.get(DownloadRow, download_id)
            return _from_row(row) if row else None

    def downloads(self) -> list[Download]:
        """Every Download being followed, oldest first."""
        with Session(self._engine) as session:
            rows = session.scalars(select(DownloadRow).order_by(DownloadRow.queued_at))
            return [_from_row(r) for r in rows]

    def staging_subfolders(self) -> set[str]:
        """The Staging subfolder of every Download being followed."""
        with Session(self._engine) as session:
            return set(session.scalars(select(DownloadRow.staging_subfolder)))

    def delete_download(self, download_id: str) -> None:
        with Session(self._engine) as session, session.begin():
            session.execute(delete(DownloadRow).where(DownloadRow.id == download_id))


def _to_row(d: Download) -> DownloadRow:
    return DownloadRow(
        id=d.id,
        batch_id=d.batch_id,
        release_id=d.release.id,
        staging_subfolder=d.staging_subfolder,
        queued_at=d.queued_at,
        top_genre=d.top_genre,
        genres=list(d.genres),
        retries=d.retries,
        release=_json(_release.dump_python(d.release, mode="json")),
        candidate=_json(_candidate.dump_python(d.candidate, mode="json")),
        enqueue_failures=_enqueue_failures.dump_python(list(d.enqueue_failures), mode="json"),
        arrived=_transfers.dump_python(list(d.arrived), mode="json"),
        track=_json(_track.dump_python(d.track, mode="json")) if d.track else None,
    )


def _from_row(row: DownloadRow) -> Download:
    return Download(
        id=row.id,
        batch_id=row.batch_id,
        release=_release.validate_python(row.release),
        candidate=_candidate.validate_python(row.candidate),
        staging_subfolder=row.staging_subfolder,
        enqueue_failures=tuple(_enqueue_failures.validate_python(row.enqueue_failures)),
        queued_at=row.queued_at,
        top_genre=row.top_genre,
        genres=tuple(row.genres),
        retries=row.retries,
        arrived=tuple(_transfers.validate_python(row.arrived)),
        track=_track.validate_python(row.track) if row.track is not None else None,
    )


def _json(value: Any) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value  # pyright: ignore[reportUnknownVariableType]
