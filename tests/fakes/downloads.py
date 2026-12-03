"""A Download with every field set, for state tests."""

from __future__ import annotations

from datetime import UTC, datetime

from slskd_mcp.domain import (
    Candidate,
    Completeness,
    Download,
    EnqueueFailure,
    QualityTier,
    SharedFile,
    TopLevelGenre,
    TransferPhase,
    TransferStatus,
    UploaderStatus,
)
from tests.fakes.releases import ok_computer


def a_download(download_id: str = "dl-abc123", subfolder: str = "Radiohead - OK Computer (1997)"):
    release = ok_computer()
    files = tuple(
        SharedFile(f"@@u\\OK Computer\\0{i} - {t.title}.flac", 30_000_000, "flac", bit_depth=16)
        for i, t in enumerate(release.tracks, start=1)
    )
    candidate = Candidate(
        username="u",
        folder="@@u\\OK Computer",
        files=files,
        tier=QualityTier.FLAC,
        quality="FLAC 16-bit / 44.1 kHz",
        bit_depth_unknown=False,
        completeness=Completeness(3, 3, 1, ("cover.jpg",)),
        release=release,
        edition_switched=False,
        uploader_status=UploaderStatus(True, 0, 1_000_000),
    )
    return Download(
        id=download_id,
        batch_id="batch-1",
        release=release,
        candidate=candidate,
        staging_subfolder=subfolder,
        enqueue_failures=(EnqueueFailure("x.flac", "File not shared"),),
        queued_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        top_genre=TopLevelGenre("Unsorted"),
        genres=("Alternative Rock",),
        retries=1,
        arrived=(
            TransferStatus(
                files[0].filename, 30_000_000, TransferPhase.SUCCEEDED, 30_000_000, 1.5, None
            ),
        ),
    )
