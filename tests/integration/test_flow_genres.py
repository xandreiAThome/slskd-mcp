"""Deciding a Release's Top-level genre before download, and filing under it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import ArtistCredit, CreditedArtist, Genre, Release
from slskd_mcp.flow import (
    NeedsChoice,
    NeedsGenreChoice,
    Queued,
    RequestItem,
    UnavailableItem,
)
from slskd_mcp.state import LearnedGenres
from tests.fakes.releases import TRACKS, US, ok_computer
from tests.integration.test_flow import World, share_flac, world

pytestmark = pytest.mark.anyio

RADIOHEAD = "a74b1b7f-71a5-4011-9441-d0b5e4122711"
TABLE = {"Rock": ["alternative rock", "art rock"], "Electronic": ["idm", "techno"]}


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


async def test_the_candidate_choice_shows_the_decided_top_level_genre_as_the_target_path(
    tmp_path: Path,
):
    w = world(tmp_path)
    with_genres(w, ("art rock", 15), ("alternative rock", 28), ("idm", 2), ("britpop", 1))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.top_genre == "Rock"
    assert result.target == "Rock/Radiohead/OK Computer"


async def test_a_filed_release_lands_under_its_decided_top_level_genre(tmp_path: Path):
    w = world(tmp_path)
    with_genres(w, ("art rock", 15), ("alternative rock", 28), ("idm", 2), ("britpop", 1))
    share_flac(w, "u")
    [result] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(result, NeedsChoice)

    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    assert queued.download.top_genre == "Rock"
    assert queued.download.genres == ("alternative rock", "art rock", "idm")
    w.restart()  # the decision is saved on the Download record
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [call] = w.filer.calls
    assert (call.top_genre, call.genres) == ("Rock", ("alternative rock", "art rock", "idm"))
    assert report.library_paths[0].is_relative_to(w.filer.library / "Rock")


async def test_the_config_genres_table_replaces_the_shipped_one(tmp_path: Path):
    w = world(tmp_path, genres={"Guitar Music": ["art rock", "alternative rock"]})
    with_genres(w, ("art rock", 15), ("alternative rock", 28))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.top_genre == "Guitar Music"


async def test_thin_release_genres_fall_back_to_the_artists_genres(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("techno", 1), artist=True)
    w.mb.artist_genres_by_id[RADIOHEAD] = (Genre("art rock", 22), Genre("idm", 4))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsChoice)
    assert result.top_genre == "Rock"
    assert w.mb.artist_lookups == [RADIOHEAD]


async def test_the_artist_is_not_looked_up_when_the_release_genres_are_enough(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("art rock", 15), artist=True)
    share_flac(w, "u")

    await w.flow.request([RequestItem(mbid=US)])

    assert w.mb.artist_lookups == []


async def test_an_unclear_fit_asks_for_the_top_level_genre_before_searching(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("hyperpop", 7), ("bubblegum bass", 3))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsGenreChoice)
    assert result.release.id == US
    assert [c.top_genre for c in result.choices] == ["Rock", "Electronic"]
    assert result.genres == ("hyperpop", "bubblegum bass")
    assert w.slskd.searches == [], "the genre is decided before Soulseek is searched"


async def test_choosing_the_genre_continues_to_the_candidate_choice_and_remembers_it(
    tmp_path: Path,
):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("hyperpop", 7), ("bubblegum bass", 3))
    share_flac(w, "u")
    [asked] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(asked, NeedsGenreChoice)
    electronic = next(c for c in asked.choices if c.top_genre == "Electronic")

    result = await w.flow.choose(electronic.choice_id)

    assert isinstance(result, NeedsChoice)
    assert result.top_genre == "Electronic"
    assert result.target == "Electronic/Radiohead/OK Computer"
    learned = LearnedGenres.in_folder(w.services.config.data_folder).read()
    assert learned == {"hyperpop": "Electronic", "bubblegum bass": "Electronic"}

    # Learned: the next request decides without asking.
    [again] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(again, NeedsChoice)
    assert again.top_genre == "Electronic"


async def test_a_genre_chosen_without_remember_saves_nothing(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("hyperpop", 7))
    share_flac(w, "u")
    [asked] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(asked, NeedsGenreChoice)

    await w.flow.choose(asked.choices[0].choice_id, remember=False)

    assert LearnedGenres.in_folder(w.services.config.data_folder).read() == {}


async def test_auto_download_takes_the_models_suggestion_for_an_unclear_fit(tmp_path: Path):
    w = world(tmp_path, genres=TABLE, auto_download=True)
    with_genres(w, ("hyperpop", 7))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US, genre="electronic")])

    assert isinstance(result, Queued)
    assert result.download.top_genre == "Electronic"
    assert result.genre_suggested
    assert LearnedGenres.in_folder(w.services.config.data_folder).read() == {}


async def test_the_models_suggested_genres_fill_the_tag_when_no_source_has_any(tmp_path: Path):
    w = world(tmp_path, genres=TABLE, auto_download=True)
    with_genres(w)
    share_flac(w, "u")

    [result] = await w.flow.request(
        [RequestItem(mbid=US, genre="Rock", genres=("art rock", "dream pop"))]
    )

    assert isinstance(result, Queued)
    assert result.download.top_genre == "Rock"
    assert result.download.genres == ("art rock", "dream pop")
    assert not result.genre_suggested, "the suggested genres mapped clearly"


async def test_auto_download_without_a_suggestion_still_asks(tmp_path: Path):
    w = world(tmp_path, genres=TABLE, auto_download=True)
    with_genres(w, ("hyperpop", 7))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsGenreChoice)


async def test_learned_mappings_at_a_newer_version_are_skipped_and_left_alone(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    learned = LearnedGenres.in_folder(w.services.config.data_folder)
    learned.path.parent.mkdir(parents=True, exist_ok=True)
    newer = 'version = 2\n\n[mappings]\nhyperpop = "Electronic"\n'
    learned.path.write_text(newer, encoding="utf-8")
    with_genres(w, ("hyperpop", 7))
    share_flac(w, "u")

    [asked] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(asked, NeedsGenreChoice), "the newer file's mapping isn't used"
    await w.flow.choose(asked.choices[0].choice_id)

    assert learned.path.read_text(encoding="utf-8") == newer


async def test_an_unavailable_release_keeps_its_decided_genre(tmp_path: Path):
    w = world(tmp_path, genres=TABLE)
    with_genres(w, ("idm", 9))
    share_flac(w, "partial", tracks=TRACKS[:2])

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, UnavailableItem)
    [saved] = w.services.store.unavailables()
    assert saved.top_genre == "Electronic"
