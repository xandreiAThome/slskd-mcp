"""What Flow needs from outside: config, the clients, the Filer, a clock and the Store, built by
server.py."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from slskd_mcp.config import Config
from slskd_mcp.domain import (
    ArtistSummary,
    Clock,
    DiscogsHit,
    Genre,
    QueuedBatch,
    RecordingSummary,
    Release,
    ReleaseGroupSummary,
    SearchMode,
    SearchTerms,
    SharedFile,
    TransferStatus,
    UrlLinks,
    UserResponse,
)
from slskd_mcp.duplicates import LibraryIndexPort
from slskd_mcp.filing import Filed, StagedFolder, ToFile, WeakMatch
from slskd_mcp.state import Store


class SlskdPort(Protocol):
    async def search(self, text: str) -> list[UserResponse]: ...
    async def list_folder(self, username: str, directory: str) -> list[SharedFile] | None: ...
    async def queue_batch(
        self, username: str, files: Sequence[SharedFile], *, destination: str, external_id: str
    ) -> QueuedBatch: ...
    async def batch_status(self, batch_id: str) -> list[TransferStatus] | None: ...
    async def cancel(self, username: str, transfer_id: str) -> None: ...


class MusicBrainzPort(Protocol):
    async def lookup_release(
        self, mbid: str, *, retries: bool = True, request_timeout: float | None = None
    ) -> Release | None: ...
    async def release_group_releases(self, release_group_id: str) -> tuple[Release, ...]: ...
    async def search_releases(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[ReleaseGroupSummary]: ...
    async def search_recordings(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[RecordingSummary]: ...
    async def search_artists(self, name: str) -> list[ArtistSummary]: ...
    async def artist_release_groups(self, artist_id: str) -> list[ReleaseGroupSummary]: ...
    async def artist_genres(self, artist_id: str) -> tuple[Genre, ...]: ...
    async def url_lookup(self, url: str) -> UrlLinks: ...


class DiscogsPort(Protocol):
    async def find(self, terms: SearchTerms) -> DiscogsHit | None: ...


class FilerPort(Protocol):
    async def file(self, to_file: ToFile) -> Filed | WeakMatch: ...
    async def inspect_staged(self, folder: Path) -> StagedFolder: ...
    async def retag_genre(
        self,
        paths: Sequence[Path],
        genres: Sequence[str],
        *,
        track_genres: Mapping[str, Sequence[str]] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class Services:
    config: Config
    slskd: SlskdPort
    musicbrainz: MusicBrainzPort
    filer: FilerPort
    clock: Clock
    store: Store
    library_index: LibraryIndexPort
    """The OpenSubsonic server: the Library index the duplicate checks ask."""
    discogs: DiscogsPort | None = None
    """Used only while `config.discogs.token` is set: without a token, Discogs is never
    called."""
