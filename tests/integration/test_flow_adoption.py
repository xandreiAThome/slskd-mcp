"""Adopting an embedded MusicBrainz Release ID from staged files at filing time."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from slskd_mcp.domain import Release, Track, TransferPhase
from slskd_mcp.errors import ServiceUnavailable
from slskd_mcp.flow import (
    DownloadReport,
    FiledItem,
    Flagged,
    Queued,
    RequestItem,
)
from tests.fakes.audio import stage_release
from tests.fakes.flow_world import World, share_flac, world
from tests.fakes.releases import JP, US, ok_computer
from tests.fakes.subsonic import ok_computer_in_library

pytestmark = pytest.mark.anyio


def official(release: Release, *, status: str | None = "Official") -> Release:
    return replace(release, status=status)


async def queue_unpinned(w: World, *, track: str | None = None) -> Queued:
    [result] = await w.flow.request(
        [RequestItem(artist="Radiohead", release="OK Computer", track=track)],
        auto_download=True,
    )
    assert isinstance(result, Queued)
    return result


def complete_with_tags(
    w: World,
    *,
    release_mbid: str | None,
    durations: tuple[float, ...] = (1.0, 1.0, 1.0),
) -> None:
    batch_id = list(w.slskd.queued)[-1]
    w.slskd.complete(batch_id)
    destination = w.slskd.queued[batch_id].destination
    w.filer.staged(
        w.downloads / destination,
        embedded_release_id=release_mbid,
        durations=durations,
    )


async def test_unpinned_download_adopts_official_same_group_edition_and_adds_note(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"), status="official")
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    queued = await queue_unpinned(w)
    assert queued.download.release.id == US
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert isinstance(report, DownloadReport)
    assert report.state == "filed"
    assert report.download.release.id == JP
    assert w.filer.calls[-1].release.id == JP
    assert w.filer.calls[-1].genres == ("alternative rock", "art rock", "electronic")
    assert [n.kind for n in report.notes] == ["edition-adopted"]


async def test_single_track_adopts_edition_matching_by_recording_id_then_title(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp_tracks = (
        us.tracks[0],
        replace(us.tracks[1], title="Paranoid Android (Remastered)"),
        us.tracks[2],
    )
    jp = official(replace(ok_computer(JP), tracks=jp_tracks))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w, track="Paranoid Android")
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == JP
    assert report.download.track is not None
    assert report.download.track.title == "Paranoid Android (Remastered)"
    assert [n.kind for n in report.notes] == ["edition-adopted"]


async def test_single_track_falls_back_to_case_insensitive_title_match(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp_tracks = (
        us.tracks[0],
        Track(1, 2, "paranoid android", 383_000, "rec-other"),
        us.tracks[2],
    )
    jp = official(replace(ok_computer(JP), tracks=jp_tracks))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w, track="Paranoid Android")
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == JP
    assert report.download.track == jp_tracks[1]
    assert [n.kind for n in report.notes] == ["edition-adopted"]


async def test_single_track_skips_adoption_when_track_not_on_embedded_release(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp_tracks = (us.tracks[0], Track(1, 2, "Bonus Track", 200_000, "rec-bonus"), us.tracks[2])
    jp = official(replace(ok_computer(JP), tracks=jp_tracks))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w, track="Paranoid Android")
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_explicit_mbid_pin_skips_adoption(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    [queued] = await w.flow.request([RequestItem(mbid=US)], auto_download=True)
    assert isinstance(queued, Queued)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_fallback_from_pinned_request_keeps_pinned_edition(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "first", queue=0)
    share_flac(w, "second", queue=5)

    [queued] = await w.flow.request([RequestItem(mbid=US)], auto_download=True)
    assert isinstance(queued, Queued)
    batch_1 = list(w.slskd.queued)[-1]
    w.slskd.complete(batch_1)
    w.slskd.fail(batch_1, "01 - Airbag.flac", TransferPhase.REJECTED, "denied")
    [falling] = await w.flow.check_downloads()
    assert falling.state == "in_progress"
    assert falling.replaces == queued.download.id

    complete_with_tags(w, release_mbid=JP)
    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_mixed_or_missing_embedded_mbid_skips_adoption(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=None)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_unknown_embedded_mbid_skips_adoption(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    w.mb.add_group(us)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)  # JP not in MusicBrainz

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_different_release_group_skips_adoption(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    other_group = official(replace(ok_computer(JP), release_group_id="rg-other"))
    w.mb.add_group(us)
    w.mb.add(other_group)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


@pytest.mark.parametrize(
    "bad_status",
    ["Promotion", "Bootleg", "Pseudo-Release", "Withdrawn", "Cancelled", None],
)
async def test_non_official_embedded_release_skips_adoption(tmp_path: Path, bad_status: str | None):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    non_official = official(ok_computer(JP), status=bad_status)
    w.mb.add_group(us, non_official)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert report.notes == ()


async def test_service_unavailable_during_adoption_is_transient_filing_failed(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    w.mb.lookup_error = ServiceUnavailable("musicbrainz", "503 busy")

    for _ in range(2):
        [report] = await w.flow.check_downloads()
        assert report.state == "filing_failed"
        assert report.flag is None
        assert w.filer.calls == [], "never falls back to pre-chosen Release"

    w.mb.lookup_error = None
    [filed] = await w.flow.check_downloads()

    assert filed.state == "filed"
    assert filed.download.release.id == JP
    assert [n.kind for n in filed.notes] == ["edition-adopted"]


async def test_three_service_unavailables_during_adoption_raise_filing_failed_flag(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    w.mb.lookup_error = ServiceUnavailable("musicbrainz", "503 busy")

    for _ in range(2):
        [report] = await w.flow.check_downloads()
        assert report.state == "filing_failed"
    [flagged] = await w.flow.check_downloads()

    assert (flagged.state, flagged.flag) == ("flagged", "filing-failed")
    assert w.filer.calls == []
    [flag] = w.flow.list_pending(kind="filing-failed").flags
    assert flag.pinned_edition is False


async def test_transient_filing_failure_after_adoption_preserves_edition_adopted_note(
    tmp_path: Path,
):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    w.library.error = ServiceUnavailable("opensubsonic", "down")

    [failed] = await w.flow.check_downloads()
    assert failed.state == "filing_failed"
    assert failed.download.release.id == JP

    w.library.error = None
    [filed] = await w.flow.check_downloads()

    assert filed.state == "filed"
    assert filed.download.release.id == JP
    assert [n.kind for n in filed.notes] == ["edition-adopted"]


async def test_adopted_release_already_in_library_stops_as_duplicate(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    w.library.add(ok_computer_in_library(JP))
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "duplicate"
    assert report.download.release.id == JP
    assert [d.kind for d in report.duplicates] == ["same-release"]
    assert w.filer.calls == []

    filed = await w.flow.manage_download(report.download.id, "file_anyway")
    assert isinstance(filed, DownloadReport)
    assert filed.state == "filed"
    assert filed.download.release.id == JP
    assert [n.kind for n in filed.notes] == ["edition-adopted"]


async def test_adopted_release_already_in_ready_stops_as_duplicate(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    stage_release(w.filer.ready / "Radiohead - OK Computer (1997)", jp, release_mbid=JP)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "duplicate"
    assert report.download.release.id == JP
    assert [d.kind for d in report.duplicates] == ["same-release"]


async def test_allow_duplicate_files_adopted_release_anyway(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    w.library.add(ok_computer_in_library(JP))
    share_flac(w, "u")

    [queued] = await w.flow.request(
        [RequestItem(artist="Radiohead", release="OK Computer")],
        auto_download=True,
        allow_duplicate=True,
    )
    assert isinstance(queued, Queued)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == JP
    assert [n.kind for n in report.notes] == ["edition-adopted"]


async def test_weak_match_on_adopted_release_flags_against_adopted_release(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")

    [report] = await w.flow.check_downloads()

    assert (report.state, report.flag) == ("flagged", "weak-match")
    assert report.download.release.id == JP
    assert len(w.filer.calls) == 1, "does not fall back to retry pre-chosen Release"
    [flag] = w.flow.list_pending(kind="weak-match").flags
    assert flag.release is not None and flag.release.id == JP
    assert flag.pinned_edition is False


async def test_a_second_attempt_after_an_adoption_does_not_run_the_edition_fallback(
    tmp_path: Path,
):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    # The first attempt adopts JP, then fails before filing: the Download keeps JP.
    w.library.error = ServiceUnavailable("opensubsonic", "down")
    [failed] = await w.flow.check_downloads()
    assert failed.state == "filing_failed"
    assert failed.download.release.id == JP

    w.library.error = None
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
    [report] = await w.flow.check_downloads()

    assert (report.state, report.flag) == ("flagged", "weak-match")
    assert report.download.release.id == JP
    assert [c.release.id for c in w.filer.calls] == [JP], "an earlier adoption still counts"
    [flag] = w.flow.list_pending(kind="weak-match").flags
    assert flag.release is not None and flag.release.id == JP


async def test_unpinned_weak_match_retry_without_mbid_adopts_embedded_mbid(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=None)
    w.filer.weak_match("weak match (0.30)")
    [report] = await w.flow.check_downloads()
    assert report.flag_id is not None

    folder = w.staging / report.download.staging_subfolder
    w.filer.staged(folder, embedded_release_id=JP, durations=(1.0, 1.0, 1.0))
    w.filer.match()

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[report.flag_id])

    assert isinstance(outcome, FiledItem)
    assert outcome.release.id == JP
    assert w.filer.calls[-1].release.id == JP
    assert [n.kind for n in outcome.notes] == ["edition-adopted"]


async def test_unpinned_filing_failed_retry_without_mbid_adopts_embedded_mbid(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=None)
    w.filer.fail("read-only")
    for _ in range(2):
        await w.flow.check_downloads()
    [report] = await w.flow.check_downloads()
    assert (report.state, report.flag) == ("flagged", "filing-failed")
    assert report.flag_id is not None

    folder = w.staging / report.download.staging_subfolder
    w.filer.staged(folder, embedded_release_id=JP, durations=(1.0, 1.0, 1.0))
    w.filer.fail("")

    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[report.flag_id])

    assert isinstance(outcome, FiledItem)
    assert outcome.release.id == JP
    assert [n.kind for n in outcome.notes] == ["edition-adopted"]


async def test_pinned_weak_match_retry_without_mbid_skips_adoption(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    [queued] = await w.flow.request([RequestItem(mbid=US)], auto_download=True)
    assert isinstance(queued, Queued)
    complete_with_tags(w, release_mbid=JP)
    w.filer.weak_match("weak match (0.30)")
    [report] = await w.flow.check_downloads()
    assert report.flag_id is not None

    w.filer.match()
    [(_, outcome)] = await w.flow.manage_pending("retry", ids=[report.flag_id])

    assert isinstance(outcome, FiledItem)
    assert outcome.release.id == US
    assert outcome.notes == ()


async def test_weak_match_retry_with_mbid_skips_adoption_and_persists_pin(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(ok_computer(JP))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)
    w.filer.weak_match("weak match (0.30)")
    [report] = await w.flow.check_downloads()
    assert report.flag_id is not None

    [(_, retry_1)] = await w.flow.manage_pending("retry", ids=[report.flag_id], mbid=US)
    assert isinstance(retry_1, Flagged)
    assert w.filer.calls[-1].release.id == US
    [flag] = w.flow.list_pending(kind="weak-match").flags
    assert flag.pinned_edition is True

    w.filer.match()
    [(_, retry_2)] = await w.flow.manage_pending("retry", ids=[report.flag_id])
    assert isinstance(retry_2, FiledItem)
    assert retry_2.release.id == US
    assert retry_2.notes == ()


async def test_duration_matched_filing_emits_duration_matched_note(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    w.mb.add_group(us)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=None)
    w.filer.duration_matched = True

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert [n.kind for n in report.notes] == ["duration-matched"]


async def test_release_group_fallback_adopts_matching_edition_without_embedded_mbid(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=None)
    w.filer.weak_release_ids.add(US)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == JP
    assert [n.kind for n in report.notes] == ["edition-adopted"]


async def test_release_group_fallback_reruns_same_release_duplicate_check(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    await queue_unpinned(w)
    w.library.add(ok_computer_in_library(release_id=JP))
    complete_with_tags(w, release_mbid=None)
    w.filer.weak_release_ids.add(US)

    [report] = await w.flow.check_downloads()

    assert report.state == "duplicate"
    assert report.download.release.id == JP


async def test_release_group_fallback_skipped_when_pinned(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    us = official(ok_computer(US))
    jp = official(replace(ok_computer(JP), country="JP", date="1997-05-21"))
    w.mb.add_group(us, jp)
    share_flac(w, "u")

    [queued] = await w.flow.request(
        [RequestItem(artist="Radiohead", release="OK Computer", mbid=US)],
        auto_download=True,
    )
    assert isinstance(queued, Queued)
    complete_with_tags(w, release_mbid=None)
    w.filer.weak_release_ids.add(US)

    [report] = await w.flow.check_downloads()

    assert report.state == "flagged"
    assert [f.kind for f in w.flow.list_pending(kind="weak-match").flags] == ["weak-match"]
    assert [c.release.id for c in w.filer.calls] == [US]


async def test_target_release_prefers_xw_then_english_then_latin(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    jp = official(replace(ok_computer(JP), country="JP", language="jpn", script="Jpan"))
    xw_zho = official(replace(ok_computer(US), country="XW", language="zho", script="Hani"))
    xw_eng = official(
        replace(
            ok_computer("33333333-3333-3333-3333-333333333333"),
            country="XW",
            language="eng",
            script="Latn",
        )
    )
    w.mb.add_group(jp, xw_zho, xw_eng)
    share_flac(w, "u")

    [queued] = await w.flow.request(
        [RequestItem(artist="Radiohead", release="OK Computer")],
        auto_download=True,
    )

    assert isinstance(queued, Queued)
    assert queued.download.release.id == xw_eng.id


async def test_adoption_does_not_override_higher_preference_target(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    xw = official(replace(ok_computer(US), country="XW", language="eng", script="Latn"))
    jp = official(replace(ok_computer(JP), country="JP", language="jpn", script="Jpan"))
    w.mb.add_group(jp, xw)
    share_flac(w, "u")

    await queue_unpinned(w)
    complete_with_tags(w, release_mbid=JP)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.download.release.id == US
    assert [n.kind for n in report.notes] == []
