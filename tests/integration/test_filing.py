"""The Filer against real beets, on generated audio in temporary folders."""

from __future__ import annotations

from pathlib import Path

import mutagen.flac
import pytest

from slskd_mcp.domain import Layout, Release, Track
from slskd_mcp.filing import Filed, Filer, WeakMatch
from tests.fakes.audio import TRACK_LENGTH_MS, stage_release

pytestmark = pytest.mark.anyio

MBID = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
TITLES = ("Airbag", "Paranoid Android", "Subterranean Homesick Alien")
LOCAL_ART_ONLY = {"fetchart": {"sources": ["filesystem"]}}
"""Tests never reach the network: fetchart looks only beside the files."""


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


async def file(filer: Filer, release: Release, folder: Path) -> Filed | WeakMatch:
    return await filer.file(release, folder, top_genre="Rock", genres=("art rock",))


async def test_a_full_release_files_to_the_default_preset_path(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    outcome = await file(f.filer(), release, f.staged)

    assert isinstance(outcome, Filed)
    album = "Rock/Radiohead/OK Computer (1997)"
    assert f.library_files() == [
        f"{album}/01 Airbag.flac",
        f"{album}/02 Paranoid Android.flac",
        f"{album}/03 Subterranean Homesick Alien.flac",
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


async def test_an_unknown_original_year_is_dropped_cleanly(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(original_date=None)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    assert f.library_files()[0] == "Rock/Radiohead/OK Computer/01 Airbag.flac"


async def test_a_multi_disc_release_numbers_tracks_per_disc_with_a_disc_prefix(tmp_path: Path):
    f = Folders(tmp_path)
    release = ok_computer(discs=2)
    stage_release(f.staged, release)

    await file(f.filer(), release, f.staged)

    album = "Rock/Radiohead/OK Computer (1997)"
    assert f.library_files() == [
        f"{album}/1-01 Airbag.flac",
        f"{album}/1-02 Paranoid Android.flac",
        f"{album}/2-01 Subterranean Homesick Alien.flac",
    ]


async def test_a_clash_at_the_target_path_gets_a_unique_suffix_and_is_reported(tmp_path: Path):
    f = Folders(tmp_path)
    existing = f.library / "Rock/Radiohead/OK Computer (1997)/01 Airbag.flac"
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


@pytest.mark.parametrize(
    ("layout", "album_folder"),
    [
        (Layout.GENRE_ARTIST_ALBUM, "Rock/Radiohead/OK Computer"),
        (Layout.ARTIST_ALBUM_YEAR, "Radiohead/OK Computer (1997)"),
        (Layout.ARTIST_ALBUM, "Radiohead/OK Computer"),
    ],
)
async def test_each_preset_lays_out_the_library(tmp_path: Path, layout: Layout, album_folder: str):
    f = Folders(tmp_path)
    release = ok_computer()
    stage_release(f.staged, release)

    await file(f.filer(layout), release, f.staged)

    assert f.library_files()[0] == f"{album_folder}/01 Airbag.flac"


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


def test_a_first_run_writes_the_marker_without_a_backup(tmp_path: Path):
    f = Folders(tmp_path)

    f.filer()

    assert (f.data / "beets.version").read_text().strip() == beets_version()
    assert not list(f.data.glob("beets.db.bak-*"))


def beets_version() -> str:
    from importlib.metadata import version

    return version("beets")
