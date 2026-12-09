"""Discogs: optional proof that a Release missing from MusicBrainz exists elsewhere."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import DiscogsHit, Genre, UrlLinks
from slskd_mcp.errors import InvalidArguments
from slskd_mcp.flow import (
    ElsewhereUrlSet,
    Flagged,
    NeedsChoice,
    NotFoundItem,
    RequestItem,
    UnavailableItem,
)
from tests.fakes.flow_world import World, share_flac, world
from tests.fakes.releases import US, ok_computer

pytestmark = pytest.mark.anyio

RG = "b1392450-e666-3926-a536-22c65f834433"

NOTHING = RequestItem(artist="Nobody", release="Nothing")
NOTHING_ON_DISCOGS = DiscogsHit(
    release_id="4950798",
    title="Nobody - Nothing",
    year="2014",
    country="Philippines",
    formats=("Vinyl", '7"', "Single"),
    label="Tiny Records",
    catalog_number="TINY-007",
)
OK_COMPUTER_ON_DISCOGS = DiscogsHit(
    release_id="1859740", title="Radiohead - OK Computer", master_id="21491"
)


async def missing(w: World, item: RequestItem = NOTHING) -> Flagged:
    [result] = await w.flow.request([item])
    assert isinstance(result, Flagged)
    return result


async def test_without_a_token_no_discogs_call_is_made(tmp_path: Path):
    w = world(tmp_path)
    w.discogs.add("Nobody", "Nothing", NOTHING_ON_DISCOGS)

    result = await missing(w)

    assert w.discogs.searches == []
    assert w.mb.url_lookups == []
    assert result.discogs is None
    assert "musicbrainz.org" in result.hint
    assert "download_override" in result.hint
    assert "user approval" in result.hint
    assert "No Discogs check ran" in result.hint
    assert "set_elsewhere_url" in result.hint


async def test_a_release_found_on_discogs_is_flagged_with_its_link(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Nobody", "Nothing", NOTHING_ON_DISCOGS)

    result = await missing(w)

    assert result.discogs == NOTHING_ON_DISCOGS
    assert "musicbrainz.org" in result.hint
    assert "download_override" in result.hint
    assert "user approval" in result.hint
    assert "https://www.discogs.com/release/4950798" in result.hint
    assert "Data provided by Discogs" in result.hint
    [flag] = w.flow.list_pending().flags
    assert (flag.discogs_id, flag.discogs_url) == (
        "4950798",
        "https://www.discogs.com/release/4950798",
    )
    assert w.mb.url_lookups == ["https://www.discogs.com/release/4950798"]


async def test_a_discogs_release_already_linked_in_musicbrainz_raises_no_flag(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Radiohead", "OK Kompooter", OK_COMPUTER_ON_DISCOGS)
    w.mb.links[OK_COMPUTER_ON_DISCOGS.url] = UrlLinks(release_ids=(US,))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Kompooter")])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == US
    assert w.flow.list_pending().flags == ()


async def test_a_group_whose_releases_all_do_not_fit_is_not_found_and_not_flagged(
    tmp_path: Path,
):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Radiohead", "OK Computer", OK_COMPUTER_ON_DISCOGS)
    w.mb.add_group(replace(ok_computer(), status="Bootleg"))

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])

    assert isinstance(result, NotFoundItem)
    assert result.reason == "MusicBrainz lists no Release in Radiohead - OK Computer"
    assert w.discogs.searches == [], "MusicBrainz has the Release group: nothing is missing"
    assert w.flow.list_pending().flags == ()


async def test_a_discogs_master_linked_in_musicbrainz_raises_no_flag(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Radiohead", "OK Kompooter", OK_COMPUTER_ON_DISCOGS)
    w.mb.links["https://www.discogs.com/master/21491"] = UrlLinks(release_group_ids=(RG,))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Kompooter")])

    assert isinstance(result, NeedsChoice)
    assert result.release.release_group_id == RG
    assert w.flow.list_pending().flags == ()


async def test_a_discogs_linked_release_unavailable_on_soulseek_keeps_the_discogs_url(
    tmp_path: Path,
):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Radiohead", "OK Kompooter", OK_COMPUTER_ON_DISCOGS)
    w.mb.links[OK_COMPUTER_ON_DISCOGS.url] = UrlLinks(release_ids=(US,))

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Kompooter")])

    assert isinstance(result, UnavailableItem)
    [unavailable] = w.flow.list_pending().unavailables
    assert unavailable.discogs_url == OK_COMPUTER_ON_DISCOGS.url


async def test_nothing_on_discogs_either_is_flagged_with_a_web_search_hint(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")

    result = await missing(w)

    assert w.discogs.searches != []
    assert result.discogs is None
    assert "musicbrainz.org" in result.hint
    assert "download_override" in result.hint
    assert "user approval" in result.hint
    assert "Discogs has no official release" in result.hint
    assert "set_elsewhere_url" in result.hint
    [flag] = w.flow.list_pending().flags
    assert flag.discogs_url is None


async def test_discogs_being_down_still_flags_the_release(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.down = True

    result = await missing(w)

    assert "musicbrainz.org" in result.hint
    assert "download_override" in result.hint
    assert "user approval" in result.hint
    assert "Discogs couldn't be checked" in result.hint
    assert len(w.flow.list_pending().flags) == 1


async def test_a_missing_track_is_looked_for_in_discogs_tracklists(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    w.discogs.add("Nobody", "Nothing", NOTHING_ON_DISCOGS, tracks=("Song",))

    result = await missing(w, RequestItem(artist="Nobody", track="Song"))

    assert result.discogs == NOTHING_ON_DISCOGS


# --- set_elsewhere_url ----------------------------------------------------------------


async def test_a_link_found_on_the_web_is_saved_on_the_missing_release_flag(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)
    url = "https://nobody.bandcamp.com/album/nothing"

    [(entry, outcome)] = await w.flow.manage_pending(
        "set_elsewhere_url", ids=[flagged.flag_id], url=url
    )

    assert (entry, outcome) == (flagged.flag_id, ElsewhereUrlSet(flagged.flag_id, url))
    [flag] = w.flow.list_pending().flags
    assert flag.elsewhere_url == url
    again = await missing(w)
    assert again.flag_id == flagged.flag_id
    [flag] = w.flow.list_pending().flags
    assert flag.elsewhere_url == url, "kept when the request is flagged again"


async def test_set_elsewhere_url_needs_one_missing_release_flag_and_a_web_link(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("set_elsewhere_url", ids=[flagged.flag_id], url="nope")
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("set_elsewhere_url", ids=[flagged.flag_id])
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending(
            "set_elsewhere_url", kind="missing-release", url="https://example.com/x"
        )


# --- Genres: source 2 -------------------------------------------------------------------


def thin_ok_computer(w: World) -> None:
    """OK Computer with too few MusicBrainz genre votes, listed on Discogs with its genres."""
    w.mb.add(replace(ok_computer(), release_group_genres=(Genre("electronic", 1),)))
    w.discogs.add(
        "Radiohead",
        "OK Computer",
        replace(OK_COMPUTER_ON_DISCOGS, genres=("Rock",), styles=("Alternative Rock",)),
    )
    share_flac(w, "u")


async def test_thin_musicbrainz_genres_fall_back_to_discogs_genres_and_styles(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    thin_ok_computer(w)

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.thin_genre is not None
    assert result.thin_genre.suggested == ("Alternative Rock", "Rock")
    assert w.mb.artist_lookups == []


async def test_without_a_token_discogs_is_no_genre_source(tmp_path: Path):
    w = world(tmp_path)
    thin_ok_computer(w)

    await w.flow.request([RequestItem(mbid=US)])

    assert w.discogs.searches == []


async def test_discogs_is_not_asked_when_musicbrainz_has_enough_votes(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    share_flac(w, "u")

    await w.flow.request([RequestItem(mbid=US)])

    assert w.discogs.searches == []


async def test_discogs_being_down_skips_it_as_a_genre_source(tmp_path: Path):
    w = world(tmp_path, discogs_token="tok")
    thin_ok_computer(w)
    w.discogs.down = True

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice), "the next source, not an error"
