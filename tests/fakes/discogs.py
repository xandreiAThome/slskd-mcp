"""In-memory Discogs: official releases found by artist and title, or by a Track on them."""

from __future__ import annotations

from dataclasses import dataclass

from slskd_mcp.domain import DiscogsHit, SearchTerms
from slskd_mcp.errors import ServiceUnavailable


@dataclass(frozen=True)
class _Listed:
    artist: str
    title: str
    tracks: tuple[str, ...]
    hit: DiscogsHit


class FakeDiscogs:
    def __init__(self) -> None:
        self.listed: list[_Listed] = []
        self.searches: list[SearchTerms] = []
        self.down = False
        """Every call fails, as when Discogs is unreachable."""

    def add(
        self, artist: str, title: str, hit: DiscogsHit, *, tracks: tuple[str, ...] = ()
    ) -> DiscogsHit:
        self.listed.append(_Listed(artist, title, tracks, hit))
        return hit

    async def find(self, terms: SearchTerms) -> DiscogsHit | None:
        self.searches.append(terms)
        if self.down:
            raise ServiceUnavailable("discogs", "HTTP 502")
        for entry in self.listed:
            if terms.artist and _norm(terms.artist) != _norm(entry.artist):
                continue
            if terms.track and _norm(terms.track) in map(_norm, entry.tracks):
                return entry.hit
            if terms.release and _norm(terms.release) == _norm(entry.title):
                return entry.hit
        return None


def _norm(text: str) -> str:
    return text.casefold().strip()
