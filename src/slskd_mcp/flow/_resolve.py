"""Step 1, Resolve, for a request by fields or free text: from what the user named to a
Release group, then to its Releases (editions) and, for a single Track, the Track itself."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from slskd_mcp.domain import (
    Release,
    ReleaseGroup,
    ReleaseGroupSummary,
    SearchMode,
    SearchTerms,
    Track,
)
from slskd_mcp.flow._services import MusicBrainzPort
from slskd_mcp.flow._text import plain

MAX_TIED_ARTISTS = 5
"""Artists tied at the top score whose Release groups are browsed; each costs a request."""

_SEARCH_NAMES = {
    SearchMode.EXACT: "an exact search",
    SearchMode.UNQUOTED: "an unquoted search",
    SearchMode.DISMAX: "a dismax search",
}
_ARTIST_BROWSE = "a look through the artist's Release groups"


@dataclass(frozen=True)
class Wanted:
    """What one request item asks for, carried across a Release group choice."""

    input: str
    terms: SearchTerms
    recording_ids: frozenset[str] = frozenset()
    """For a single Track: the recordings the search found for it."""


@dataclass(frozen=True)
class Found:
    """The Release groups that best fit, tied at the top score. Empty means missing: only
    after every looser search that applies came up empty."""

    groups: list[ReleaseGroupSummary]
    wanted: Wanted
    """With the recordings found, for a single Track."""
    tried: tuple[str, ...]
    """What ran, in order, e.g. "an exact search"."""


@dataclass(frozen=True)
class SoulseekTarget:
    """What to look for on Soulseek: the Release group, the Release to aim at, and the
    single Track, if one is wanted."""

    group: ReleaseGroup
    """Every Release a Candidate may fit: for a single Track, only those with the Track."""
    release: Release
    track: Track | None
    """The wanted Track on `release`, for a single Track."""


async def find_release_groups(mb: MusicBrainzPort, wanted: Wanted) -> Found:
    """Search Releases, strictest first, then browse the artist's Release groups."""
    terms = wanted.terms
    tried: list[str] = []
    for mode in _modes(terms):
        tried.append(_SEARCH_NAMES[mode])
        groups = await mb.search_releases(terms, mode)
        if groups:
            return Found(_top(groups), wanted, tuple(tried))
    return Found(await _browse_artist(mb, terms, tried), wanted, tuple(tried))


async def find_track(mb: MusicBrainzPort, wanted: Wanted) -> Found:
    """Search recordings, strictest first; `wanted` comes back with the recordings found.
    Falls back to the named release among the artist's Release groups."""
    terms = wanted.terms
    tried: list[str] = []
    for mode in _modes(terms):
        tried.append(_SEARCH_NAMES[mode])
        recordings = await mb.search_recordings(terms, mode)
        if recordings:
            best = recordings[0].score
            top = [r for r in recordings if r.score == best]
            groups = _unique(g for r in top for g in r.release_groups)
            ids = frozenset(r.id for r in top)
            return Found(groups, Wanted(wanted.input, terms, ids), tuple(tried))
    return Found(await _browse_artist(mb, terms, tried), wanted, tuple(tried))


async def soulseek_target(
    mb: MusicBrainzPort, summary: ReleaseGroupSummary, wanted: Wanted
) -> SoulseekTarget | None:
    """The Release group's Releases, and the one to aim for; None when none fits."""
    releases = await mb.release_group_releases(summary.id)
    title = wanted.terms.track
    if title:
        releases = tuple(r for r in releases if track_on(r, wanted.recording_ids, title))
    if not releases:
        return None
    # A request by fields names no edition: aim at an official one, and let ranking switch to
    # whichever edition a folder fits.
    target = next((r for r in releases if (r.status or "").casefold() == "official"), releases[0])
    group = ReleaseGroup(summary.id, summary.title, summary.artist, releases)
    track = track_on(target, wanted.recording_ids, title) if title else None
    return SoulseekTarget(group, target, track)


def track_on(release: Release, recording_ids: Collection[str], title: str) -> Track | None:
    """The Track on `release` that is one of `recording_ids`, else the first with `title`."""
    by_recording = (t for t in release.tracks if t.recording_id and t.recording_id in recording_ids)
    by_title = (t for t in release.tracks if _same_title(t.title, title))
    return next(by_recording, None) or next(by_title, None)


def _modes(terms: SearchTerms) -> list[SearchMode]:
    fielded = terms.artist or terms.release or terms.track
    # Without fields, the unquoted search would send the same query again.
    return [m for m in SearchMode if fielded or m is not SearchMode.UNQUOTED]


async def _browse_artist(
    mb: MusicBrainzPort, terms: SearchTerms, tried: list[str]
) -> list[ReleaseGroupSummary]:
    """The named release among the named artist's own Release groups. Artists tied at the top
    score are each browsed, as Release groups tied at the top are each offered."""
    if not (terms.artist and terms.release):
        return []
    tried.append(_ARTIST_BROWSE)
    artists = await mb.search_artists(terms.artist)
    if not artists:
        return []
    best = artists[0].score
    tied = [a for a in artists if a.score == best][:MAX_TIED_ARTISTS]
    found: list[ReleaseGroupSummary] = []
    for artist in tied:
        groups = await mb.artist_release_groups(artist.id)
        found += [g for g in groups if _same_title(g.title, terms.release)]
    return _unique(found)


def _top(groups: Sequence[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    best = max(g.score for g in groups)
    return [g for g in groups if g.score == best]


def _unique(groups: Iterable[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    seen: dict[str, ReleaseGroupSummary] = {}
    for g in groups:
        seen.setdefault(g.id, g)
    return list(seen.values())


def _same_title(a: str, b: str) -> bool:
    return plain(a.casefold()) == plain(b.casefold())
