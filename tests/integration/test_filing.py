"""The Filer against real beets, on generated audio in temporary folders."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import anyio
import beets.util
import mediafile
import mutagen.flac
import pytest
from beets.util import FilesystemError

from slskd_mcp.config import load
from slskd_mcp.domain import ArtistCredit, CreditedArtist, Layout, Release, TopLevelGenre, Track
from slskd_mcp.errors import ConfigError, FilingFailed
from slskd_mcp.filing import (
    AlreadyFiled,
    Filed,
    Filer,
    ToFile,
    WeakMatch,
    beets_export,
    example_paths,
    target_folder,
)
from tests.fakes.audio import TRACK_LENGTH_MS, stage_release

pytestmark = pytest.mark.anyio

ROCK = TopLevelGenre("Rock")
MBID = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
TITLES = ("Airbag", "Paranoid Android", "Subterranean Homesick Alien")
RELEASE_FOLDER = "Rock/Radiohead/OK Computer (1997)"
"""Where `ok_computer()` lands in the default Layout."""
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
        self.data = tmp_path / "data"
        self.library = tmp_path / "library"
        self.staged = tmp_path / "downloads" / "slskd-mcp" / "Radiohead - OK Computer (1997)"

    def filer(self, layout: Layout = Layout.GENRE_ARTIST_ALBUM_YEAR) -> Filer:
        return Filer.create(
            data_dir=self.data, library=self.library, layout=layout, passthrough=LOCAL_ART_ONLY
        )

    def library_files(self) -> list[str]:
        return sorted(
            p.relative_to(self.library).as_posix() for p in self.library.rglob("*") if p.is_file()
        )


async def file(filer: Filer, release: Release, folder: Path) -> Filed | WeakMatch | AlreadyFiled:
    return await filer.file(
        ToFile(release=release, folder=folder, top_genre=ROCK, genres=("art rock",))
    )


async def test_a_full_release_files_to_the_default_preset_path(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert f.library_files() == [
        f"{RELEASE_FOLDER}/01 Airbag.flac",
        f"{RELEASE_FOLDER}/02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/03 Subterranean Homesick Alien.flac",
    ]
    assert [p.relative_to(f.library).as_posix() for p in outcome.paths] == f.library_files()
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
    assert f.library_files() == []


async def test_a_single_track_files_into_its_release_folder(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release, skip=[0, 2])
    track = release.tracks[1]

    outcome = await f.filer().file(
        ToFile(release=release, folder=f.staged, top_genre=ROCK, track=track)
    )

    assert isinstance(outcome, Filed)
    assert f.library_files() == [f"{RELEASE_FOLDER}/02 Paranoid Android.flac"]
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

    outcome = await f.filer().file(
        ToFile(release=wanted, folder=f.staged, top_genre=ROCK, track=other)
    )

    assert isinstance(outcome, WeakMatch)
    assert f.library_files() == []
    assert list(f.staged.glob("*.flac")), "the file stays in Staging"


async def test_an_unknown_original_year_is_dropped_cleanly(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(original_date=None)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert f.library_files()[0] == "Rock/Radiohead/OK Computer/01 Airbag.flac"


# --- beets' duplicate detection (verify.md #3) ---------------------------------------


async def test_a_release_beets_already_filed_is_held_in_staging_as_already_filed(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    await file(f.filer(), release, f.staged)
    first = f.library_files()
    again = stage_release(f.staged, release)

    # Retitled in the tags, so only the Release ID (pinned by search_id) says it's the same.
    outcome = await file(f.filer(), replace(release, title="OK Computer (Remaster)"), f.staged)

    assert isinstance(outcome, AlreadyFiled)
    assert outcome.folder == f.staged
    assert outcome.existing == (f.library / RELEASE_FOLDER,)
    assert all(p.exists() for p in again), "the files stay in Staging"
    assert f.library_files() == first


async def test_another_release_with_the_same_name_is_not_already_filed(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    await file(f.filer(), release, f.staged)
    other = replace(release, id="1834eae1-741b-3c03-9ca5-0df3decb43ea", country="JP")
    stage_release(f.staged, other)

    outcome = await file(f.filer(), other, f.staged)

    assert isinstance(outcome, Filed)


async def test_allow_duplicate_files_a_second_copy_beside_the_first(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    await file(f.filer(), release, f.staged)
    stage_release(f.staged, release)

    outcome = await f.filer().file(
        ToFile(release=release, folder=f.staged, top_genre=ROCK, allow_duplicate=True)
    )

    assert isinstance(outcome, Filed)
    assert len(f.library_files()) == 2 * len(TITLES)
    assert not list(f.staged.glob("*.flac"))


async def test_a_single_track_beets_already_filed_is_already_filed(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    track = release.tracks[1]
    to_file = ToFile(release=release, folder=f.staged, top_genre=ROCK, track=track)
    stage_release(f.staged, release, skip=[0, 2])
    await f.filer().file(to_file)
    stage_release(f.staged, release, skip=[0, 2])

    outcome = await f.filer().file(to_file)

    assert isinstance(outcome, AlreadyFiled)
    assert outcome.existing == (f.library / RELEASE_FOLDER,)


async def test_a_multi_disc_release_numbers_tracks_per_disc_with_a_disc_prefix(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert f.library_files() == [
        f"{RELEASE_FOLDER}/1-01 Airbag.flac",
        f"{RELEASE_FOLDER}/1-02 Paranoid Android.flac",
        f"{RELEASE_FOLDER}/2-01 Subterranean Homesick Alien.flac",
    ]


async def test_a_clash_at_the_target_path_gets_a_unique_suffix_and_is_reported(tmp_path: Path):
    f = Folders(tmp_path)
    existing = f.library / RELEASE_FOLDER / "01 Airbag.flac"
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


def cover_clash(f: Folders, existing_name: str = "cover.jpg") -> tuple[Release, Path]:
    """Stage `ok_computer()` with a `cover.jpg`, where the Library's Release folder already
    holds someone else's art named `existing_name`. Returns the Release and that art."""
    existing = f.library / RELEASE_FOLDER / existing_name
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
    before = f.library_files()
    path = outcome.paths[0]
    album = mutagen.flac.FLAC(path)["album"]

    await filer.retag_genre(outcome.paths, ("alternative rock", "britpop"))

    assert f.library_files() == before, "nothing moves"
    tags = mutagen.flac.FLAC(path)
    assert tags["genre"] == ["alternative rock", "britpop"]
    assert tags["album"] == album
    with contextlib.closing(sqlite3.connect(f.data / "beets.db")) as db:
        stored = [row[0] for row in db.execute("SELECT genres FROM items")]
    assert stored and all("britpop" in g for g in stored), "beets.db agrees with the files"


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
    assert (first.albumstatus, first.media, first.barcode) == ("Official", "CD", "724385522925")
    assert (first.script, first.language) == ("Latn", "eng")
    assert second.artist == "Radiohead feat. The Guest"
    assert second.artist_sort == "Radiohead feat. Guest, The"
    assert second.mb_artistids == [RADIOHEAD.artist_id, GUEST.artist_id]
    assert second.albumartist == "Radiohead"
    assert (third.mb_artistid, third.artist_sort) == (RADIOHEAD.artist_id, "Radiohead, The")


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


@pytest.mark.parametrize(
    ("layout", "release_folder"),
    [
        (Layout.GENRE_ARTIST_ALBUM, "Rock/Radiohead/OK Computer"),
        (Layout.ARTIST_ALBUM_YEAR, "Radiohead/OK Computer (1997)"),
        (Layout.ARTIST_ALBUM, "Radiohead/OK Computer"),
    ],
)
async def test_each_preset_lays_out_the_library(
    tmp_path: Path, layout: Layout, release_folder: str
):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    await file(f.filer(layout), release, f.staged)

    assert f.library_files()[0] == f"{release_folder}/01 Airbag.flac"


async def test_a_custom_layout_uses_the_raw_beets_format(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)
    filer = Filer.create(
        data_dir=f.data,
        library=f.library,
        layout=Layout.CUSTOM,
        custom_format="$albumartist - $album/$track",
        passthrough=LOCAL_ART_ONLY,
    )

    await file(filer, release, f.staged)

    assert f.library_files()[0] == "Radiohead - OK Computer/01.flac"


@pytest.mark.parametrize(
    ("layout", "custom_format"),
    [
        (Layout.GENRE_ARTIST_ALBUM_YEAR, None),
        (Layout.GENRE_ARTIST_ALBUM, None),
        (Layout.ARTIST_ALBUM_YEAR, None),
        (Layout.CUSTOM, "$top_genre/$albumartist - $album/$track"),
    ],
)
async def test_the_target_folder_shown_before_download_is_where_the_release_is_filed(
    tmp_path: Path, layout: Layout, custom_format: str | None
):
    f = Folders(tmp_path)
    release = replace(ok_computer(), artist="AC/DC")
    stage_release(f.staged, release)
    filer = Filer.create(
        data_dir=f.data,
        library=f.library,
        layout=layout,
        custom_format=custom_format,
        passthrough=LOCAL_ART_ONLY,
    )

    await file(filer, release, f.staged)

    filed_folder = f.library_files()[0].rpartition("/")[0]
    assert target_folder(layout, release, ROCK, custom_format) == filed_folder


def test_the_target_folder_drops_an_unknown_year_cleanly():
    release = ok_computer(original_date=None)

    folder = target_folder(Layout.GENRE_ARTIST_ALBUM_YEAR, release, ROCK)

    assert folder == "Rock/Radiohead/OK Computer"


LAYOUTS = [
    (Layout.GENRE_ARTIST_ALBUM_YEAR, None),
    (Layout.GENRE_ARTIST_ALBUM, None),
    (Layout.ARTIST_ALBUM_YEAR, None),
    (Layout.ARTIST_ALBUM, None),
    (Layout.CUSTOM, "$top_genre/$albumartist - $album/$disc_prefix$track - $title"),
]


@pytest.mark.parametrize(("layout", "custom_format"), LAYOUTS)
async def test_example_paths_are_where_the_first_track_of_each_disc_is_filed(
    tmp_path: Path, layout: Layout, custom_format: str | None
):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    stage_release(f.staged, release)
    filer = Filer.create(
        data_dir=f.data,
        library=f.library,
        layout=layout,
        custom_format=custom_format,
        passthrough=LOCAL_ART_ONLY,
    )

    await file(filer, release, f.staged)

    filed = f.library_files()
    assert example_paths(layout, release, ROCK, custom_format) == (filed[0], filed[2])


@pytest.mark.parametrize(
    ("custom_format", "problem"),
    [
        ("$albumartist/%left{$album}/$track $title", "%left"),
        ("$albumartist/%if{$year,a,b,c}/$title", "%if"),
        ("   ", "needs a format"),
    ],
)
def test_example_paths_refuse_a_custom_format_that_does_not_render(
    custom_format: str, problem: str
):
    with pytest.raises(ValueError, match=problem):
        example_paths(Layout.CUSTOM, ok_computer(), ROCK, custom_format)


@pytest.mark.parametrize(("layout", "custom_format"), LAYOUTS)
async def test_the_exported_beets_config_reproduces_the_layout_in_a_plain_beets_run(
    tmp_path: Path, layout: Layout, custom_format: str | None
):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    stage_release(f.staged, release)
    filer = Filer.create(
        data_dir=f.data,
        library=f.library,
        layout=layout,
        custom_format=custom_format,
        passthrough=LOCAL_ART_ONLY,
    )
    await file(filer, release, f.staged)
    plain = tmp_path / "plain"
    plain.mkdir()
    exported = beets_export(layout, custom_format)
    config = {**exported, "directory": str(plain / "library"), "library": str(plain / "b.db")}
    # JSON is YAML: the user puts the same keys in their own beets config.
    (plain / "config.yaml").write_text(json.dumps(config))

    # The README's "move only" run (`-A`), copying here so both trees can be compared.
    args = ["import", "-q", "-A", "-c", "--set", f"top_genre={ROCK}", str(f.library)]
    await anyio.run_process(
        [sys.executable, "-m", "beets", "-c", str(plain / "config.yaml"), *args],
        env={**os.environ, "BEETSDIR": str(plain)},
    )

    reproduced = plain / "library"
    assert sorted(p.relative_to(reproduced).as_posix() for p in reproduced.rglob("*.flac")) == (
        f.library_files()
    )


@pytest.mark.parametrize("layout", [*Layout.presets(), Layout.CUSTOM])
def test_the_exported_beets_config_numbers_tracks_per_disc(layout: Layout):
    # An autotagging run (no `-A`) renumbers Tracks: without this, disc 2 starts at 11.
    exported = beets_export(layout, "$album/$track" if layout is Layout.CUSTOM else None)
    assert exported["per_disc_numbering"] is True


def test_a_changed_beets_version_backs_up_beets_db_once_and_updates_the_marker(
    tmp_path: Path,
):
    f = Folders(tmp_path)
    f.data.mkdir()
    (f.data / "beets.db").write_bytes(b"library of 2.13")
    (f.data / "beets.version").write_text("2.13.1\n")
    (f.data / "beets.db.bak-2.12.0").write_bytes(b"an older backup")

    f.filer()
    f.filer()

    assert (f.data / "beets.db.bak-2.13.1").read_bytes() == b"library of 2.13"
    assert not (f.data / "beets.db.bak-2.12.0").exists(), "only the latest backup is kept"
    assert (f.data / "beets.version").read_text().strip() == beets_version()
    assert sorted(p.name for p in f.data.glob("beets.db.bak-*")) == ["beets.db.bak-2.13.1"]


def test_a_failed_backup_keeps_the_previous_one_and_the_old_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    f = Folders(tmp_path)
    f.data.mkdir()
    (f.data / "beets.db").write_bytes(b"library of 2.13")
    (f.data / "beets.version").write_text("2.13.1\n")
    (f.data / "beets.db.bak-2.12.0").write_bytes(b"an older backup")

    def full_disk(src: Path, dst: Path) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(shutil, "copy2", full_disk)
    with pytest.raises(ConfigError, match="No space left") as raised:
        f.filer()

    assert raised.value.key == "data_dir"

    assert (f.data / "beets.db.bak-2.12.0").read_bytes() == b"an older backup"
    assert (f.data / "beets.version").read_text().strip() == "2.13.1", "tried again next load"


def test_a_data_folder_that_cannot_be_created_is_a_config_error(tmp_path: Path):
    f = Folders(tmp_path)
    f.data.parent.mkdir(exist_ok=True)
    f.data.write_text("a file where the data folder should be")

    with pytest.raises(ConfigError) as raised:
        f.filer()

    assert raised.value.key == "data_dir"
    assert str(f.data) in raised.value.problem


def test_a_beets_db_without_a_marker_is_backed_up_as_unknown(tmp_path: Path):
    f = Folders(tmp_path)
    f.data.mkdir()
    (f.data / "beets.db").write_bytes(b"library of some beets")

    f.filer()

    assert (f.data / "beets.db.bak-unknown").read_bytes() == b"library of some beets"
    assert (f.data / "beets.version").read_text().strip() == beets_version()


def test_a_first_run_writes_the_marker_without_a_backup(tmp_path: Path):
    f = Folders(tmp_path)

    f.filer()

    assert (f.data / "beets.version").read_text().strip() == beets_version()
    assert not list(f.data.glob("beets.db.bak-*"))


def beets_version() -> str:
    from importlib.metadata import version

    return version("beets")


# --- A failure midway leaves nothing behind ------------------------------------------------


def fail_on_copy(monkeypatch: pytest.MonkeyPatch, n: int, *, then: Callable[[Path], None] = noop):
    """Make beets' `n`th file copy into the Library fail as a full disk would: part of the file
    written, then beets' own error. `then` runs on the target first."""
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


def library_items(f: Folders) -> list[object]:
    with sqlite3.connect(f.data / "beets.db") as db:
        return (
            db.execute("SELECT id FROM items").fetchall()
            + db.execute("SELECT id FROM albums").fetchall()
        )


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
    assert f.library_files() == [], "the copied file and the half-written one are removed"
    assert not list(f.library.rglob("*/")), "and so are the folders made for it"
    assert library_items(f) == [], "beets.db no longer lists the Release"
    assert all(p.exists() for p in staged), "Staging is untouched"

    monkeypatch.undo()
    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    assert len(f.library_files()) == 3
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

    assert failed.value.leftovers == (f.library / RELEASE_FOLDER / "01 Airbag.flac",)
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
    assert len(f.library_files()) == 3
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
    assert f.library_files() == []
    assert library_items(f) == []
    assert all(p.exists() for p in staged), "Staging is untouched"


async def test_an_undo_after_the_art_is_set_keeps_the_art_already_in_the_library(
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
    assert f.library_files() == [f"{RELEASE_FOLDER}/cover.jpg"], "only the existing art is left"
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
    assert f.library_files() == [f"{RELEASE_FOLDER}/cover.jpg"], "only the existing art is left"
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
    assert f.library_files() == []
    assert all(p.exists() for p in [*staged, extra])


async def test_a_weak_match_with_a_subfolder_leaves_everything_in_staging(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    staged = stage_release(f.staged, release, skip=[1])
    extra = stray_audio(f)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, WeakMatch)
    assert f.library_files() == []
    assert all(p.exists() for p in [*staged, extra])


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
library = '/music/library'

"""


def _generated_keys(tmp_path: Path) -> list[str]:
    Filer.create(data_dir=tmp_path / "data", library=tmp_path / "lib", layout=Layout.ARTIST_ALBUM)
    text = (tmp_path / "data" / "beets.yaml").read_text(encoding="utf-8")
    generated = json.loads("".join(line for line in text.splitlines() if not line.startswith("#")))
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
