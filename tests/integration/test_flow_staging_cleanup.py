"""Staging folder cleanup after filing, cancelling, switching, or failing Downloads (#93)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import remote_basename
from slskd_mcp.flow import Cancelled, Dismissed, NeedsChoice, Queued
from tests.fakes.pending import a_weak_match
from tests.integration.test_flow import share_flac, world
from tests.integration.test_flow_fallback import fail_latest, queued_from

pytestmark = pytest.mark.anyio


async def test_filing_removes_staging_folder_with_leftover_non_audio_files_and_prunes_parents(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    # Simulate a nested staging_subfolder and leftover non-audio files.
    d = w.services.store.download(dl_id)
    assert d is not None
    nested = "Radiohead/1997/OK Computer"
    w.services.store.save_download(replace(d, staging_subfolder=nested))
    folder = w.staging / nested
    folder.mkdir(parents=True, exist_ok=True)
    for f in d.candidate.files:
        (folder / remote_basename(f.filename)).write_bytes(b"audio")
    for extra in ("cover.jpg", "rip.log", "album.cue", "info.nfo", "playlist.m3u", "readme.txt"):
        (folder / extra).write_text("non-audio")

    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert not folder.exists()
    assert not (w.staging / "Radiohead" / "1997").exists()
    assert not (w.staging / "Radiohead").exists()
    assert w.staging.is_dir()


async def test_filing_keeps_staging_folder_when_unimported_audio_remains(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    folder = w.staging / d.staging_subfolder
    folder.mkdir(parents=True, exist_ok=True)
    for f in d.candidate.files:
        (folder / remote_basename(f.filename)).write_bytes(b"audio")
    (folder / "bonus_unimported.mp3").write_bytes(b"extra audio")
    (folder / "cover.jpg").write_text("art")

    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert folder.is_dir()
    assert (folder / "bonus_unimported.mp3").is_file()
    assert (folder / "cover.jpg").is_file()


async def test_filing_keeps_staging_folder_when_another_active_download_shares_it(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    # Another active Download shares the exact same staging_subfolder.
    w.services.store.save_download(replace(d, id="dl-sibling", batch_id="batch-sibling"))
    folder = w.staging / d.staging_subfolder
    folder.mkdir(parents=True, exist_ok=True)
    for f in d.candidate.files:
        (folder / remote_basename(f.filename)).write_bytes(b"audio")
    (folder / "cover.jpg").write_text("art")

    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)

    reports = await w.flow.check_downloads()
    filed = [r for r in reports if r.download.id == dl_id]
    assert len(filed) == 1 and filed[0].state == "filed"
    assert folder.is_dir()
    assert (folder / "cover.jpg").is_file()


async def test_cancel_does_not_delete_staging_folder_referenced_by_flag(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    w.services.store.raise_flag(
        replace(a_weak_match("fl-1"), staging_subfolder=d.staging_subfolder)
    )
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / d.staging_subfolder
    assert folder.is_dir()

    result = await w.flow.manage_download(dl_id, "cancel")

    assert result == Cancelled(dl_id, None)
    assert w.services.store.download(dl_id) is None
    assert folder.is_dir()


async def test_dismiss_delete_files_does_not_delete_folder_referenced_by_download(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    flag = w.services.store.raise_flag(
        replace(a_weak_match("fl-1"), staging_subfolder=d.staging_subfolder)
    )
    batch = list(w.slskd.queued)[-1]
    w.slskd.complete(batch)
    folder = w.staging / d.staging_subfolder
    assert folder.is_dir()

    [(_, outcome)] = await w.flow.manage_pending("dismiss", ids=[flag.id], delete_files=True)

    assert outcome == Dismissed(flag.id, deleted=None)
    assert w.services.store.flag(flag.id) is None
    assert folder.is_dir()


async def test_cancel_prunes_empty_ancestor_directories_up_to_staging_root(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    nested = "Artist/Year/Album"
    w.services.store.save_download(replace(d, staging_subfolder=nested))
    folder = w.staging / nested
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "partial.flac").write_bytes(b"partial")

    result = await w.flow.manage_download(dl_id, "cancel")

    assert result == Cancelled(dl_id, folder)
    assert not folder.exists()
    assert not (w.staging / "Artist" / "Year").exists()
    assert not (w.staging / "Artist").exists()
    assert w.staging.is_dir()


async def test_switch_cleans_old_staging_and_prunes_empty_ancestors(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    share_flac(w, "second", queue=3)
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    nested = "OldArtist/OldAlbum"
    w.services.store.save_download(replace(d, staging_subfolder=nested))
    old_folder = w.staging / nested
    old_folder.mkdir(parents=True, exist_ok=True)
    (old_folder / "partial.flac").write_bytes(b"partial")

    offer = await w.flow.manage_download(dl_id, "switch")
    assert isinstance(offer, NeedsChoice)
    queued = await w.flow.choose(offer.choices[0].choice_id)
    assert isinstance(queued, Queued)

    assert not old_folder.exists()
    assert not (w.staging / "OldArtist").exists()
    assert w.staging.is_dir()


async def test_terminal_unavailable_cleans_staging_and_prunes_empty_ancestors(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "first")
    dl_id = await queued_from(w, "first")
    d = w.services.store.download(dl_id)
    assert d is not None
    nested = "FailedArtist/FailedAlbum"
    w.services.store.save_download(replace(d, staging_subfolder=nested))
    old_folder = w.staging / nested
    old_folder.mkdir(parents=True, exist_ok=True)
    for f in d.candidate.files:
        (old_folder / remote_basename(f.filename)).write_bytes(b"partial")
    fail_latest(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert not old_folder.exists()
    assert not (w.staging / "FailedArtist").exists()
    assert w.staging.is_dir()
