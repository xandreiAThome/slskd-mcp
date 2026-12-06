"""In-process background poller, persisted auto_download, Candidate shortlist reuse,
one-time background reporting, and per-Download locking (issue #88)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from slskd_mcp.domain import TransferPhase
from slskd_mcp.errors import NotFound
from slskd_mcp.flow import Queued, RequestItem
from tests.fakes.releases import US
from tests.integration.test_flow import share_flac, world

pytestmark = pytest.mark.anyio

PARANOID = "02 - Paranoid Android.flac"


async def test_per_call_auto_download_persists_and_falls_back_automatically(tmp_path: Path):
    w = world(tmp_path, auto_download=False)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)], auto_download=True)
    assert isinstance(queued, Queued)
    assert queued.download.auto_download is True

    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    w.slskd.fail(batch, PARANOID, TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "in_progress"
    assert report.replaces == queued.download.id
    assert report.download.candidate.username == "second"
    assert report.download.auto_download is True


async def test_fallback_reuses_ranked_candidates_before_researching(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    share_flac(w, "third", queue=5)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    initial_searches = len(w.slskd.searches)
    assert initial_searches == 1

    # Fail first -> reuses "second" without a new Soulseek search.
    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")
    [r1] = await w.flow.check_downloads()
    assert r1.state == "in_progress"
    assert r1.download.candidate.username == "second"
    assert len(w.slskd.searches) == initial_searches

    # Fail second -> reuses "third" without a new Soulseek search.
    batch2 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch2)
    w.slskd.fail(batch2, PARANOID, TransferPhase.REJECTED, "File not shared.")
    [r2] = await w.flow.check_downloads()
    assert r2.state == "in_progress"
    assert r2.download.candidate.username == "third"
    assert len(w.slskd.searches) == initial_searches

    # Exhaustion with a 2-candidate pool is verified in the test below.


async def test_fallback_researches_when_cached_shortlist_is_exhausted(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    assert len(w.slskd.searches) == 1

    # Fail first -> reuses "second" without searching.
    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")
    [r1] = await w.flow.check_downloads()
    assert r1.download.candidate.username == "second"
    assert len(w.slskd.searches) == 1

    # A new uploader appears on Soulseek before "second" fails.
    share_flac(w, "latecomer", queue=1)
    batch2 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch2)
    w.slskd.fail(batch2, PARANOID, TransferPhase.REJECTED, "File not shared.")
    [r2] = await w.flow.check_downloads()
    assert r2.state == "in_progress"
    assert r2.download.candidate.username == "latecomer"
    assert len(w.slskd.searches) == 2


async def test_fallback_researches_when_cached_shortlist_is_stale(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    assert len(w.slskd.searches) == 1

    w.clock.advance(31 * 60)
    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")
    [r1] = await w.flow.check_downloads()
    assert r1.state == "in_progress"
    assert r1.download.candidate.username == "second"
    assert len(w.slskd.searches) == 2


async def test_poller_auto_falls_back_and_buffers_replaces_once(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    first_id = queued.download.id

    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")

    await w.flow.poll_once()

    # Next check_downloads reports the replacement once.
    [r1] = await w.flow.check_downloads()
    assert r1.state == "in_progress"
    assert r1.download.candidate.username == "second"
    assert r1.replaces == first_id

    # Subsequent check_downloads no longer repeats `replaces`.
    [r2] = await w.flow.check_downloads()
    assert r2.state == "in_progress"
    assert r2.replaces is None


async def test_targeted_check_downloads_preserves_buffered_replaces(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    first_id = queued.download.id

    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")

    [polled] = await w.flow.poll_once()
    replacement_id = polled.download.id
    assert replacement_id != first_id

    # Targeted check_downloads preserves buffered `replaces` and `failures` once.
    [r1] = await w.flow.check_downloads(download_ids=[replacement_id])
    assert r1.state == "in_progress"
    assert r1.download.id == replacement_id
    assert r1.replaces == first_id
    assert r1.failures

    # Subsequent targeted check_downloads no longer repeats `replaces`.
    [r2] = await w.flow.check_downloads(download_ids=[replacement_id])
    assert r2.state == "in_progress"
    assert r2.replaces is None


async def test_poller_files_succeeded_download_and_reports_once(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    w.slskd.complete(queued.download.batch_id)

    await w.flow.poll_once()

    # Next check_downloads reports the background `filed` outcome once.
    [r1] = await w.flow.check_downloads()
    assert r1.state == "filed"
    assert r1.download.id == queued.download.id

    # Cleared after being reported once.
    assert await w.flow.check_downloads() == []


async def test_poller_never_acts_on_stalled_download(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)

    w.clock.advance(7 * 3600)
    await w.flow.poll_once()

    # Still the original Download, not cancelled or fallen back.
    assert len(w.slskd.queued) == 1
    [r] = await w.flow.check_downloads()
    assert r.state == "stalled"
    assert r.download.id == queued.download.id


async def test_poller_sleeps_idle_and_wakes_on_queue_with_cadence(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")

    poller = asyncio.create_task(w.flow.run_poller())
    try:
        # Let poller enter idle wait: 0 downloads, 0 polls.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert w.flow.poll_interval_for_active() is None

        [queued] = await w.flow.request([RequestItem(mbid=US)])
        assert isinstance(queued, Queued)

        # Within first 30s after queueing -> 5s cadence.
        assert w.flow.poll_interval_for_active() == 5.0

        # After 30s -> backs off to 30s cadence.
        w.clock.advance(31.0)
        assert w.flow.poll_interval_for_active() == 30.0
    finally:
        poller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await poller


async def test_per_download_lock_serializes_poller_and_cancel(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)

    [queued] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(queued, Queued)
    dl_id = queued.download.id

    batch1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch1)
    w.slskd.fail(batch1, PARANOID, TransferPhase.REJECTED, "File not shared.")

    async def try_cancel() -> str:
        try:
            await w.flow.manage_download(dl_id, "cancel")
            return "cancelled"
        except NotFound:
            return "not_found"

    poll_res, cancel_res = await asyncio.gather(w.flow.poll_once(), try_cancel())
    # Either poller replaced it first (cancel saw NotFound) or cancel dropped it first.
    assert cancel_res in ("cancelled", "not_found")
    if cancel_res == "cancelled":
        assert len(w.slskd.queued) == 1
    else:
        assert len(w.slskd.queued) == 2
        assert poll_res and poll_res[0].replaces == dl_id


