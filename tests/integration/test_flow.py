from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from slskd_mcp.config import Config, DownloadConfig, PathsConfig, SlskdConfig
from slskd_mcp.domain import QualityTier, Release, SharedFile, Track, TransferPhase
from slskd_mcp.errors import NotFound
from slskd_mcp.flow import (
    ChoiceExpired,
    Flow,
    NeedsChoice,
    NotFoundItem,
    Queued,
    QueueFailed,
    RequestItem,
    Services,
    Unavailable,
)
from tests.fakes.clock import FakeClock
from tests.fakes.musicbrainz import FakeMusicBrainz
from tests.fakes.releases import JP, TRACKS, US, ok_computer
from tests.fakes.slskd import FakeSlskd, folder_of

pytestmark = pytest.mark.anyio


@dataclass
class World:
    flow: Flow
    slskd: FakeSlskd
    mb: FakeMusicBrainz
    clock: FakeClock
    downloads: Path

    @property
    def staging(self) -> Path:
        return self.downloads / "slskd-mcp"


def world(tmp_path: Path, *, auto_download: bool = False, shortlist_size: int = 5) -> World:
    clock = FakeClock()
    downloads = tmp_path / "downloads"
    downloads.mkdir(parents=True)
    slskd = FakeSlskd(downloads, clock)
    mb = FakeMusicBrainz()
    mb.add(ok_computer())
    config = Config(
        auto_download=auto_download,
        slskd=SlskdConfig(url="http://slskd", api_key="k"),
        paths=PathsConfig(slskd_downloads=str(downloads)),
        download=DownloadConfig(
            quality=(QualityTier.FLAC, QualityTier.MP3_320), shortlist_size=shortlist_size
        ),
    )
    services = Services(config=config, slskd=slskd, musicbrainz=mb, clock=clock)
    return World(Flow(lambda: services), slskd, mb, clock, downloads)


def share_flac(
    w: World, user: str, *, queue: int = 0, tracks=TRACKS, folder: str | None = None
) -> None:
    w.slskd.share(
        user,
        folder_of(*tracks, folder=folder or f"@@{user}\\Radiohead\\OK Computer (1997)"),
        queue=queue,
    )


async def request_choice(w: World) -> NeedsChoice:
    [result] = await w.flow.request([RequestItem(mbid=US)])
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

    assert isinstance(result, Unavailable)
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


async def test_an_edition_switch_queues_the_release_the_folder_fits(tmp_path: Path):
    w = world(tmp_path)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "u", tracks=japan_tracks)

    choice = await request_choice(w)
    [only] = choice.choices
    assert only.candidate.edition_switched
    result = await w.flow.choose(only.choice_id)

    assert isinstance(result, Queued)
    assert result.download.release.id == JP
    [call] = w.slskd.queued.values()
    assert call.external_id == JP


async def test_two_downloads_of_one_release_get_separate_staging_folders(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    share_flac(w, "u")

    [first] = await w.flow.request([RequestItem(mbid=US)])
    [second] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(first, Queued) and isinstance(second, Queued)
    assert first.download.staging_subfolder != second.download.staging_subfolder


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


async def test_a_settled_download_with_its_files_in_staging_succeeded(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "succeeded"
    assert report.percent == 100.0
    assert report.path == w.staging / "Radiohead - OK Computer (1997)"


async def test_succeeded_waits_for_the_files_to_reach_staging(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch, write_files=False)

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    assert any("not in the Staging folder" in f.reason for f in report.failures)
    assert w.clock.sleeps, "re-checks briefly before giving up"


async def test_a_settled_download_with_a_failed_file_failed(tmp_path: Path):
    w = world(tmp_path)
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)
    w.slskd.fail(
        batch, "02 - Paranoid Android.flac", TransferPhase.ERRORED, "Remote connection closed"
    )

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
    [failure] = report.failures
    assert failure.filename == "02 - Paranoid Android.flac"
    assert failure.reason.startswith("errored")
    assert "Remote connection closed" in failure.reason


async def test_a_file_that_failed_to_enqueue_fails_the_download(tmp_path: Path):
    w = world(tmp_path)
    w.slskd.fail_enqueue("03 - Subterranean Homesick Alien.flac")
    await queued(w)
    [batch] = w.slskd.queued
    w.slskd.complete(batch)

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"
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

    assert report.state == "succeeded"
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


async def test_an_uploader_gone_offline_before_queueing_is_reported(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "u")
    choice = await request_choice(w)
    w.slskd.go_offline("u")

    result = await w.flow.choose(choice.choices[0].choice_id)

    assert isinstance(result, QueueFailed)
    assert "offline" in result.reason


async def test_a_near_miss_from_the_first_search_survives_an_empty_retry(tmp_path: Path):
    w = world(tmp_path)
    share_flac(w, "partial", tracks=TRACKS[:2], folder="@@partial\\Radiohead\\OK Computer")

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Unavailable)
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

    assert report.state == "succeeded", report.failures


async def test_a_missing_file_with_a_clashing_name_is_noticed(tmp_path: Path):
    w = world(tmp_path)
    await two_disc_download_with_clashing_names(w)
    (w.staging / "Radiohead - OK Computer (1997)" / "01 - Airbag_1.flac").unlink()

    [report] = await w.flow.check_downloads()

    assert report.state == "failed"


async def test_auto_download_prefers_an_exact_fit_over_a_better_switched_edition(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "japan", tracks=japan_tracks)
    w.slskd.share("exact", mp3s("@@exact\\Radiohead\\OK Computer (1997)"))

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert result.download.candidate.username == "exact"
    assert result.download.release.id == US


async def test_auto_download_queues_a_switched_edition_when_nothing_fits_exactly(tmp_path: Path):
    w = world(tmp_path, auto_download=True)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "japan", tracks=japan_tracks)

    [result] = await w.flow.request([RequestItem(mbid=US)])

    assert isinstance(result, Queued)
    assert result.download.release.id == JP


async def test_confirm_first_still_ranks_by_quality_and_shows_the_switch(tmp_path: Path):
    w = world(tmp_path)
    japan_tracks = (*TRACKS, ("Polyethylene", 263))
    w.mb.add(ok_computer(JP, japan_tracks))
    share_flac(w, "japan", tracks=japan_tracks)
    w.slskd.share("exact", mp3s("@@exact\\Radiohead\\OK Computer (1997)"))

    choice = await request_choice(w)

    assert [c.candidate.username for c in choice.choices] == ["japan", "exact"]
    assert choice.choices[0].candidate.edition_switched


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
