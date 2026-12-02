"""Step 1, Resolve, for a request by fields or free text: from what the user named to a
Release group, then to its Releases (editions) and, for a single Track, the Track itself."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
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


@dataclass(frozen=True)
class Wanted:
    """What one request item asks for, carried across a Release group choice."""

    input: str
    terms: SearchTerms
    recording_ids: frozenset[str] = frozenset()
    """For a single Track: the recordings the search found for it."""


@dataclass(frozen=True)
class Editions:
    group: ReleaseGroup
    """Every Release a Candidate may fit: for a single Track, only those with the Track."""
    target: Release
    track: Track | None
    """The wanted Track on `target`, for a single Track."""


async def find_release_groups(mb: MusicBrainzPort, wanted: Wanted) -> list[ReleaseGroupSummary]:
    """The Release groups that best fit, tied at the top score. Empty means missing: only
    after every looser search, and the artist's Release groups, came up empty."""
    terms = wanted.terms
    for mode in _modes(terms):
        groups = await mb.search_releases(terms, mode)
        if groups:
            return _top(groups)
    return await _browse_artist(mb, terms)


async def find_track(
    mb: MusicBrainzPort, wanted: Wanted
) -> tuple[list[ReleaseGroupSummary], Wanted]:
    """The Release groups the wanted Track is on, tied at the top score, and `wanted` with the
    recordings found. Falls back to the named release among the artist's Release groups."""
    terms = wanted.terms
    for mode in _modes(terms):
        recordings = await mb.search_recordings(terms, mode)
        if recordings:
            best = recordings[0].score
            top = [r for r in recordings if r.score == best]
            groups = _unique(g for r in top for g in r.release_groups)
            ids = frozenset(r.id for r in top)
            return groups, Wanted(wanted.input, terms, ids)
    return await _browse_artist(mb, terms), wanted


async def editions(
    mb: MusicBrainzPort, summary: ReleaseGroupSummary, wanted: Wanted
) -> Editions | None:
    """The Release group's Releases, and the one to aim for; None when none fits."""
    releases = await mb.release_group_releases(summary.id)
    track_title = wanted.terms.track
    if track_title:
        releases = tuple(r for r in releases if _track_on(r, wanted) is not None)
    if not releases:
        return None
    # A request by fields names no edition: aim at an official one, and let ranking switch to
    # whichever edition a folder fits.
    target = next((r for r in releases if (r.status or "").casefold() == "official"), releases[0])
    group = ReleaseGroup(summary.id, summary.title, summary.artist, releases)
    return Editions(group, target, _track_on(target, wanted) if track_title else None)


def track_on(release: Release, track: Track) -> Track:
    """The same Track on another edition of its Release group."""
    by_recording = [t for t in release.tracks if t.recording_id == track.recording_id]
    if track.recording_id and by_recording:
        return by_recording[0]
    return next(t for t in release.tracks if same_title(t.title, track.title))


def same_title(a: str, b: str) -> bool:
    return _normalized(a) == _normalized(b)


def _track_on(release: Release, wanted: Wanted) -> Track | None:
    title = wanted.terms.track or ""
    by_recording = [t for t in release.tracks if t.recording_id in wanted.recording_ids]
    if by_recording:
        return by_recording[0]
    return next((t for t in release.tracks if same_title(t.title, title)), None)


def _modes(terms: SearchTerms) -> list[SearchMode]:
    fielded = terms.artist or terms.release or terms.track
    # Without fields, the unquoted search would send the same query again.
    return [m for m in SearchMode if fielded or m is not SearchMode.UNQUOTED]


async def _browse_artist(mb: MusicBrainzPort, terms: SearchTerms) -> list[ReleaseGroupSummary]:
    """The named release among the named artist's own Release groups."""
    if not (terms.artist and terms.release):
        return []
    artists = await mb.search_artists(terms.artist)
    if not artists:
        return []
    groups = await mb.artist_release_groups(artists[0].id)
    return [g for g in groups if same_title(g.title, terms.release)]


def _top(groups: Sequence[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    best = max(g.score for g in groups)
    return [g for g in groups if g.score == best]


def _unique(groups: Iterable[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    seen: dict[str, ReleaseGroupSummary] = {}
    for g in groups:
        seen.setdefault(g.id, g)
    return list(seen.values())


def _normalized(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())
