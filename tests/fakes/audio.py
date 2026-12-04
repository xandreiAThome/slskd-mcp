"""Small tagged audio files in Staging, as an uploader would have shared them."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

import mutagen.flac

from slskd_mcp.domain import Release

AUDIO = Path(__file__).parent.parent / "fixtures" / "audio"
TRACK_LENGTH_MS = 1000
"""Every generated file is one second of silence."""


def stage_release(
    folder: Path,
    release: Release,
    *,
    bit_depth: int = 16,
    skip: Sequence[int] = (),
    release_mbid: str | None = None,
) -> list[Path]:
    """Write one tagged FLAC per Track into `folder`, leaving out the Track indexes in `skip`."""
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for i, track in enumerate(release.tracks):
        if i in skip:
            continue
        path = folder / f"{i + 1:02d} - {track.title}.flac"
        shutil.copy(AUDIO / f"silence-{bit_depth}bit.flac", path)
        tags = mutagen.flac.FLAC(path)
        tags["title"] = track.title
        tags["artist"] = release.artist
        tags["album"] = release.title
        tags["tracknumber"] = str(track.position)
        tags["discnumber"] = str(track.medium)
        tags["genre"] = "uploader's own genre"
        if release_mbid is not None:
            tags["musicbrainz_albumid"] = release_mbid
        tags.save()
        written.append(path)
    return written
