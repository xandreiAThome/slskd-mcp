"""`Store`: every read and write of state.db, in domain types."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import Engine, and_, create_engine, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from slskd_mcp.domain import (
    BLOCKING_FLAG_KINDS,
    Candidate,
    Download,
    Duplicate,
    EnqueueFailure,
    Flag,
    FlagKind,
    GenreOverride,
    NearMiss,
    Release,
    SearchTerms,
    Track,
    TransferStatus,
    Unavailable,
)
from slskd_mcp.state._migrate import MIGRATIONS, cant_open, migrate
from slskd_mcp.state._models import DownloadRow, FlagRow, GenreOverrideRow, UnavailableRow

_release = TypeAdapter(Release)
_candidate = TypeAdapter(Candidate)
_enqueue_failures = TypeAdapter(list[EnqueueFailure])
_transfers = TypeAdapter(list[TransferStatus])
_track = TypeAdapter(Track)
_duplicates = TypeAdapter(list[Duplicate])
_terms = TypeAdapter(SearchTerms)
_near_miss = TypeAdapter(NearMiss)
_flag_kind: TypeAdapter[FlagKind] = TypeAdapter(FlagKind)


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

    def downloads_of(self, release_group_id: str) -> list[Download]:
        """The Downloads being followed of any edition in the Release group."""
        return [d for d in self.downloads() if d.release.release_group_id == release_group_id]

    def staging_subfolders(self) -> set[str]:
        """The Staging subfolder of every Download being followed."""
        with Session(self._engine) as session:
            return set(session.scalars(select(DownloadRow.staging_subfolder)))

    def staging_subfolder_in_use(
        self, staging_subfolder: str, *, exclude_download_id: str | None = None
    ) -> bool:
        """Whether any active Download or Flag still references `staging_subfolder`."""
        with Session(self._engine) as session:
            dl_query = select(DownloadRow.id).where(
                DownloadRow.staging_subfolder == staging_subfolder
            )
            if exclude_download_id is not None:
                dl_query = dl_query.where(DownloadRow.id != exclude_download_id)
            if session.scalars(dl_query.limit(1)).first() is not None:
                return True
            return (
                session.scalars(
                    select(FlagRow.id)
                    .where(FlagRow.staging_subfolder == staging_subfolder)
                    .limit(1)
                ).first()
                is not None
            )

    def record_progress(self, download_id: str, progress_bytes: int, at: datetime) -> None:
        """Bytes were seen moving in the Download's latest batch: what a stall is measured
        from. Touches nothing else, so it can't undo a retry made meanwhile."""
        with Session(self._engine) as session, session.begin():
            session.execute(
                update(DownloadRow)
                .where(DownloadRow.id == download_id)
                .values(progress_bytes=progress_bytes, progress_at=at)
            )

    def delete_download(self, download_id: str) -> None:
        with Session(self._engine) as session, session.begin():
            session.execute(delete(DownloadRow).where(DownloadRow.id == download_id))

    # --- Flags ---------------------------------------------------------------------

    def raise_flag(self, flag: Flag) -> Flag:
        """Save `flag`, or update the Flag of the same (subject, kind), which keeps its ID and
        when it was first raised. Returns the Flag as saved."""
        with Session(self._engine) as session, session.begin():
            existing = session.scalars(
                select(FlagRow).where(FlagRow.subject == flag.subject, FlagRow.kind == flag.kind)
            ).one_or_none()
            if existing is not None:
                flag = replace(
                    flag,
                    id=existing.id,
                    raised_at=existing.raised_at,
                    elsewhere_url=flag.elsewhere_url or existing.elsewhere_url,
                    last_tried=flag.last_tried or existing.last_tried,
                    attempts=max(flag.attempts, existing.attempts),
                    library_paths=tuple(
                        dict.fromkeys((*existing.library_paths, *flag.library_paths))
                    ),
                )
                session.delete(existing)
                session.flush()
            session.add(_flag_row(flag))
        return flag

    def save_flag(self, flag: Flag) -> Flag:
        """Replace the saved Flag with `flag`'s ID, e.g. with a new subject."""
        with Session(self._engine) as session, session.begin():
            session.merge(_flag_row(flag))
        return flag

    def flag(self, flag_id: str) -> Flag | None:
        with Session(self._engine) as session:
            row = session.get(FlagRow, flag_id)
            return _flag(row) if row else None

    def flags(self) -> list[Flag]:
        """Every Flag, oldest first."""
        with Session(self._engine) as session:
            rows = session.scalars(select(FlagRow).order_by(FlagRow.raised_at, FlagRow.id))
            return [_flag(r) for r in rows]

    def thin_genre_flag(self, release_group_id: str) -> Flag | None:
        """The Release group's thin-genre Flag, shared by its editions."""
        with Session(self._engine) as session:
            row = session.scalars(
                select(FlagRow).where(
                    FlagRow.subject == release_group_id, FlagRow.kind == "thin-genre"
                )
            ).one_or_none()
            return _flag(row) if row else None

    def delete_flag(self, flag_id: str) -> None:
        with Session(self._engine) as session, session.begin():
            session.execute(delete(FlagRow).where(FlagRow.id == flag_id))

    def clear_blocking_flags(self, release_id: str, staging_subfolder: str) -> None:
        """A Release was filed from `staging_subfolder`: the blocking Flags on that folder are
        resolved, and those on the Release that hold no staged folder. A Flag on another
        staged copy of the Release still holds its own files, so it stays."""
        with Session(self._engine) as session, session.begin():
            session.execute(
                delete(FlagRow).where(
                    FlagRow.kind.in_(BLOCKING_FLAG_KINDS),
                    or_(
                        FlagRow.staging_subfolder == staging_subfolder,
                        and_(
                            FlagRow.staging_subfolder.is_(None),
                            FlagRow.release_id == release_id,
                        ),
                    ),
                )
            )

    # --- Unavailables --------------------------------------------------------------

    def save_unavailable(self, u: Unavailable) -> Unavailable:
        """Save `u`, or add its `attempts` to the saved Unavailable of the same Release and
        Track, keeping its ID and when it was first seen. Returns it as saved."""
        with Session(self._engine) as session, session.begin():
            existing = session.scalars(
                select(UnavailableRow).where(
                    UnavailableRow.release_id == u.release.id,
                    UnavailableRow.recording_id == _recording_id(u.track),
                )
            ).one_or_none()
            if existing is not None:
                u = replace(
                    u,
                    id=existing.id,
                    first_seen=existing.first_seen,
                    attempts=existing.attempts + u.attempts,
                )
                session.delete(existing)
                session.flush()
            session.add(_unavailable_row(u))
        return u

    def unavailables(self) -> list[Unavailable]:
        """Every Unavailable, first seen first."""
        with Session(self._engine) as session:
            rows = session.scalars(
                select(UnavailableRow).order_by(UnavailableRow.first_seen, UnavailableRow.id)
            )
            return [_unavailable(r) for r in rows]

    def delete_unavailable(self, unavailable_id: str) -> None:
        with Session(self._engine) as session, session.begin():
            session.execute(delete(UnavailableRow).where(UnavailableRow.id == unavailable_id))

    def clear_unavailables(self, release_group_id: str, track: Track | None) -> None:
        """A Download was queued for the Release group, or for one Track of it: the
        Unavailable of any edition for the same Release or Track is resolved."""
        with Session(self._engine) as session, session.begin():
            session.execute(
                delete(UnavailableRow).where(
                    UnavailableRow.release_group_id == release_group_id,
                    UnavailableRow.recording_id == _recording_id(track),
                )
            )

    def pending_counts(self) -> tuple[int, int]:
        """How many Flags and Unavailables are waiting."""
        with Session(self._engine) as session:
            flags = session.scalar(select(func.count()).select_from(FlagRow)) or 0
            unavailables = session.scalar(select(func.count()).select_from(UnavailableRow)) or 0
            return flags, unavailables

    # --- Genre overrides -----------------------------------------------------------

    def save_genre_override(self, override: GenreOverride) -> None:
        with Session(self._engine) as session, session.begin():
            session.merge(
                GenreOverrideRow(
                    release_group_id=override.release_group_id,
                    name=override.name,
                    saved_at=override.saved_at,
                )
            )

    def has_genre_override(self, release_group_id: str) -> bool:
        with Session(self._engine) as session:
            return session.get(GenreOverrideRow, release_group_id) is not None

    def genre_overrides(self) -> list[GenreOverride]:
        with Session(self._engine) as session:
            rows = session.scalars(select(GenreOverrideRow).order_by(GenreOverrideRow.saved_at))
            return [GenreOverride(r.release_group_id, r.name, r.saved_at) for r in rows]

    def delete_genre_override(self, release_group_id: str) -> None:
        with Session(self._engine) as session, session.begin():
            session.execute(
                delete(GenreOverrideRow).where(
                    GenreOverrideRow.release_group_id == release_group_id
                )
            )


def _recording_id(track: Track | None) -> str:
    return track.recording_id if track else ""


def _to_row(d: Download) -> DownloadRow:
    return DownloadRow(
        id=d.id,
        batch_id=d.batch_id,
        release_id=d.release.id,
        staging_subfolder=d.staging_subfolder,
        queued_at=d.queued_at,
        genres=list(d.genres),
        retries=d.retries,
        release=_json(_release.dump_python(d.release, mode="json")),
        candidate=_json(_candidate.dump_python(d.candidate, mode="json")),
        enqueue_failures=_enqueue_failures.dump_python(list(d.enqueue_failures), mode="json"),
        arrived=_transfers.dump_python(list(d.arrived), mode="json"),
        track=_json(_track.dump_python(d.track, mode="json")) if d.track else None,
        missing_flag_id=d.missing_flag_id,
        filing_attempts=d.filing_attempts,
        attempts=d.attempts,
        excluded_uploaders=list(d.excluded_uploaders),
        awaiting_fallback=d.awaiting_fallback,
        progress_bytes=d.progress_bytes,
        progress_at=d.progress_at,
        allow_duplicate=d.allow_duplicate,
        duplicate_of=_duplicates.dump_python(list(d.duplicate_of), mode="json"),
        pinned_edition=d.pinned_edition,
        auto_download=d.auto_download,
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
        genres=tuple(row.genres),
        retries=row.retries,
        arrived=tuple(_transfers.validate_python(row.arrived)),
        track=_track.validate_python(row.track) if row.track is not None else None,
        missing_flag_id=row.missing_flag_id,
        filing_attempts=row.filing_attempts,
        attempts=row.attempts,
        excluded_uploaders=tuple(row.excluded_uploaders),
        awaiting_fallback=row.awaiting_fallback,
        progress_bytes=row.progress_bytes,
        progress_at=row.progress_at,
        allow_duplicate=row.allow_duplicate,
        duplicate_of=tuple(_duplicates.validate_python(row.duplicate_of)),
        pinned_edition=row.pinned_edition,
        auto_download=row.auto_download,
    )


def _flag_row(f: Flag) -> FlagRow:
    return FlagRow(
        id=f.id,
        kind=f.kind,
        subject=f.subject,
        reason=f.reason,
        raised_at=f.raised_at,
        release_id=f.release.id if f.release else None,
        release=_json(_release.dump_python(f.release, mode="json")) if f.release else None,
        track=_json(_track.dump_python(f.track, mode="json")) if f.track else None,
        staging_subfolder=f.staging_subfolder,
        request=_json(_terms.dump_python(f.request, mode="json")) if f.request else None,
        genres=list(f.genres),
        discogs_id=f.discogs_id,
        discogs_url=f.discogs_url,
        elsewhere_url=f.elsewhere_url,
        last_tried=f.last_tried,
        attempts=f.attempts,
        library_paths=list(f.library_paths),
        pinned_edition=f.pinned_edition,
        allow_duplicate=f.allow_duplicate,
    )


def _flag(row: FlagRow) -> Flag:
    return Flag(
        id=row.id,
        kind=_flag_kind.validate_python(row.kind),
        subject=row.subject,
        reason=row.reason,
        raised_at=row.raised_at,
        release=_release.validate_python(row.release) if row.release is not None else None,
        track=_track.validate_python(row.track) if row.track is not None else None,
        staging_subfolder=row.staging_subfolder,
        request=_terms.validate_python(row.request) if row.request is not None else None,
        genres=tuple(row.genres),
        discogs_id=row.discogs_id,
        discogs_url=row.discogs_url,
        elsewhere_url=row.elsewhere_url,
        last_tried=row.last_tried,
        attempts=row.attempts,
        library_paths=tuple(row.library_paths),
        pinned_edition=row.pinned_edition,
        allow_duplicate=row.allow_duplicate,
    )


def _unavailable_row(u: Unavailable) -> UnavailableRow:
    return UnavailableRow(
        id=u.id,
        release_id=u.release.id,
        release_group_id=u.release.release_group_id,
        recording_id=_recording_id(u.track),
        release=_json(_release.dump_python(u.release, mode="json")),
        track=_json(_track.dump_python(u.track, mode="json")) if u.track else None,
        near_miss=_json(_near_miss.dump_python(u.near_miss, mode="json")) if u.near_miss else None,
        discogs_url=u.discogs_url,
        first_seen=u.first_seen,
        last_tried=u.last_tried,
        attempts=u.attempts,
    )


def _unavailable(row: UnavailableRow) -> Unavailable:
    return Unavailable(
        id=row.id,
        release=_release.validate_python(row.release),
        near_miss=_near_miss.validate_python(row.near_miss) if row.near_miss else None,
        first_seen=row.first_seen,
        last_tried=row.last_tried,
        attempts=row.attempts,
        track=_track.validate_python(row.track) if row.track is not None else None,
        discogs_url=row.discogs_url,
    )


def _json(value: Any) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value  # pyright: ignore[reportUnknownVariableType]
