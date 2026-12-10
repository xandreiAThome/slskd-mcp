"""One set of filing rules for a Download (`check_downloads`) and a Flag retry
(`manage_pending` `retry`), driven through Flow's interface, not through `file_staged`.

Every rule is parametrized over the two entry points, so a rule added to one and not the other
fails here.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest

from slskd_mcp.domain import Release
from slskd_mcp.errors import ServiceUnavailable
from slskd_mcp.flow import (
    DownloadReport,
    FiledItem,
    FilingFailedItem,
    FilingNote,
    Flagged,
    NeedsChoice,
    Queued,
    RequestItem,
)
from tests.fakes.audio import stage_release
from tests.fakes.flow_world import World, share_flac, world
from tests.fakes.releases import JP, US, ok_computer
from tests.fakes.subsonic import ok_computer_in_library

pytestmark = pytest.mark.anyio

Via = Literal["download", "flag"]
SUBFOLDER = "Radiohead - OK Computer (1997)"
FRESH_GENRES = ("alternative rock", "art rock", "electronic")


def official(release: Release, *, status: str | None = "Official") -> Release:
    return replace(release, status=status)


async def prepare(via: Via, w: World, *, allow_duplicate: bool = False) -> str:
    """Queue OK Computer from an unpinned request, complete it, and for the Flag path hold it
    under a weak-match Flag. Returns the Download's or the Flag's ID."""
    w.mb.add_group(official(ok_computer(US)))
    share_flac(w, "u")
    [choice] = await w.flow.request(
        [RequestItem(artist="Radiohead", release="OK Computer")], allow_duplicate=allow_duplicate
    )
    assert isinstance(choice, NeedsChoice)
    queued = await w.flow.choose(choice.choices[0].choice_id)
    assert isinstance(queued, Queued)
    w.slskd.complete(list(w.slskd.queued)[-1])
    w.filer.staged(w.staging / SUBFOLDER, durations=(1.0, 1.0, 1.0))
    if via == "download":
        return queued.download.id
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
    [report] = await w.flow.check_downloads()
    assert (report.state, report.flag) == ("flagged", "weak-match")
    w.filer.match()
    assert report.flag_id is not None
    return report.flag_id


async def file_it(
    via: Via, w: World, *, flag_id: str | None = None
) -> DownloadReport | FiledItem | FilingFailedItem | Flagged:
    """File the prepared folder through the entry point under test."""
    if via == "download":
        [report] = await w.flow.check_downloads()
        return report
    if flag_id is None:
        [flag] = w.flow.list_pending(kind="weak-match").flags
        flag_id = flag.id
    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[flag_id])
    assert isinstance(outcome, FiledItem | FilingFailedItem | Flagged)
    return outcome


def filed_release(outcome: object) -> Release:
    match outcome:
        case DownloadReport(download=download):
            return download.release
        case FiledItem(release=release):
            return release
        case _:
            raise AssertionError(f"not filed: {outcome!r}")


def filing_notes(outcome: object) -> tuple[FilingNote, ...]:
    match outcome:
        case DownloadReport(notes=notes) | FiledItem(notes=notes):
            return notes
        case _:
            raise AssertionError(f"not filed: {outcome!r}")


# --- Adoption --------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_filing_adopts_the_edition_named_by_the_embedded_tags(via: Via, tmp_path: Path):
    w = world(tmp_path)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"))
    w.mb.add_group(us, jp)
    await prepare(via, w)
    w.filer.staged(w.staging / SUBFOLDER, embedded_release_id=JP, durations=(1.0, 1.0, 1.0))

    outcome = await file_it(via, w)

    assert filed_release(outcome).id == JP
    assert w.filer.calls[-1].release.id == JP
    assert [n.kind for n in filing_notes(outcome)] == ["edition-adopted"]


# --- Duplicate checks ------------------------------------------------------------------


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_filing_stops_when_the_release_is_already_in_the_library(via: Via, tmp_path: Path):
    w = world(tmp_path)
    flag_id = await prepare(via, w)
    calls = len(w.filer.calls)
    w.library.add(ok_computer_in_library(US))

    outcome = await file_it(via, w, flag_id=flag_id)

    assert len(w.filer.calls) == calls, "not filed"
    if via == "download":
        assert isinstance(outcome, DownloadReport)
        assert outcome.state == "duplicate"
        assert [d.kind for d in outcome.duplicates] == ["same-release"]
    else:
        assert isinstance(outcome, Flagged)
        assert (outcome.flag, outcome.flag_id) == ("weak-match", flag_id)
        assert "already filed" in outcome.reason
        assert "Dismiss the Flag" in outcome.hint
        [still] = w.flow.list_pending(kind="weak-match").flags
        assert still.id == flag_id
        assert still.reason == outcome.reason


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_filing_stops_when_the_release_is_already_in_the_ready_folder(
    via: Via, tmp_path: Path
):
    w = world(tmp_path)
    flag_id = await prepare(via, w)
    calls = len(w.filer.calls)
    stage_release(w.filer.ready / SUBFOLDER, ok_computer(), release_mbid=US)

    outcome = await file_it(via, w, flag_id=flag_id)

    assert len(w.filer.calls) == calls, "not filed"
    if via == "download":
        assert isinstance(outcome, DownloadReport)
        assert outcome.state == "duplicate"
        assert [d.kind for d in outcome.duplicates] == ["same-release"]
    else:
        assert isinstance(outcome, Flagged)
        assert outcome.flag_id == flag_id
        assert "already filed" in outcome.reason


# --- Release group fallback ------------------------------------------------------------


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_a_weak_match_tries_another_edition_in_the_release_group(via: Via, tmp_path: Path):
    w = world(tmp_path)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"))
    w.mb.add_group(us, jp)
    await prepare(via, w)
    w.filer.weak_release_ids.add(US)

    outcome = await file_it(via, w)

    assert filed_release(outcome).id == JP
    assert w.filer.calls[-1].release.id == JP
    assert [n.kind for n in filing_notes(outcome)] == ["edition-adopted"]


# --- Genres ----------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_filing_uses_fresh_genres_with_the_stored_ones_only_as_a_fallback(
    via: Via, tmp_path: Path
):
    w = world(tmp_path)
    await prepare(via, w)
    stale = ("stale genre",)
    if via == "download":
        [saved] = w.services.store.downloads()
        w.services.store.save_download(replace(saved, genres=stale))
    else:
        [flag] = w.flow.list_pending(kind="weak-match").flags
        w.services.store.save_flag(replace(flag, genres=stale))

    outcome = await file_it(via, w)

    assert filed_release(outcome).id == US
    assert w.filer.calls[-1].genres == FRESH_GENRES


# --- Leftovers -------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["download", "flag"])
async def test_a_filing_whose_undo_left_files_is_reported_and_not_tried_again(
    via: Via, tmp_path: Path
):
    w = world(tmp_path)
    flag_id = await prepare(via, w)
    stuck = w.filer.ready / SUBFOLDER / "01 Airbag.flac"
    w.filer.fail("beets could not file the Release: disk full", leftovers=(stuck,))

    outcome = await file_it(via, w, flag_id=flag_id)

    if via == "download":
        assert isinstance(outcome, DownloadReport)
        assert outcome.state == "filing_failed"
        assert outcome.detail is not None
        assert str(stuck) in outcome.detail
        assert "re-request" in outcome.detail
        assert await w.flow.check_downloads() == []
    else:
        assert isinstance(outcome, FilingFailedItem)
        assert outcome.leftovers == (stuck,)
        assert "disk full" in outcome.reason
        assert w.flow.list_pending().flags == (), "not tried again: it would collide"
    assert (w.staging / SUBFOLDER).is_dir()


# --- allow_duplicate on a Flag ---------------------------------------------------------


async def test_a_flag_holding_a_staged_folder_copies_the_downloads_allow_duplicate(
    tmp_path: Path,
):
    w = world(tmp_path)

    await prepare("flag", w, allow_duplicate=True)

    [flag] = w.flow.list_pending(kind="weak-match").flags
    assert flag.allow_duplicate is True


async def test_a_flag_with_allow_duplicate_files_a_release_already_in_the_library(
    tmp_path: Path,
):
    w = world(tmp_path)
    flag_id = await prepare("flag", w, allow_duplicate=True)
    w.library.add(ok_computer_in_library(US))

    outcome = await file_it("flag", w, flag_id=flag_id)

    assert isinstance(outcome, FiledItem)
    assert outcome.library_paths
    assert w.flow.list_pending().flags == ()


# --- A retry that cannot check the Library ---------------------------------------------


async def held_by(w: World, kind: str) -> str:
    """A `weak-match` or `filing-failed` Flag on the staged folder; returns its ID."""
    await prepare("download", w)
    if kind == "weak-match":
        w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
        [report] = await w.flow.check_downloads()
        assert (report.state, report.flag) == ("flagged", "weak-match")
    else:
        w.filer.fail("beets could not file the Release: Library is read-only")
        for _ in range(2):
            [report] = await w.flow.check_downloads()
            assert report.state == "filing_failed"
        [report] = await w.flow.check_downloads()
        assert (report.state, report.flag) == ("flagged", "filing-failed")
    assert report.flag_id is not None
    return report.flag_id


@pytest.mark.parametrize("kind", ["weak-match", "filing-failed"])
async def test_a_retry_that_cannot_check_the_library_keeps_the_flag(
    kind: Literal["weak-match", "filing-failed"], tmp_path: Path
):
    w = world(tmp_path)
    flag_id = await held_by(w, kind)
    calls = len(w.filer.calls)
    w.library.error = ServiceUnavailable("opensubsonic", "connection refused")

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[flag_id])

    assert isinstance(outcome, Flagged)
    assert (outcome.flag, outcome.flag_id) == (kind, flag_id)
    assert "could not be checked for duplicates" in outcome.reason
    assert len(w.filer.calls) == calls, "nothing was imported"
    [flag] = w.flow.list_pending().flags
    assert flag.id == flag_id
    assert flag.kind == kind
    assert flag.reason == outcome.reason
    assert flag.attempts == 1
