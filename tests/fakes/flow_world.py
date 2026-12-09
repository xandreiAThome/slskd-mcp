"""The shared `flow` test world: fake clients, fake filer, fake clock, real Store."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from slskd_mcp.config import (
    Config,
    DiscogsConfig,
    DownloadConfig,
    OpenSubsonicConfig,
    PathsConfig,
    SlskdConfig,
)
from slskd_mcp.domain import (
    Candidate,
    Completeness,
    Download,
    QualityTier,
    Release,
    TransferPhase,
    UploaderStatus,
)
from slskd_mcp.flow import Flow, NeedsChoice, Queued, RequestItem, Services
from slskd_mcp.state import Store
from tests.fakes.clock import FakeClock
from tests.fakes.discogs import FakeDiscogs
from tests.fakes.filer import FakeFiler
from tests.fakes.musicbrainz import FakeMusicBrainz
from tests.fakes.releases import TRACKS, US, ok_computer
from tests.fakes.slskd import FakeSlskd, folder_of
from tests.fakes.subsonic import FakeSubsonic

PARANOID = "02 - Paranoid Android.flac"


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


def _candidate(release: Release) -> Candidate:
    return Candidate(
        username="u",
        folder="@@u\\Radiohead\\OK Computer (1997)",
        files=tuple(folder_of(*TRACKS, folder="@@u\\Radiohead\\OK Computer (1997)")),
        tier=QualityTier.FLAC,
        quality="FLAC 16-bit / 44.1 kHz",
        bit_depth_unknown=False,
        completeness=Completeness(3, 3, 1, ("cover.jpg",)),
        release=release,
        edition_switched=False,
        uploader_status=UploaderStatus(True, 0, 1_000_000),
    )


def seeded_download(w: World, **overrides: object) -> Download:
    """A Download saved straight into the world's Store, with a matching fake-slskd batch.

    Every field has a default, so a test passes only what it needs (`retries`,
    `awaiting_fallback`, `duplicate_of`, `missing_flag_id`, `filing_attempts`, ...). It is
    queued at the fake clock's now, so the stall rule does not fire before the test moves it,
    and `check_downloads` follows it as if it had been queued through `choose`.
    """
    release = cast(Release, overrides.pop("release", ok_computer()))
    candidate = cast(Candidate, overrides.pop("candidate", _candidate(release)))
    download = replace(
        Download(
            id="dl-seeded",
            batch_id="batch-seeded",
            release=release,
            candidate=candidate,
            staging_subfolder="Radiohead - OK Computer (1997)",
            enqueue_failures=(),
            queued_at=w.clock.now(),
        ),
        **cast(Any, overrides),
    )
    w.services.store.save_download(download)
    destination = f"{w.services.config.paths.staging_subdir}/{download.staging_subfolder}"
    w.slskd.register_batch(
        download.batch_id,
        download.candidate.username,
        download.candidate.files,
        destination=destination,
    )
    return download
