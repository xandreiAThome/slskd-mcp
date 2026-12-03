"""Discogs, for a Release missing from MusicBrainz: proof it exists elsewhere, and a check
that MusicBrainz doesn't link that Discogs release after all. See docs/spec/request-flow.md,
"Missing from MusicBrainz"."""

from __future__ import annotations

from dataclasses import dataclass

from slskd_mcp.domain import (
    DISCOGS_ATTRIBUTION,
    DiscogsHit,
    Release,
    ReleaseGroupSummary,
    SearchTerms,
)
from slskd_mcp.errors import AuthRejected, ServiceUnavailable
from slskd_mcp.flow._services import DiscogsPort, Services

SAVE_ELSEWHERE = (
    "If it exists, save the link with manage_pending set_elsewhere_url; once it is added to "
    "MusicBrainz, retry the Flag."
)
NO_CHECK_HINT = (
    "No Discogs check ran (no discogs.token is set). Search the web for it. " + SAVE_ELSEWHERE
)
NOTHING_ON_DISCOGS_HINT = (
    "Discogs has no official release of it either. Search the web for it. " + SAVE_ELSEWHERE
)


@dataclass(frozen=True)
class Elsewhere:
    """What the Discogs check found for a Release missing from MusicBrainz."""

    hint: str
    hit: DiscogsHit | None = None
    in_musicbrainz: ReleaseGroupSummary | None = None
    """MusicBrainz links the Discogs release (or its master) after all: carry on with it."""


def discogs_of(s: Services) -> DiscogsPort | None:
    """The Discogs client, only while a token is set: without one, Discogs is never called."""
    return s.discogs if s.config.discogs.token else None


async def check_elsewhere(s: Services, terms: SearchTerms) -> Elsewhere:
    """Search Discogs for what `terms` name, then MusicBrainz's URL lookup for the Discogs
    release and master found."""
    discogs = discogs_of(s)
    if discogs is None:
        return Elsewhere(NO_CHECK_HINT)
    try:
        hit = await discogs.find(terms)
    except (ServiceUnavailable, AuthRejected) as e:
        return Elsewhere(
            f"Discogs couldn't be checked ({e}). Search the web for it. " + SAVE_ELSEWHERE
        )
    if hit is None:
        return Elsewhere(NOTHING_ON_DISCOGS_HINT)
    for url in (hit.url, hit.master_url):
        if url is None:
            continue
        linked = await _linked(s, url)
        if linked is not None:
            return Elsewhere("", hit, linked)
    hint = (
        f"It exists on Discogs: {hit.url} ({DISCOGS_ATTRIBUTION}). Add it to MusicBrainz from "
        "that release (Harmony or the Discogs importer take this URL), then retry the Flag."
    )
    return Elsewhere(hint, hit)


async def _linked(s: Services, url: str) -> ReleaseGroupSummary | None:
    """The Release group of the first Release (or Release group) MusicBrainz links to `url`."""
    links = await s.musicbrainz.url_lookup(url)
    for release_id in links.release_ids:
        release = await s.musicbrainz.lookup_release(release_id)
        if release is not None:
            return _summary(release)
    for release_group_id in links.release_group_ids:
        releases = await s.musicbrainz.release_group_releases(release_group_id)
        if releases:
            return _summary(releases[0])
    return None


def _summary(release: Release) -> ReleaseGroupSummary:
    return ReleaseGroupSummary(
        id=release.release_group_id,
        title=release.title,
        artist=release.artist,
        first_release_date=release.original_date,
        score=100,
    )
