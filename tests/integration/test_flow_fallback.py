"""Failed Downloads, steps 2 and 3 (fallback to a new Candidate, then Unavailable), stalled
Downloads, and manage_download. See docs/spec/downloads.md."""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path

import anyio
import pytest

from slskd_mcp.domain import TransferPhase
from slskd_mcp.errors import InvalidArguments, NotFound
from slskd_mcp.flow import (
    Cancelled,
    ChoiceExpired,
    DownloadReport,
    Flagged,
    NeedsChoice,
    NeedsOverrideChoice,
    Queued,
    RequestItem,
    UnavailableItem,
)
from tests.fakes.releases import US
from tests.fakes.slskd import folder_of
from tests.integration.test_flow import World, request_choice, share_flac, world

pytestmark = pytest.mark.anyio

PARANOID = "02 - Paranoid Android.flac"
FOLDER = "Radiohead - OK Computer (1997)"


async def queued_from(w: World, user: str) -> str:
    """Queue the Candidate of `user` from a fresh request; return the Download's ID."""
    choice = await request_choice(w)
    [pick] = [c for c in choice.choices if c.candidate.username == user]
    result = await w.flow.choose(pick.choice_id)
    assert isinstance(result, Queued)
    return result.download.id


def fail_latest(w: World, phase: TransferPhase = TransferPhase.REJECTED) -> None:
    """The latest batch settles with Paranoid Android failed, unretryable by default."""
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    w.slskd.fail(batch, PARANOID, phase, "File not shared.")


async def awaiting(w: World) -> DownloadReport:
    [report] = await w.flow.check_downloads()
    assert report.state == "awaiting_fallback", report
    assert report.fallback is not None
    return report


def uploaders(choice: NeedsChoice) -> list[str]:
    return [c.candidate.username for c in choice.choices]


# --- Fallback, confirm-first ---------------------------------------------------------


async def test_a_failed_uploader_is_left_out_of_the_fallback_shortlist(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    dl = await queued_from(w, "first")
    fail_latest(w)

    report = await awaiting(w)

    assert report.download.id == dl
    assert report.fallback is not None
    assert report.fallback.kind == "fallback"
    assert uploaders(report.fallback) == ["second"]
    assert [f.filename for f in report.failures] == [PARANOID]
    assert report.actions == ("cancel",)


async def test_a_download_awaiting_its_fallback_offers_the_same_shortlist_again(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await queued_from(w, "first")
    fail_latest(w)
    first = await awaiting(w)
    searches = len(w.slskd.searches)

    again = await awaiting(w)

    assert again.fallback == first.fallback
    assert len(w.slskd.searches) == searches, "not searched again"


async def test_once_the_fallback_choices_expire_the_next_check_searches_again(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await queued_from(w, "first")
    fail_latest(w)
    first = await awaiting(w)
    w.clock.advance(31 * 60)

    again = await awaiting(w)

    assert again.fallback is not None and first.fallback is not None
    assert again.fallback.choices[0].choice_id != first.fallback.choices[0].choice_id
    assert uploaders(again.fallback) == ["second"]


async def test_a_fallback_is_followed_after_a_restart(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await queued_from(w, "first")
    fail_latest(w)
    await awaiting(w)

    w.restart()
    report = await awaiting(w)

    assert report.fallback is not None
    assert uploaders(report.fallback) == ["second"]


async def test_choosing_a_fallback_queues_a_new_download_and_drops_the_failed_one(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    failed = await queued_from(w, "first")
    fail_latest(w)
    report = await awaiting(w)
    assert report.fallback is not None
    assert (w.staging / FOLDER).is_dir()

    result = await w.flow.choose(report.fallback.choices[0].choice_id)

    assert isinstance(result, Queued)
    assert result.download.id != failed
    assert result.download.candidate.username == "second"
    assert result.download.attempts == 2
    assert not (w.staging / FOLDER).exists(), "the failed Download's folder is deleted"
    [followed] = await w.flow.check_downloads()
    assert followed.download.id == result.download.id
    assert followed.state == "in_progress"


async def test_a_failed_uploader_is_never_offered_again_for_the_same_release(tmp_path: Path):
    w = world(tmp_path)
    for i, user in enumerate(["first", "second", "third"]):
        share_flac(w, user, queue=i)
    await queued_from(w, "first")
    fail_latest(w)
    report = await awaiting(w)
    assert report.fallback is not None
    await w.flow.choose(report.fallback.choices[0].choice_id)
    fail_latest(w)

    report = await awaiting(w)

    assert report.fallback is not None
    assert uploaders(report.fallback) == ["third"]


async def test_the_third_failed_candidate_makes_the_release_unavailable(tmp_path: Path):
    w = world(tmp_path)
    for i, user in enumerate(["first", "second", "third", "fourth"]):
        share_flac(w, user, queue=i)
    await queued_from(w, "first")
    for _ in range(2):
        fail_latest(w)
        report = await awaiting(w)
        assert report.fallback is not None
        await w.flow.choose(report.fallback.choices[0].choice_id)
    fail_latest(w)
    searches = len(w.slskd.searches)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert report.unavailable is not None
    [entry] = w.flow.list_pending().unavailables
    assert entry.id == report.unavailable.unavailable_id
    assert entry.attempts == 3
    assert len(w.slskd.searches) == searches, "max_fallbacks reached: not searched again"
    assert await w.flow.check_downloads() == [], "reported once"
    assert list(w.staging.iterdir()) == []


async def test_a_fallback_that_finds_nothing_makes_the_release_unavailable(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    await queued_from(w, "first")
    fail_latest(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    [entry] = w.flow.list_pending().unavailables
    assert entry.attempts == 1
    assert await w.flow.check_downloads() == []
    assert not (w.staging / FOLDER).exists()


async def test_with_max_fallbacks_zero_a_failure_is_unavailable_at_once(tmp_path: Path):
    w = world(tmp_path, max_fallbacks=0)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await queued_from(w, "first")
    fail_latest(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"


async def test_a_fallback_chosen_after_its_download_was_cancelled_has_expired(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    dl = await queued_from(w, "first")
    fail_latest(w)
    report = await awaiting(w)
    assert report.fallback is not None
    choice_id = report.fallback.choices[0].choice_id

    await w.flow.manage_download(dl, "cancel")
    result = await w.flow.choose(choice_id)

    assert isinstance(result, ChoiceExpired)
    assert len(w.slskd.queued) == 1


async def test_overlapping_checks_fall_back_once(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await queued_from(w, "first")
    fail_latest(w)
    searches = len(w.slskd.searches)
    reports: list[DownloadReport] = []

    async def check() -> None:
        reports.extend(await w.flow.check_downloads())

    async with anyio.create_task_group() as tg:
        tg.start_soon(check)
        tg.start_soon(check)

    assert [r.state for r in reports] == ["awaiting_fallback", "awaiting_fallback"]
    assert reports[0].fallback == reports[1].fallback
    assert len(w.slskd.searches) == searches + 1


async def test_a_chosen_uploader_gone_offline_offers_the_others(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    choice = await request_choice(w)
    w.slskd.go_offline("first")

    result = await w.flow.choose(choice.choices[0].choice_id)

    assert isinstance(result, NeedsChoice)
    assert result.kind == "fallback"
    assert uploaders(result) == ["second"]


async def test_a_failed_override_download_gets_no_fallback(tmp_path: Path):
    w = world(tmp_path)
    w.mb.releases.clear()
    [flagged] = await w.flow.request([RequestItem(artist="Nobody", release="Nothing")])
    assert isinstance(flagged, Flagged) and flagged.override_choice_id is not None
    w.slskd.share("u", folder_of(("Song", 200), folder="@@u\\Nobody\\Nothing"))
    w.slskd.share("v", folder_of(("Song", 200), folder="@@v\\Nobody\\Nothing"))
    offered = await w.flow.choose(flagged.override_choice_id)
    assert isinstance(offered, NeedsOverrideChoice)
    await w.flow.choose(offered.choices[0].choice_id)
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    w.slskd.fail(batch, "01 - Song.flac", TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert report.actions == ("cancel",)
    assert len(w.slskd.queued) == 1


# --- Fallback under auto_download ----------------------------------------------------


async def test_under_auto_download_a_failure_queues_the_top_other_candidate(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    share_flac(w, "third", queue=5)
    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    fail_latest(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "in_progress"
    assert report.replaces == queued.download.id
    assert report.download.candidate.username == "second"
    assert report.download.attempts == 2
    assert w.slskd.queued[report.download.batch_id].username == "second"
    assert not (w.staging / queued.download.staging_subfolder).exists()


async def test_under_auto_download_an_offline_top_candidate_queues_the_next(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    original = w.slskd.queue_batch

    async def first_goes_offline(username: str, *args: object, **kwargs: object):
        if username == "first":
            w.slskd.go_offline("first")
        return await original(username, *args, **kwargs)  # type: ignore[arg-type]

    w.slskd.queue_batch = first_goes_offline  # type: ignore[method-assign]

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert result.download.candidate.username == "second"


async def test_wait_seconds_follows_a_fallback_queued_under_auto_download(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    await w.flow.request([RequestItem(mbid=US)])
    fail_latest(w)
    w.slskd.complete_at("batch-2", w.clock.monotonic() + 6)

    [report] = await w.flow.check_downloads(wait_seconds=30)

    assert report.state == "filed", report


# --- Stalled -------------------------------------------------------------------------


async def test_a_download_still_queued_after_queue_stall_after_is_stalled(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    await queued_from(w, "first")
    w.clock.advance(6 * 3600 - 1)
    [before] = await w.flow.check_downloads()
    w.clock.advance(1)

    [report] = await w.flow.check_downloads()

    assert before.state == "in_progress"
    assert report.state == "stalled"
    assert report.stall is not None
    assert report.stall.threshold == "queue_stall_after"
    assert report.stall.seconds == 6 * 3600
    assert report.actions == ("wait", "cancel", "switch")


async def test_a_started_download_with_no_bytes_moving_for_stall_after_is_stalled(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "first")
    await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.progress(batch, PARANOID, TransferPhase.IN_PROGRESS, 1_000_000, 1000)
    await w.flow.check_downloads()
    w.clock.advance(31 * 60)
    w.slskd.progress(batch, PARANOID, TransferPhase.IN_PROGRESS, 2_000_000, 1000)
    [moving] = await w.flow.check_downloads()
    w.clock.advance(30 * 60)

    [report] = await w.flow.check_downloads()

    assert moving.state == "in_progress", "bytes moved: the clock starts again"
    assert report.state == "stalled"
    assert report.stall is not None
    assert report.stall.threshold == "stall_after"


async def test_stalled_is_reported_under_auto_download_and_nothing_happens(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    w.clock.advance(7 * 3600)

    [report] = await w.flow.check_downloads()
    [again] = await w.flow.check_downloads()

    assert report.state == again.state == "stalled"
    assert report.download.id == queued.download.id
    assert len(w.slskd.queued) == 1, "no fallback queued"
    assert w.slskd.cancelled == [], "nothing cancelled"


# --- manage_download -----------------------------------------------------------------


async def test_cancel_cancels_the_transfers_and_deletes_the_folder_and_record(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    w.slskd.progress(batch, PARANOID, TransferPhase.IN_PROGRESS, 1_000_000, 1000)
    assert (w.staging / FOLDER).is_dir()

    result = await w.flow.manage_download(dl, "cancel")

    assert result == Cancelled(dl, w.staging / FOLDER)
    assert w.slskd.cancelled == [("first", f"{batch}/1")], "only the unfinished transfer"
    assert not (w.staging / FOLDER).exists()
    assert await w.flow.check_downloads() == []


async def test_cancel_revalidates_staging_parent_when_folder_looks_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / FOLDER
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

    result = await w.flow.manage_download(dl, "cancel")

    assert revalidated
    assert result == Cancelled(dl, folder)
    assert not folder.exists()
    assert await w.flow.check_downloads() == []


async def test_cancel_keeps_download_record_when_staging_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / FOLDER
    assert folder.is_dir()

    def busy_rmtree(path: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy", str(path))

    monkeypatch.setattr(shutil, "rmtree", busy_rmtree)

    with pytest.raises(OSError, match="Device or resource busy"):
        await w.flow.manage_download(dl, "cancel")

    assert w.services.store.download(dl) is not None
    assert folder.is_dir()


async def test_cancel_handles_staging_folder_disappearing_before_rmtree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / FOLDER
    assert folder.is_dir()

    real_is_dir = Path.is_dir
    removed_concurrently = False

    def vanishing_is_dir(self: Path) -> bool:
        nonlocal removed_concurrently
        if self == folder and not removed_concurrently:
            removed_concurrently = True
            shutil.rmtree(folder)
            return True
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", vanishing_is_dir)

    result = await w.flow.manage_download(dl, "cancel")

    assert result == Cancelled(dl, None)
    assert w.services.store.download(dl) is None


async def test_cancel_finishes_removal_when_child_file_vanishes_mid_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / FOLDER
    assert len(list(folder.iterdir())) == 3

    real_unlink = os.unlink
    vanished = False

    def racing_unlink(path: str | os.PathLike[str], *, dir_fd: int | None = None) -> None:
        nonlocal vanished
        if not vanished and Path(path).name.endswith(".flac"):
            vanished = True
            real_unlink(path, dir_fd=dir_fd)
        real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", racing_unlink)

    result = await w.flow.manage_download(dl, "cancel")

    assert vanished
    assert result == Cancelled(dl, folder)
    assert not folder.exists()
    assert w.services.store.download(dl) is None


async def test_fallback_queue_leaves_no_split_brain_when_old_staging_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    offer = await w.flow.manage_download(dl, "switch")
    assert isinstance(offer, NeedsChoice)
    assert (w.staging / FOLDER).is_dir()

    def busy_rmtree(path: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy", str(path))

    monkeypatch.setattr(shutil, "rmtree", busy_rmtree)

    with pytest.raises(OSError, match="Device or resource busy"):
        await w.flow.choose(offer.choices[0].choice_id)

    assert [d.id for d in w.services.store.downloads()] == [dl]
    assert (w.staging / FOLDER).is_dir()
    assert any(user == "second" for user, _ in w.slskd.cancelled)


async def test_marking_unavailable_leaves_no_split_brain_when_staging_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    fail_latest(w)
    assert (w.staging / FOLDER).is_dir()

    def busy_rmtree(path: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy", str(path))

    monkeypatch.setattr(shutil, "rmtree", busy_rmtree)

    with pytest.raises(OSError, match="Device or resource busy"):
        await w.flow.check_downloads()

    assert [d.id for d in w.services.store.downloads()] == [dl]
    assert w.flow.list_pending().unavailables == ()
    assert (w.staging / FOLDER).is_dir()


async def test_switch_cancels_and_offers_a_fallback_shortlist(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    dl = await queued_from(w, "first")
    batch = list(w.slskd.queued)[-1]

    result = await w.flow.manage_download(dl, "switch")

    assert isinstance(result, NeedsChoice)
    assert result.kind == "fallback"
    assert uploaders(result) == ["second"]
    assert len(w.slskd.cancelled) == 3
    assert {phase for t in w.slskd.transfers[batch] for phase in [t.phase]} == {
        TransferPhase.CANCELLED
    }
    report = await awaiting(w)
    assert report.fallback == result
    queued = await w.flow.choose(result.choices[0].choice_id)
    assert isinstance(queued, Queued)
    assert queued.download.attempts == 2
    assert [r.download.id for r in await w.flow.check_downloads()] == [queued.download.id]


async def test_switch_with_nobody_else_sharing_is_unavailable(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl = await queued_from(w, "first")

    result = await w.flow.manage_download(dl, "switch")

    assert isinstance(result, UnavailableItem)
    assert await w.flow.check_downloads() == []


async def test_an_override_download_cannot_be_switched(tmp_path: Path):
    w = world(tmp_path)
    w.mb.releases.clear()
    [flagged] = await w.flow.request([RequestItem(artist="Nobody", release="Nothing")])
    assert isinstance(flagged, Flagged) and flagged.override_choice_id is not None
    w.slskd.share("u", folder_of(("Song", 200), folder="@@u\\Nobody\\Nothing"))
    offered = await w.flow.choose(flagged.override_choice_id)
    assert isinstance(offered, NeedsOverrideChoice)
    queued = await w.flow.choose(offered.choices[0].choice_id)
    assert isinstance(queued, Queued)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_download(queued.download.id, "switch")


async def test_managing_an_unknown_download_is_not_found(tmp_path: Path):
    w = world(tmp_path)

    with pytest.raises(NotFound):
        await w.flow.manage_download("dl-nope", "cancel")
