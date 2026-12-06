from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

import anyio
import pytest

from slskd_mcp.config import (
    Config,
    DiscogsConfig,
    DownloadConfig,
    OpenSubsonicConfig,
    PathsConfig,
    SlskdConfig,
)
from slskd_mcp.domain import Genre, QualityTier, Release, SharedFile, Track, TransferPhase
from slskd_mcp.errors import NotFound, ServiceUnavailable
from slskd_mcp.flow import (
    ChoiceExpired,
    DownloadReport,
    Flow,
    ItemError,
    NeedsChoice,
    NotFoundItem,
    Queued,
    RequestItem,
    Services,
    UnavailableItem,
)
from slskd_mcp.state import Store
from tests.fakes.clock import FakeClock
from tests.fakes.discogs import FakeDiscogs
from tests.fakes.filer import FakeFiler
from tests.fakes.musicbrainz import FakeMusicBrainz
from tests.fakes.releases import GENRES, JP, TRACKS, US, ok_computer
from tests.fakes.slskd import ACCESS_DENIED, FakeSlskd, folder_of
from tests.fakes.subsonic import FakeSubsonic

pytestmark = pytest.mark.anyio


@dataclass
class World:
    flow: Flow
    slskd: FakeSlskd
    mb: FakeMusicBrainz
    clock: FakeClock
    downloads: Path
    filer: FakeFiler
    services: Services
    discogs: FakeDiscogs
    library: FakeSubsonic

    @property
    def staging(self) -> Path:
        return self.downloads / "slskd-mcp"

    def restart(self) -> None:
        """A new server process: a fresh Flow on the same state.db; slskd keeps running."""
        self.services.store.close()
        services = replace(self.services, store=Store.open(self.services.config.state_db))
        self.services = services
        self.flow = Flow(lambda: services)


def world(
    tmp_path: Path,
    *,
    auto_download: bool = False,
    shortlist_size: int = 5,
    retry_failed_files: int = 1,
    max_fallbacks: int = 3,
    quality: tuple[QualityTier, ...] = (QualityTier.FLAC, QualityTier.MP3_320),
    discogs_token: str = "",
) -> World:
    clock = FakeClock()
    downloads = tmp_path / "downloads"
    downloads.mkdir(parents=True)
    slskd = FakeSlskd(downloads, clock)
    mb = FakeMusicBrainz()
    mb.add(ok_computer())
    filer = FakeFiler(downloads / "ready")
    config = Config(
        auto_download=auto_download,
        slskd=SlskdConfig(url="http://slskd", api_key="k"),
        opensubsonic=OpenSubsonicConfig(url="http://navidrome", user="u", password="p"),
        data_dir=str(tmp_path / "data"),
        paths=PathsConfig(slskd_downloads=str(downloads), ready=str(filer.ready)),
        download=DownloadConfig(
            quality=quality,
            shortlist_size=shortlist_size,
            retry_failed_files=retry_failed_files,
            max_fallbacks=max_fallbacks,
        ),
        discogs=DiscogsConfig(token=discogs_token),
    )
    discogs = FakeDiscogs()
    library = FakeSubsonic()
    services = Services(
        config=config,
        slskd=slskd,
        musicbrainz=mb,
        filer=filer,
        clock=clock,
        store=Store.open(config.state_db),
        library_index=library,
        discogs=discogs,
    )
    return World(
        Flow(lambda: services), slskd, mb, clock, downloads, filer, services, discogs, library
    )


def share_flac(
    w: World, user: str, *, queue: int = 0, tracks=TRACKS, folder: str | None = None
) -> None:
    w.slskd.share(
        user,
        folder_of(*tracks, folder=folder or f"@@{user}\\Radiohead\\OK Computer (1997)"),
        queue=queue,
    )


async def request_choice(w: World, *, allow_duplicate: bool = False) -> NeedsChoice:
    [result] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=allow_duplicate)
    assert isinstance(result, NeedsChoice)
    return result


# --- request_release ---------------------------------------------------------------


async def test_a_release_by_mbid_comes_back_as_a_candidate_choice(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "second", queue=4)
    share_flac(w, "first", queue=0)

    result = await request_choice(w)

    assert result.release.id == US
    assert "OK Computer" in result.question
    assert [c.candidate.username for c in result.choices] == ["first", "second"]
    assert [c.recommended for c in result.choices] == [True, False]
    assert all(c.choice_id.startswith("c-") for c in result.choices)
    assert w.slskd.searches == ["Radiohead OK Computer"]


async def test_a_musicbrainz_url_works_like_an_mbid(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")

    [result] = await w.flow.request([RequestItem(mbid=f"https://musicbrainz.org/release/{US}")])

    assert isinstance(result, NeedsChoice)


async def test_the_shortlist_is_capped_at_shortlist_size(tmp_path: Path):
    w = world(tmp_path, shortlist_size=2)
    for i in range(4):
        share_flac(w, f"u{i}", queue=i)

    result = await request_choice(w)

    assert [c.candidate.username for c in result.choices] == ["u0", "u1"]


@pytest.mark.parametrize("mbid", ["not-an-id", "https://musicbrainz.org/artist/" + US])
async def test_something_that_isnt_a_release_mbid_is_not_found(tmp_path: Path, mbid: str):
    w = world(tmp_path)

    [result] = await w.flow.request([RequestItem(mbid=mbid)])

    assert isinstance(result, NotFoundItem)
    assert w.mb.lookups == []


async def test_an_unknown_mbid_is_not_found(tmp_path: Path):
    w = world(tmp_path)

    [result] = await w.flow.request([RequestItem(mbid="00000000-1111-2222-3333-444444444444")])

    assert isinstance(result, NotFoundItem)
    assert "MusicBrainz" in result.reason


async def test_nothing_qualifying_retries_with_title_and_year_then_is_unavailable(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "partial", tracks=TRACKS[:2])

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, UnavailableItem)
    assert result.near_miss is not None
    assert result.near_miss.reason == "2/3 tracks"
    assert w.slskd.searches == ["Radiohead OK Computer", "OK Computer 1997"]


async def test_the_title_and_year_retry_can_find_it(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u", folder="@@u\\rips\\OK Computer 1997")

    result = await request_choice(w)

    assert w.slskd.searches == ["Radiohead OK Computer", "OK Computer 1997"]
    assert result.choices[0].candidate.username == "u"


async def test_several_items_each_get_a_result(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")

    results = await w.flow.request([RequestItem(mbid=US), RequestItem(mbid="bad")])

    assert [type(r) for r in results] == [NeedsChoice, NotFoundItem]


# --- auto_download -----------------------------------------------------------------


async def test_auto_download_queues_the_top_candidate(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "second", queue=4)
    share_flac(w, "first")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert result.download.candidate.username == "first"
    assert [c.username for c in w.slskd.queued.values()] == ["first"]


async def test_auto_download_per_call_overrides_config_both_ways(tmp_path: Path):
    on = world(tmp_path / "on", auto_download=True)
    off = world(tmp_path / "off", auto_download=False)
    for w in (on, off):
        share_flac(w, "u")

    [from_on] = await on.flow.request([RequestItem(mbid=US)], auto_download=False)
    [from_off] = await off.flow.request([RequestItem(mbid=US)], auto_download=True)

    assert isinstance(from_on, NeedsChoice)
    assert isinstance(from_off, Queued)


# --- choose -------------------------------------------------------------------------


async def test_choose_queues_the_candidates_folder_into_staging(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")
    choice = await request_choice(w)

    result = await w.flow.choose(choice.choices[0].choice_id)

    assert isinstance(result, Queued)
    download = result.download
    assert download.id.startswith("dl-")
    assert download.release.id == US
    assert download.staging_subfolder == "Radiohead - OK Computer (1997)"
    [call] = w.slskd.queued.values()
    assert call.username == "u"
    assert call.destination == "slskd-mcp/Radiohead - OK Computer (1997)"
    assert call.external_id == US
    assert [f.basename for f in call.files] == [
        "01 - Airbag.flac",
        "02 - Paranoid Android.flac",
        "03 - Subterranean Homesick Alien.flac",
    ]


async def test_a_choice_can_be_used_once(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "a")
    share_flac(w, "b", queue=1)
    choice = await request_choice(w)
    await w.flow.choose(choice.choices[0].choice_id)

    again = await w.flow.choose(choice.choices[1].choice_id)

    assert isinstance(again, ChoiceExpired)
    assert len(w.slskd.queued) == 1


async def test_choices_expire_after_thirty_minutes(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")
    choice = await request_choice(w)

    w.clock.advance(31 * 60)
    result = await w.flow.choose(choice.choices[0].choice_id)

    assert isinstance(result, ChoiceExpired)
    assert w.slskd.queued == {}


async def test_an_unknown_choice_id_is_reported_as_expired(tmp_path: Path):
    w = world(tmp_path)

    assert isinstance(await w.flow.choose("c-nope"), ChoiceExpired)


@pytest.mark.parametrize("auto_download", [False, True])
async def test_a_request_by_mbid_never_switches_to_another_edition(
    tmp_path: Path, auto_download: bool
):
    """A Release MBID names an edition; a folder that only fits another edition doesn't count."""
    w = world(tmp_path, auto_download=auto_download)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "japan", tracks=japan_tracks)

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, UnavailableItem)
    assert w.slskd.queued == {}


async def test_two_downloads_of_one_release_get_separate_staging_folders(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "u")

    [first] = await w.flow.request([RequestItem(mbid=US)])
    [second] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=True)

    assert isinstance(first, Queued) and isinstance(second, Queued)
    assert first.download.staging_subfolder != second.download.staging_subfolder


async def test_staging_subfolder_avoids_existing_dirs_via_listdir_without_probing_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "u")
    (w.staging / "Radiohead - OK Computer (1997)").mkdir(parents=True)

    real_listdir = os.listdir
    real_exists = Path.exists
    listed: list[Path] = []
    probed_children: list[Path] = []

    def spy_listdir(path: str | os.PathLike[str] = ".") -> list[str]:
        listed.append(Path(path))
        return real_listdir(path)

    def spy_exists(self: Path, *, follow_symlinks: bool = True) -> bool:
        if self.parent == w.staging:
            probed_children.append(self)
        return real_exists(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "listdir", spy_listdir)
    monkeypatch.setattr(Path, "exists", spy_exists)

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert result.download.staging_subfolder == "Radiohead - OK Computer (1997) (2)"
    assert w.staging in listed
    assert probed_children == []


# --- check_downloads ------------------------------------------------------------------


async def queued(w: World) -> str:
    share_flac(w, "u")
    choice = await request_choice(w)
    result = await w.flow.choose(choice.choices[0].choice_id)
    assert isinstance(result, Queued)
    return result.download.id


async def test_a_download_in_progress_reports_percent_and_speed(tmp_path: Path):
    w = world(tmp_path)
    dl = await queued(w)
    [batch] = w.slskd.queued
    w.slskd.progress(batch, "01 - Airbag.flac", TransferPhase.SUCCEEDED, 30_000_000, 2_000_000)
    w.slskd.progress(
        batch, "02 - Paranoid Android.flac", TransferPhase.IN_PROGRESS, 15_000_000, 1_500_000
    )

    [report] = await w.flow.check_downloads()

    assert report.download.id == dl
    assert report.state == "in_progress"
    assert report.percent == 50.0
    assert report.speed == 1_500_000


async def settled(w: World) -> str:
    dl = await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    return dl


async def test_a_succeeded_download_is_filed_in_the_same_call(tmp_path: Path):
    w = world(tmp_path)
    await settled(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert report.percent == 100.0
    [call] = w.filer.calls
    assert call.folder == w.staging / "Radiohead - OK Computer (1997)"
    assert call.release.id == US
    assert report.library_paths == tuple(
        w.filer.ready / "Radiohead - OK Computer" / name
        for name in (
            "01 Airbag.flac",
            "02 Paranoid Android.flac",
            "03 Subterranean Homesick Alien.flac",
        )
    )
    assert report.notes == ()


async def test_a_filed_download_is_no_longer_followed(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    [filed] = await w.flow.check_downloads()
    assert filed.state == "filed"

    assert await w.flow.check_downloads() == []
    [retained] = await w.flow.check_downloads(download_ids=[dl])
    assert retained == filed


async def test_settled_download_report_expires_after_24_hours(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    [filed] = await w.flow.check_downloads()

    w.clock.advance(24 * 3600 - 1)
    assert await w.flow.check_downloads(download_ids=[dl]) == [filed]

    w.clock.advance(1)
    with pytest.raises(NotFound):
        await w.flow.check_downloads(download_ids=[dl])


async def test_settled_download_cache_evicts_oldest_past_200(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "alice")
    ids: list[str] = []
    for _ in range(201):
        [res] = await w.flow.request([RequestItem(mbid=US)], allow_duplicate=True)
        assert isinstance(res, Queued)
        w.slskd.complete(list(w.slskd.queued)[-1])
        [report] = await w.flow.check_downloads(download_ids=[res.download.id])
        assert report.state == "filed"
        ids.append(res.download.id)

    with pytest.raises(NotFound):
        await w.flow.check_downloads(download_ids=[ids[0]])
    [second] = await w.flow.check_downloads(download_ids=[ids[1]])
    assert second.state == "filed"
    [latest] = await w.flow.check_downloads(download_ids=[ids[-1]])
    assert latest.state == "filed"


async def test_cancelling_check_downloads_mid_filing_still_commits_settled_report(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    w.filer.hold = anyio.Event()
    w.filer.entered = anyio.Event()

    async def check_with_cancel(scope_holder: list[anyio.CancelScope]) -> None:
        with anyio.CancelScope() as scope:
            scope_holder.append(scope)
            await w.flow.check_downloads(download_ids=[dl])

    scopes: list[anyio.CancelScope] = []
    async with anyio.create_task_group() as tg:
        tg.start_soon(check_with_cancel, scopes)
        await w.filer.entered.wait()
        scopes[0].cancel()
        w.filer.hold.set()

    assert await w.flow.check_downloads() == []
    [report] = await w.flow.check_downloads(download_ids=[dl])
    assert report.state == "filed"
    assert report.library_paths


async def test_filing_enrichment_uses_single_attempt_with_10s_timeout_and_falls_back(
    tmp_path: Path,
):
    w = world(tmp_path)
    dl = await settled(w)
    w.mb.lookup_calls.clear()
    w.mb.lookup_error = ServiceUnavailable("musicbrainz", "request failed: ReadTimeout")

    [report] = await w.flow.check_downloads(download_ids=[dl])

    assert report.state == "filed"
    assert w.mb.lookup_calls == [(US, False, 10.0)]


async def test_a_download_is_followed_after_a_restart(tmp_path: Path):
    w = world(tmp_path)
    dl = await queued(w)
    [batch] = w.slskd.queued
    w.restart()
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.download.id == dl
    assert report.state == "filed"
    assert w.filer.calls[0].release.id == US


async def test_a_retried_download_is_followed_after_a_restart(tmp_path: Path):
    w = world(tmp_path)
    dl = await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    [retrying] = await w.flow.check_downloads()
    assert retrying.state == "retrying"
    w.restart()
    w.slskd.complete(retrying.download.batch_id)

    [report] = await w.flow.check_downloads(download_ids=[dl])

    assert report.state == "filed"
    assert len(w.filer.calls) == 1


async def test_a_restart_keeps_two_downloads_of_one_release_in_separate_folders(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "u")
    share_flac(w, "v")
    choice = await request_choice(w)
    first = await w.flow.choose(choice.choices[0].choice_id)
    w.restart()

    again = await request_choice(w, allow_duplicate=True)
    second = await w.flow.choose(again.choices[0].choice_id)

    assert isinstance(first, Queued)
    assert isinstance(second, Queued)
    assert first.download.staging_subfolder != second.download.staging_subfolder


async def test_overlapping_checks_file_a_download_once_and_both_see_it_filed(tmp_path: Path):
    w = world(tmp_path)
    await settled(w)
    w.filer.hold = anyio.Event()
    reports: list[DownloadReport] = []

    async def check() -> None:
        reports.extend(await w.flow.check_downloads())

    async with anyio.create_task_group() as tg:
        tg.start_soon(check)
        tg.start_soon(check)
        await anyio.wait_all_tasks_blocked()
        w.filer.hold.set()

    assert len(w.filer.calls) == 1
    first, second = reports
    assert first.state == second.state == "filed"
    assert first.library_paths == second.library_paths
    assert await w.flow.check_downloads() == []


async def test_a_weak_match_is_flagged_and_held_in_staging(tmp_path: Path):
    w = world(tmp_path)
    await settled(w)
    w.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")

    [report] = await w.flow.check_downloads()

    assert report.state == "flagged"
    assert report.flag == "weak-match"
    assert report.detail == "weak match (0.30): 1 Track(s) of the Release missing"
    assert report.path == w.staging / "Radiohead - OK Computer (1997)"
    assert report.library_paths == ()
    assert await w.flow.check_downloads() == [], "reported once, not re-filed on every check"


async def test_files_in_a_tier_the_user_rejected_get_a_quality_mismatch_note(tmp_path: Path):
    w = world(tmp_path, quality=(QualityTier.FLAC,))
    await settled(w)
    w.filer.bit_depth = 24

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [note] = report.notes
    assert note.kind == "quality-mismatch"
    assert "flac-24" in note.message
    assert note.paths == report.library_paths


async def test_files_in_an_accepted_tier_get_no_quality_note(tmp_path: Path):
    w = world(tmp_path, quality=(QualityTier.FLAC, QualityTier.FLAC_24))
    await settled(w)
    w.filer.bit_depth = 24

    [report] = await w.flow.check_downloads()

    assert report.notes == ()


async def test_a_clash_in_the_library_gets_a_path_collision_note_with_both_paths(
    tmp_path: Path,
):
    w = world(tmp_path)
    await settled(w)
    w.filer.collide_first = True

    [report] = await w.flow.check_downloads()

    [note] = report.notes
    assert note.kind == "path-collision"
    existing, filed = note.paths
    assert filed == report.library_paths[0]
    assert existing.name == "01 Airbag.flac"
    assert filed.name == "01 Airbag.1.flac"


async def test_files_that_would_not_leave_staging_get_a_note_and_are_not_filed_again(
    tmp_path: Path,
):
    w = world(tmp_path)
    dl = await settled(w)
    w.filer.stuck_in_staging = True

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [note] = report.notes
    assert note.kind == "staging-leftover"
    assert note.paths
    assert all(p.parent == report.path for p in note.paths)
    assert await w.flow.check_downloads() == []
    assert await w.flow.check_downloads(download_ids=[dl]) == [report]
    assert len(w.filer.calls) == 1


async def test_a_filing_failure_keeps_the_download_to_try_again(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    w.filer.fail("beets could not file the Release: disk full")

    [report] = await w.flow.check_downloads()

    assert report.state == "filing_failed"
    assert report.detail is not None
    assert "disk full" in report.detail
    w.filer.fail("")
    [retried] = await w.flow.check_downloads(download_ids=[dl])
    assert retried.state == "filed"


async def test_a_filing_failure_that_left_files_in_the_library_is_not_retried(tmp_path: Path):
    w = world(tmp_path)
    dl = await settled(w)
    leftover = w.filer.ready / "Radiohead/OK Computer/01 Airbag.flac"
    w.filer.fail("beets could not file the Release: disk full", leftovers=(leftover,))

    [report] = await w.flow.check_downloads()

    assert report.state == "filing_failed"
    assert report.detail is not None
    assert str(leftover) in report.detail
    assert "re-request" in report.detail
    assert await w.flow.check_downloads() == []
    assert await w.flow.check_downloads(download_ids=[dl]) == [report]
    assert len(w.filer.calls) == 1


async def test_succeeded_waits_for_the_files_to_reach_staging(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch, write_files=False)

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert any("not in the Staging folder" in f.reason for f in report.failures)
    assert w.clock.sleeps, "re-checks briefly before giving up"


async def test_a_succeeded_file_slskd_could_not_move_fails_with_slskds_reason(tmp_path: Path):
    w = world(tmp_path)
    await settled(w)
    [batch] = w.slskd.queued
    w.slskd.succeed_unmoved(batch, "02 - Paranoid Android.flac", ACCESS_DENIED)

    [report] = await w.flow.check_downloads()
    [again] = await w.flow.check_downloads()

    assert report.state == "failed"
    [failure] = report.failures
    assert failure.filename == "02 - Paranoid Android.flac"
    assert ACCESS_DENIED in failure.reason
    assert report.flag is None
    assert again.state == "failed"
    assert w.filer.calls == [], "never filed"
    assert len(w.slskd.queued) == 1, "never retried"


async def test_a_download_failed_for_a_file_slskd_could_not_move_is_not_re_checked(
    tmp_path: Path,
):
    w = world(tmp_path)
    await settled(w)
    [batch] = w.slskd.queued
    w.slskd.succeed_unmoved(batch, PARANOID, ACCESS_DENIED)
    await w.flow.check_downloads()
    waited = len(w.clock.sleeps)

    [again] = await w.flow.check_downloads()

    assert again.state == "failed"
    assert [f.filename for f in again.failures] == [PARANOID]
    assert len(w.clock.sleeps) == waited, "the brief re-check runs once, not on every check"


async def test_a_file_that_reaches_staging_during_the_re_check_is_filed(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch, write_files=False)
    w.clock.at(w.clock.monotonic() + 1, lambda: w.slskd.complete(batch))

    [report] = await w.flow.check_downloads()

    assert report.state == "filed", report.failures
    assert w.clock.sleeps, "found on a re-check, not the first look"


async def test_a_file_that_reaches_staging_after_failing_is_filed_on_next_check(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch, write_files=False)

    [first] = await w.flow.check_downloads()
    assert first.state == "failed"
    assert any("not in the Staging folder" in f.reason for f in first.failures)
    waited = len(w.clock.sleeps)

    w.slskd.complete(batch)
    [recovered] = await w.flow.check_downloads()

    assert recovered.state == "filed", recovered.failures
    assert len(w.clock.sleeps) == waited, "re-check sleeps only once per settled batch"


async def test_with_no_retries_a_failed_file_goes_straight_to_fallback(tmp_path: Path):
    w = world(tmp_path, retry_failed_files=0)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    w.slskd.fail(
        batch, "02 - Paranoid Android.flac", TransferPhase.ERRORED, "Remote connection closed"
    )

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    [failure] = report.failures
    assert failure.filename == "02 - Paranoid Android.flac"
    assert failure.reason.startswith("errored")
    assert "Remote connection closed" in failure.reason


# --- Failures, step 1: retry from the same Candidate ---------------------------------

PARANOID = "02 - Paranoid Android.flac"


async def test_an_errored_file_is_re_posted_alone_and_the_rest_are_kept(tmp_path: Path):
    w = world(tmp_path)
    dl = await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    w.slskd.fail(batch, PARANOID, TransferPhase.ERRORED, "Remote connection closed")
    kept = sorted(p.name for p in (w.staging / "Radiohead - OK Computer (1997)").iterdir())

    [report] = await w.flow.check_downloads()

    assert report.state == "retrying"
    assert [f.filename for f in report.failures] == [PARANOID]
    first, retry = w.slskd.queued.values()
    assert retry.username == first.username
    assert retry.destination == first.destination
    [file] = retry.files
    assert file.basename == PARANOID
    assert file.size == next(f.size for f in first.files if f.basename == PARANOID)
    folder = w.staging / "Radiohead - OK Computer (1997)"
    assert sorted(p.name for p in folder.iterdir()) == kept
    assert w.filer.calls == [], "a partial Release is never filed"

    w.slskd.complete(list(w.slskd.queued)[1])
    [report] = await w.flow.check_downloads()

    assert report.download.id == dl
    assert report.state == "filed", report.failures


async def failed_once(w: World, phase: TransferPhase, exception: str) -> str:
    """A queued Download whose batch settled with Paranoid Android in `phase`."""
    dl = await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    w.slskd.fail(batch, PARANOID, phase, exception)
    return dl


@pytest.mark.parametrize(
    ("phase", "exception"),
    [
        (TransferPhase.ERRORED, "Remote connection closed"),
        (TransferPhase.TIMED_OUT, "Inactivity timeout of 15000 milliseconds was reached"),
        (TransferPhase.REJECTED_QUEUE_FULL, "Too many files"),
        (TransferPhase.REJECTED_QUEUE_FULL, "Too many megabytes"),
    ],
)
async def test_a_retryable_failure_is_retried(tmp_path: Path, phase: TransferPhase, exception: str):
    w = world(tmp_path)
    await failed_once(w, phase, exception)

    [report] = await w.flow.check_downloads()

    assert report.state == "retrying"
    assert report.flag is None
    assert len(w.slskd.queued) == 2


@pytest.mark.parametrize(
    ("phase", "exception"),
    [
        (TransferPhase.REJECTED, "File not shared."),
        (TransferPhase.REJECTED, "Banned"),
        (TransferPhase.REJECTED, "Transfer rejected: Too many files this week"),
        (TransferPhase.REJECTED, "Transfer rejected: Too many megabytes today"),
        (TransferPhase.ABORTED, "Transfer aborted"),
        (TransferPhase.CANCELLED, "Operation cancelled"),
        (TransferPhase.UNKNOWN_FAILURE, "A final state slskd-mcp doesn't know"),
    ],
)
async def test_a_failure_that_is_not_retryable_goes_straight_to_fallback(
    tmp_path: Path, phase: TransferPhase, exception: str
):
    w = world(tmp_path)
    await failed_once(w, phase, exception)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert report.flag is None
    assert [f.filename for f in report.failures] == [PARANOID]
    assert exception in report.failures[0].reason
    assert len(w.slskd.queued) == 1, "nothing re-posted"
    assert w.filer.calls == []


async def test_one_failure_that_is_not_retryable_means_nothing_is_retried(tmp_path: Path):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    [batch] = w.slskd.queued
    w.slskd.fail(batch, "01 - Airbag.flac", TransferPhase.REJECTED, "File not shared.")

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert sorted(f.filename for f in report.failures) == ["01 - Airbag.flac", PARANOID]
    assert len(w.slskd.queued) == 1


async def test_a_file_slskd_could_not_move_fails_the_download_unretried_beside_a_retryable_failure(
    tmp_path: Path,
):
    """A permissions error would fail again from any uploader, so it fails the Download
    straight away, even beside a failure that could be retried."""
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    [batch] = w.slskd.queued
    w.slskd.succeed_unmoved(batch, "01 - Airbag.flac", ACCESS_DENIED)

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert sorted(f.filename for f in report.failures) == ["01 - Airbag.flac", PARANOID]
    assert len(w.slskd.queued) == 1, "nothing re-posted"
    assert w.filer.calls == []
    assert report.flag is None


async def test_a_retry_underway_is_reported_as_retrying(tmp_path: Path):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    await w.flow.check_downloads()
    retry = list(w.slskd.queued)[1]
    w.slskd.progress(retry, PARANOID, TransferPhase.IN_PROGRESS, 15_000_000, 1_000_000)

    [report] = await w.flow.check_downloads()

    assert report.state == "retrying"
    total = 30_000_000 * len(TRACKS)
    assert report.percent == round(100 * (total - 15_000_000) / total, 1)
    assert report.speed == 1_000_000


async def test_a_file_that_fails_again_after_its_last_retry_falls_back(
    tmp_path: Path,
):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    await w.flow.check_downloads()
    retry = list(w.slskd.queued)[1]
    w.slskd.fail(retry, PARANOID, TransferPhase.TIMED_OUT, "Inactivity timeout")

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert [f.filename for f in report.failures] == [PARANOID]
    assert "Inactivity timeout" in report.failures[0].reason
    assert len(w.slskd.queued) == 2
    assert w.filer.calls == []


async def test_retry_failed_files_sets_how_many_times_a_file_is_retried(tmp_path: Path):
    w = world(tmp_path, retry_failed_files=2)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    for _ in range(2):
        [report] = await w.flow.check_downloads()
        assert report.state == "retrying"
        w.slskd.fail(list(w.slskd.queued)[-1], PARANOID, TransferPhase.ERRORED, "closed")

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert len(w.slskd.queued) == 3


async def test_an_uploader_gone_offline_before_the_retry_ends_the_candidate(tmp_path: Path):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    w.slskd.go_offline("u")

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable", "nobody else shares it"
    assert await w.flow.check_downloads() == [], "reported once"
    assert len(w.slskd.queued) == 1


async def test_wait_seconds_keeps_polling_through_a_retry(tmp_path: Path):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    w.slskd.complete_at("batch-2", w.clock.monotonic() + 10)

    [report] = await w.flow.check_downloads(wait_seconds=30)

    assert report.state == "filed", report.failures


async def test_overlapping_checks_retry_a_failed_file_once(tmp_path: Path):
    w = world(tmp_path)
    await failed_once(w, TransferPhase.ERRORED, "Remote connection closed")
    release_queueing = w.slskd.hold_queueing()
    reports: list[DownloadReport] = []

    async def check() -> None:
        reports.extend(await w.flow.check_downloads())

    async with anyio.create_task_group() as tg:
        tg.start_soon(check)
        tg.start_soon(check)
        await anyio.wait_all_tasks_blocked()
        release_queueing.set()

    assert [r.state for r in reports] == ["retrying", "retrying"]
    assert len(w.slskd.queued) == 2


async def test_a_file_that_failed_to_enqueue_falls_back(tmp_path: Path):
    w = world(tmp_path)
    w.slskd.fail_enqueue("03 - Subterranean Homesick Alien.flac")
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "unavailable"
    assert [f.filename for f in report.failures] == ["03 - Subterranean Homesick Alien.flac"]


async def test_a_retrying_transfer_is_not_settled(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    w.slskd.progress(batch, "02 - Paranoid Android.flac", TransferPhase.QUEUED_LOCALLY, 0)

    [report] = await w.flow.check_downloads()

    assert report.state == "in_progress"


async def test_wait_seconds_polls_until_something_settles(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete_at(batch, w.clock.monotonic() + 7)
    start = w.clock.monotonic()

    [report] = await w.flow.check_downloads(wait_seconds=20)

    assert report.state == "filed"
    assert 7 <= w.clock.monotonic() - start < 20


async def test_wait_seconds_is_capped_at_thirty(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    start = w.clock.monotonic()

    [report] = await w.flow.check_downloads(wait_seconds=600)

    assert report.state == "in_progress"
    assert w.clock.monotonic() - start <= 30


async def test_check_downloads_can_pick_downloads_by_id(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "u")
    [a] = await w.flow.request([RequestItem(mbid=US)])
    await w.flow.request([RequestItem(mbid=US)])
    assert isinstance(a, Queued)

    reports = await w.flow.check_downloads(download_ids=[a.download.id])

    assert [r.download.id for r in reports] == [a.download.id]


async def test_an_unknown_download_id_is_not_found(tmp_path: Path):
    w = world(tmp_path)

    with pytest.raises(NotFound):
        await w.flow.check_downloads(download_ids=["dl-nope"])


async def test_an_uploader_gone_offline_before_queueing_leaves_nothing_else_unavailable(
    tmp_path: Path,
):
    w = world(tmp_path)
    share_flac(w, "u")
    choice = await request_choice(w)
    w.slskd.go_offline("u")

    result = await w.flow.choose(choice.choices[0].choice_id)

    assert isinstance(result, UnavailableItem)
    assert w.slskd.queued == {}


async def test_a_near_miss_from_the_first_search_survives_an_empty_retry(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "partial", tracks=TRACKS[:2], folder="@@partial\\Radiohead\\OK Computer")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, UnavailableItem)
    assert result.near_miss is not None
    assert result.near_miss.username == "partial"


async def two_disc_download_with_clashing_names(w: World) -> str:
    two_discs = Release(
        id=US,
        title="OK Computer",
        artist="Radiohead",
        date="1997-07-01",
        country="US",
        release_group_id="rg-2",
        medium_count=2,
        tracks=(Track(1, 1, "Airbag", 284_000, "r1"), Track(2, 1, "Lull", 200_000, "r2")),
        release_group_genres=GENRES,
    )
    w.mb.add(two_discs)
    base = "@@u\\Radiohead\\OK Computer (1997)"
    w.slskd.share(
        "u",
        [
            *folder_of(("Airbag", 284), folder=f"{base}\\CD1"),
            *folder_of(("Airbag", 200), folder=f"{base}\\CD2"),
        ],
    )
    choice = await request_choice(w)
    await w.flow.choose(choice.choices[0].choice_id)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    return batch


async def test_a_multi_disc_download_with_clashing_names_succeeds(tmp_path: Path):
    w = world(tmp_path)
    await two_disc_download_with_clashing_names(w)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed", report.failures


async def test_a_missing_file_with_a_clashing_name_is_noticed(tmp_path: Path):
    w = world(tmp_path)
    await two_disc_download_with_clashing_names(w)
    (w.staging / "Radiohead - OK Computer (1997)" / "01 - Airbag_1.flac").unlink()

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"


async def test_files_with_a_clashing_name_slskd_could_not_move_keep_their_own_reasons(
    tmp_path: Path,
):
    w = world(tmp_path)
    batch = await two_disc_download_with_clashing_names(w)
    w.slskd.succeed_unmoved(batch, "CD1\\01 - Airbag.flac", "Access to the path 'CD1' is denied.")
    w.slskd.succeed_unmoved(batch, "CD2\\01 - Airbag.flac", "Access to the path 'CD2' is denied.")
    for staged in (w.staging / "Radiohead - OK Computer (1997)").iterdir():
        staged.unlink()

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    reasons = sorted(f.reason for f in report.failures)
    assert len(reasons) == 2
    assert "'CD1' is denied." in reasons[0]
    assert "'CD2' is denied." in reasons[1]


async def test_a_request_by_mbid_offers_only_folders_that_fit_it(tmp_path: Path):
    w = world(tmp_path)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "japan", tracks=japan_tracks)
    w.slskd.share("exact", mp3s("@@exact\\Radiohead\\OK Computer (1997)"))

    choice = await request_choice(w)

    assert [c.candidate.username for c in choice.choices] == ["exact"]
    assert not choice.choices[0].candidate.edition_switched


async def test_filing_fetches_rich_release_metadata_from_musicbrainz_before_tagging(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    w.mb.lookups.clear()
    rich = replace(
        w.mb.releases[US],
        asin="B000002UJQ",
        disambiguation="US reissue",
        tracks=tuple(
            replace(t, isrc=f"GBAYE970137{i}") for i, t in enumerate(w.mb.releases[US].tracks)
        ),
    )
    w.mb.add(rich)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    assert w.mb.lookups == [US]
    [call] = w.filer.calls
    assert call.release.asin == "B000002UJQ"
    assert call.release.disambiguation == "US reissue"
    assert call.release.tracks[0].isrc == "GBAYE9701370"


async def test_filing_falls_back_to_stored_release_when_musicbrainz_is_unreachable(tmp_path: Path):
    w = world(tmp_path)
    dl_id = await queued(w)
    stored = w.services.store.download(dl_id)
    assert stored is not None
    w.mb.lookup_error = ServiceUnavailable("musicbrainz", "down")
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "filed"
    [call] = w.filer.calls
    assert call.release == stored.release


async def test_request_release_appends_fallback_hint_on_musicbrainz_503(tmp_path: Path):
    w = world(tmp_path)
    w.mb.search_error = ServiceUnavailable(
        "musicbrainz", "busy: still answering 503 after backing off", status_code=503
    )

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])

    assert isinstance(result, ItemError)
    assert result.service == "musicbrainz"
    assert "musicbrainz.org" in result.message
    assert "mbid" in result.message


async def test_request_release_omits_503_hint_when_mbid_is_set(tmp_path: Path):
    w = world(tmp_path)
    w.mb.lookup_error = ServiceUnavailable(
        "musicbrainz", "busy: still answering 503 after backing off", status_code=503
    )

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, ItemError)
    assert "musicbrainz.org" not in result.message


async def test_request_release_appends_track_fallback_hint_on_musicbrainz_503(tmp_path: Path):
    w = world(tmp_path)
    w.mb.search_error = ServiceUnavailable(
        "musicbrainz", "busy: still answering 503 after backing off", status_code=503
    )

    [result] = await w.flow.request([RequestItem(artist="Radiohead", track="Paranoid Android")])

    assert isinstance(result, ItemError)
    assert "musicbrainz.org" in result.message
    assert "mbid" in result.message
    assert "track" in result.message


async def test_request_release_omits_503_hint_on_non_503_musicbrainz_error(tmp_path: Path):
    w = world(tmp_path)
    w.mb.search_error = ServiceUnavailable("musicbrainz", "request failed: ConnectError")

    [result] = await w.flow.request([RequestItem(artist="Radiohead", release="OK Computer")])

    assert isinstance(result, ItemError)
    assert "musicbrainz.org" not in result.message


async def test_request_by_mbid_with_track_picks_exact_normalized_match(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "flacfan")

    [result] = await w.flow.request(
        [RequestItem(mbid=US, track="paranoid android")], auto_download=True
    )

    assert isinstance(result, Queued)
    assert result.download.track is not None
    assert result.download.track.title == "Paranoid Android"
    assert len(w.slskd.queued[result.download.batch_id].files) == 1


async def test_request_by_mbid_with_track_picks_unique_substring_match(tmp_path: Path):
    w = world(tmp_path)
    tracks = (
        ("Opening", 240),
        ("KOMM, SÜSSER TOD (M-10 Director's Edit. Version)", 240),
        ("Ending", 240),
    )
    release = replace(
        ok_computer(),
        id=US,
        artist="Shiro Sagisu",
        title="The End of Evangelion",
        tracks=tuple(
            Track(1, i + 1, name, length * 1000, f"rec-{i + 1}")
            for i, (name, length) in enumerate(tracks)
        ),
    )
    w.mb.add(release)
    share_flac(w, "flacfan", tracks=tracks, folder="@@flacfan\\Shiro Sagisu\\The End of Evangelion")

    [result] = await w.flow.request(
        [RequestItem(mbid=US, track="Komm, süsser Tod")], auto_download=True
    )

    assert isinstance(result, Queued)
    assert result.download.track is not None
    assert result.download.track.title == "KOMM, SÜSSER TOD (M-10 Director's Edit. Version)"
    assert len(w.slskd.queued[result.download.batch_id].files) == 1


async def test_request_by_mbid_with_track_returns_not_found_on_multiple_substring_matches(
    tmp_path: Path,
):
    w = world(tmp_path)
    tracks = (
        ("Opening", 240),
        ("Komm, süsser Tod (Original)", 240),
        ("Komm, süsser Tod (Remix)", 240),
    )
    release = replace(
        ok_computer(),
        id=US,
        artist="Shiro Sagisu",
        title="The End of Evangelion",
        tracks=tuple(
            Track(1, i + 1, name, length * 1000, f"rec-{i + 1}")
            for i, (name, length) in enumerate(tracks)
        ),
    )
    w.mb.add(release)

    [result] = await w.flow.request([RequestItem(mbid=US, track="Komm, süsser Tod")])

    assert isinstance(result, NotFoundItem)
    assert "Komm, süsser Tod (Original)" in result.reason
    assert "Komm, süsser Tod (Remix)" in result.reason


async def test_request_by_mbid_with_track_returns_not_found_on_zero_matches(
    tmp_path: Path,
):
    w = world(tmp_path)

    [result] = await w.flow.request([RequestItem(mbid=US, track="Nonexistent Song")])

    assert isinstance(result, NotFoundItem)
    assert "Radiohead" in result.reason
    assert "OK Computer" in result.reason
    assert "Airbag" in result.reason
    assert "Paranoid Android" in result.reason


async def test_request_by_mbid_with_track_caps_listed_tracks_for_large_release(tmp_path: Path):
    w = world(tmp_path)
    large_tracks = tuple(
        Track(1, i + 1, f"Track {i + 1:02d}", 180_000, f"rec-{i + 1}") for i in range(30)
    )
    release = replace(ok_computer(), id=US, title="Huge Box Set", tracks=large_tracks)
    w.mb.add(release)

    [result] = await w.flow.request([RequestItem(mbid=US, track="Missing")])

    assert isinstance(result, NotFoundItem)
    assert "Huge Box Set" in result.reason
    assert "Track 01" in result.reason
    assert "Track 30" not in result.reason
    assert "more" in result.reason


async def test_single_track_download_reports_and_files_recording_genres(tmp_path: Path):
    w = world(tmp_path)
    base = ok_computer()
    tracks = (
        replace(base.tracks[0], genres=(Genre("shoegaze", 4), Genre("dream pop", 2))),
        *base.tracks[1:],
    )
    release = replace(base, tracks=tracks)
    w.mb.add(release)
    w.slskd.share("alice", folder_of(*TRACKS, folder=r"@@alice\Radiohead\OK Computer (1997)"))

    [queued] = await w.flow.request(
        [RequestItem(mbid=release.id, track="Airbag")], auto_download=True
    )
    assert isinstance(queued, Queued)
    assert queued.download.genres == ("shoegaze", "dream pop")

    w.slskd.complete(queued.download.batch_id)
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"
    assert report.download.genres == ("shoegaze", "dream pop")
    assert w.filer.calls[-1].track_genres == {tracks[0].recording_id: ("shoegaze", "dream pop")}


async def test_full_release_download_reports_release_genres_and_passes_track_genres(tmp_path: Path):
    w = world(tmp_path)
    base = ok_computer()
    tracks = (
        replace(base.tracks[0], genres=(Genre("shoegaze", 4),)),
        *base.tracks[1:],
    )
    release = replace(base, tracks=tracks)
    w.mb.add(release)
    w.slskd.share("alice", folder_of(*TRACKS, folder=r"@@alice\Radiohead\OK Computer (1997)"))

    [queued] = await w.flow.request([RequestItem(mbid=release.id)], auto_download=True)
    assert isinstance(queued, Queued)
    assert queued.download.genres == ("alternative rock", "art rock", "electronic")

    w.slskd.complete(queued.download.batch_id)
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"
    assert report.download.genres == ("alternative rock", "art rock", "electronic")
    assert w.filer.calls[-1].track_genres == {tracks[0].recording_id: ("shoegaze",)}


async def test_thin_genre_retry_passes_per_track_recording_genres_to_retag(tmp_path: Path):
    w = world(tmp_path)
    base = ok_computer()
    tracks = (
        replace(base.tracks[0], genres=(Genre("shoegaze", 3),)),
        *base.tracks[1:],
    )
    thin_release = replace(base, release_group_genres=(), genres=(), tracks=tracks)
    w.mb.add(thin_release)
    w.slskd.share("alice", folder_of(*TRACKS, folder=r"@@alice\Radiohead\OK Computer (1997)"))

    [queued] = await w.flow.request(
        [RequestItem(mbid=thin_release.id, genres=("indie rock",))], auto_download=True
    )
    assert isinstance(queued, Queued)
    assert queued.thin_genre is not None
    flag_id = queued.thin_genre.flag_id
    assert flag_id is not None

    w.slskd.complete(queued.download.batch_id)
    [report] = await w.flow.check_downloads()
    assert report.state == "filed"

    rich_release = replace(
        thin_release,
        release_group_genres=(Genre("art rock", 5), Genre("alternative rock", 3)),
    )
    w.mb.add(rich_release)
    await w.flow.manage_pending("retry", ids=[flag_id])

    assert w.filer.retags
    assert w.filer.retag_track_genres[-1] == {tracks[0].recording_id: ("shoegaze",)}


async def test_mixed_script_title_falls_back_to_latin_only_search(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    la_vaguelette = Release(
        id="44444444-4444-4444-4444-444444444444",
        title="原神 さざ波 La vaguelette Original Game Soundtrack",
        artist="HOYO-MiX",
        date="2023-11-13",
        country="XW",
        medium_count=1,
        release_group_id="55555555-5555-5555-5555-555555555555",
        release_group_genres=(Genre("soundtrack", 5), Genre("classical", 3)),
        tracks=(
            Track(
                1,
                1,
                "さざ波 La vaguelette",
                150_000,
                "rec-lv-1",
            ),
            Track(
                1,
                2,
                "さざ波 La vaguelette (伴奏ver.)",
                150_000,
                "rec-lv-2",
            ),
        ),
    )
    w.mb.add(la_vaguelette)
    w.slskd.share(
        "sharer",
        [
            SharedFile(
                filename="Music\\La vaguelette\\01 - La vaguelette.flac",
                size=18_000_000,
                extension="flac",
                bit_depth=16,
                sample_rate=44100,
                length_s=150,
            ),
            SharedFile(
                filename="Music\\La vaguelette\\02 - La vaguelette (Instrumental).flac",
                size=18_000_000,
                extension="flac",
                bit_depth=16,
                sample_rate=44100,
                length_s=150,
            ),
        ],
    )

    [result] = await w.flow.request(
        [RequestItem(mbid=la_vaguelette.id, track="さざ波 La vaguelette")],
        auto_download=True,
    )

    assert isinstance(result, Queued)
    assert "La vaguelette" in w.slskd.searches


def mp3s(folder: str) -> list[SharedFile]:
    return [
        SharedFile(
            filename=f"{folder}\\{i + 1:02d} - {name}.mp3",
            size=9_000_000,
            extension="mp3",
            bit_rate=320,
            is_variable_bit_rate=False,
            length_s=length,
        )
        for i, (name, length) in enumerate(TRACKS)
    ]
