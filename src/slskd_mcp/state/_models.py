"""The ORM models: what state.db holds. They stay inside `state`; `Store` returns domain types."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, MetaData, String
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
    top_genre: Mapped[str] = mapped_column(String)
    genres: Mapped[list[str]] = mapped_column(JSON)
    retries: Mapped[int] = mapped_column(Integer)
    release: Mapped[dict[str, Any]] = mapped_column(JSON)
    """The Release as looked up in MusicBrainz, with its tracklist, for tagging."""
    candidate: Mapped[dict[str, Any]] = mapped_column(JSON)
    enqueue_failures: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    arrived: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    track: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    """Set for a single Track: only its file was queued."""
