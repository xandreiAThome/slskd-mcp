"""Flags and Unavailables with their fields set, for state and flow tests."""

from __future__ import annotations

from datetime import UTC, datetime

from slskd_mcp.domain import Flag, NearMiss, SearchTerms, TopLevelGenre, Unavailable
from tests.fakes.releases import ok_computer

RAISED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def a_weak_match(flag_id: str = "fl-weak01", subject: str = "Radiohead - OK Computer (1997)"):
    return Flag(
        id=flag_id,
        kind="weak-match",
        subject=subject,
        reason="weak match (0.30): 1 Track(s) of the Release missing",
        raised_at=RAISED,
        release=ok_computer(),
        staging_subfolder=subject,
        top_genre=TopLevelGenre("Unsorted"),
        genres=("Alternative Rock",),
    )


def a_missing_release(
    flag_id: str = "fl-miss01", subject: str = "artist: Nobody, release: Nothing"
):
    return Flag(
        id=flag_id,
        kind="missing-release",
        subject=subject,
        reason="MusicBrainz has no official Release matching this",
        raised_at=RAISED,
        request=SearchTerms(artist="Nobody", release="Nothing"),
    )


def an_unavailable(unavailable_id: str = "un-abc123", *, at: datetime = RAISED):
    return Unavailable(
        id=unavailable_id,
        release=ok_computer(),
        top_genre=TopLevelGenre("Unsorted"),
        near_miss=NearMiss("u", "@@u\\OK Computer", "2/3 tracks"),
        first_seen=at,
        last_tried=at,
    )
