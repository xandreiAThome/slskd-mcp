"""Requests by fields and free text, the Release group choice, and single Tracks."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import ArtistCredit, CreditedArtist, SearchMode
from slskd_mcp.flow import (
    ChoiceExpired,
    ChoseTogether,
    Flagged,
    NeedsChoice,
    NeedsReleaseGroupChoice,
    NotFoundItem,
    Queued,
    RequestItem,
    UnavailableItem,
)
from tests.fakes.releases import JP, TRACKS, US, ok_computer
from tests.fakes.slskd import folder_of
from tests.integration.test_flow import World, share_flac, world

pytestmark = pytest.mark.anyio

OK_COMPUTER = RequestItem(artist="Radiohead", release="OK Computer")
OTHER_GROUP = "0f0f0f0f-1111-4222-8333-444444444444"


def free_text_world(tmp_path: Path, **kwargs: object) -> World:
    w = world(tmp_path, **kwargs)  # type: ignore[arg-type]
    w.mb.releases.clear()
    return w


async def test_a_release_by_artist_and_title_resolves_through_its_release_group(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == US
    assert w.mb.searches == [("release", SearchMode.EXACT)]
    assert w.slskd.searches == ["Radiohead OK Computer"]


async def test_a_candidate_may_fit_any_edition_of_the_release_group(tmp_path: Path):
    w = free_text_world(tmp_path)
    jp = ok_computer(JP, tracks=(*TRACKS, ("Lucky", 259)))
    w.mb.add_group(ok_computer(), jp)
    share_flac(w, "u", tracks=(*TRACKS, ("Lucky", 259)))

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)
    assert result.choices[0].candidate.release.id == JP


async def test_release_groups_tied_at_the_top_score_are_a_release_group_choice(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    reissue = replace(ok_computer(JP), release_group_id=OTHER_GROUP, date="2017-06-23")
    w.mb.add_group(reissue)
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.id for c in result.choices] == [
        ok_computer().release_group_id,
        OTHER_GROUP,
    ]
    assert w.slskd.searches == [], "nothing is searched on Soulseek before the choice"

    chosen = await w.flow.choose(result.choices[0].choice_id)

    assert isinstance(chosen, NeedsChoice)
    assert chosen.release.id == US
    assert isinstance(await w.flow.choose(result.choices[1].choice_id), ChoiceExpired)


async def test_a_lower_scored_release_group_is_not_offered(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    w.mb.add_group(replace(ok_computer(JP), release_group_id=OTHER_GROUP), score=80)
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)


async def test_an_empty_search_retries_unquoted_then_dismax(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer(), found_by=SearchMode.DISMAX)
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)
    assert w.mb.searches == [
        ("release", SearchMode.EXACT),
        ("release", SearchMode.UNQUOTED),
        ("release", SearchMode.DISMAX),
    ]


async def test_a_loose_search_returning_something_else_counts_as_finding_nothing(
    tmp_path: Path,
):
    w = free_text_world(tmp_path)
    w.mb.add_group(
        replace(ok_computer(), title="Kid A", release_group_id=OTHER_GROUP),
        found_by=SearchMode.UNQUOTED,
        any_terms=True,
    )
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, Flagged)
    assert [mode for _, mode in w.mb.searches] == [*SearchMode, *SearchMode]


async def test_a_close_match_from_a_loose_search_is_asked_about_not_picked(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer(), found_by=SearchMode.DISMAX, any_terms=True)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohed", release="OK Computr")])

    assert isinstance(result, NeedsReleaseGroupChoice)
    [choice] = result.choices
    assert choice.release_group.title == "OK Computer"
    assert "exactly" in result.question
    assert w.slskd.searches == []

    chosen = await w.flow.choose(choice.choice_id)

    assert isinstance(chosen, NeedsChoice)


async def test_an_ampersand_and_and_name_the_same_artist(tmp_path: Path):
    w = free_text_world(tmp_path)
    bookends = replace(ok_computer(), title="Bookends", artist="Simon & Garfunkel")
    w.mb.add_group(bookends, found_by=SearchMode.UNQUOTED, any_terms=True)

    [result] = await w.flow.request([RequestItem(artist="Simon and Garfunkel", release="Bookends")])

    # Picked, not asked about as a close match; nobody shares it.
    assert isinstance(result, UnavailableItem)
    assert result.release.title == "Bookends"


async def test_browsing_the_artists_release_groups_comes_after_every_search(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer(), found_by=None)
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)
    assert len(w.mb.searches) == 3
    assert w.mb.browsed_artists == ["artist-Radiohead"]


async def test_a_release_missing_after_every_retry_is_flagged_and_nothing_downloads(
    tmp_path: Path,
):
    w = free_text_world(tmp_path)
    w.mb.add_group(replace(ok_computer(), title="Kid A", release_group_id=OTHER_GROUP))
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, Flagged)
    assert result.flag == "missing-release"
    assert "Radiohead" in result.input
    assert "web" in result.hint
    assert [mode for _, mode in w.mb.searches] == [*SearchMode, *SearchMode]
    assert 'artist="Radiohead", release="OK Computer"' in result.reason
    assert "title-only" in result.reason
    assert w.mb.browsed_artists == ["artist-Radiohead"]
    assert w.slskd.searches == []
    for ran in ("exact", "unquoted", "dismax", "the artist's Release groups"):
        assert ran in result.reason


async def test_a_missing_free_text_query_names_only_the_searches_that_ran(tmp_path: Path):
    w = free_text_world(tmp_path)

    [result] = await w.flow.request([RequestItem(query="nobody - nothing")])

    assert isinstance(result, Flagged)
    assert "exact" in result.reason and "dismax" in result.reason
    assert "unquoted" not in result.reason
    assert "artist" not in result.reason


async def test_artists_tied_by_name_are_each_browsed(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer(), found_by=None, artist_id="radiohead-1")
    w.mb.add_group(
        replace(ok_computer(JP), release_group_id=OTHER_GROUP),
        found_by=None,
        artist_id="radiohead-2",
    )
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert w.mb.browsed_artists == ["radiohead-1", "radiohead-2"]
    assert isinstance(result, NeedsReleaseGroupChoice)
    assert {c.release_group.id for c in result.choices} == {
        ok_computer().release_group_id,
        OTHER_GROUP,
    }


async def test_a_free_text_query_is_searched(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(query="radiohead - ok computer (1997)")])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == US


async def test_an_item_naming_no_release_track_or_query_is_not_found(tmp_path: Path):
    w = free_text_world(tmp_path)

    [result] = await w.flow.request([RequestItem(artist="Radiohead")])

    assert isinstance(result, NotFoundItem)
    assert w.mb.searches == []


# --- Single Tracks -----------------------------------------------------------------


PARANOID = RequestItem(artist="Radiohead", track="Paranoid Android")


async def test_a_single_track_is_searched_by_its_own_title_first(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, NeedsChoice)
    assert result.track is not None
    assert result.track.title == "Paranoid Android"
    assert w.mb.searches == [("recording", SearchMode.EXACT)]
    assert w.slskd.searches == ["Radiohead Paranoid Android"]


async def test_a_single_track_credited_with_a_featured_artist_is_found(tmp_path: Path):
    w = free_text_world(tmp_path)
    release = ok_computer()
    featuring = ArtistCredit(
        (
            CreditedArtist("radiohead", "Radiohead", "Radiohead", " feat. "),
            CreditedArtist("guest", "A Guest", "Guest, A"),
        )
    )
    tracks = tuple(
        replace(t, credit=featuring) if t.title == "Paranoid Android" else t for t in release.tracks
    )
    w.mb.add_group(replace(release, tracks=tracks))
    share_flac(w, "u")

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, NeedsChoice)
    assert result.track is not None and result.track.title == "Paranoid Android"


async def test_a_single_track_falls_back_to_the_album_query(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    # The uploader's file names don't carry the Track title the search looks for.
    renamed = [(f"Track {i + 1}", length) for i, (_, length) in enumerate(TRACKS)]
    w.slskd.share("u", folder_of(*renamed, folder="@@u\\Radiohead\\OK Computer (1997)"))

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, NeedsChoice)
    assert w.slskd.searches == ["Radiohead Paranoid Android", "Radiohead OK Computer"]


async def test_only_the_single_tracks_file_is_queued_and_it_files_into_its_release(
    tmp_path: Path,
):
    w = free_text_world(tmp_path, auto_download=True)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, Queued)
    assert result.download.track is not None
    [(batch, call)] = w.slskd.queued.items()
    assert [f.basename for f in call.files] == ["02 - Paranoid Android.flac"]

    w.slskd.complete(batch)
    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [to_file] = w.filer.calls
    assert to_file.track is not None and to_file.track.title == "Paranoid Android"
    assert [p.relative_to(w.filer.ready).as_posix() for p in report.library_paths] == [
        "Radiohead - OK Computer/02 Paranoid Android.flac"
    ]


async def test_a_single_track_nobody_shares_is_unavailable(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, UnavailableItem)
    assert result.track is not None


async def test_a_single_track_missing_from_musicbrainz_is_flagged(tmp_path: Path):
    w = free_text_world(tmp_path)

    [result] = await w.flow.request([PARANOID])

    assert isinstance(result, Flagged)
    assert [kind for kind, _ in w.mb.searches] == ["recording"] * 6
    assert "unquoted" in result.reason
    assert "title-only" in result.reason
    assert 'artist="Radiohead", track="Paranoid Android"' in result.reason
    assert "artist's Release groups" not in result.reason, (
        "no release named, so no artist browse ran"
    )


async def test_twenty_items_each_get_a_result(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    results = await w.flow.request([OK_COMPUTER] * 20)

    assert len(results) == 20
    assert all(isinstance(r, NeedsChoice) for r in results)


# --- Several Candidate choices at once ------------------------------------------------


async def test_one_choice_confirms_every_row_still_open_and_keeps_a_swapped_row(
    tmp_path: Path,
):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "first")
    share_flac(w, "second", queue=5)
    results = await w.flow.request([OK_COMPUTER] * 3)
    rows = [r for r in results if isinstance(r, NeedsChoice)]
    assert len(rows) == 3
    together = w.flow.offer_together([r.choices[0].choice_id for r in rows])

    swapped = await w.flow.choose(rows[1].choices[1].choice_id)
    confirmed = await w.flow.choose(together)

    assert isinstance(swapped, Queued)
    assert swapped.download.candidate.username == "second"
    assert isinstance(confirmed, ChoseTogether)
    assert [choice_id for choice_id, _ in confirmed.results] == [
        rows[0].choices[0].choice_id,
        rows[2].choices[0].choice_id,
    ]
    for _, outcome in confirmed.results:
        assert isinstance(outcome, Queued)
        assert outcome.download.candidate.username == "first"
    assert len(w.slskd.queued) == 3
    assert isinstance(await w.flow.choose(together), ChoiceExpired)
    assert isinstance(await w.flow.choose(rows[0].choices[1].choice_id), ChoiceExpired)


async def test_confirming_together_once_every_row_is_decided_has_expired(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "first")
    rows = await w.flow.request([OK_COMPUTER] * 2)
    ids = [r.choices[0].choice_id for r in rows if isinstance(r, NeedsChoice)]
    together = w.flow.offer_together(ids)

    for choice_id in ids:
        await w.flow.choose(choice_id)

    assert isinstance(await w.flow.choose(together), ChoiceExpired)


# --- Title-only fallback and omitting artist -----------------------------------------


async def test_release_title_only_fallback_finds_franchise_prefixed_soundtrack(tmp_path: Path):
    w = free_text_world(tmp_path)
    soundtrack = replace(
        ok_computer(),
        title="Genshin Impact - Realm of Tranquil Eternity",
        artist="Yu-Peng Chen & HOYO-MiX",
    )
    w.mb.add_group(soundtrack, any_terms=True)
    share_flac(w, "u")

    [result] = await w.flow.request(
        [RequestItem(artist="Genshin Impact", release="Realm of Tranquil Eternity")]
    )

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.title for c in result.choices] == [
        "Genshin Impact - Realm of Tranquil Eternity"
    ]
    assert "nothing named exactly" in result.question


async def test_track_title_only_fallback_asks_to_confirm(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Wrong Artist", track="Paranoid Android")])

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.id for c in result.choices] == [ok_computer().release_group_id]
    assert "nothing named exactly" in result.question


async def test_track_without_artist_with_multiple_artists_offers_each_artist(tmp_path: Path):
    w = free_text_world(tmp_path)
    other = replace(
        ok_computer(JP),
        release_group_id=OTHER_GROUP,
        artist="Weezer",
        title="Blue Album",
    )
    w.mb.add_group(ok_computer())
    w.mb.add_group(other)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(track="Paranoid Android")])

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert {c.release_group.artist for c in result.choices} == {"Radiohead", "Weezer"}
    assert "Which of these" in result.question


async def test_release_and_track_without_artist_proceed_on_single_exact_match(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [rel_result] = await w.flow.request([RequestItem(release="OK Computer")])
    assert isinstance(rel_result, NeedsChoice)
    assert rel_result.release.id == US

    [track_result] = await w.flow.request([RequestItem(track="Paranoid Android")])
    assert isinstance(track_result, NeedsChoice)
    assert track_result.track is not None
    assert track_result.track.title == "Paranoid Android"


async def test_release_only_substring_matches_prefixed_and_suffixed_title(tmp_path: Path):
    w = free_text_world(tmp_path)
    soundtrack = replace(
        ok_computer(),
        title="Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)",
        artist="Yu-Peng Chen & HOYO-MiX",
    )
    w.mb.add_group(soundtrack, found_by=SearchMode.UNQUOTED, any_terms=True)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(release="Realm of Tranquil Eternity")])

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.title for c in result.choices] == [
        "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)"
    ]
    assert "nothing named exactly" in result.question


async def test_query_substring_matches_suffixed_title(tmp_path: Path):
    w = free_text_world(tmp_path)
    soundtrack = replace(
        ok_computer(),
        title="Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)",
        artist="Yu-Peng Chen & HOYO-MiX",
    )
    w.mb.add_group(soundtrack, any_terms=True)
    share_flac(w, "u")

    [result] = await w.flow.request(
        [RequestItem(query="Genshin Impact - Realm of Tranquil Eternity")]
    )

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.title for c in result.choices] == [
        "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)"
    ]
    assert "nothing named exactly" in result.question


async def test_same_titled_album_ep_and_single_are_offered_with_primary_type(tmp_path: Path):
    w = free_text_world(tmp_path)
    album = replace(
        ok_computer(), id="rel-album", release_group_id="rg-album", primary_type="Album"
    )
    ep = replace(ok_computer(), id="rel-ep", release_group_id="rg-ep", primary_type="EP")
    single = replace(
        ok_computer(), id="rel-single", release_group_id="rg-single", primary_type="Single"
    )
    w.mb.add_group(album)
    w.mb.add_group(ep)
    w.mb.add_group(single)

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [(c.release_group.id, c.release_group.primary_type) for c in result.choices] == [
        ("rg-album", "Album"),
        ("rg-ep", "EP"),
        ("rg-single", "Single"),
    ]


async def test_single_track_prefers_album_over_ep_over_single(tmp_path: Path):
    w = free_text_world(tmp_path)
    single = replace(
        ok_computer(), id="rel-single", release_group_id="rg-single", primary_type="Single"
    )
    ep = replace(ok_computer(), id="rel-ep", release_group_id="rg-ep", primary_type="EP")
    album = replace(
        ok_computer(), id="rel-album", release_group_id="rg-album", primary_type="Album"
    )
    w.mb.add_group(single)
    w.mb.add_group(ep)
    w.mb.add_group(album)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", track="Paranoid Android")])

    assert isinstance(result, NeedsChoice)
    assert result.release.release_group_id == "rg-album"


async def test_single_track_prefers_primary_type_tier_over_no_secondary_types(tmp_path: Path):
    w = free_text_world(tmp_path)
    single = replace(
        ok_computer(),
        id="rel-single",
        release_group_id="rg-single",
        primary_type="Single",
        secondary_types=(),
    )
    comp = replace(
        ok_computer(),
        id="rel-comp",
        release_group_id="rg-comp",
        primary_type="Album",
        secondary_types=("Compilation",),
    )
    w.mb.add_group(single)
    w.mb.add_group(comp)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", track="Paranoid Android")])

    assert isinstance(result, NeedsChoice)
    assert result.release.release_group_id == "rg-comp"


async def test_single_track_prefers_no_secondary_types_within_same_primary_type_tier(
    tmp_path: Path,
):
    w = free_text_world(tmp_path)
    live_ep = replace(
        ok_computer(),
        id="rel-ep-live",
        release_group_id="rg-ep-live",
        primary_type="EP",
        secondary_types=("Live",),
    )
    studio_ep = replace(
        ok_computer(),
        id="rel-ep",
        release_group_id="rg-ep",
        primary_type="EP",
        secondary_types=(),
    )
    single = replace(
        ok_computer(),
        id="rel-single",
        release_group_id="rg-single",
        primary_type="Single",
        secondary_types=(),
    )
    w.mb.add_group(live_ep)
    w.mb.add_group(studio_ep)
    w.mb.add_group(single)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", track="Paranoid Android")])

    assert isinstance(result, NeedsChoice)
    assert result.release.release_group_id == "rg-ep"


async def test_pseudo_release_fallback_excludes_bootleg_and_prefers_official(tmp_path: Path):
    w = free_text_world(tmp_path)
    bootleg = replace(ok_computer(), id="rel-boot", status="Bootleg")
    pseudo = replace(ok_computer(), id="rel-pseudo", status="Pseudo-Release")
    w.mb.add_group(bootleg, pseudo)
    share_flac(w, "u")

    [result] = await w.flow.request([OK_COMPUTER])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == "rel-pseudo"


# --- Soulseek search fallbacks (classical / long titles) ---------------------------


async def test_soulseek_search_falls_back_to_release_group_title(tmp_path: Path):
    w = free_text_world(tmp_path)
    debussy_id = "774e48f1-ab3b-4e5a-9025-6bc39dd76fef"
    classical = replace(
        ok_computer(),
        id=debussy_id,
        release_group_id="rg-debussy",
        title="Préludes, Livres I et II / Deux arabesques / L'isle joyeuse / Pour le piano",
        release_group_title="Complete Works for Solo Piano, Vol. 1",
        artist="Debussy; Jean-Yves Thibaudet",
        date="1996",
        medium_count=2,
    )
    w.mb.add_group(classical)
    parent = (
        "@@u\\Jean-Yves Thibaudet\\"
        "Jean-Yves Thibaudet - Debussy Complete Works for Solo Piano, Vol.1 (1996)"
    )
    disc1 = folder_of(*TRACKS[:2], folder=f"{parent}\\Disc 1")
    disc2 = folder_of(*TRACKS[2:], folder=f"{parent}\\Disc 2")
    w.slskd.share("u", [*disc1, *disc2])

    [result] = await w.flow.request([RequestItem(mbid=debussy_id)])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == debussy_id
    assert any("Complete Works for Solo Piano Vol 1" in q for q in w.slskd.searches)


async def test_soulseek_search_falls_back_to_short_query_for_long_titles(tmp_path: Path):
    w = free_text_world(tmp_path)
    debussy_short_id = "774e48f1-ab3b-4e5a-9025-6bc39dd76fe0"
    classical = replace(
        ok_computer(),
        id=debussy_short_id,
        release_group_id="rg-debussy-short",
        title="Préludes, Livres I et II / Deux arabesques / L'isle joyeuse / Pour le piano",
        release_group_title="Complete Works for Solo Piano, Vol. 1",
        artist="Claude Debussy; Jean-Yves Thibaudet",
        date="1996",
    )
    w.mb.add_group(classical)
    # Uploader omits first names ("Claude", "Jean-Yves") and "Vol. 1".
    w.slskd.share(
        "u",
        folder_of(*TRACKS, folder="@@u\\Debussy - Complete Works for Solo Piano (Thibaudet)"),
    )

    [result] = await w.flow.request([RequestItem(mbid=debussy_short_id)])

    assert isinstance(result, NeedsChoice)
    assert result.release.id == debussy_short_id
    assert w.slskd.searches[-1] == "Debussy Thibaudet Complete Works Solo"


async def test_short_release_title_does_not_add_extra_short_fallback(tmp_path: Path):
    w = free_text_world(tmp_path)
    w.mb.add_group(ok_computer())

    await w.flow.request([OK_COMPUTER])

    assert w.slskd.searches == ["Radiohead OK Computer", "OK Computer 1997"]
