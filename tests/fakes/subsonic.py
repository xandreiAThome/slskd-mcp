"""In-memory OpenSubsonic server: albums go in, search3 matches words (and IDs, when it can)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from slskd_mcp.clients.subsonic import ServerInfo
from slskd_mcp.domain import IndexCapabilities, IndexedRelease, IndexedTrack, IndexHits, IndexMode
from slskd_mcp.errors import SlskdMcpError

NAVIDROME = ServerInfo(
    open_subsonic=True, server_type="navidrome", server_version="0.57.0", extensions=()
)


@dataclass
class FakeSubsonic:
    info: ServerInfo = NAVIDROME
    release_id_search: bool = True
    """Whether search3 matches a Release ID (Navidrome, gonic and LMS do)."""
    recording_id_search: bool = True
    error: SlskdMcpError | None = None
    """Raised by every call, as an unreachable server or rejected credentials would."""
    releases: list[IndexedRelease] = field(default_factory=lambda: [])
    tracks: list[IndexedTrack] = field(default_factory=lambda: [])
    probes: int = 0

    def add(self, release: IndexedRelease, tracks: Sequence[IndexedTrack] = ()) -> None:
        self.releases.append(release)
        self.tracks.extend(tracks)

    async def server_info(self) -> ServerInfo:
        self._fail()
        return self.info

    async def search(self, query: str) -> IndexHits:
        self._fail()
        words = query.casefold()
        return IndexHits(
            releases=tuple(
                r
                for r in self.releases
                if words in f"{r.artist} {r.title}".casefold()
                or (self.release_id_search and r.release_id == query)
            ),
            tracks=tuple(
                t
                for t in self.tracks
                if words in f"{t.artist} {t.title}".casefold()
                or (self.recording_id_search and t.recording_id == query)
            ),
        )

    async def album_tracks(self, album_id: str) -> tuple[IndexedTrack, ...] | None:
        self._fail()
        if not any(r.id == album_id for r in self.releases):
            return None
        return tuple(t for t in self.tracks if t.album_id == album_id)

    async def probe(self) -> IndexCapabilities:
        self._fail()
        self.probes += 1
        with_ids = sum(1 for r in self.releases if r.release_id)
        if not with_ids:
            mode = IndexMode.NAME_ONLY
        elif self.release_id_search:
            mode = IndexMode.FAST
        else:
            mode = IndexMode.PORTABLE
        return IndexCapabilities(
            mode=mode,
            sampled=len(self.releases),
            with_release_id=with_ids,
            recording_id_search=mode is IndexMode.FAST and self.recording_id_search,
        )

    async def capabilities(self) -> IndexCapabilities:
        return await self.probe()

    def _fail(self) -> None:
        if self.error is not None:
            raise self.error


def ok_computer_in_library(release_id: str | None) -> IndexedRelease:
    return IndexedRelease(
        id="al-okc", title="OK Computer", artist="Radiohead", release_id=release_id, year=1997
    )
