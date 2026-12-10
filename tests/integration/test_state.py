"""state.db against a real SQLite file in a temporary folder."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from slskd_mcp.domain import Duplicate, GenreOverride
from slskd_mcp.errors import ConfigError
from slskd_mcp.state import Store
from tests.fakes.downloads import a_download
from tests.fakes.pending import RAISED, a_missing_release, a_weak_match, an_unavailable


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


def test_staging_subfolder_in_use_checks_active_downloads_and_flags(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    store.save_download(a_download("dl-1", "shared/album"))
    store.raise_flag(replace(a_weak_match("fl-1"), staging_subfolder="flagged/album"))

    assert store.staging_subfolder_in_use("shared/album") is True
    assert store.staging_subfolder_in_use("flagged/album") is True
    assert store.staging_subfolder_in_use("unused/album") is False

    store.delete_download("dl-1")
    store.delete_flag("fl-1")
    assert store.staging_subfolder_in_use("shared/album") is False
    assert store.staging_subfolder_in_use("flagged/album") is False


def test_a_single_tracks_download_keeps_its_track(tmp_path: Path):
    db = tmp_path / "state.db"
    d = a_download()
    single = replace(d, track=d.release.tracks[1])
    Store.open(db).save_download(single)

    assert Store.open(db).download(single.id) == single


def test_a_downloads_filing_attempts_are_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    d = replace(a_download(), filing_attempts=2)
    Store.open(db).save_download(d)

    assert Store.open(db).download(d.id) == d


def test_a_downloads_auto_download_flag_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    d = replace(a_download(), auto_download=True)
    Store.open(db).save_download(d)

    saved = Store.open(db).download(d.id)
    assert saved == d
    assert saved is not None and saved.auto_download is True


def test_a_downloads_fallback_and_progress_are_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    d = replace(
        a_download(),
        attempts=3,
        excluded_uploaders=("first", "second"),
        awaiting_fallback=True,
        progress_bytes=12_000_000,
        progress_at=datetime(2026, 12, 1, 13, tzinfo=UTC),
    )
    Store.open(db).save_download(d)

    assert Store.open(db).download(d.id) == d


def test_a_downloads_pinned_edition_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    d = replace(a_download(), pinned_edition=True)
    Store.open(db).save_download(d)

    saved = Store.open(db).download(d.id)
    assert saved is not None
    assert saved.pinned_edition is True


def test_recording_progress_changes_only_the_progress(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    d = a_download()
    store.save_download(d)
    store.save_download(replace(d, batch_id="batch-2", retries=1))
    at = datetime(2026, 12, 1, 13, tzinfo=UTC)

    store.record_progress(d.id, 5_000_000, at)

    saved = store.download(d.id)
    assert saved is not None
    assert (saved.batch_id, saved.retries) == ("batch-2", 1)
    assert (saved.progress_bytes, saved.progress_at) == (5_000_000, at)


# --- Flags ---------------------------------------------------------------------------


def test_a_raised_flag_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    flag = a_weak_match()
    Store.open(db).raise_flag(flag)

    store = Store.open(db)

    assert store.flag(flag.id) == flag
    assert store.flags() == [flag]


def test_a_flags_pinned_edition_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    flag = replace(a_weak_match(), pinned_edition=True)
    Store.open(db).raise_flag(flag)

    saved = Store.open(db).flag(flag.id)
    assert saved is not None
    assert saved.pinned_edition is True


def test_a_flags_allow_duplicate_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    flag = replace(a_weak_match(), allow_duplicate=True)
    Store.open(db).raise_flag(flag)

    saved = Store.open(db).flag(flag.id)
    assert saved is not None
    assert saved.allow_duplicate is True


def test_raising_the_same_subject_and_kind_again_updates_the_flag(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    first = store.raise_flag(a_weak_match("fl-first"))

    again = store.raise_flag(replace(a_weak_match("fl-second"), reason="1 file matches no Track"))

    assert again.id == first.id
    [saved] = store.flags()
    assert saved.id == "fl-first"
    assert saved.reason == "1 file matches no Track"


def test_one_subject_can_carry_flags_of_several_kinds(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    subject = "Radiohead - OK Computer (1997)"
    store.raise_flag(a_weak_match(subject=subject))
    store.raise_flag(a_missing_release(subject=subject))

    assert {f.kind for f in store.flags()} == {"weak-match", "missing-release"}


def test_a_missing_release_keeps_the_original_request(tmp_path: Path):
    db = tmp_path / "state.db"
    flag = a_missing_release()
    Store.open(db).raise_flag(flag)

    assert Store.open(db).flag(flag.id) == flag


def test_a_flag_saved_by_id_can_change_its_subject(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    flag = store.raise_flag(a_missing_release())

    store.save_flag(replace(flag, subject="Nobody - Nothing", staging_subfolder="Nobody - Nothing"))

    [saved] = store.flags()
    assert (saved.id, saved.subject) == (flag.id, "Nobody - Nothing")


def test_filing_a_staged_folder_clears_its_blocking_flags_only(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    filed = store.raise_flag(a_weak_match("fl-filed", subject="Filed folder"))
    assert filed.release is not None
    unstaged = store.raise_flag(
        replace(a_weak_match("fl-unstaged", subject="Unstaged"), staging_subfolder=None)
    )
    same_release_elsewhere = store.raise_flag(a_weak_match("fl-elsewhere", subject="Elsewhere"))
    other = a_weak_match("fl-other", subject="Other folder")
    assert other.release is not None
    other = store.raise_flag(
        replace(other, staging_subfolder=None, release=replace(other.release, id="other-release"))
    )

    store.clear_blocking_flags(filed.release.id, "Filed folder")

    remaining = {f.id for f in store.flags()}
    assert filed.id not in remaining
    assert unstaged.id not in remaining, "no staged folder of its own, and the same Release"
    assert same_release_elsewhere.id in remaining, "another staged copy of the Release"
    assert other.id in remaining


def test_a_dismissed_flag_is_gone(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    flag = store.raise_flag(a_weak_match())

    store.delete_flag(flag.id)

    assert store.flags() == []


# --- Unavailables ----------------------------------------------------------------------


def test_an_unavailable_is_read_back_after_reopening(tmp_path: Path):
    db = tmp_path / "state.db"
    saved = Store.open(db).save_unavailable(an_unavailable())

    assert saved.attempts == 1
    assert Store.open(db).unavailables() == [saved]


def test_the_same_release_unavailable_again_counts_another_attempt(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    first = store.save_unavailable(an_unavailable("un-first"))
    later = datetime(2026, 12, 3, tzinfo=UTC)

    again = store.save_unavailable(an_unavailable("un-second", at=later))

    assert again.id == first.id
    assert (again.first_seen, again.last_tried, again.attempts) == (first.first_seen, later, 2)
    assert store.unavailables() == [again]


def test_an_unavailable_after_several_candidates_failed_counts_each_of_them(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    store.save_unavailable(an_unavailable("un-first"))

    again = store.save_unavailable(replace(an_unavailable("un-second"), attempts=3))

    assert again.attempts == 4


def test_a_single_track_is_unavailable_apart_from_its_release(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    whole = store.save_unavailable(an_unavailable("un-whole"))
    track = whole.release.tracks[1]

    single = store.save_unavailable(replace(an_unavailable("un-single"), track=track))

    assert set(store.unavailables()) == {whole, single}


def test_queueing_clears_the_unavailables_of_its_release_group_and_track(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    whole = store.save_unavailable(an_unavailable("un-whole"))
    single = store.save_unavailable(
        replace(an_unavailable("un-single"), track=whole.release.tracks[1])
    )

    store.clear_unavailables(whole.release.release_group_id, None)

    assert store.unavailables() == [single]


def test_counts_of_what_is_waiting(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    store.raise_flag(a_weak_match())
    store.raise_flag(a_missing_release())
    store.save_unavailable(an_unavailable())

    assert store.pending_counts() == (2, 1)


# --- Genre overrides ---------------------------------------------------------------------


def test_a_genre_override_is_saved_once_per_release_group_and_removed(tmp_path: Path):
    store = Store.open(tmp_path / "state.db")
    override = GenreOverride("rg-1", "Radiohead - OK Computer", RAISED)
    store.save_genre_override(override)
    store.save_genre_override(override)

    assert store.genre_overrides() == [override]
    store.delete_genre_override("rg-1")
    assert store.genre_overrides() == []


def test_a_download_held_as_a_duplicate_keeps_the_existing_copy(tmp_path: Path):
    db = tmp_path / "state.db"
    existing = Duplicate(
        "same-release",
        "Radiohead",
        "OK Computer",
        "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29",
        "al-okc",
        path="/music/Rock/Radiohead/OK Computer",
    )
    d = replace(a_download(), duplicate_of=(existing,), allow_duplicate=True)
    Store.open(db).save_download(d)

    assert Store.open(db).download(d.id) == d
