from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.errors import ServiceUnavailable
from slskd_mcp.flow import (
    ItemError,
    LookupAmbiguous,
    LookupResolved,
    NotFoundItem,
    RequestItem,
)
from tests.fakes.releases import US, ok_computer
from tests.integration.test_flow import world

pytestmark = pytest.mark.anyio


async def test_lookup_by_mbid_returns_release_group_and_tracks_without_side_effects(
    tmp_path: Path,
):
    w = world(tmp_path)
    release = replace(ok_computer(), primary_type="Album", secondary_types=("Soundtrack",))
    w.mb.add(release)
    # Fail if OpenSubsonic is touched: lookup_release is strictly MusicBrainz-only.
    w.library.error = ServiceUnavailable("opensubsonic", "should not be called")

    result = await w.flow.lookup_release(RequestItem(mbid=US))

    assert isinstance(result, LookupResolved)
    assert result.release.id == US
    assert result.release.artist == "Radiohead"
    assert result.release.title == "OK Computer"
    assert result.release_group_mbid == release.release_group_id
    assert result.primary_type == "Album"
    assert result.secondary_types == ("Soundtrack",)
    assert result.track is None
    assert result.tracks == release.tracks
    assert w.mb.lookups == [US]
    assert w.slskd.searches == []
    assert w.flow.pending_counts() == (0, 0)


async def test_lookup_by_mbid_url_and_track(tmp_path: Path):
    w = world(tmp_path)
    url = f"https://musicbrainz.org/release/{US}"

    result = await w.flow.lookup_release(RequestItem(mbid=url, track="Paranoid Android"))

    assert isinstance(result, LookupResolved)
    assert result.release.id == US
    assert result.track is not None
    assert result.track.title == "Paranoid Android"
    assert result.tracks == ok_computer().tracks


async def test_lookup_by_mbid_with_unknown_track_returns_not_found(tmp_path: Path):
    w = world(tmp_path)

    result = await w.flow.lookup_release(RequestItem(mbid=US, track="Nonexistent Song"))

    assert isinstance(result, NotFoundItem)
    assert "Nonexistent Song" in result.reason


async def test_lookup_by_artist_and_release_resolves_single_group(tmp_path: Path):
    w = world(tmp_path)
    release = replace(ok_computer(), primary_type="Album")
    w.mb.add_group(release)

    result = await w.flow.lookup_release(RequestItem(artist="Radiohead", release="OK Computer"))

    assert isinstance(result, LookupResolved)
    assert result.release.id == US
    assert result.release_group_mbid == release.release_group_id
    assert result.primary_type == "Album"
    assert result.tracks == release.tracks
    assert w.slskd.searches == []


async def test_lookup_by_artist_and_track_resolves_release_and_matched_track(tmp_path: Path):
    w = world(tmp_path)
    release = replace(ok_computer(), primary_type="Album")
    w.mb.add_group(release)

    result = await w.flow.lookup_release(RequestItem(artist="Radiohead", track="Paranoid Android"))

    assert isinstance(result, LookupResolved)
    assert result.release.id == US
    assert result.track is not None
    assert result.track.title == "Paranoid Android"
    assert result.tracks == release.tracks


async def test_lookup_ambiguous_returns_candidates_without_stateful_choices(tmp_path: Path):
    w = world(tmp_path)
    blue = replace(
        ok_computer(),
        id="11111111-1111-1111-1111-111111111111",
        release_group_id="rg-blue",
        artist="Weezer",
        title="Weezer",
        date="1994-05-10",
        primary_type="Album",
    )
    green = replace(
        ok_computer(),
        id="22222222-2222-2222-2222-222222222222",
        release_group_id="rg-green",
        artist="Weezer",
        title="Weezer",
        date="2001-05-15",
        primary_type="Album",
    )
    w.mb.add_group(blue, disambiguation="Blue Album")
    w.mb.add_group(green, disambiguation="Green Album")

    result = await w.flow.lookup_release(RequestItem(artist="Weezer", release="Weezer"))

    assert isinstance(result, LookupAmbiguous)
    assert [c.id for c in result.candidates] == ["rg-blue", "rg-green"]
    assert [c.disambiguation for c in result.candidates] == ["Blue Album", "Green Album"]
    assert w.flow.pending_counts() == (0, 0)


async def test_lookup_not_found_does_not_raise_flag_or_call_discogs(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.down = True

    result = await w.flow.lookup_release(RequestItem(artist="Nobody", release="Nothing"))

    assert isinstance(result, NotFoundItem)
    assert "MusicBrainz" in result.reason
    assert w.discogs.searches == []
    assert w.flow.pending_counts() == (0, 0)


async def test_lookup_empty_item_returns_not_found(tmp_path: Path):
    w = world(tmp_path)

    result = await w.flow.lookup_release(RequestItem())

    assert isinstance(result, NotFoundItem)


async def test_lookup_musicbrainz_503_includes_fallback_hint(tmp_path: Path):
    w = world(tmp_path)
    err = ServiceUnavailable("musicbrainz", "rate limited", status_code=503)
    w.mb.search_error = err
    w.mb.lookup_error = err

    release_err = await w.flow.lookup_release(
        RequestItem(artist="Radiohead", release="OK Computer")
    )
    track_err = await w.flow.lookup_release(RequestItem(artist="Radiohead", track="Karma Police"))
    mbid_err = await w.flow.lookup_release(RequestItem(mbid=US))

    assert isinstance(release_err, ItemError)
    assert release_err.service == "musicbrainz"
    assert "musicbrainz.org" in release_err.message
    assert "alongside track" not in release_err.message

    assert isinstance(track_err, ItemError)
    assert "alongside track" in track_err.message

    assert isinstance(mbid_err, ItemError)
    assert "musicbrainz.org" not in mbid_err.message
