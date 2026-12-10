"""A seeded Download, built straight into the Store, is followed like a queued one."""

from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.domain import Duplicate, TransferPhase
from slskd_mcp.errors import NotFound
from slskd_mcp.flow import Cancelled, Discarded, DownloadReport, NeedsChoice
from tests.fakes.flow_world import PARANOID, seeded_download, share_flac, world
from tests.fakes.pending import a_missing_release
from tests.fakes.releases import US

pytestmark = pytest.mark.anyio


async def test_a_seeded_download_in_progress_reports_percent_and_speed(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.progress(
        dl.batch_id, "02 - Paranoid Android.flac", TransferPhase.IN_PROGRESS, 15_000_000, 1_500_000
    )

    [report] = await w.flow.check_downloads()

    assert report.download.id == dl.id
    assert report.state == "in_progress"
    assert report.percent == 16.7
    assert report.speed == 1_500_000


async def test_a_seeded_download_that_completes_is_filed_and_no_longer_followed(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.percent == 100.0
    assert w.services.store.download(dl.id) is None


async def test_a_seeded_duplicate_download_is_reported_as_a_duplicate(tmp_path: Path):
    w = world(tmp_path)
    existing = Duplicate(
        kind="same-release",
        artist="Radiohead",
        title="OK Computer",
        release_id=US,
        same_release=True,
    )
    seeded_download(w, duplicate_of=(existing,))

    [report] = await w.flow.check_downloads()

    assert report.state == "duplicate"
    assert report.duplicates == (existing,)
    assert report.actions == ("discard", "file_anyway")


async def test_a_seeded_download_awaiting_a_fallback_is_offered_the_shortlist(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "second")
    seeded_download(w, awaiting_fallback=True)

    [report] = await w.flow.check_downloads()

    assert report.state == "awaiting_fallback"
    assert report.fallback is not None
    assert [c.candidate.username for c in report.fallback.choices] == ["second"]
    assert report.fallback.kind == "fallback"


async def test_a_seeded_missing_release_override_is_held_under_its_flag(tmp_path: Path):
    w = world(tmp_path)
    flag = w.services.store.raise_flag(a_missing_release())
    dl = seeded_download(w, missing_flag_id=flag.id)
    w.slskd.complete(dl.batch_id)

    [report] = await w.flow.check_downloads()

    assert (report.state, report.flag, report.flag_id) == ("flagged", "missing-release", flag.id)
    [held] = w.flow.list_pending().flags
    assert held.id == flag.id
    assert held.staging_subfolder == dl.staging_subfolder


async def test_a_seeded_retry_underway_is_reported_as_retrying(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w, retries=1)
    w.slskd.progress(
        dl.batch_id, "02 - Paranoid Android.flac", TransferPhase.IN_PROGRESS, 15_000_000, 1_500_000
    )

    [report] = await w.flow.check_downloads()

    assert report.state == "retrying"


async def test_a_seeded_download_that_stalls_is_reported_as_stalled(tmp_path: Path):
    w = world(tmp_path)
    seeded_download(w)

    w.clock.advance(7 * 3600)
    [report] = await w.flow.check_downloads()

    assert report.state == "stalled"
    assert report.stall is not None


async def test_a_seeded_download_with_a_retryable_failure_is_retried_from_the_same_candidate(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "u")
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)
    w.slskd.fail(dl.batch_id, PARANOID, TransferPhase.ERRORED, "Remote connection closed")

    [report] = await w.flow.check_downloads()

    assert report.state == "retrying"
    assert report.download.id == dl.id
    assert report.download.batch_id != dl.batch_id
    assert report.download.retries == 1


async def test_a_seeded_download_whose_retry_is_used_up_falls_back(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "second")
    dl = seeded_download(w, retries=1)
    w.slskd.complete(dl.batch_id)
    w.slskd.fail(dl.batch_id, PARANOID, TransferPhase.ERRORED, "Remote connection closed")

    [report] = await w.flow.check_downloads()

    assert report.state == "awaiting_fallback"
    assert report.fallback is not None
    assert [c.candidate.username for c in report.fallback.choices] == ["second"]


async def test_a_seeded_download_with_no_fallback_candidate_is_unavailable(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)
    w.slskd.fail(dl.batch_id, PARANOID, TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert w.services.store.download(dl.id) is None


async def test_a_seeded_download_falls_back_automatically_when_configured(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "second", queue=3)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)
    w.slskd.fail(dl.batch_id, PARANOID, TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "in_progress"
    assert report.replaces == dl.id
    assert report.download.candidate.username == "second"


async def test_a_seeded_download_whose_batch_slskd_lost_has_failed(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.transfers.pop(dl.batch_id)

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert report.actions == ("cancel",)
    assert report.failures[0].filename == "*"
    assert w.services.store.download(dl.id) is not None


async def test_a_seeded_download_with_a_file_slskd_never_moved_has_failed(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)
    w.slskd.succeed_unmoved(dl.batch_id, PARANOID, "Access to the path is denied.")

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert [f.filename for f in report.failures] == [PARANOID]
    assert w.services.store.download(dl.id) is not None


async def test_a_seeded_override_download_that_fails_has_failed(tmp_path: Path):
    w = world(tmp_path)
    flag = w.services.store.raise_flag(a_missing_release())
    dl = seeded_download(w, missing_flag_id=flag.id)
    w.slskd.complete(dl.batch_id)
    w.slskd.fail(dl.batch_id, PARANOID, TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert report.actions == ("cancel",)
    assert w.services.store.download(dl.id) is not None


async def test_a_seeded_download_can_be_cancelled(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)

    outcome = await w.flow.manage_download(dl.id, "cancel")

    assert isinstance(outcome, Cancelled)
    assert w.services.store.download(dl.id) is None


async def test_a_seeded_download_can_be_switched_to_a_fallback_offer(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "second")
    dl = seeded_download(w)

    outcome = await w.flow.manage_download(dl.id, "switch")

    assert isinstance(outcome, NeedsChoice)
    assert [c.candidate.username for c in outcome.choices] == ["second"]
    held = w.services.store.download(dl.id)
    assert held is not None and held.awaiting_fallback


async def test_a_seeded_duplicate_can_be_discarded(tmp_path: Path):
    w = world(tmp_path)
    existing = Duplicate(
        kind="same-release",
        artist="Radiohead",
        title="OK Computer",
        release_id=US,
        same_release=True,
    )
    dl = seeded_download(w, duplicate_of=(existing,))

    outcome = await w.flow.manage_download(dl.id, "discard")

    assert isinstance(outcome, Discarded)
    assert w.services.store.download(dl.id) is None


async def test_a_seeded_duplicate_can_be_filed_anyway(tmp_path: Path):
    w = world(tmp_path)
    existing = Duplicate(
        kind="same-release",
        artist="Radiohead",
        title="OK Computer",
        release_id=US,
        same_release=True,
    )
    dl = seeded_download(w, duplicate_of=(existing,))
    w.slskd.complete(dl.batch_id)

    outcome = await w.flow.manage_download(dl.id, "file_anyway")

    assert isinstance(outcome, DownloadReport)
    assert outcome.state == "filed"
    assert w.services.store.download(dl.id) is None


async def test_a_settled_download_can_be_read_again_by_id_for_24_hours(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)
    [filed] = await w.flow.check_downloads(download_ids=[dl.id])
    assert filed.state == "filed"

    [again] = await w.flow.check_downloads(download_ids=[dl.id])
    assert again.state == "filed"

    w.clock.advance(25 * 3600)
    with pytest.raises(NotFound):
        await w.flow.check_downloads(download_ids=[dl.id])


async def test_a_download_settled_by_poll_once_is_reported_once_on_the_next_check(tmp_path: Path):
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)

    await w.flow.poll_once()

    [reported] = await w.flow.check_downloads()
    assert reported.download.id == dl.id
    assert reported.state == "filed"

    assert await w.flow.check_downloads() == []

    [again] = await w.flow.check_downloads(download_ids=[dl.id])
    assert again.download.id == dl.id
    assert again.state == "filed"


async def test_a_settled_download_leaves_no_lock_entry(tmp_path: Path):
    # White-box by necessity: lock cleanup is the one lifecycle outcome no report shows.
    w = world(tmp_path)
    dl = seeded_download(w)
    w.slskd.complete(dl.batch_id)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert dl.id not in w.flow._tracker._download_locks


async def test_a_cancelled_download_leaves_no_lock_entry(tmp_path: Path):
    # White-box by necessity: lock cleanup is the one lifecycle outcome no report shows.
    w = world(tmp_path)
    dl = seeded_download(w)

    await w.flow.manage_download(dl.id, "cancel")

    assert dl.id not in w.flow._tracker._download_locks


async def test_a_seeded_download_one_filing_attempt_from_the_limit_is_held(tmp_path: Path):
    w = world(tmp_path)
    seeded_download(w, filing_attempts=2)
    w.slskd.complete("batch-seeded")
    w.filer.fail("beets could not file the Release: disk full")

    [report] = await w.flow.check_downloads()

    assert (report.state, report.flag) == ("flagged", "filing-failed")
    [flag] = w.flow.list_pending().flags
    assert flag.kind == "filing-failed"
    assert flag.subject == "Radiohead - OK Computer (1997)"
