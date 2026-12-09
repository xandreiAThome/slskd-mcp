"""The two shared MusicBrainz resolutions: by free text, and by Release ID with a Track."""

from __future__ import annotations

from dataclasses import replace

import pytest

from slskd_mcp.domain import SearchTerms, Track
from slskd_mcp.errors import AuthRejected, ServiceUnavailable
from slskd_mcp.flow._resolve import (
    Ambiguous,
    NotFoundResult,
    Resolved,
    Wanted,
    musicbrainz_error_message,
    resolve_free_text,
    resolve_mbid,
)
from tests.fakes.musicbrainz import FakeMusicBrainz
from tests.fakes.releases import JP, US, ok_computer

pytestmark = pytest.mark.anyio

OK_COMPUTER = SearchTerms(artist="Radiohead", release="OK Computer")


def wanted(
    terms: SearchTerms = OK_COMPUTER, text: str = "Radiohead, release: OK Computer"
) -> Wanted:
    return Wanted(text, terms)


# --- resolve_free_text ---------------------------------------------------------------------


async def test_free_text_with_one_group_resolves_its_preferred_release():
    mb = FakeMusicBrainz()
    mb.add_group(ok_computer())

    result = await resolve_free_text(mb, wanted())

    assert isinstance(result, Resolved)
    assert result.release.id == US
    assert result.track is None
    assert result.summary is not None and result.summary.id == ok_computer().release_group_id
    assert [r.id for r in result.release_group.releases] == [US]
    assert result.wanted is not None and result.wanted.terms == OK_COMPUTER


async def test_free_text_without_a_group_reports_the_fields_and_searches():
    mb = FakeMusicBrainz()

    result = await resolve_free_text(mb, wanted(SearchTerms(artist="Nobody", release="Nothing")))

    assert isinstance(result, NotFoundResult)
    assert result.reason == (
        'MusicBrainz has no official Release matching artist="Nobody", release="Nothing", after '
        "an exact search, an unquoted search, a dismax search, a look through the artist's Release "
        "groups and a title-only search"
    )
    assert result.tried == (
        "an exact search",
        "an unquoted search",
        "a dismax search",
        "a look through the artist's Release groups",
        "a title-only search",
    )


async def test_a_retry_words_the_missing_reason_with_still():
    mb = FakeMusicBrainz()

    result = await resolve_free_text(
        mb, wanted(SearchTerms(artist="Nobody", release="Nothing")), still=True
    )

    assert isinstance(result, NotFoundResult)
    assert result.reason.startswith(
        'MusicBrainz still has no official Release matching artist="Nobody", release="Nothing"'
    )


async def test_two_tied_groups_are_ambiguous():
    mb = FakeMusicBrainz()
    mb.add_group(replace(ok_computer(), id=US, release_group_id="rg-a"))
    mb.add_group(replace(ok_computer(), id=JP, release_group_id="rg-b"))

    result = await resolve_free_text(mb, wanted())

    assert isinstance(result, Ambiguous)
    assert (len(result.groups), result.close) == (2, False)
    assert [g.id for g in result.groups] == ["rg-a", "rg-b"]
    assert result.wanted.terms == OK_COMPUTER


async def test_a_close_only_group_is_ambiguous():
    mb = FakeMusicBrainz()
    mb.add_group(replace(ok_computer(), title="OK Computr"), any_terms=True)

    result = await resolve_free_text(mb, wanted())

    assert isinstance(result, Ambiguous)
    assert (len(result.groups), result.close) == (1, True)


async def test_a_track_request_resolves_the_track_and_its_recordings():
    mb = FakeMusicBrainz()
    mb.add_group(ok_computer())

    result = await resolve_free_text(
        mb,
        wanted(
            SearchTerms(artist="Radiohead", track="Paranoid Android"), "track: Paranoid Android"
        ),
    )

    assert isinstance(result, Resolved)
    assert result.track is not None and result.track.title == "Paranoid Android"
    assert result.wanted is not None
    assert result.wanted.recording_ids == frozenset({"rec-1"})


async def test_a_group_whose_releases_all_do_not_fit_is_not_found():
    mb = FakeMusicBrainz()
    mb.add_group(replace(ok_computer(), status="Bootleg"))

    result = await resolve_free_text(mb, wanted())

    assert isinstance(result, NotFoundResult)
    assert result.reason == "MusicBrainz lists no Release in Radiohead - OK Computer"


async def test_preferred_countries_pick_the_edition():
    mb = FakeMusicBrainz()
    mb.add_group(ok_computer(), replace(ok_computer(JP), country="JP"))
    terms = wanted()

    default = await resolve_free_text(mb, terms)
    japanese = await resolve_free_text(mb, terms, preferred_countries=("JP", "XW"))

    assert isinstance(default, Resolved) and default.release.id == US
    assert isinstance(japanese, Resolved) and japanese.release.id == JP


# --- resolve_mbid --------------------------------------------------------------------------

MBID_CASES = [
    (US, None, None),
    (f"https://musicbrainz.org/release/{US}", None, None),
    (US, "paranoid android", "Paranoid Android"),
    (US, "Paranoid", "Paranoid Android"),
]


@pytest.mark.parametrize(("text", "track", "expected_track"), MBID_CASES)
async def test_resolve_mbid_resolves_the_release_and_the_track(
    text: str, track: str | None, expected_track: str | None
):
    mb = FakeMusicBrainz()
    mb.add(ok_computer())

    result = await resolve_mbid(mb, text, track)

    assert isinstance(result, Resolved)
    assert result.release.title == "OK Computer"
    if expected_track is None:
        assert result.track is None
    else:
        assert result.track is not None
        assert result.track.title == expected_track
    assert result.summary is None
    assert result.wanted is None
    assert result.release_group.releases == (ok_computer(),)


async def test_resolve_mbid_rejects_text_that_is_not_an_id_or_url():
    mb = FakeMusicBrainz()

    result = await resolve_mbid(mb, "not-an-id")

    assert isinstance(result, NotFoundResult)
    assert result.reason == "not a MusicBrainz Release ID or release URL"
    assert mb.lookups == []


async def test_resolve_mbid_reports_an_unknown_release():
    mb = FakeMusicBrainz()

    result = await resolve_mbid(mb, US)

    assert isinstance(result, NotFoundResult)
    assert result.reason == "MusicBrainz has no Release with this ID"


async def test_resolve_mbid_lists_every_track_matching_a_substring():
    mb = FakeMusicBrainz()
    release = replace(
        ok_computer(),
        tracks=(
            Track(1, 1, "Opening", 240_000, "rec-1"),
            Track(1, 2, "Komm, süsser Tod (Original)", 240_000, "rec-2"),
            Track(1, 3, "Komm, süsser Tod (Remix)", 240_000, "rec-3"),
        ),
    )
    mb.add(release)

    result = await resolve_mbid(mb, US, "Komm, süsser Tod")

    assert isinstance(result, NotFoundResult)
    assert result.reason == (
        "Multiple Tracks on Radiohead - OK Computer match 'Komm, süsser Tod': "
        "Komm, süsser Tod (Original), Komm, süsser Tod (Remix). "
        "Retry with the exact Track title."
    )


async def test_resolve_mbid_lists_the_first_twenty_tracks_when_none_matches():
    mb = FakeMusicBrainz()
    release = replace(
        ok_computer(),
        title="Huge Box Set",
        tracks=tuple(Track(1, i, f"Track {i:02d}", 180_000, f"rec-{i}") for i in range(1, 31)),
    )
    mb.add(release)

    result = await resolve_mbid(mb, US, "Missing")

    assert isinstance(result, NotFoundResult)
    assert "Track 01" in result.reason
    assert "Track 30" not in result.reason
    assert result.reason.endswith(
        "Tracks: " + ", ".join(f"Track {i:02d}" for i in range(1, 21)) + " (and 10 more)"
    )


# --- musicbrainz_error_message ---------------------------------------------------------------

ERROR_CASES = [
    (
        ServiceUnavailable("musicbrainz", "rate limited", status_code=503),
        False,
        "musicbrainz.org",
        True,
    ),
    (
        ServiceUnavailable("musicbrainz", "rate limited", status_code=503),
        True,
        "alongside track",
        True,
    ),
    (ServiceUnavailable("musicbrainz", "connect error"), False, "musicbrainz.org", False),
    (ServiceUnavailable("opensubsonic", "busy", status_code=503), False, "musicbrainz.org", False),
    (AuthRejected("musicbrainz", "bad credentials"), False, "musicbrainz.org", False),
]


@pytest.mark.parametrize(("error", "track", "needle", "present"), ERROR_CASES)
def test_musicbrainz_error_message_adds_the_503_hint_only_for_a_musicbrainz_503(
    error: ServiceUnavailable | AuthRejected, track: bool, needle: str, present: bool
):
    message = musicbrainz_error_message(error, track=track)

    assert message.startswith(str(error))
    assert (needle in message) is present
