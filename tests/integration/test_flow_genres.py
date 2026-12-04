"""Deciding a Release's genre tags before download, and tagging with them."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import ArtistCredit, CreditedArtist, Genre, Release
from slskd_mcp.flow import (
    NeedsChoice,
    Queued,
    RequestItem,
)
from tests.fakes.releases import US, ok_computer
from tests.integration.test_flow import World, share_flac, world

pytestmark = pytest.mark.anyio

RADIOHEAD = "a74b1b7f-71a5-4011-9441-d0b5e4122711"


def with_genres(w: World, *genres: tuple[str, int], artist: bool = False) -> Release:
    """OK Computer with these Release group genres, credited to an artist MusicBrainz knows
    when `artist` is set."""
    release = replace(
        ok_computer(),
        release_group_genres=tuple(Genre(n, c) for n, c in genres),
        credit=ArtistCredit((CreditedArtist(RADIOHEAD, "Radiohead", "Radiohead"),))
        if artist
        else None,
    )
    w.mb.add(release)
    return release


async def test_the_candidate_choice_shows_the_decided_genres_and_target_path(
    tmp_path: Path,
):
    w = world(tmp_path)
    with_genres(w, ("art rock", 15), ("alternative rock", 28), ("idm", 2), ("britpop", 1))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.target == "Radiohead - OK Computer"


async def test_a_filed_release_keeps_its_decided_genres_across_restart(tmp_path: Path):
    w = world(tmp_path)
    with_genres(w, ("art rock", 15), ("alternative rock", 28), ("idm", 2), ("britpop", 1))
    share_flac(w, "u")
    [result] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(result, NeedsChoice)

    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    assert queued.download.genres == ("alternative rock", "art rock", "idm", "britpop")
    w.restart()  # the decision is saved on the Download record
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [call] = w.filer.calls
    assert call.genres == ("alternative rock", "art rock", "idm", "britpop")
    assert report.library_paths[0].is_relative_to(w.filer.ready)


async def test_thin_release_genres_fall_back_to_the_artists_genres(tmp_path: Path):
    w = world(tmp_path)
    with_genres(w, ("techno", 1), artist=True)
    w.mb.artist_genres_by_id[RADIOHEAD] = (Genre("art rock", 22), Genre("idm", 4))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.thin_genre is not None
    assert result.thin_genre.suggested == ("art rock", "idm")
    assert w.mb.artist_lookups == [RADIOHEAD]


async def test_one_musicbrainz_genre_stays_on_the_tag_while_the_flag_suggests_fallbacks(
    tmp_path: Path,
):
    w = world(tmp_path, auto_download=True)
    with_genres(w, ("techno", 1), artist=True)
    w.mb.artist_genres_by_id[RADIOHEAD] = (Genre("art rock", 22), Genre("idm", 4))
    share_flac(w, "u")

    [queued] = await w.flow.request([RequestItem(mbid=US, genres=("dream pop",))])

    assert isinstance(queued, Queued)
    assert queued.download.genres == ("techno",)
    assert queued.thin_genre is not None
    assert queued.thin_genre.suggested == ("art rock", "idm")
    [flag] = w.services.store.flags()
    assert flag.genres == ("art rock", "idm")


async def test_the_artist_is_not_looked_up_when_the_release_genres_are_enough(tmp_path: Path):
    w = world(tmp_path)
    with_genres(w, ("art rock", 15), ("alternative rock", 5), artist=True)
    share_flac(w, "u")

    await w.flow.request([RequestItem(mbid=US)])

    assert w.mb.artist_lookups == []


async def test_the_models_suggested_genres_fill_the_tag_when_no_source_has_any(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    with_genres(w)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US, genres=("art rock", "dream pop"))])

    assert isinstance(result, Queued)
    assert result.download.genres == ("art rock", "dream pop")
