"""The ORM models: what state.db holds. They stay inside `state`; `Store` returns domain types."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, MetaData, String, UniqueConstraint
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator[datetime]):
    """A timezone-aware UTC datetime. SQLite keeps no offset, so it is stored as naive UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class DownloadRow(Base):
    """One Download, followed until it is filed or fails. See docs/spec/downloads.md."""

    __tablename__ = "download"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String)
    """slskd's latest batch for this Download."""
    release_id: Mapped[str] = mapped_column(String, index=True)
    staging_subfolder: Mapped[str] = mapped_column(String)
    """Relative to the Staging root, so a changed mount or path doesn't break the record."""
    queued_at: Mapped[datetime] = mapped_column(UtcDateTime)
    genres: Mapped[list[str]] = mapped_column(JSON)
    retries: Mapped[int] = mapped_column(Integer)
    release: Mapped[dict[str, Any]] = mapped_column(JSON)
    """The Release as looked up in MusicBrainz, with its tracklist, for tagging."""
    candidate: Mapped[dict[str, Any]] = mapped_column(JSON)
    enqueue_failures: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    arrived: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    track: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """Set for a single Track: only its file was queued."""
    missing_flag_id: Mapped[str | None] = mapped_column(String, nullable=True)
    """Set for a missing-release override download: held in Staging, never filed."""
    filing_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    """How many times in a row filing has failed."""
    attempts: Mapped[int] = mapped_column(Integer, server_default="1")
    """How many Candidates have been tried for the Release, this one included."""
    excluded_uploaders: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    """Uploaders that already failed for the Release, left out of a fallback search."""
    awaiting_fallback: Mapped[bool] = mapped_column(Boolean, server_default="0")
    progress_bytes: Mapped[int] = mapped_column(Integer, server_default="0")
    progress_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    """When bytes were last seen moving: what a stall is measured from."""
    allow_duplicate: Mapped[bool] = mapped_column(Boolean, server_default="0")
    """File it even when the Release is already in the Library."""
    duplicate_of: Mapped[list[dict[str, Any]]] = mapped_column(JSON, server_default="[]")
    """Set when filing found the Release already in the Library: held until the user picks."""
    pinned_edition: Mapped[bool] = mapped_column(Boolean, server_default="0")
    """The user explicitly pinned a Release by MBID, so filing does not adopt embedded tags."""
    auto_download: Mapped[bool] = mapped_column(Boolean, server_default="0")
    """Queue fallbacks automatically without asking, whether set via config or per-call."""


class FlagRow(Base):
    """One per (subject, kind). See docs/spec/state.md, Flags."""

    __tablename__ = "flag"
    __table_args__ = (UniqueConstraint("subject", "kind"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    subject: Mapped[str] = mapped_column(String)
    reason: Mapped[str] = mapped_column(String)
    raised_at: Mapped[datetime] = mapped_column(UtcDateTime)
    release_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    release: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    track: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    staging_subfolder: Mapped[str | None] = mapped_column(String, nullable=True)
    """Relative to the Staging root."""
    request: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    genres: Mapped[list[str]] = mapped_column(JSON)
    discogs_id: Mapped[str | None] = mapped_column(String, nullable=True)
    discogs_url: Mapped[str | None] = mapped_column(String, nullable=True)
    elsewhere_url: Mapped[str | None] = mapped_column(String, nullable=True)
    last_tried: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer)
    library_paths: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    """thin-genre: the filed files whose genre tag a retry rewrites."""
    pinned_edition: Mapped[bool] = mapped_column(Boolean, server_default="0")
    """The user explicitly pinned this Release by MBID."""
    allow_duplicate: Mapped[bool] = mapped_column(Boolean, server_default="0")
    """It holds a Download's staged folder queued with `allow_duplicate`."""


class UnavailableRow(Base):
    """One per (Release ID, Track or none); `recording_id` is "" for a whole Release."""

    __tablename__ = "unavailable"
    __table_args__ = (UniqueConstraint("release_id", "recording_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    release_id: Mapped[str] = mapped_column(String)
    release_group_id: Mapped[str] = mapped_column(String, index=True)
    recording_id: Mapped[str] = mapped_column(String)
    release: Mapped[dict[str, Any]] = mapped_column(JSON)
    track: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    near_miss: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    discogs_url: Mapped[str | None] = mapped_column(String, nullable=True)
    first_seen: Mapped[datetime] = mapped_column(UtcDateTime)
    last_tried: Mapped[datetime] = mapped_column(UtcDateTime)
    attempts: Mapped[int] = mapped_column(Integer)


class GenreOverrideRow(Base):
    """One per Release group: its current genres are accepted as enough."""

    __tablename__ = "genre_override"

    release_group_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    saved_at: Mapped[datetime] = mapped_column(UtcDateTime)
