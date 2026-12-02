"""state.db against a real SQLite file in a temporary folder."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from slskd_mcp.errors import ConfigError
from slskd_mcp.state import Store
from tests.fakes.downloads import a_download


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


def test_staging_subfolders_lists_the_folder_of_each_download(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    store.save_download(a_download("dl-1", "Radiohead - OK Computer (1997)"))
    store.save_download(a_download("dl-2", "Radiohead - OK Computer (1997) (2)"))

    assert store.staging_subfolders() == {
        "Radiohead - OK Computer (1997)",
        "Radiohead - OK Computer (1997) (2)",
    }


def test_a_single_tracks_download_keeps_its_track(tmp_path: Path):
    db = tmp_path / "state.db"
    d = a_download()
    single = replace(d, track=d.release.tracks[1])
    Store.open(db).save_download(single)

    assert Store.open(db).download(single.id) == single
