"""In-memory MusicBrainz: Releases grouped into Release groups, found by search or browse."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from slskd_mcp.domain import (
    ArtistSummary,
    Genre,
    RecordingSummary,
    Release,
    ReleaseGroupSummary,
    SearchMode,
    SearchTerms,
    UrlLinks,
)
from slskd_mcp.errors import ServiceUnavailable

_STRICTNESS = list(SearchMode)


@dataclass
class _Group:
    summary: ReleaseGroupSummary
    found_by: SearchMode | None
    """The strictest search that finds it; None when only browsing the artist does."""
    artist_id: str
    any_terms: bool = False
    """Returned by a loose search whatever it asks, as MusicBrainz's are."""


class FakeMusicBrainz:
    def __init__(self) -> None:
        self.releases: dict[str, Release] = {}
        self.groups: dict[str, _Group] = {}
        self.lookups: list[str] = []
        self.lookup_calls: list[tuple[str, bool, float | None]] = []
        self.searches: list[tuple[str, SearchMode]] = []
        """(`release` or `recording`, mode) of each search, in order."""
        self.browsed_artists: list[str] = []
        self.artist_genres_by_id: dict[str, tuple[Genre, ...]] = {}
        self.artist_lookups: list[str] = []
        self.links: dict[str, UrlLinks] = {}
        """What MusicBrainz links to each URL."""
        self.url_lookups: list[str] = []
        self.lookup_error: ServiceUnavailable | None = None
        self.search_error: ServiceUnavailable | None = None

    # --- Scenario setup -------------------------------------------------------------

    def add(self, *releases: Release) -> None:
        """Releases that can be looked up by MBID only."""
        for r in releases:
            self.releases[r.id] = r

    def add_group(
        self,
        *releases: Release,
        found_by: SearchMode | None = SearchMode.EXACT,
        score: int = 100,
        artist_id: str | None = None,
        title: str | None = None,
        disambiguation: str | None = None,
        any_terms: bool = False,
    ) -> ReleaseGroupSummary:
        """An official album Release group with these editions, found by search from
        `found_by` on, and always by browsing its artist. Artists are told apart by
        `artist_id`, by default one per name. Only browsing gives its first release date."""
        self.add(*releases)
        first = releases[0]
        summary = ReleaseGroupSummary(
            id=first.release_group_id,
            title=title or first.release_group_title or first.title,
            artist=first.artist,
            first_release_date=min((r.date for r in releases if r.date), default=None),
            score=score,
            disambiguation=disambiguation,
            primary_type=first.primary_type,
            secondary_types=first.secondary_types,
        )
        artist = artist_id or f"artist-{first.artist}"
        self.groups[summary.id] = _Group(summary, found_by, artist, any_terms)
        return summary

    # --- The MusicBrainz interface ---------------------------------------------------

    async def lookup_release(
        self, mbid: str, *, retries: bool = True, request_timeout: float | None = None
    ) -> Release | None:
        self.lookups.append(mbid)
        self.lookup_calls.append((mbid, retries, request_timeout))
        if self.lookup_error is not None:
            raise self.lookup_error
        return self.releases.get(mbid)

    async def release_group_releases(self, release_group_id: str) -> tuple[Release, ...]:
        return tuple(r for r in self.releases.values() if r.release_group_id == release_group_id)

    async def search_releases(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[ReleaseGroupSummary]:
        self.searches.append(("release", mode))
        if self.search_error is not None:
            raise self.search_error
        return [
            _searched(g.summary)
            for g in self._searchable(mode)
            if _matches(terms, g.summary.artist, g.summary.title)
            or (g.any_terms and mode is not SearchMode.EXACT)
        ]

    async def search_recordings(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[RecordingSummary]:
        self.searches.append(("recording", mode))
        if self.search_error is not None:
            raise self.search_error
        found: dict[str, RecordingSummary] = {}
        for g in self._searchable(mode):
            if terms.release and not _same(terms.release, g.summary.title):
                continue
            for release in self.releases.values():
                if release.release_group_id != g.summary.id:
                    continue
                for t in release.tracks:
                    # The track's own credit, which may add "feat." artists to the Release's.
                    credit = t.credit.name if t.credit else release.artist
                    names = [a.name for a in t.credit.artists] if t.credit else [release.artist]
                    if not any(
                        _matches(SearchTerms(artist=terms.artist, release=terms.track), n, t.title)
                        for n in names
                    ):
                        continue
                    seen = found.get(t.recording_id)
                    groups = seen.release_groups if seen else ()
                    if _searched(g.summary) not in groups:
                        groups = (*groups, _searched(g.summary))
                    found[t.recording_id] = RecordingSummary(
                        t.recording_id, t.title, credit, g.summary.score, groups
                    )
        return list(found.values())

    async def search_artists(self, name: str) -> list[ArtistSummary]:
        found = {
            (g.artist_id, g.summary.artist)
            for g in self.groups.values()
            if _same(name, g.summary.artist)
        }
        return [ArtistSummary(i, n, 100) for i, n in sorted(found)]

    async def artist_release_groups(self, artist_id: str) -> list[ReleaseGroupSummary]:
        self.browsed_artists.append(artist_id)
        return [g.summary for g in self.groups.values() if g.artist_id == artist_id]

    async def artist_genres(self, artist_id: str) -> tuple[Genre, ...]:
        self.artist_lookups.append(artist_id)
        return self.artist_genres_by_id.get(artist_id, ())

    async def url_lookup(self, url: str) -> UrlLinks:
        self.url_lookups.append(url)
        return self.links.get(url, UrlLinks())

    def _searchable(self, mode: SearchMode) -> list[_Group]:
        return [
            g
            for g in self.groups.values()
            if g.found_by is not None and _STRICTNESS.index(g.found_by) <= _STRICTNESS.index(mode)
        ]


def _searched(summary: ReleaseGroupSummary) -> ReleaseGroupSummary:
    """As a search lists it: without a first release date."""
    return replace(summary, first_release_date=None)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def _same(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


def _matches(terms: SearchTerms, artist: str, title: str) -> bool:
    if terms.query:
        q = _norm(terms.query)
        return _norm(title) in q and (_norm(artist) in q or not terms.artist)
    if terms.artist and not _same(terms.artist, artist):
        return False
    return bool(terms.release) and _same(terms.release or "", title)
