"""Flags and Unavailables: raised by the request flow and filing, listed, retried, dismissed."""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import anyio
import pytest

from slskd_mcp.domain import Flag, Genre
from slskd_mcp.errors import InvalidArguments, NotFound, ServiceUnavailable
from slskd_mcp.flow import (
    Dismissed,
    DownloadReport,
    FiledItem,
    FilingFailedItem,
    Flagged,
    ItemError,
    NeedsChoice,
    NeedsOverrideChoice,
    OverrideUnavailableItem,
    Queued,
    RequestItem,
    UnavailableItem,
)
from tests.fakes.flow_world import World, share_flac, world
from tests.fakes.releases import JP, TRACKS, US, ok_computer
from tests.fakes.slskd import folder_of
from tests.integration.test_flow import settled

pytestmark = pytest.mark.anyio

NOTHING = RequestItem(artist="Nobody", release="Nothing")
OK_COMPUTER = RequestItem(artist="Radiohead", release="OK Computer")
ALBUM_FOLDER = "@@u\\Radiohead\\OK Computer"


async def unavailable(w: World) -> UnavailableItem:
    share_flac(w, "partial", tracks=TRACKS[:2])
    [result] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(result, UnavailableItem)
    return result


async def weak_match(w: World) -> str:
    """A Download of OK Computer that beets held as a weak match; returns the Flag's ID."""
    share_flac(w, "u")
    [choice] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(choice, NeedsChoice)
    await w.flow.choose(choice.choices[0].choice_id)
    w.slskd.complete(list(w.slskd.queued)[-1])
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
    [report] = await w.flow.check_downloads()
    assert report.flag_id is not None
    return report.flag_id


async def missing(w: World) -> Flagged:
    w.mb.releases.clear()
    [result] = await w.flow.request([NOTHING])
    assert isinstance(result, Flagged)
    return result


# --- Unavailables ----------------------------------------------------------------------


async def test_an_unavailable_release_is_saved_and_listed(tmp_path: Path):
    w = world(tmp_path)

    result = await unavailable(w)

    pending = w.flow.list_pending()
    [saved] = pending.unavailables
    assert saved.id == result.unavailable_id
    assert saved.id.startswith("un-")
    assert saved.release.id == US
    assert saved.near_miss == result.near_miss
    assert pending.counts["unavailable"] == 1
    assert w.flow.pending_counts() == (0, 1)


async def test_queueing_a_download_clears_its_unavailable(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    await unavailable(w)
    share_flac(w, "full")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert w.flow.list_pending().unavailables == ()


async def test_retrying_an_unavailable_searches_again_and_leads_to_a_choice(tmp_path: Path):
    w = world(tmp_path)
    entry = await unavailable(w)
    share_flac(w, "full")
    w.slskd.searches.clear()

    [(entry_id, result)] = await w.flow.manage_pending("retry", ids=[entry.unavailable_id])

    assert entry_id == entry.unavailable_id
    assert isinstance(result, NeedsChoice)
    assert w.slskd.searches[0] == "Radiohead OK Computer"
    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    assert w.flow.list_pending().unavailables == ()


async def test_retrying_a_still_unavailable_release_counts_the_attempt(tmp_path: Path):
    w = world(tmp_path)
    entry = await unavailable(w)
    w.clock.advance(3600)

    [(_, result)] = await w.flow.manage_pending("retry", kind="unavailable")

    assert isinstance(result, UnavailableItem)
    assert result.unavailable_id == entry.unavailable_id
    [saved] = w.flow.list_pending().unavailables
    assert saved.attempts == 2
    assert saved.last_tried == w.clock.now()


async def test_retry_skips_entries_tried_since_last_tried_before(tmp_path: Path):
    w = world(tmp_path)
    await unavailable(w)

    outcomes = await w.flow.manage_pending(
        "retry", every=True, last_tried_before=w.clock.now() - timedelta(days=1)
    )

    assert outcomes == []


# --- weak-match ------------------------------------------------------------------------


async def test_a_weak_match_is_saved_as_a_flag_and_listed(tmp_path: Path):
    w = world(tmp_path)

    flag_id = await weak_match(w)

    [flag] = w.flow.list_pending(kind="weak-match").flags
    assert flag.id == flag_id
    assert flag.subject == "Radiohead - OK Computer (1997)"
    assert flag.staging_subfolder == "Radiohead - OK Computer (1997)"
    assert flag.release is not None and flag.release.id == US
    assert "missing" in flag.reason
    assert w.flow.pending_counts() == (1, 0)


async def test_retrying_a_weak_match_files_the_staged_folder_and_clears_the_flag(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    w.filer.match()

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(result, FiledItem)
    assert result.library_paths
    assert w.filer.calls[-1].folder == w.staging / "Radiohead - OK Computer (1997)"
    assert w.flow.list_pending().flags == ()


async def test_a_weak_match_retry_can_be_pinned_to_another_release(tmp_path: Path):
    w = world(tmp_path)
    w.mb.add(ok_computer(JP))
    flag_id = await weak_match(w)
    w.filer.match()

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id], mbid=JP)

    assert isinstance(result, FiledItem)
    assert w.filer.calls[-1].release.id == JP


async def test_a_weak_match_still_weak_on_retry_stays_flagged(tmp_path: Path):
    w = world(tmp_path)
    flag_id = await weak_match(w)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(result, Flagged)
    assert (result.flag, result.flag_id) == ("weak-match", flag_id)
    [flag] = w.flow.list_pending().flags
    assert flag.attempts == 1


async def test_dismissing_a_weak_match_leaves_the_staged_files(tmp_path: Path):
    w = world(tmp_path)
    flag_id = await weak_match(w)

    [(_, result)] = await w.flow.manage_pending("dismiss", ids=[flag_id])

    assert isinstance(result, Dismissed)
    assert result.deleted is None
    assert (w.staging / "Radiohead - OK Computer (1997)").is_dir()
    assert w.flow.list_pending().flags == ()


async def test_dismissing_with_delete_files_removes_the_staged_folder(tmp_path: Path):
    w = world(tmp_path)
    flag_id = await weak_match(w)

    [(_, result)] = await w.flow.manage_pending("dismiss", ids=[flag_id], delete_files=True)

    assert isinstance(result, Dismissed)
    folder = w.staging / "Radiohead - OK Computer (1997)"
    assert result.deleted == folder
    assert not folder.exists()


async def test_dismissing_with_delete_files_revalidates_staging_parent_when_folder_looks_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    folder = w.staging / "Radiohead - OK Computer (1997)"
    assert folder.is_dir()

    real_is_dir = Path.is_dir
    real_listdir = os.listdir
    revalidated = False

    def stale_is_dir(self: Path) -> bool:
        if self == folder and not revalidated:
            return False
        return real_is_dir(self)

    def revalidating_listdir(path: str | os.PathLike[str] = ".") -> list[str]:
        nonlocal revalidated
        if Path(path) == folder.parent:
            revalidated = True
        return real_listdir(path)

    monkeypatch.setattr(Path, "is_dir", stale_is_dir)
    monkeypatch.setattr(os, "listdir", revalidating_listdir)

    [(_, result)] = await w.flow.manage_pending("dismiss", ids=[flag_id], delete_files=True)

    assert revalidated
    assert result == Dismissed(flag_id, deleted=folder)
    assert not folder.exists()
    assert w.flow.list_pending().flags == ()


async def test_dismissing_with_delete_files_keeps_flag_when_staging_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    folder = w.staging / "Radiohead - OK Computer (1997)"
    assert folder.is_dir()

    def busy_rmtree(path: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy", str(path))

    monkeypatch.setattr(shutil, "rmtree", busy_rmtree)

    [(_, outcome)] = await w.flow.manage_pending("dismiss", ids=[flag_id], delete_files=True)

    assert outcome == Dismissed(flag_id, deleted=None, leftover=folder)
    assert w.flow.list_pending().flags == ()
    assert folder.is_dir()


async def test_retrying_weak_match_revalidates_staging_parent_when_folder_looks_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    w.filer.match()
    folder = w.staging / "Radiohead - OK Computer (1997)"
    assert folder.is_dir()

    real_is_dir = Path.is_dir
    real_listdir = os.listdir
    revalidated = False

    def stale_is_dir(self: Path) -> bool:
        if self == folder and not revalidated:
            return False
        return real_is_dir(self)

    def revalidating_listdir(path: str | os.PathLike[str] = ".") -> list[str]:
        nonlocal revalidated
        if Path(path) == folder.parent:
            revalidated = True
        return real_listdir(path)

    monkeypatch.setattr(Path, "is_dir", stale_is_dir)
    monkeypatch.setattr(os, "listdir", revalidating_listdir)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert revalidated
    assert isinstance(result, FiledItem)
    assert w.flow.list_pending().flags == ()


async def test_filing_another_copy_of_a_release_keeps_the_flag_on_its_other_staged_folder(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    w.filer.match()

    await weak_match_free_download(w)

    [flag] = w.flow.list_pending().flags
    assert flag.id == flag_id
    assert flag.staging_subfolder == "Radiohead - OK Computer (1997)"


async def test_retrying_a_weak_match_whose_undo_left_files_reports_them_and_drops_the_flag(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag_id = await weak_match(w)
    stuck = w.filer.ready / "Radiohead - OK Computer (1997)" / "01 Airbag.flac"
    w.filer.fail("beets could not file the Release: disk full", leftovers=(stuck,))

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(result, FilingFailedItem)
    assert result.leftovers == (stuck,)
    assert "disk full" in result.reason
    assert w.flow.list_pending().flags == (), "not tried again: it would collide"
    assert (w.staging / "Radiohead - OK Computer (1997)").is_dir()


async def weak_match_free_download(w: World) -> None:
    # Another copy while the first is held: past the duplicate check.
    [choice] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=True)
    assert isinstance(choice, NeedsChoice)
    await w.flow.choose(choice.choices[0].choice_id)
    w.slskd.complete(list(w.slskd.queued)[-1])
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"


# --- filing-failed ---------------------------------------------------------------------


async def filing_failed(w: World) -> str:
    """A Download of OK Computer that failed to file three times in a row; returns the Flag's
    ID."""
    dl = await settled(w)
    w.filer.fail("beets could not file the Release: Library is read-only")
    for _ in range(2):
        [report] = await w.flow.check_downloads(download_ids=[dl])
        assert report.state == "filing_failed"
    [report] = await w.flow.check_downloads(download_ids=[dl])
    assert (report.state, report.flag) == ("flagged", "filing-failed")
    assert report.flag_id is not None
    return report.flag_id


async def test_a_download_that_fails_to_file_three_times_is_no_longer_retried(tmp_path: Path):
    w = world(tmp_path)

    flag_id = await filing_failed(w)

    assert len(w.filer.calls) == 3
    assert await w.flow.check_downloads() == []
    assert len(w.filer.calls) == 3
    [flag] = w.flow.list_pending(kind="filing-failed").flags
    assert flag.id == flag_id
    assert flag.blocking
    assert flag.staging_subfolder == "Radiohead - OK Computer (1997)"
    assert flag.release is not None and flag.release.id == US
    assert "read-only" in flag.reason
    assert (w.staging / "Radiohead - OK Computer (1997)").is_dir()


async def test_retrying_a_filing_failed_flag_files_the_staged_folder(tmp_path: Path):
    w = world(tmp_path)
    flag_id = await filing_failed(w)
    w.filer.fail("")

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(result, FiledItem)
    assert result.library_paths
    assert w.filer.calls[-1].folder == w.staging / "Radiohead - OK Computer (1997)"
    assert w.filer.calls[-1].release.id == US
    assert w.flow.list_pending().flags == ()


async def test_a_filing_failed_retry_that_fails_again_stays_flagged(tmp_path: Path):
    w = world(tmp_path)
    flag_id = await filing_failed(w)
    w.filer.fail("beets could not file the Release: disk full")

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(result, Flagged)
    assert (result.flag, result.flag_id) == ("filing-failed", flag_id)
    assert "disk full" in result.reason
    assert len(w.filer.calls) == 4, "a retry is one attempt, made now"
    [flag] = w.flow.list_pending().flags
    assert "disk full" in flag.reason
    assert flag.attempts == 1


async def test_a_download_cancelled_while_its_last_filing_fails_raises_no_flag(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    w.filer.fail("beets could not file the Release: Library is read-only")
    for _ in range(2):
        await w.flow.check_downloads(download_ids=[dl])
    w.filer.hold = anyio.Event()
    reports: list[DownloadReport] = []

    async def check() -> None:
        reports.extend(await w.flow.check_downloads(download_ids=[dl]))

    async with anyio.create_task_group() as tg:
        tg.start_soon(check)
        await anyio.wait_all_tasks_blocked()
        w.services.store.delete_download(dl)  # cancelled meanwhile
        w.filer.hold.set()

    [report] = reports
    assert report.state == "filing_failed"
    assert report.flag is None
    assert w.flow.list_pending().flags == ()


# --- missing-release -------------------------------------------------------------------


async def test_a_missing_release_is_saved_as_a_flag_with_its_request(tmp_path: Path):
    w = world(tmp_path)

    result = await missing(w)

    [flag] = w.flow.list_pending().flags
    assert flag.id == result.flag_id
    assert flag.kind == "missing-release"
    assert flag.request is not None
    assert (flag.request.artist, flag.request.release) == ("Nobody", "Nothing")


async def test_the_same_missing_request_again_updates_its_flag(tmp_path: Path):
    w = world(tmp_path)
    first = await missing(w)

    again = await missing(w)

    assert again.flag_id == first.flag_id
    assert len(w.flow.list_pending().flags) == 1


async def test_a_missing_release_found_on_retry_clears_the_flag(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)
    w.mb.add_group(ok_computer())
    share_flac(w, "u")

    [(_, result)] = await w.flow.manage_pending(
        "retry", ids=[flagged.flag_id], mbid=f"https://musicbrainz.org/release/{US}"
    )

    assert isinstance(result, NeedsChoice)
    assert w.flow.list_pending().flags == ()


async def test_the_missing_release_override_downloads_unchecked_and_holds_it(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)
    w.slskd.share("u", folder_of(("Song", 200), ("Other", 180), folder="@@u\\Nobody\\Nothing"))

    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])

    assert isinstance(offered, NeedsOverrideChoice)
    [choice] = offered.choices
    assert choice.candidate.folder == "@@u\\Nobody\\Nothing"
    queued = await w.flow.choose(choice.choice_id)
    assert isinstance(queued, Queued)
    w.slskd.complete(list(w.slskd.queued)[-1])

    [report] = await w.flow.check_downloads()

    assert (report.state, report.flag, report.flag_id) == (
        "flagged",
        "missing-release",
        flagged.flag_id,
    )
    assert w.filer.calls == [], "no MusicBrainz Release to file it by"
    [flag] = w.flow.list_pending().flags
    assert flag.subject == flag.staging_subfolder == queued.download.staging_subfolder
    assert (w.staging / queued.download.staging_subfolder).is_dir()
    assert await w.flow.check_downloads() == []

    w.mb.add(ok_computer())
    [(_, filed)] = await w.flow.manage_pending("retry", ids=[flag.id], mbid=US)

    assert isinstance(filed, FiledItem)
    assert w.filer.calls[-1].folder == w.staging / queued.download.staging_subfolder
    assert w.flow.list_pending().flags == ()


async def test_an_override_nobody_shares_is_unavailable_and_keeps_the_flag(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)

    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])

    assert isinstance(offered, OverrideUnavailableItem)
    assert offered.status == "unavailable"
    assert offered.flag_id == flagged.flag_id, "download_override can search again later"
    assert offered.searched == ("Nobody Nothing",)
    pending = w.flow.list_pending()
    assert [f.id for f in pending.flags] == [flagged.flag_id]
    assert pending.unavailables == (), "no MusicBrainz Release to save an Unavailable by"


LONG = RequestItem(
    artist="Edward Christopher Wren",
    release="Conversations with the Northern Lights Symphony Orchestra",
)
LONG_FULL = "Edward Christopher Wren Conversations with the Northern Lights Symphony Orchestra"
LONG_SHORT = "Wren Conversations Northern Lights"


async def long_missing(w: World) -> Flagged:
    w.mb.releases.clear()
    [result] = await w.flow.request([LONG])
    assert isinstance(result, Flagged)
    w.slskd.searches.clear()
    return result


async def test_the_override_tries_the_short_text_when_the_full_one_finds_nothing(tmp_path: Path):
    w = world(tmp_path)
    flagged = await long_missing(w)
    w.slskd.share(
        "u",
        folder_of(("Wren Conversations Northern Lights", 200), folder="@@u\\Wren\\Blue"),
    )

    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])

    assert isinstance(offered, NeedsOverrideChoice)
    assert [c.candidate.folder for c in offered.choices] == ["@@u\\Wren\\Blue"]
    assert w.slskd.searches == [LONG_FULL, LONG_SHORT]


async def test_the_override_stops_at_the_first_text_that_finds_folders(tmp_path: Path):
    w = world(tmp_path)
    flagged = await long_missing(w)
    w.slskd.share(
        "u",
        folder_of((LONG_FULL, 200), folder="@@u\\Edward Christopher Wren\\Complete"),
    )

    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])

    assert isinstance(offered, NeedsOverrideChoice)
    assert w.slskd.searches == [LONG_FULL]


async def test_an_override_unavailable_for_a_long_request_records_every_text_tried(
    tmp_path: Path,
):
    w = world(tmp_path)
    flagged = await long_missing(w)

    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])

    assert isinstance(offered, OverrideUnavailableItem)
    assert offered.searched == (LONG_FULL, LONG_SHORT)
    assert w.slskd.searches == [LONG_FULL, LONG_SHORT]


async def test_download_override_rejects_bad_arguments(tmp_path: Path):
    w = world(tmp_path)
    weak_id = await weak_match(w)
    flagged = await missing(w)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override")
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", ids=[])
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", ids=[flagged.flag_id, weak_id])
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", kind="missing-release")
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", every=True)
    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", ids=[weak_id])
    with pytest.raises(NotFound):
        await w.flow.manage_pending("download_override", ids=["fl-missing"])


async def test_download_override_rejects_already_staged_missing_release(tmp_path: Path):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_pending("download_override", ids=[flag.id])


async def staged_override(
    w: World, item: RequestItem, folder: str, *files: tuple[str, int]
) -> Flag:
    """`item` is missing from MusicBrainz; its override download is held in Staging. Returns
    the missing-release Flag on the staged folder."""
    w.mb.releases.clear()
    [flagged] = await w.flow.request([item])
    assert isinstance(flagged, Flagged)
    w.slskd.share("u", folder_of(*files, folder=folder))
    [(_, offered)] = await w.flow.manage_pending("download_override", ids=[flagged.flag_id])
    assert isinstance(offered, NeedsOverrideChoice)
    queued = await w.flow.choose(offered.choices[0].choice_id)
    assert isinstance(queued, Queued)
    w.slskd.complete(list(w.slskd.queued)[-1])
    [report] = await w.flow.check_downloads()
    assert (report.state, report.flag) == ("flagged", "missing-release")
    [flag] = w.flow.list_pending().flags
    return flag


async def test_a_staged_missing_release_retried_without_mbid_resolves_again_and_files(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)
    w.mb.add_group(ok_computer())

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(result, FiledItem)
    assert w.filer.calls[-1].release.id == US
    assert w.filer.calls[-1].folder == w.staging / (flag.staging_subfolder or "")
    assert w.flow.list_pending().flags == ()


async def test_a_staged_missing_release_files_under_the_genre_decided_once_resolved(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)
    w.mb.add_group(ok_computer())

    await w.flow.manage_pending("retry", ids=[flag.id])

    assert w.filer.calls[-1].genres == ("alternative rock", "art rock", "electronic")


async def test_a_staged_missing_release_filed_with_thin_genres_raises_the_thin_genre_flag(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)
    w.mb.add_group(replace(ok_computer(), release_group_genres=(Genre("art rock", 1),)))

    [(_, filed)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(filed, FiledItem)
    assert filed.thin_genre is not None, "shown in the filing report"
    [thin] = w.flow.list_pending(kind="thin-genre").flags
    assert filed.thin_genre.flag_id == thin.id
    assert thin.library_paths == tuple(str(p) for p in filed.library_paths)


async def test_a_staged_missing_release_still_missing_on_retry_stays_flagged(tmp_path: Path):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(result, Flagged)
    assert (result.flag, result.flag_id) == ("missing-release", flag.id)
    assert w.filer.calls == []
    [still] = w.flow.list_pending().flags
    assert still.staging_subfolder == flag.staging_subfolder
    assert still.attempts == 1


async def test_a_staged_retry_with_several_groups_lists_each_mbid_and_keeps_the_flag(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag = await staged_override(w, OK_COMPUTER, ALBUM_FOLDER, *TRACKS)
    w.mb.add_group(
        replace(ok_computer(), id="11111111-1111-1111-1111-111111111111", release_group_id="rg-a")
    )
    w.mb.add_group(
        replace(ok_computer(), id="22222222-2222-2222-2222-222222222222", release_group_id="rg-b")
    )

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag.id])

    assert isinstance(result, Flagged)
    assert "rg-a" in result.reason and "rg-b" in result.reason
    assert "OK Computer" in result.reason
    [still] = w.flow.list_pending().flags
    assert still.id == flag.id


async def test_a_missing_release_retry_on_a_musicbrainz_503_shows_the_hint(tmp_path: Path):
    w = world(tmp_path)
    flagged = await missing(w)
    w.mb.search_error = ServiceUnavailable("musicbrainz", "rate limited", status_code=503)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flagged.flag_id])

    assert isinstance(result, ItemError)
    assert "musicbrainz.org" in result.message
    assert "alongside track" not in result.message


async def test_a_missing_track_retry_on_a_musicbrainz_503_shows_the_track_hint(tmp_path: Path):
    w = world(tmp_path)
    w.mb.releases.clear()
    [flagged] = await w.flow.request([RequestItem(artist="Radiohead", track="Paranoid Android")])
    assert isinstance(flagged, Flagged)
    w.mb.search_error = ServiceUnavailable("musicbrainz", "rate limited", status_code=503)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flagged.flag_id])

    assert isinstance(result, ItemError)
    assert "alongside track" in result.message


async def test_a_retry_whose_release_id_lookup_fails_keeps_the_flag_without_the_free_text_503_hint(
    tmp_path: Path,
):
    w = world(tmp_path)
    w.mb.add_group(ok_computer(), ok_computer(JP))
    share_flac(w, "u")
    [choice] = await w.flow.request([OK_COMPUTER])
    assert isinstance(choice, NeedsChoice)
    await w.flow.choose(choice.choices[0].choice_id)
    w.slskd.complete(list(w.slskd.queued)[-1])
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
    [report] = await w.flow.check_downloads()
    assert report.flag_id is not None
    # Filing looks the staged folder's embedded Release ID up: no free-text search runs.
    w.filer.staged(w.staging / "Radiohead - OK Computer (1997)", embedded_release_id=JP)
    w.mb.lookup_error = ServiceUnavailable("musicbrainz", "rate limited", status_code=503)

    [(_, result)] = await w.flow.manage_pending("retry", ids=[report.flag_id])

    assert isinstance(result, Flagged)
    assert (result.flag, result.flag_id) == ("weak-match", report.flag_id)
    assert "rate limited" in result.reason
    assert "musicbrainz.org" not in result.hint, "that hint is for a free-text search"
    assert w.flow.list_pending(kind="weak-match").flags[0].reason == result.reason


async def test_a_staged_missing_single_track_files_only_that_track(tmp_path: Path):
    w = world(tmp_path)
    flag = await staged_override(
        w,
        RequestItem(artist="Radiohead", track="Paranoid Android"),
        "@@u\\Radiohead\\Paranoid Android",
        TRACKS[1],
    )
    w.mb.add(ok_computer())

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag.id], mbid=US)

    assert isinstance(result, FiledItem)
    track = w.filer.calls[-1].track
    assert track is not None and track.title == "Paranoid Android"


async def test_a_staged_missing_single_track_retried_by_mbid_accepts_a_partial_title(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag = await staged_override(
        w,
        RequestItem(artist="Radiohead", track="Paranoid"),
        "@@u\\Radiohead\\Paranoid Android",
        TRACKS[1],
    )
    w.mb.add(ok_computer())

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flag.id], mbid=US)

    assert isinstance(result, FiledItem)
    track = w.filer.calls[-1].track
    assert track is not None and track.title == "Paranoid Android"


async def test_a_missing_single_track_retried_by_mbid_keeps_the_track_and_its_genres(
    tmp_path: Path,
):
    w = world(tmp_path)
    w.mb.releases.clear()
    [flagged] = await w.flow.request(
        [RequestItem(artist="Radiohead", track="Paranoid Android", genres=("shoegaze",))]
    )
    assert isinstance(flagged, Flagged)
    w.mb.add(replace(ok_computer(), release_group_genres=()))
    share_flac(w, "u")

    [(_, result)] = await w.flow.manage_pending("retry", ids=[flagged.flag_id], mbid=US)

    assert isinstance(result, NeedsChoice)
    assert result.track is not None and result.track.title == "Paranoid Android"
    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    assert len(w.slskd.queued[queued.download.batch_id].files) == 1
    w.slskd.complete(queued.download.batch_id)
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"
    assert w.filer.calls[-1].genres == ("shoegaze",)


# --- list_pending and targets --------------------------------------------------------------


async def test_list_pending_filters_by_kind_and_text_and_counts_every_kind(tmp_path: Path):
    w = world(tmp_path)
    await unavailable(w)
    await missing(w)

    by_kind = w.flow.list_pending(kind="unavailable")
    by_text = w.flow.list_pending(text="nobody")

    assert (len(by_kind.flags), len(by_kind.unavailables)) == (0, 1)
    assert (len(by_text.flags), len(by_text.unavailables)) == (1, 0)
    assert by_kind.counts == {
        "missing-release": 1,
        "weak-match": 0,
        "filing-failed": 0,
        "thin-genre": 0,
        "unavailable": 1,
        "genre-override": 0,
    }


async def test_list_pending_older_than_lists_only_older_entries(tmp_path: Path):
    w = world(tmp_path)
    await unavailable(w)
    w.clock.advance(7200)
    await missing(w)

    older = w.flow.list_pending(older_than=w.clock.now() - timedelta(hours=1))

    assert (len(older.flags), len(older.unavailables)) == (0, 1)


async def test_an_unknown_pending_id_is_not_found(tmp_path: Path):
    w = world(tmp_path)

    with pytest.raises(NotFound):
        await w.flow.manage_pending("dismiss", ids=["fl-nope"])
