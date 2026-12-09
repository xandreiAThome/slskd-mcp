"""Duplicate checks in the flow: after resolve, and again at filing. See
docs/spec/duplicates.md."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.errors import InvalidArguments, ServiceUnavailable
from slskd_mcp.flow import (
    ChoiceExpired,
    Discarded,
    DownloadReport,
    DuplicateStopped,
    ItemError,
    ManageAction,
    NeedsChoice,
    NeedsDuplicateChoice,
    Queued,
    RequestItem,
    UnavailableItem,
)
from tests.fakes.flow_world import (
    World,
    request_choice,
    share_flac,
    world,
)
from tests.fakes.pending import a_weak_match
from tests.fakes.releases import JP, US, ok_computer
from tests.fakes.subsonic import ok_computer_in_library
from tests.integration.test_flow import queued

pytestmark = pytest.mark.anyio


async def test_the_release_already_in_the_library_stops_the_request(tmp_path: Path):
    w = world(tmp_path)
    w.library.add(ok_computer_in_library(US))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, DuplicateStopped)
    assert result.release.id == US
    [dup] = result.duplicates
    assert (dup.kind, dup.album_id) == ("same-release", "al-okc")
    assert w.slskd.searches == [], "nothing is searched on Soulseek"


async def test_allow_duplicate_requests_it_anyway(tmp_path: Path):
    w = world(tmp_path)
    w.library.add(ok_computer_in_library(US))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=True)

    assert isinstance(result, NeedsChoice)
    assert result.kind == "candidate"


async def test_another_edition_in_the_library_is_put_to_the_user(tmp_path: Path):
    w = world(tmp_path)
    w.mb.add_group(ok_computer(), ok_computer(JP))
    w.library.add(ok_computer_in_library(JP))
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])

    assert isinstance(result, NeedsDuplicateChoice)
    assert [(d.kind, d.release_id) for d in result.duplicates] == [("other-edition", JP)]
    assert "anyway" in result.question
    assert w.slskd.searches == []

    [choice] = result.choices
    assert choice.action == "download_anyway"
    shortlist = await w.flow.choose(choice.choice_id)

    assert isinstance(shortlist, NeedsChoice)
    assert shortlist.kind == "candidate"


async def test_a_release_already_downloading_is_put_to_the_user(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")
    first = await w.flow.choose((await request_choice(w)).choices[0].choice_id)
    assert isinstance(first, Queued)

    [again] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(again, NeedsDuplicateChoice)
    [dup] = again.duplicates
    assert (dup.kind, dup.download_id, dup.same_release) == (
        "downloading",
        first.download.id,
        True,
    )


async def test_a_release_held_under_a_flag_says_to_resolve_the_flag(tmp_path: Path):
    w = world(tmp_path)
    w.services.store.raise_flag(a_weak_match("fl-weak01"))

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, NeedsDuplicateChoice)
    assert [d.kind for d in result.duplicates] == ["held"]
    assert "fl-weak01" in result.question
    assert "resolve" in result.question


async def test_an_expired_duplicate_choice_is_expired(tmp_path: Path):
    w = world(tmp_path)
    w.services.store.raise_flag(a_weak_match())
    [result] = await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(result, NeedsDuplicateChoice)
    w.clock.advance(31 * 60)

    assert isinstance(await w.flow.choose(result.choices[0].choice_id), ChoiceExpired)


async def test_an_unreachable_library_index_is_an_error_for_the_item(tmp_path: Path):
    w = world(tmp_path)
    w.library.error = ServiceUnavailable("opensubsonic", "connection refused")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, ItemError)
    assert result.service == "opensubsonic"


# --- At filing ------------------------------------------------------------------------

FOLDER = "Radiohead - OK Computer (1997)"


async def held_as_duplicate(w: World) -> DownloadReport:
    """Queue OK Computer; it is filed meanwhile by someone else, then the batch settles."""
    dl = await queued(w)
    w.library.add(ok_computer_in_library(US))
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    [report] = await w.flow.check_downloads()
    assert report.download.id == dl
    assert report.state == "duplicate", report
    return report


async def test_the_release_filed_meanwhile_holds_the_download_as_a_duplicate(tmp_path: Path):
    w = world(tmp_path)

    report = await held_as_duplicate(w)

    [dup] = report.duplicates
    assert (dup.kind, dup.album_id) == ("same-release", "al-okc")
    assert report.actions == ("discard", "file_anyway")
    assert w.filer.calls == [], "not filed"
    assert (w.staging / FOLDER).is_dir(), "held in Staging"


async def test_a_duplicate_download_is_neither_filed_nor_deleted_on_later_checks(
    tmp_path: Path,
):
    w = world(tmp_path)
    await held_as_duplicate(w)
    w.library.releases.clear()
    w.restart()

    [report] = await w.flow.check_downloads()

    assert report.state == "duplicate"
    assert [d.album_id for d in report.duplicates] == ["al-okc"]
    assert w.filer.calls == []
    assert (w.staging / FOLDER).is_dir()


async def test_discard_deletes_the_staged_folder_and_the_record(tmp_path: Path):
    w = world(tmp_path)
    report = await held_as_duplicate(w)

    outcome = await w.flow.manage_download(report.download.id, "discard")

    assert isinstance(outcome, Discarded)
    assert outcome.deleted == w.staging / FOLDER
    assert not (w.staging / FOLDER).exists()
    assert await w.flow.check_downloads() == []


async def test_file_anyway_files_it_beside_the_existing_copy(tmp_path: Path):
    w = world(tmp_path)
    report = await held_as_duplicate(w)

    outcome = await w.flow.manage_download(report.download.id, "file_anyway")

    assert isinstance(outcome, DownloadReport)
    assert outcome.state == "filed"
    assert len(w.filer.calls) == 1
    assert await w.flow.check_downloads() == []


async def test_file_anyway_revalidates_staging_parent_when_folder_looks_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path)
    report = await held_as_duplicate(w)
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

    outcome = await w.flow.manage_download(report.download.id, "file_anyway")

    assert revalidated
    assert isinstance(outcome, DownloadReport)
    assert outcome.state == "filed"
    assert len(w.filer.calls) == 1


async def test_a_release_requested_with_allow_duplicate_is_filed_without_asking(
    tmp_path: Path,
):
    w = world(tmp_path)
    w.library.add(ok_computer_in_library(US))
    share_flac(w, "u")
    [result] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=True)
    assert isinstance(result, NeedsChoice)
    assert isinstance(await w.flow.choose(result.choices[0].choice_id), Queued)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert len(w.filer.calls) == 1


@pytest.mark.parametrize("action", ["discard", "file_anyway"])
async def test_only_a_duplicate_download_can_be_discarded_or_filed_anyway(
    tmp_path: Path, action: ManageAction
):
    w = world(tmp_path)
    dl = await queued(w)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_download(dl, action)
    assert w.services.store.download(dl) is not None


async def test_a_duplicate_download_cant_be_switched(tmp_path: Path):
    w = world(tmp_path)
    report = await held_as_duplicate(w)

    with pytest.raises(InvalidArguments):
        await w.flow.manage_download(report.download.id, "switch")
    assert (w.staging / FOLDER).is_dir()


async def test_retrying_an_unavailable_checks_other_editions_in_the_library(tmp_path: Path):
    w = world(tmp_path)
    w.mb.add_group(ok_computer(), replace(ok_computer(), id=JP))
    [first] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])
    assert isinstance(first, UnavailableItem)
    w.library.add(ok_computer_in_library(JP))

    [(_, result)] = await w.flow.manage_pending("retry", ids=[first.unavailable_id])

    assert isinstance(result, NeedsDuplicateChoice)
    assert [d.kind for d in result.duplicates] == ["other-edition"]
