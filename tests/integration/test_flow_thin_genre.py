"""The thin-genre Flag: raised when a Release group's MusicBrainz genres are thin, shared by its
editions, accepted with a genre override, and retried by fetching the votes again."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import ArtistCredit, CreditedArtist, Flag, Genre, Release
from slskd_mcp.errors import InvalidArguments, NotFound
from slskd_mcp.flow import (
    Flagged,
    GenreOverridden,
    NeedsChoice,
    OverrideRemoved,
    Queued,
    RequestItem,
    Retagged,
    StillThin,
)
from tests.fakes.releases import JP, US, ok_computer
from tests.integration.test_flow import World, share_flac, world

pytestmark = pytest.mark.anyio

GROUP = ok_computer().release_group_id
RADIOHEAD = "a74b1b7f-71a5-4011-9441-d0b5e4122711"


def thin(w: World, rid: str = US, *genres: tuple[str, int]) -> Release:
    """An edition of OK Computer whose MusicBrainz genres have fewer than 2 votes each."""
    release = replace(
        ok_computer(rid),
        release_group_genres=tuple(Genre(n, c) for n, c in genres or (("art rock", 1),)),
    )
    w.mb.add(release)
    return release


async def queue(w: World, mbid: str = US) -> Queued:
    """Request and queue `mbid`, with the model suggesting "art rock" to fill a thin gap.
    Another edition, or the same one again, is queued past the duplicate check."""
    item = RequestItem(mbid=mbid, genres=("art rock",))
    [result] = await w.flow.request([item], allow_duplicate=True)
    assert isinstance(result, NeedsChoice)
    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    return queued


async def test_a_thin_release_group_raises_one_flag_shared_by_its_editions(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    thin(w, JP)
    share_flac(w, "u")

    await queue(w, US)
    await queue(w, JP)

    [flag] = w.services.store.flags()
    assert flag.kind == "thin-genre"
    assert flag.subject == GROUP
    assert not flag.blocking
    assert flag.voting_url == f"https://musicbrainz.org/release-group/{GROUP}/tags"


async def test_the_candidate_choice_shows_the_voting_link_and_the_suggested_genres_to_vote_for(
    tmp_path: Path,
):
    w = world(tmp_path)
    thin(w, US, ("art rock", 1))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US, genres=("dream pop",))])

    assert isinstance(result, NeedsChoice)
    assert result.thin_genre is not None
    assert result.thin_genre.voting_url == f"https://musicbrainz.org/release-group/{GROUP}/tags"
    assert result.thin_genre.suggested == ("dream pop",), "the source that filled the gap"
    assert w.services.store.flags() == [], "saved only once the Download is queued"


async def test_the_flag_suggests_the_genres_of_the_source_that_filled_the_gap(tmp_path: Path):
    w = world(tmp_path)
    release = thin(w, US, ("art rock", 1))
    credit = ArtistCredit((CreditedArtist(RADIOHEAD, "Radiohead", "Radiohead"),))
    w.mb.add(replace(release, credit=credit))
    w.mb.artist_genres_by_id[RADIOHEAD] = (Genre("alternative rock", 9), Genre("idm", 4))
    share_flac(w, "u")

    queued = await queue(w, US)

    assert queued.thin_genre is not None, "raised even though the artist filled the gap"
    [flag] = w.services.store.flags()
    assert queued.thin_genre.flag_id == flag.id
    assert flag.genres == ("alternative rock", "idm")


async def test_a_release_group_with_enough_voted_genres_raises_no_flag(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US, ("art rock", 1), ("alternative rock", 1))
    share_flac(w, "u")

    queued = await queue(w, US)

    assert queued.thin_genre is None
    assert w.services.store.flags() == []


async def test_an_override_clears_the_flag_and_stops_it_being_raised_again(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    thin(w, JP)
    share_flac(w, "u")
    await queue(w, US)
    [flag] = w.services.store.flags()

    [(entry, outcome)] = await w.flow.manage_pending("override_genre", ids=[flag.id])

    assert (entry, outcome) == (flag.id, GenreOverridden(GROUP, "Radiohead - OK Computer"))
    assert w.services.store.flags() == []
    queued = await queue(w, JP)
    assert queued.thin_genre is None
    assert w.services.store.flags() == []
    [override] = w.flow.list_pending(kind="genre-override").genre_overrides
    assert override.release_group_id == GROUP


async def test_removing_an_override_lets_the_flag_be_raised_again(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    share_flac(w, "u")
    await queue(w, US)
    [flag] = w.services.store.flags()
    await w.flow.manage_pending("override_genre", ids=[flag.id])

    [(entry, outcome)] = await w.flow.manage_pending("remove_override", ids=[GROUP])

    assert (entry, outcome) == (GROUP, OverrideRemoved(GROUP))
    assert w.services.store.genre_overrides() == []
    queued = await queue(w, US)
    assert queued.thin_genre is not None


async def test_only_a_thin_genre_flag_takes_a_genre_override(tmp_path: Path):
    w = world(tmp_path)
    [missing] = await w.flow.request([RequestItem(artist="Nobody", release="Nothing")])
    assert isinstance(missing, Flagged)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("override_genre", ids=[missing.flag_id])


async def test_filing_attaches_the_library_paths_and_reports_the_flag(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    share_flac(w, "u")
    await queue(w, US)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [flag] = w.services.store.flags()
    assert flag.library_paths == tuple(str(p) for p in report.library_paths)
    assert report.thin_genre is not None
    assert report.thin_genre.flag_id == flag.id


async def filed_thin(w: World) -> Flag:
    """OK Computer queued and filed with thin genres: its thin-genre Flag, holding its paths."""
    thin(w, US)
    share_flac(w, "u")
    await queue(w, US)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"
    [flag] = w.services.store.flags()
    return flag


async def test_retry_while_still_thin_keeps_the_flag_and_rewrites_nothing(tmp_path: Path):
    w = world(tmp_path)
    flag = await filed_thin(w)

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(outcome, StillThin)
    assert outcome.thin_genre.flag_id == flag.id
    assert w.filer.retags == []
    [still] = w.services.store.flags()
    assert still.attempts == 1


async def test_retry_once_voted_rewrites_only_the_genre_tag_and_clears_the_flag(tmp_path: Path):
    w = world(tmp_path)
    flag = await filed_thin(w)
    thin(w, US, ("electronic", 3), ("art rock", 5), ("idm", 1), ("britpop", 2))

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(outcome, Retagged)
    assert outcome.genres == ("art rock", "electronic", "britpop", "idm")
    assert w.filer.retags == [
        (tuple(Path(p) for p in flag.library_paths), ("art rock", "electronic", "britpop", "idm"))
    ]
    assert len(w.filer.calls) == 1, "not filed again: the folder never moves"
    assert w.services.store.flags() == []


async def test_retry_before_filing_updates_the_genres_the_download_files_with(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    share_flac(w, "u")
    queued = await queue(w, US)
    [flag] = w.services.store.flags()
    thin(w, US, ("idm", 4), ("electronic", 2))

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(outcome, Retagged)
    assert outcome.library_paths == ()
    assert w.filer.retags == []
    saved = w.services.store.download(queued.download.id)
    assert saved is not None
    assert saved.genres == ("idm", "electronic")
    assert w.services.store.flags() == []


async def test_a_later_queue_that_finds_enough_votes_clears_the_flag_and_retags(tmp_path: Path):
    w = world(tmp_path)
    flag = await filed_thin(w)
    thin(w, JP, ("art rock", 5), ("alternative rock", 2))

    queued = await queue(w, JP)

    assert queued.thin_genre is None
    assert w.services.store.flags() == []
    assert w.filer.retags == [
        (tuple(Path(p) for p in flag.library_paths), ("art rock", "alternative rock"))
    ]


async def test_a_release_group_with_no_flag_can_be_overridden_by_its_mbid(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    share_flac(w, "u")

    [(entry, outcome)] = await w.flow.manage_pending("override_genre", ids=[GROUP])

    assert (entry, outcome) == (GROUP, GenreOverridden(GROUP, "Radiohead - OK Computer"))
    queued = await queue(w, US)
    assert queued.thin_genre is None
    assert w.services.store.flags() == []


async def test_overriding_a_release_group_by_mbid_clears_its_flag(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US)
    share_flac(w, "u")
    await queue(w, US)

    await w.flow.manage_pending("override_genre", ids=[GROUP])

    assert w.services.store.flags() == []
    assert [o.release_group_id for o in w.services.store.genre_overrides()] == [GROUP]


async def test_an_unknown_release_group_cannot_be_overridden(tmp_path: Path):
    w = world(tmp_path)

    with pytest.raises(NotFound):
        await w.flow.manage_pending("override_genre", ids=["00000000-0000-0000-0000-000000000000"])


async def test_filing_refreshes_genres_and_clears_thin_flag_when_voted_during_download(
    tmp_path: Path,
):
    w = world(tmp_path)
    thin(w, US, ("art rock", 1))
    share_flac(w, "u")
    await queue(w, US)
    [flag] = w.services.store.flags()

    # User votes on MusicBrainz while the Download is in progress.
    thin(w, US, ("electronic", 3), ("art rock", 5), ("idm", 1))
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert w.filer.calls[0].genres == ("art rock", "electronic", "idm")
    assert report.download.genres == ("art rock", "electronic", "idm")
    assert report.thin_genre is None
    assert w.services.store.flags() == []
    assert any(
        n.kind == "thin-genre-cleared"
        and flag.id in n.message
        and "art rock, electronic, idm" in n.message
        for n in report.notes
    )


async def test_filing_retags_earlier_ready_paths_on_cleared_flag_and_adds_note(tmp_path: Path):
    w = world(tmp_path)
    flag = await filed_thin(w)
    earlier_paths = tuple(Path(p) for p in flag.library_paths)
    thin(w, JP, ("art rock", 1))
    await queue(w, JP)

    # Votes arrive while JP is downloading.
    thin(w, JP, ("art rock", 5), ("alternative rock", 2))
    w.slskd.complete(list(w.slskd.queued)[-1])

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.thin_genre is None
    assert w.services.store.flags() == []
    assert w.filer.retags == [(earlier_paths, ("art rock", "alternative rock"))]
    assert any(
        n.kind == "genres-retagged" and n.paths == earlier_paths and flag.id in n.message
        for n in report.notes
    )


async def test_filing_treats_retag_failure_of_earlier_files_as_non_fatal_note(tmp_path: Path):
    w = world(tmp_path)
    await filed_thin(w)
    thin(w, JP, ("art rock", 1))
    await queue(w, JP)

    thin(w, JP, ("art rock", 5), ("alternative rock", 2))
    w.filer.retag_failure = "permission denied"
    w.slskd.complete(list(w.slskd.queued)[-1])

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.thin_genre is None
    assert any(n.kind == "retag-failed" and "permission denied" in n.message for n in report.notes)


async def test_filing_keeps_fallback_genres_when_musicbrainz_is_still_thin(tmp_path: Path):
    w = world(tmp_path)
    release = thin(w, US, ("art rock", 1))
    credit = ArtistCredit((CreditedArtist(RADIOHEAD, "Radiohead", "Radiohead"),))
    w.mb.add(replace(release, credit=credit))
    w.mb.artist_genres_by_id[RADIOHEAD] = (Genre("alternative rock", 9), Genre("idm", 4))
    share_flac(w, "u")
    queued = await queue(w, US)

    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert w.filer.calls[0].genres == queued.download.genres
    assert report.download.genres == queued.download.genres
    assert report.thin_genre is not None


async def test_filing_refreshes_genres_even_without_open_thin_flag(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US, ("art rock", 5), ("alternative rock", 2))
    share_flac(w, "u")
    await queue(w, US)
    assert w.services.store.flags() == []

    thin(w, US, ("electronic", 9), ("art rock", 5), ("idm", 3))
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert w.filer.calls[0].genres == ("electronic", "art rock", "idm")
    assert report.download.genres == ("electronic", "art rock", "idm")
    assert report.thin_genre is None


async def test_weak_match_does_not_clear_thin_genre_flag(tmp_path: Path):
    w = world(tmp_path)
    thin(w, US, ("art rock", 1))
    share_flac(w, "u")
    await queue(w, US)
    [flag] = w.services.store.flags()

    thin(w, US, ("electronic", 3), ("art rock", 5))
    w.filer.weak_match()
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "flagged"
    assert w.services.store.thin_genre_flag(GROUP) is not None
    assert w.services.store.thin_genre_flag(GROUP).id == flag.id  # type: ignore[union-attr]
