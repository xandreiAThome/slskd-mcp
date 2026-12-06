"""The duplicate check against an in-memory Library index and a real state.db. See
docs/spec/duplicates.md."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp import duplicates
from slskd_mcp.domain import IndexedRelease, IndexedTrack, ReleaseGroup
from slskd_mcp.state import Store
from tests.fakes.downloads import a_download
from tests.fakes.pending import a_missing_release, a_weak_match
from tests.fakes.releases import JP, US, ok_computer
from tests.fakes.subsonic import FakeSubsonic, ok_computer_in_library

pytestmark = pytest.mark.anyio

RELEASE = ok_computer()
OTHER_EDITION = ok_computer(JP)
GROUP = ReleaseGroup(RELEASE.release_group_id, "OK Computer", "Radiohead", (RELEASE, OTHER_EDITION))
PARANOID = RELEASE.tracks[1]


def store(tmp_path: Path) -> Store:
    return Store.open(tmp_path / "state.db")


async def test_the_release_in_the_library_is_a_same_release_duplicate(tmp_path: Path):
    index = FakeSubsonic()
    index.add(ok_computer_in_library(US))

    found = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    [dup] = found
    assert dup.kind == "same-release"
    assert (dup.artist, dup.title, dup.release_id, dup.album_id) == (
        "Radiohead",
        "OK Computer",
        US,
        "al-okc",
    )


async def test_another_release_of_the_group_is_an_other_edition_duplicate(tmp_path: Path):
    index = FakeSubsonic()
    index.add(ok_computer_in_library(JP))

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    assert (dup.kind, dup.release_id) == ("other-edition", JP)


async def test_nothing_in_the_library_is_no_duplicate(tmp_path: Path):
    index = FakeSubsonic()
    index.add(IndexedRelease("al-kida", "Kid A", "Radiohead", release_id="kid-a-id"))

    assert await duplicates.check(index, store(tmp_path), RELEASE, GROUP) == []


@pytest.mark.parametrize(("in_library", "kind"), [(US, "same-release"), (JP, "other-edition")])
async def test_the_portable_path_searches_the_title_and_compares_ids(
    tmp_path: Path, in_library: str, kind: str
):
    index = FakeSubsonic(release_id_search=False)
    index.add(ok_computer_in_library(in_library))
    index.add(IndexedRelease("al-x", "OK Computer", "Someone Else", release_id="unrelated"))

    found = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    assert [(d.kind, d.release_id) for d in found] == [(kind, in_library)]


async def test_a_name_match_without_an_id_is_a_possible_duplicate(tmp_path: Path):
    # Name-only: no album in the Library carries a MusicBrainz ID.
    index = FakeSubsonic()
    index.add(IndexedRelease("al-okc", "OK Computer", "Radiohead"))
    index.add(IndexedRelease("al-oknotok", "OK Computer OKNOTOK 1997 2017", "Radiohead"))

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    assert (dup.kind, dup.album_id, dup.release_id) == ("possible", "al-okc", None)


async def test_on_the_portable_path_an_untagged_album_by_name_is_possible(tmp_path: Path):
    index = FakeSubsonic(release_id_search=False)
    index.add(IndexedRelease("al-kida", "Kid A", "Radiohead", release_id="kid-a-id"))
    index.add(IndexedRelease("al-okc", "OK Computer", "radiohead"))

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    assert (dup.kind, dup.album_id) == ("possible", "al-okc")


async def test_no_path_is_needed_to_identify_a_duplicate(tmp_path: Path):
    index = FakeSubsonic()
    index.add(replace(ok_computer_in_library(US), path=None))

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP)

    assert dup.kind == "same-release"
    assert dup.path is None


def paranoid_on(album_id: str, album: str, recording_id: str | None) -> IndexedTrack:
    return IndexedTrack(
        id=f"tr-{album_id}",
        title="Paranoid Android",
        artist="Radiohead",
        album_id=album_id,
        album=album,
        recording_id=recording_id,
    )


@pytest.mark.parametrize("recording_id_search", [True, False])
async def test_a_tracks_recording_on_another_release_is_track_elsewhere(
    tmp_path: Path, recording_id_search: bool
):
    index = FakeSubsonic(recording_id_search=recording_id_search)
    best_of = IndexedRelease("al-best", "The Best Of", "Radiohead", release_id="best-of-id")
    index.add(best_of, [paranoid_on("al-best", "The Best Of", PARANOID.recording_id)])

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert (dup.kind, dup.album_id, dup.title, dup.track) == (
        "track-elsewhere",
        "al-best",
        "The Best Of",
        "Paranoid Android",
    )


async def test_a_track_on_the_release_in_the_library_is_only_same_release(tmp_path: Path):
    index = FakeSubsonic()
    index.add(
        ok_computer_in_library(US), [paranoid_on("al-okc", "OK Computer", PARANOID.recording_id)]
    )

    found = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert [d.kind for d in found] == ["same-release"]


async def test_an_untagged_track_by_name_is_a_possible_duplicate(tmp_path: Path):
    index = FakeSubsonic()
    index.add(
        IndexedRelease("al-live", "Live Bootleg", "Radiohead"),
        [paranoid_on("al-live", "Live Bootleg", None)],
    )

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert (dup.kind, dup.album_id, dup.track) == ("possible", "al-live", "Paranoid Android")


async def test_a_download_of_the_release_group_is_downloading(tmp_path: Path):
    s = store(tmp_path)
    s.save_download(replace(a_download("dl-jp"), release=OTHER_EDITION))
    s.save_download(a_download("dl-us", "Radiohead - OK Computer (1997) (2)"))

    found = await duplicates.check(FakeSubsonic(), s, RELEASE, GROUP)

    assert [(d.kind, d.download_id, d.same_release) for d in found] == [
        ("downloading", "dl-us", True),
        ("downloading", "dl-jp", False),
    ]


async def test_a_download_of_another_track_is_no_duplicate_of_a_track(tmp_path: Path):
    s = store(tmp_path)
    s.save_download(replace(a_download("dl-airbag"), track=RELEASE.tracks[0]))

    assert await duplicates.check(FakeSubsonic(), s, RELEASE, GROUP, PARANOID) == []


async def test_a_release_held_under_a_blocking_flag_is_held(tmp_path: Path):
    s = store(tmp_path)
    s.raise_flag(a_weak_match("fl-weak01"))
    s.raise_flag(a_missing_release())

    [dup] = await duplicates.check(FakeSubsonic(), s, RELEASE, GROUP)

    assert (dup.kind, dup.flag_id, dup.flag, dup.same_release) == (
        "held",
        "fl-weak01",
        "weak-match",
        True,
    )


async def test_duplicates_come_strongest_first(tmp_path: Path):
    s = store(tmp_path)
    s.raise_flag(a_weak_match())
    s.save_download(a_download())
    index = FakeSubsonic()
    index.add(ok_computer_in_library(JP))
    index.add(replace(ok_computer_in_library(US), id="al-okc-us"))

    found = await duplicates.check(index, s, RELEASE, GROUP)

    assert [d.kind for d in found] == ["same-release", "other-edition", "downloading", "held"]


async def test_a_track_duplicate_keeps_the_servers_path_when_given(tmp_path: Path):
    index = FakeSubsonic()
    best_of = IndexedRelease("al-best", "The Best Of", "Radiohead", release_id="best-of-id")
    track = replace(
        paranoid_on("al-best", "The Best Of", PARANOID.recording_id),
        path="Rock/Radiohead/The Best Of/02 Paranoid Android.flac",
    )
    index.add(best_of, [track])

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert dup.kind == "track-elsewhere"
    assert dup.path == "Rock/Radiohead/The Best Of/02 Paranoid Android.flac"


async def test_a_release_sitting_in_the_ready_folder_is_found_as_a_duplicate(tmp_path: Path):
    from slskd_mcp.filing import Filed, Filer, ToFile
    from tests.fakes.audio import TRACK_LENGTH_MS, stage_release

    ready = tmp_path / "ready"
    staged = tmp_path / "staged"
    short = replace(
        RELEASE, tracks=tuple(replace(t, length_ms=TRACK_LENGTH_MS) for t in RELEASE.tracks)
    )
    stage_release(staged, short)
    outcome = await Filer.create(
        ready=ready, passthrough={"fetchart": {"sources": ["filesystem"]}}
    ).file(ToFile(release=short, folder=staged))
    assert isinstance(outcome, Filed)

    found = await duplicates.check(FakeSubsonic(), store(tmp_path), short, GROUP, ready=ready)

    assert len(found) == 1
    assert found[0].kind == "same-release"
    assert found[0].release_id == short.id


async def test_a_partial_copy_in_the_library_is_not_a_duplicate_for_a_full_release(tmp_path: Path):
    index = FakeSubsonic()
    index.add(
        replace(ok_computer_in_library(US), track_count=1),
        [paranoid_on("al-okc", "OK Computer", PARANOID.recording_id)],
    )

    assert await duplicates.check(index, store(tmp_path), RELEASE, GROUP) == []


async def test_a_partial_copy_of_another_track_is_not_a_duplicate_for_a_single_track(
    tmp_path: Path,
):
    index = FakeSubsonic()
    index.add(
        replace(ok_computer_in_library(US), track_count=1),
        [paranoid_on("al-okc", "OK Computer", PARANOID.recording_id)],
    )
    airbag = RELEASE.tracks[0]

    assert await duplicates.check(index, store(tmp_path), RELEASE, GROUP, airbag) == []


async def test_a_partial_copy_containing_the_requested_track_is_same_release(tmp_path: Path):
    index = FakeSubsonic()
    index.add(
        replace(ok_computer_in_library(US), track_count=1),
        [paranoid_on("al-okc", "OK Computer", PARANOID.recording_id)],
    )

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert dup.kind == "same-release"
    assert dup.release_id == US
    assert dup.track == "Paranoid Android"


async def test_a_partial_copy_containing_the_requested_track_by_title_is_same_release(
    tmp_path: Path,
):
    index = FakeSubsonic(recording_id_search=False)
    index.add(
        replace(ok_computer_in_library(US), track_count=1),
        [paranoid_on("al-okc", "OK Computer", None)],
    )

    [dup] = await duplicates.check(index, store(tmp_path), RELEASE, GROUP, PARANOID)

    assert dup.kind == "same-release"
    assert dup.release_id == US
    assert dup.track == "Paranoid Android"


async def test_a_partial_single_track_in_ready_does_not_block_full_release_or_other_tracks(
    tmp_path: Path,
):
    from slskd_mcp.filing import Filed, Filer, ToFile
    from tests.fakes.audio import TRACK_LENGTH_MS, stage_release

    ready = tmp_path / "ready"
    staged = tmp_path / "staged"
    short = replace(
        RELEASE, tracks=tuple(replace(t, length_ms=TRACK_LENGTH_MS) for t in RELEASE.tracks)
    )
    stage_release(staged, short, skip=[0, 2])
    outcome = await Filer.create(
        ready=ready, passthrough={"fetchart": {"sources": ["filesystem"]}}
    ).file(ToFile(release=short, folder=staged, track=short.tracks[1]))
    assert isinstance(outcome, Filed)

    s = store(tmp_path)
    # Full Release is not a duplicate.
    assert await duplicates.check(FakeSubsonic(), s, short, GROUP, ready=ready) == []
    # A different Track of the same Release is not a duplicate.
    assert (
        await duplicates.check(FakeSubsonic(), s, short, GROUP, short.tracks[0], ready=ready) == []
    )
    # The same Track IS a same-release duplicate.
    [dup] = await duplicates.check(FakeSubsonic(), s, short, GROUP, short.tracks[1], ready=ready)
    assert dup.kind == "same-release"
    assert dup.release_id == short.id
