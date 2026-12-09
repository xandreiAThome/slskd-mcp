"""A seeded Download, built straight into the Store, is followed like a queued one."""

from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.domain import Duplicate, TransferPhase
from tests.fakes.flow_world import seeded_download, share_flac, world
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
