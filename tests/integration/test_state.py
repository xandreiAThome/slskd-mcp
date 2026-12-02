"""state.db against a real SQLite file in a temporary folder."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from slskd_mcp.domain import (
    Candidate,
    Completeness,
    Download,
    EnqueueFailure,
    QualityTier,
    SharedFile,
    TransferPhase,
    TransferStatus,
    UploaderStatus,
)
from slskd_mcp.errors import ConfigError
from slskd_mcp.state import Store
from tests.fakes.releases import ok_computer


def a_download(download_id: str = "dl-abc123", subfolder: str = "Radiohead - OK Computer (1997)"):
    release = ok_computer()
    files = tuple(
        SharedFile(f"@@u\\OK Computer\\0{i} - {t.title}.flac", 30_000_000, "flac", bit_depth=16)
        for i, t in enumerate(release.tracks, start=1)
    )
    candidate = Candidate(
        username="u",
        folder="@@u\\OK Computer",
        files=files,
        tier=QualityTier.FLAC,
        quality="FLAC 16-bit / 44.1 kHz",
        bit_depth_unknown=False,
        completeness=Completeness(3, 3, 1, ("cover.jpg",)),
        release=release,
        edition_switched=False,
        uploader_status=UploaderStatus(True, 0, 1_000_000),
    )
    return Download(
        id=download_id,
        batch_id="batch-1",
        release=release,
        candidate=candidate,
        staging_subfolder=subfolder,
        enqueue_failures=(EnqueueFailure("x.flac", "File not shared"),),
        queued_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        top_genre="Unsorted",
        genres=("Alternative Rock",),
        retries=1,
        arrived=(
            TransferStatus(
                files[0].filename, 30_000_000, TransferPhase.SUCCEEDED, 30_000_000, 1.5, None
            ),
        ),
    )


def test_a_saved_download_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    d = a_download()
    Store.open(db).save_download(d)

    store = Store.open(db)

    assert store.download(d.id) == d
    assert store.downloads() == [d]


def test_saving_a_download_again_replaces_it(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    d = a_download()
    store.save_download(d)

    store.save_download(replace(d, batch_id="batch-2", retries=2))

    [saved] = store.downloads()
    assert (saved.batch_id, saved.retries) == ("batch-2", 2)


def test_a_deleted_download_is_gone(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    d = a_download()
    store.save_download(d)
    store.save_download(a_download("dl-other", "Other"))

    store.delete_download(d.id)

    assert store.download(d.id) is None
    assert [x.id for x in store.downloads()] == ["dl-other"]


def test_downloads_come_back_in_the_order_they_were_queued(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    later = replace(a_download("dl-later"), queued_at=datetime(2026, 12, 2, tzinfo=UTC))
    earlier = a_download("dl-earlier")
    store.save_download(later)
    store.save_download(earlier)

    assert [d.id for d in store.downloads()] == ["dl-earlier", "dl-later"]


def test_the_data_folder_is_created(tmp_path: Path):
    db = tmp_path / "data" / "nested" / "state.db"

    Store.open(db)

    assert db.is_file()


def test_a_data_folder_that_cannot_be_written_is_a_config_error(tmp_path: Path):
    (tmp_path / "data").write_text("a file where the data folder should be")

    with pytest.raises(ConfigError) as raised:
        Store.open(tmp_path / "data" / "state.db")

    assert raised.value.key == "data_dir"
