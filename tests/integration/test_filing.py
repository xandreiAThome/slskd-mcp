"""The Filer against real beets, on generated audio in temporary folders."""

from __future__ import annotations

import contextlib
import os
import shutil
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import beets.util
import mediafile
import mutagen.flac
import pytest
from beets.util import FilesystemError

from slskd_mcp.config import load
from slskd_mcp.domain import ArtistCredit, CreditedArtist, Release, Track
from slskd_mcp.errors import ConfigError, FilingFailed
from slskd_mcp.filing import (
    Filed,
    Filer,
    StagedFolder,
    ToFile,
    WeakMatch,
    scan_ready,
    target_folder,
)
from slskd_mcp.filing._beets import generated_config
from tests.fakes.audio import TRACK_LENGTH_MS, stage_release

pytestmark = pytest.mark.anyio

MBID = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
TITLES = ("Airbag", "Paranoid Android", "Subterranean Homesick Alien")
RELEASE_FOLDER = "Radiohead - OK Computer (1997)"
"""Where `ok_computer()` lands in the Ready folder."""
LOCAL_ART_ONLY = {"fetchart": {"sources": ["filesystem"]}}
"""Tests never reach the network: fetchart looks only beside the files."""


def noop(_: Path) -> None:
    pass


def ok_computer(*, original_date: str | None = "1997-05-21", discs: int = 1) -> Release:
    per_disc = -(-len(TITLES) // discs)
    return Release(
        id=MBID,
        title="OK Computer",
        artist="Radiohead",
        date="1997-07-01",
        country="US",
        release_group_id="b1392450-e666-3926-a536-22c65f834433",
        medium_count=discs,
        tracks=tuple(
            Track(i // per_disc + 1, i % per_disc + 1, title, TRACK_LENGTH_MS, f"rec-{i}")
            for i, title in enumerate(TITLES)
        ),
        original_date=original_date,
    )


class Folders:
    def __init__(self, tmp_path: Path) -> None:
        self.ready = tmp_path / "downloads" / "ready"
        self.staged = tmp_path / "downloads" / "slskd-mcp" / "Radiohead - OK Computer (1997)"

    def filer(self) -> Filer:
        return Filer.create(ready=self.ready, passthrough=LOCAL_ART_ONLY)

    def ready_files(self) -> list[str]:
        if not self.ready.exists():
            return []
        return sorted(
            p.relative_to(self.ready).as_posix() for p in self.ready.rglob("*") if p.is_file()
        )


async def file(filer: Filer, release: Release, folder: Path) -> Filed | WeakMatch:
    return await filer.file(ToFile(release=release, folder=folder, genres=("art rock",)))


async def test_a_full_release_tags_into_the_ready_folder(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]
    assert [p.relative_to(f.ready).as_posix() for p in outcome.paths] == f.ready_files()
    assert outcome.collisions == ()
    assert not list(f.staged.glob("*.flac")), "files leave Staging"


async def test_a_release_with_a_missing_track_is_held_in_staging_as_a_weak_match(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release, skip=[1])

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert outcome.folder == f.staged
    assert "1 Track(s) of the Release missing" in outcome.reason
    assert all(p.exists() for p in staged), "the files stay in Staging"
    assert f.ready_files() == []


async def test_a_single_track_files_into_its_release_folder(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release, skip=[0, 2])
    track = release.tracks[1]

    outcome = await f.filer().file(ToFile(release=release, folder=f.staged, track=track))

    assert isinstance(outcome, Filed)
    assert f.ready_files() == [f"{RELEASE_FOLDER}/02 Paranoid Android.flac"]
    tags = mutagen.flac.FLAC(outcome.paths[0])
    assert tags["musicbrainz_albumid"] == [MBID]
    assert tags["album"] == ["OK Computer"]
    assert tags["albumartist"] == ["Radiohead"]
    assert tags["musicbrainz_trackid"] == ["rec-1"]
    assert not f.staged.exists(), "the file leaves Staging"


async def test_a_single_track_that_does_not_match_is_held_as_a_weak_match(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release, skip=[0, 2])
    other = replace(release.tracks[1], title="Something Else Entirely", length_ms=600_000)
    wanted = replace(release, tracks=(release.tracks[0], other, release.tracks[2]))

    outcome = await f.filer().file(ToFile(release=wanted, folder=f.staged, track=other))

    assert isinstance(outcome, WeakMatch)
    assert f.ready_files() == []
    assert list(f.staged.glob("*.flac")), "the file stays in Staging"


async def test_an_unknown_original_year_is_dropped_cleanly(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(original_date=None)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert f.ready_files()[0] == "Radiohead - OK Computer/01 Airbag.flac"


async def test_scan_ready_reads_tagged_releases_and_tracks_in_ready(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    await file(f.filer(), release, f.staged)

    hits = await scan_ready(f.ready)

    assert len(hits.releases) == 1
    assert hits.releases[0].release_id == MBID
    assert hits.releases[0].artist == "Radiohead"
    assert hits.releases[0].title == "OK Computer"
    assert hits.releases[0].track_count == 3
    assert {t.recording_id for t in hits.tracks} == {"rec-0", "rec-1", "rec-2"}


async def test_a_multi_disc_release_numbers_tracks_per_disc_with_a_disc_prefix(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/1-01 Airbag.flac",
        f"{RELEASE_FOLDER}/1-02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/2-01 Subterranean Homesick Alien.flac",
    ]


async def test_a_clash_at_the_target_path_gets_a_unique_suffix_and_is_reported(tmp_path: Path):
    f = Folders(tmp_path)
    existing = f.ready / RELEASE_FOLDER / "01 Airbag.flac"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"someone else's file")
    release = ok_computer()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert existing.read_bytes() == b"someone else's file", "the existing file is untouched"
    [collision] = outcome.collisions
    assert collision.existing == existing
    assert collision.filed == existing.with_name("01 Airbag.1.flac")
    assert collision.filed in outcome.paths
    assert collision.filed.stat().st_size > len(b"someone else's file")


async def test_filing_a_full_release_over_a_partial_single_track_overwrites_cleanly(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer()
    single_staged = tmp_path / "downloads" / "slskd-mcp" / "single"
    stage_release(single_staged, release, skip=[0, 2])
    first = await f.filer().file(
        ToFile(release=release, folder=single_staged, genres=("art rock",), track=release.tracks[1])
    )
    assert isinstance(first, Filed)
    assert f.ready_files() == [f"{RELEASE_FOLDER}/02 Paranoid Android.flac"]

    stage_release(f.staged, release)
    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert outcome.collisions == ()
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]


async def test_weak_match_does_not_remove_existing_partial_single_track_in_ready(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    single_staged = tmp_path / "downloads" / "slskd-mcp" / "single"
    stage_release(single_staged, release, skip=[0, 2])
    first = await f.filer().file(
        ToFile(release=release, folder=single_staged, genres=("art rock",), track=release.tracks[1])
    )
    assert isinstance(first, Filed)

    stage_release(f.staged, release, skip=[2])
    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert f.ready_files() == [f"{RELEASE_FOLDER}/02 Paranoid Android.flac"]


def cover_clash(f: Folders, existing_name: str = "cover.jpg") -> tuple[Release, Path]:
    """Stage `ok_computer()` with a `cover.jpg`, where the Ready folder's Release folder already
    holds someone else's art named `existing_name`. Returns the Release and that art."""
    existing = f.ready / RELEASE_FOLDER / existing_name
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"someone else's cover")
    release = ok_computer()
    stage_release(f.staged, release)
    (f.staged / "cover.jpg").write_bytes(b"the Download's cover")
    return release, existing


async def test_existing_cover_art_in_the_target_folder_is_kept_and_reported(tmp_path: Path):
    f = Folders(tmp_path)
    release, existing = cover_clash(f)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert existing.read_bytes() == b"someone else's cover", "the existing art is untouched"
    [collision] = outcome.collisions
    assert collision.existing == existing
    assert collision.filed == existing.with_name("cover.1.jpg")
    assert collision.filed.read_bytes() == b"the Download's cover"


async def test_existing_art_under_another_extension_is_kept_and_reported(tmp_path: Path):
    f = Folders(tmp_path)
    release, existing = cover_clash(f, existing_name="cover.png")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert existing.read_bytes() == b"someone else's cover", "the existing art is untouched"
    [collision] = outcome.collisions
    assert collision.existing == existing
    assert collision.filed == existing.with_name("cover.jpg")
    assert collision.filed.read_bytes() == b"the Download's cover"


async def test_retagging_rewrites_only_the_genre_tag_in_place(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    filer = f.filer()
    outcome = await file(filer, release, f.staged)
    assert isinstance(outcome, Filed)
    before = f.ready_files()
    path = outcome.paths[0]
    album = mutagen.flac.FLAC(path)["album"]

    await filer.retag_genre(outcome.paths, ("alternative rock", "britpop"))

    assert f.ready_files() == before, "nothing moves"
    tags = mutagen.flac.FLAC(path)
    assert tags["genre"] == ["alternative rock", "britpop"]
    assert tags["album"] == album


async def test_filed_files_carry_the_releases_tags_and_our_genres(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    tags = mutagen.flac.FLAC(outcome.paths[0])
    assert tags["musicbrainz_albumid"] == [MBID]
    assert tags["genre"] == ["art rock"], "the uploader's genre is replaced"
    assert outcome.files[0].format == "FLAC"
    assert outcome.files[0].bit_depth == 16


RADIOHEAD = CreditedArtist("a74b1b7f-71a5-4011-9441-d0b5e4122711", "Radiohead", "Radiohead")
GUEST = CreditedArtist("0a8e1e8f-0000-4000-8000-000000000001", "The Guest", "Guest, The")


def ok_computer_with_tag_fields() -> Release:
    """OK Computer as a full lookup returns it, with a guest on the second Track and no
    credit of its own on the third."""
    release = ok_computer()
    featured = ArtistCredit((replace(RADIOHEAD, joinphrase=" feat. "), GUEST))
    tracks = tuple(
        replace(
            t,
            credit=(ArtistCredit((RADIOHEAD,)), featured, None)[i],
            media="CD",
        )
        for i, t in enumerate(release.tracks)
    )
    return replace(
        release,
        tracks=tracks,
        credit=ArtistCredit((replace(RADIOHEAD, sort_name="Radiohead, The"),)),
        label="Parlophone",
        catalog_number="NODATA 02",
        primary_type="Album",
        secondary_types=("Live",),
        status="Official",
        barcode="724385522925",
        script="Latn",
        language="eng",
    )


async def test_filed_files_carry_label_catalogue_number_artist_ids_sort_names_and_type(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer_with_tag_fields()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    first, second, third = (mediafile.MediaFile(p) for p in outcome.paths)
    assert (first.label, first.catalognum) == ("Parlophone", "NODATA 02")
    assert first.mb_albumartistid == RADIOHEAD.artist_id
    assert first.mb_artistid == RADIOHEAD.artist_id
    assert first.albumartist_sort == "Radiohead, The"
    assert first.artist_sort == "Radiohead"
    assert (first.albumtype, first.albumtypes) == ("album", ["album", "live"])
    assert (first.albumstatus, first.media, first.barcode) == ("official", "CD", "724385522925")
    assert (first.script, first.language) == ("Latn", "eng")
    assert second.artist == "Radiohead feat. The Guest"
    assert second.artist_sort == "Radiohead feat. Guest, The"
    assert second.mb_artistids == [RADIOHEAD.artist_id, GUEST.artist_id]
    assert second.albumartist == "Radiohead"
    assert (third.mb_artistid, third.artist_sort) == (RADIOHEAD.artist_id, "Radiohead, The")


async def test_filed_files_carry_rich_musicbrainz_metadata_and_uncapped_genres(tmp_path: Path):
    f = Folders(tmp_path)
    base = ok_computer_with_tag_fields()
    rich_first = replace(
        base.tracks[0],
        release_track_id="rt-0",
        disctitle="Disc One",
        track_alt="A1",
        isrc="GBAYE9701377",
        work="Airbag",
        work_id="work-0",
        work_disambiguation="album version",
        arrangers=("Jonny Greenwood",),
        composers=("Thom Yorke", "Jonny Greenwood"),
        composer_sort="Yorke, Thom, Greenwood, Jonny",
        lyricists=("Thom Yorke",),
        remixers=("Four Tet",),
    )
    release = replace(
        base,
        tracks=(rich_first, *base.tracks[1:]),
        asin="B000002UJQ",
        disambiguation="US reissue",
        release_group_disambiguation="studio album",
        catalog_numbers=("NODATA 02", "CDP 7243 8 55229 2 5"),
        languages=("eng", "fra"),
    )
    stage_release(f.staged, release)
    genres = ("alternative rock", "art rock", "electronic", "britpop", "indie rock")

    outcome = await f.filer().file(ToFile(release=release, folder=f.staged, genres=genres))

    assert isinstance(outcome, Filed)
    first = mediafile.MediaFile(outcome.paths[0])
    assert first.genres == list(genres)
    assert first.asin == "B000002UJQ"
    assert first.albumdisambig == "US reissue"
    assert first.albumstatus == "official"
    assert first.catalognum == "NODATA 02"
    assert first.catalognums == ["NODATA 02", "CDP 7243 8 55229 2 5"]
    assert first.language == "eng"
    assert first.languages == ["eng", "fra"]
    assert first.mb_releasetrackid == "rt-0"
    assert first.disctitle == "Disc One"
    assert first.isrc == "GBAYE9701377"
    assert first.mb_workid == "work-0"
    assert first.arrangers == ["Jonny Greenwood"]
    assert first.composers == ["Thom Yorke", "Jonny Greenwood"]
    assert first.composer_sort == "Yorke, Thom, Greenwood, Jonny"
    assert first.lyricists == ["Thom Yorke"]
    assert first.remixers == ["Four Tet"]


async def test_a_release_whose_media_differ_is_tagged_media(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    release = replace(
        release,
        tracks=tuple(replace(t, media="CD" if t.medium == 1 else None) for t in release.tracks),
    )
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert mediafile.MediaFile(outcome.paths[0]).media == "Media"


async def test_another_editions_label_catalogue_number_and_media_do_not_weaken_the_match(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer_with_tag_fields()
    for path in stage_release(f.staged, release):
        tags = mutagen.flac.FLAC(path)
        tags["label"] = "Capitol Records"
        tags["catalognumber"] = "CDP 7243 8 55229 2 5"
        tags["media"] = '12" Vinyl'
        tags.save()

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed), "the Release is pinned by MBID; the edition is chosen"


async def test_another_editions_album_id_year_and_country_do_not_weaken_the_match(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer_with_tag_fields()
    for path in stage_release(f.staged, release):
        tags = mutagen.flac.FLAC(path)
        tags["musicbrainz_albumid"] = "e5a79f4f-24d3-4420-a0d0-77e1d626492e"
        tags["date"] = "2015-11-06"
        tags["releasecountry"] = "XE"
        tags.save()

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed), "the Release is pinned by MBID; the edition is chosen"


async def test_the_target_folder_shown_before_download_is_where_the_release_is_filed(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = replace(ok_computer(), artist="AC/DC")
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    filed_folder = f.ready_files()[0].rpartition("/")[0]
    assert target_folder(release) == filed_folder


def test_the_target_folder_drops_an_unknown_year_cleanly():
    release = ok_computer(original_date=None)

    assert target_folder(release) == "Radiohead - OK Computer"


# --- A failure midway leaves nothing behind ------------------------------------------------


def fail_on_copy(monkeypatch: pytest.MonkeyPatch, n: int, *, then: Callable[[Path], None] = noop):
    """Make beets' `n`th file copy into the Ready folder fail as a full disk would: part of the
    file written, then beets' own error. `then` runs on the target first."""
    real_copy = beets.util.copy
    copies = 0

    def copy(path: bytes, dest: bytes, replace: bool = False) -> None:
        nonlocal copies
        copies += 1
        if copies == n:
            target = Path(os.fsdecode(dest))
            then(target)
            with contextlib.suppress(OSError):
                target.write_bytes(b"half a FLAC")
            raise FilesystemError(OSError("No space left on device"), "copy", (path, dest))
        real_copy(path, dest, replace)

    monkeypatch.setattr(beets.util, "copy", copy)


async def test_a_failure_midway_undoes_the_import_and_a_retry_starts_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    fail_on_copy(monkeypatch, 2)

    with pytest.raises(FilingFailed, match="No space left on device") as failed:
        await file(f.filer(), release, f.staged)

    assert failed.value.leftovers == ()
    assert f.ready_files() == [], "the copied file and the half-written one are removed"
    assert not list(f.ready.rglob("*/")), "and so are the folders made for it"
    assert all(p.exists() for p in staged), "Staging is untouched"

    monkeypatch.undo()
    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert len(f.ready_files()) == 3
    assert outcome.collisions == ()


async def test_an_undo_that_cannot_remove_a_file_lists_it_as_a_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    locked: list[Path] = []

    def lock(dest: Path) -> None:
        dest.parent.chmod(0o555)
        locked.append(dest.parent)

    fail_on_copy(monkeypatch, 2, then=lock)
    try:
        with pytest.raises(FilingFailed) as failed:
            await file(f.filer(), release, f.staged)
    finally:
        for folder in locked:
            folder.chmod(0o755)

    assert failed.value.leftovers == (f.ready / RELEASE_FOLDER / "01 Airbag.flac",)
    assert all(p.exists() for p in staged)


async def test_staging_keeps_files_beets_did_not_import(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    (f.staged / "rip.log").write_text("EAC log")

    await file(f.filer(), release, f.staged)

    assert sorted(p.name for p in f.staged.iterdir()) == ["rip.log"]


async def test_an_emptied_staging_folder_is_removed(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert not f.staged.exists()


async def test_a_staging_file_that_cannot_be_removed_is_listed_and_the_release_is_filed(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    f.staged.chmod(0o555)  # slskd owns Staging
    try:
        outcome = await file(f.filer(), release, f.staged)
    finally:
        f.staged.chmod(0o755)

    assert isinstance(outcome, Filed)
    assert len(f.ready_files()) == 3
    assert sorted(outcome.left_in_staging) == sorted(staged)


async def test_a_tag_write_failure_undoes_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)

    def read_only(self: mediafile.MediaFile) -> None:
        raise mediafile.UnreadableFileError(self.filename, "read-only file system")

    monkeypatch.setattr(mediafile.MediaFile, "save", read_only)

    with pytest.raises(FilingFailed, match="tags") as failed:
        await file(f.filer(), release, f.staged)

    assert failed.value.leftovers == ()
    assert f.ready_files() == []
    assert all(p.exists() for p in staged), "Staging is untouched"


async def test_an_undo_after_the_art_is_set_keeps_the_art_already_in_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release, existing = cover_clash(f)

    def read_only(self: mediafile.MediaFile) -> None:
        raise mediafile.UnreadableFileError(self.filename, "read-only file system")

    monkeypatch.setattr(mediafile.MediaFile, "save", read_only)

    with pytest.raises(FilingFailed, match="tags") as failed:
        await file(f.filer(), release, f.staged)

    assert failed.value.leftovers == ()
    assert f.ready_files() == [f"{RELEASE_FOLDER}/cover.jpg"], "only the existing art is left"
    assert existing.read_bytes() == b"someone else's cover"


async def test_art_half_written_beside_existing_art_is_removed_by_the_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release, existing = cover_clash(f)
    half_written: list[Path] = []
    fail_on_copy(monkeypatch, len(TITLES) + 1, then=half_written.append)  # after the audio

    with pytest.raises(FilingFailed, match="No space left on device") as failed:
        await file(f.filer(), release, f.staged)

    assert half_written == [existing.with_name("cover.1.jpg")]
    assert failed.value.leftovers == ()
    assert f.ready_files() == [f"{RELEASE_FOLDER}/cover.jpg"], "only the existing art is left"
    assert existing.read_bytes() == b"someone else's cover"


def stray_audio(f: Folders) -> Path:
    """An uploader's bonus track in a subfolder of the staged Release."""
    extra = f.staged / "Extras" / "Lift (demo).flac"
    extra.parent.mkdir(parents=True)
    shutil.copy(next(f.staged.glob("*.flac")), extra)
    tags = mutagen.flac.FLAC(extra)
    tags["title"] = "Lift (demo)"
    tags["tracknumber"] = "1"
    tags.save()
    return extra


async def test_stray_audio_in_a_subfolder_is_matched_with_the_release_as_one_import(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    extra = stray_audio(f)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch), "never the top folder filed and the subfolder held"
    assert "1 file(s) matching no Track" in outcome.reason
    assert f.ready_files() == []
    assert all(p.exists() for p in [*staged, extra])


async def test_a_weak_match_with_a_subfolder_leaves_everything_in_staging(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release, skip=[1, 2])
    extra = stray_audio(f)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert f.ready_files() == []
    assert all(p.exists() for p in [*staged, extra])


def _write_silence_wav(path: Path, seconds: float) -> None:
    """A valid WAV of `seconds` of silence: an audio file of any length, without a fixture."""
    sample_rate = 8000
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(sample_rate * seconds))


def _tag_albumid(path: Path, mbid: str | None) -> None:
    tags = mutagen.flac.FLAC(path)
    if mbid is None:
        tags.pop("musicbrainz_albumid", None)
    else:
        tags["musicbrainz_albumid"] = mbid
    tags.save()


async def test_inspect_staged_reads_the_unanimous_embedded_release_id(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    (f.staged / "cover.jpg").write_bytes(b"img")
    (f.staged / "rip.log").write_text("log")
    for p in files:
        _tag_albumid(p, MBID.upper())

    staged = await f.filer().inspect_staged(f.staged)

    assert staged.embedded_release_id == MBID


async def test_inspect_staged_reads_every_audio_duration_in_path_order(tmp_path: Path):
    f = Folders(tmp_path)
    f.staged.mkdir(parents=True)
    # Distinct lengths, named so that path order is not duration order.
    _write_silence_wav(f.staged / "01 - Long.wav", 3.0)
    _write_silence_wav(f.staged / "02 - Short.wav", 1.0)
    _write_silence_wav(f.staged / "10 - Medium.wav", 2.0)
    (f.staged / "cover.jpg").write_bytes(b"img")

    staged = await f.filer().inspect_staged(f.staged)

    assert staged.durations == (3.0, 1.0, 2.0)
    assert staged.has_audio is True


async def test_inspect_staged_reports_audio_in_a_subfolder(tmp_path: Path):
    f = Folders(tmp_path)
    disc = f.staged / "CD1"
    stage_release(disc, ok_computer())
    (f.staged / "cover.jpg").write_bytes(b"img")

    staged = await f.filer().inspect_staged(f.staged)

    assert staged.has_audio is True
    assert staged.durations == (1.0, 1.0, 1.0)


async def test_inspect_staged_returns_none_on_mixed_missing_or_corrupt_audio(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    other = "1834eae1-741b-3c03-9ca5-0df3decb43ea"

    # Mixed
    _tag_albumid(files[0], MBID)
    _tag_albumid(files[1], other)
    _tag_albumid(files[2], MBID)
    assert (await f.filer().inspect_staged(f.staged)).embedded_release_id is None

    # Partial (one missing)
    _tag_albumid(files[1], None)
    assert (await f.filer().inspect_staged(f.staged)).embedded_release_id is None

    # Blank
    _tag_albumid(files[1], "   ")
    assert (await f.filer().inspect_staged(f.staged)).embedded_release_id is None

    # Unanimous, then a corrupt audio file is added
    _tag_albumid(files[1], MBID)
    (f.staged / "04 - broken.flac").write_bytes(b"not flac")
    staged = await f.filer().inspect_staged(f.staged)
    assert staged.embedded_release_id is None
    assert staged.durations == (1.0, 1.0, 1.0)
    assert staged.has_audio is True


async def test_inspect_staged_reports_an_empty_folder(tmp_path: Path):
    f = Folders(tmp_path)
    f.staged.mkdir(parents=True)
    (f.staged / "cover.jpg").write_bytes(b"img")

    staged = await f.filer().inspect_staged(f.staged)

    assert staged == StagedFolder(None, (), False)


async def test_inspect_staged_reports_a_missing_folder(tmp_path: Path):
    f = Folders(tmp_path)

    staged = await f.filer().inspect_staged(f.staged)

    assert staged == StagedFolder(None, (), False)


async def test_matching_lrc_sidecars_move_to_ready_and_leave_staging(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    files[0].with_suffix(".lrc").write_text("[00:01.00] Airbag lyrics")
    files[1].with_name(files[1].stem.lower() + ".LRC").write_text("[00:02.00] Paranoid lyrics")
    (f.staged / f"{files[2].name}.lrc").write_text("[00:03.00] Subterranean lyrics")
    unmatched = f.staged / "bonus.lrc"
    unmatched.write_text("[00:00.00] Unmatched")

    filer = f.filer()
    outcome = await file(filer, release, f.staged)

    assert isinstance(outcome, Filed)
    assert [p.relative_to(f.ready).as_posix() for p in outcome.paths] == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/01 Airbag.lrc",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.lrc",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.lrc",
    ]
    assert (f.ready / RELEASE_FOLDER / "01 Airbag.lrc").read_text() == "[00:01.00] Airbag lyrics"
    assert [p.name for p in f.staged.iterdir()] == ["bonus.lrc"]
    await filer.retag_genre(outcome.paths, ("art rock", "space rock"))


async def test_lrc_sidecars_in_disc_subfolders_prune_emptied_staging(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    disc1 = f.staged / "CD1"
    disc2 = f.staged / "CD2"
    stage_release(disc1, replace(release, tracks=release.tracks[:2]))
    stage_release(disc2, replace(release, tracks=release.tracks[2:]))
    (disc1 / "01 - Airbag.lrc").write_text("[00:01.00] Airbag")
    (disc2 / "01 - Subterranean Homesick Alien.lrc").write_text("[00:03.00] Subterranean")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/1-01 Airbag.flac",
        f"{RELEASE_FOLDER}/1-01 Airbag.lrc",
        f"{RELEASE_FOLDER}/1-02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/2-01 Subterranean Homesick Alien.flac",
        f"{RELEASE_FOLDER}/2-01 Subterranean Homesick Alien.lrc",
    ]
    assert not f.staged.exists()


async def test_lrc_collision_keeps_existing_file_and_reports_collision(tmp_path: Path):
    f = Folders(tmp_path)
    existing_lrc = f.ready / RELEASE_FOLDER / "01 Airbag.lrc"
    existing_lrc.parent.mkdir(parents=True)
    existing_lrc.write_text("existing lyrics")
    release = ok_computer()
    files = stage_release(f.staged, release)
    files[0].with_suffix(".lrc").write_text("new lyrics")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert existing_lrc.read_text() == "existing lyrics"
    [collision] = outcome.collisions
    assert collision.existing == existing_lrc
    assert collision.filed == existing_lrc.with_name("01 Airbag.1.lrc")
    assert collision.filed.read_text() == "new lyrics"
    assert not f.staged.exists()


async def test_lrc_copy_failure_undoes_the_whole_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    lrcs = [
        files[0].with_suffix(".lrc"),
        files[1].with_suffix(".lrc"),
    ]
    for p in lrcs:
        p.write_text("lyrics")
    fail_on_copy(monkeypatch, len(TITLES) + 2)  # fail on the 2nd .lrc copy

    with pytest.raises(FilingFailed, match="No space left on device") as failed:
        await file(f.filer(), release, f.staged)

    assert failed.value.leftovers == ()
    assert f.ready_files() == []
    assert not list(f.ready.rglob("*/"))
    assert all(p.exists() for p in [*files, *lrcs]), "Staging is untouched"


async def test_weak_match_leaves_lrc_sidecars_in_staging(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release, skip=[1])
    lrc = files[0].with_suffix(".lrc")
    lrc.write_text("lyrics")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert f.ready_files() == []
    assert lrc.exists()


async def test_lrc_broken_symlink_in_ready_triggers_collision_without_writing_target(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    target_outside = tmp_path / "outside.lrc"
    intended = f.ready / RELEASE_FOLDER / "01 Airbag.lrc"
    intended.parent.mkdir(parents=True)
    intended.symlink_to(target_outside)
    release = ok_computer()
    files = stage_release(f.staged, release)
    files[0].with_suffix(".lrc").write_text("new lyrics")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert not target_outside.exists()
    assert intended.is_symlink()
    [collision] = outcome.collisions
    assert collision.existing == intended
    assert collision.filed == intended.with_name("01 Airbag.1.lrc")
    assert collision.filed.read_text() == "new lyrics"


async def test_lrc_exact_stem_is_not_stolen_by_earlier_case_mismatch(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    upper_lrc = f.staged / f"{files[1].name.upper()}.lrc"
    exact_lrc = f.staged / f"{files[1].name}.lrc"
    upper_lrc.write_text("upper")
    exact_lrc.write_text("exact")

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert (f.ready / RELEASE_FOLDER / "02 Paranoid Android.lrc").read_text() == "exact"
    assert [p.name for p in f.staged.iterdir()] == [upper_lrc.name]


async def test_relative_staging_folder_with_lrc_prunes_completely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    release = ok_computer()
    files = stage_release(f.staged, release)
    files[0].with_suffix(".lrc").write_text("lyrics")
    monkeypatch.chdir(tmp_path)
    rel_staged = f.staged.relative_to(tmp_path)

    outcome = await file(f.filer(), release, rel_staged)

    assert isinstance(outcome, Filed)
    assert not f.staged.exists()


# Keys the generated config sets that a user may still change through [beets]: fetchart's
# sources are a documented passthrough, and an import log is harmless.
_OVERRIDABLE = {"fetchart", "import.log"}

_CONFIG = """
[slskd]
url = 'http://slskd.lan:5030'
api_key = 'k'

[opensubsonic]
url = 'http://navidrome.lan:4533'
user = 'u'
password = 'p'

[paths]
slskd_downloads = '/music/unsorted'

"""


def _generated_keys(tmp_path: Path) -> list[str]:
    generated = generated_config(ready=tmp_path / "ready", passthrough={})
    return [
        *(k for k in generated if k != "import"),
        *(f"import.{k}" for k in generated["import"]),
    ]


def test_every_key_the_generated_config_owns_is_refused_in_the_beets_passthrough(tmp_path: Path):
    config_file = tmp_path / "config.toml"
    accepted: list[str] = []
    for key in _generated_keys(tmp_path):
        if key in _OVERRIDABLE:
            continue
        table, _, name = key.rpartition(".")
        config_file.write_text(_CONFIG + f"[beets{'.' + table if table else ''}]\n{name} = 'x'\n")
        error = load(config_file)
        if not (isinstance(error, ConfigError) and error.key == f"beets.{key}"):
            accepted.append(key)

    assert accepted == []


async def test_filing_writes_per_track_genres_falling_back_to_release_genres(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    first_rec = release.tracks[0].recording_id

    outcome = await f.filer().file(
        ToFile(
            release=release,
            folder=f.staged,
            genres=("art rock",),
            track_genres={first_rec: ("shoegaze", "dream pop")},
        )
    )

    assert isinstance(outcome, Filed)
    tags = [mediafile.MediaFile(p) for p in sorted(outcome.paths)]
    assert tags[0].genres == ["shoegaze", "dream pop"]
    assert tags[1].genres == ["art rock"]
    assert tags[2].genres == ["art rock"]


async def test_retag_genre_preserves_recording_genres_and_updates_fallback_tracks(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    first_rec = release.tracks[0].recording_id
    filer = f.filer()

    outcome = await filer.file(
        ToFile(
            release=release,
            folder=f.staged,
            genres=("art rock",),
            track_genres={first_rec: ("shoegaze", "dream pop")},
        )
    )
    assert isinstance(outcome, Filed)

    await filer.retag_genre(
        outcome.paths,
        ("alternative rock", "art rock"),
        track_genres={first_rec: ("shoegaze", "dream pop")},
    )

    tags = [mediafile.MediaFile(p) for p in sorted(outcome.paths)]
    assert tags[0].genres == ["shoegaze", "dream pop"]
    assert tags[1].genres == ["alternative rock", "art rock"]
    assert tags[2].genres == ["alternative rock", "art rock"]


async def test_different_track_ids_and_minor_tag_differences_still_file(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    for i, path in enumerate(staged):
        tags = mediafile.MediaFile(path)
        tags.mb_trackid = f"other-edition-rec-{i}"
        tags.title = f"{TITLES[i]} (Remastered)"
        tags.save()

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert len(outcome.files) == len(TITLES)


async def test_single_track_with_different_album_and_track_id_still_files(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    track = release.tracks[1]
    staged = stage_release(f.staged, release, skip=[0, 2])
    tags = mediafile.MediaFile(staged[0])
    tags.album = "Radiohead: The Best Of"
    tags.mb_albumid = "99999999-9999-9999-9999-999999999999"
    tags.mb_trackid = "different-compilation-rec-id"
    tags.save()

    outcome = await f.filer().file(
        ToFile(release=release, folder=f.staged, genres=("art rock",), track=track)
    )

    assert isinstance(outcome, Filed)
    assert f.ready_files() == [f"{RELEASE_FOLDER}/02 Paranoid Android.flac"]


def _strip_tags(path: Path) -> None:
    audio = mutagen.flac.FLAC(path)
    audio.delete()
    audio.save()


async def test_untagged_files_with_titled_filenames_file_via_fromfilename(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    for path in staged:
        _strip_tags(path)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert outcome.duration_matched is False
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]


async def test_bare_filename_untagged_files_match_by_duration(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release)
    for i, path in enumerate(staged, start=1):
        _strip_tags(path)
        path.rename(path.with_name(f"{i:02d}.flac"))

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert outcome.duration_matched is True
    assert f.ready_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]


async def test_bare_filename_untagged_files_outside_duration_tolerance_are_weak_match(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    base = ok_computer()
    release = replace(
        base,
        tracks=(
            base.tracks[0],
            replace(base.tracks[1], length_ms=60_000),
            base.tracks[2],
        ),
    )
    staged = stage_release(f.staged, release)
    for i, path in enumerate(staged, start=1):
        _strip_tags(path)
        path.rename(path.with_name(f"{i:02d}.flac"))

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert f.ready_files() == []


async def test_filing_writes_role_credit_tags_and_leaves_empty_roles_unset(tmp_path: Path):
    f = Folders(tmp_path)
    base = ok_computer()
    release = replace(
        base,
        tracks=(
            replace(
                base.tracks[0],
                arrangers=("Jonny Greenwood", "Nigel Godrich"),
                producers=("Nigel Godrich", "Radiohead"),
                conductors=("Track Conductor",),
                engineers=("Jim Warren", "Chris Blair"),
                mixers=("Nigel Godrich",),
                directors=("Stanley Donwood",),
            ),
            base.tracks[1],
            base.tracks[2],
        ),
    )
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    t0 = mutagen.flac.FLAC(outcome.paths[0])
    assert t0["arranger"] == ["Jonny Greenwood", "Nigel Godrich"]
    assert t0["producer"] == ["Nigel Godrich", "Radiohead"]
    assert t0["conductor"] == ["Track Conductor"]
    assert t0["engineer"] == ["Jim Warren", "Chris Blair"]
    assert t0["mixer"] == ["Nigel Godrich"]
    assert t0["director"] == ["Stanley Donwood"]

    t1 = mutagen.flac.FLAC(outcome.paths[1])
    for key in ("arranger", "producer", "conductor", "engineer", "mixer", "director"):
        assert key not in t1


async def test_filing_writes_performer_tags_and_leaves_empty_performers_unset(tmp_path: Path):
    f = Folders(tmp_path)
    base = ok_computer()
    release = replace(
        base,
        tracks=(
            replace(
                base.tracks[0],
                performers=(
                    ("", "London Philharmonic Orchestra"),
                    ("guitar", "陈致逸"),
                    ("piano", "陈致逸"),
                    ("solo violin", "高胜寒"),
                    ("vocals", "林禾"),
                ),
            ),
            base.tracks[1],
            base.tracks[2],
        ),
    )
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    t0 = mutagen.flac.FLAC(outcome.paths[0])
    assert t0["performer"] == [
        "London Philharmonic Orchestra",
        "陈致逸 (guitar)",
        "陈致逸 (piano)",
        "高胜寒 (solo violin)",
        "林禾 (vocals)",
    ]

    t1 = mutagen.flac.FLAC(outcome.paths[1])
    assert "performer" not in t1
