"""What tagging into the Ready folder takes and returns."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from slskd_mcp.domain import Release, Track


def _empty_track_genres() -> dict[str, tuple[str, ...]]:
    return {}


@dataclass(frozen=True, kw_only=True)
class ToFile:
    """What to tag and move: a staged folder, the Release it holds, and its specific genres."""

    release: Release
    folder: Path
    """The staging subfolder holding the Release's files."""
    genres: tuple[str, ...] = ()
    """Release-level decided specific genres, used for Tracks without recording genres."""
    track_genres: Mapping[str, tuple[str, ...]] = field(default_factory=_empty_track_genres)
    """Per-Track recording genres keyed by `recording_id`, replacing `genres` for those Tracks."""
    track: Track | None = None
    """Set for a single Track: the folder holds only its file, placed into the Release's
    folder in the Ready folder like the rest of the Release would be."""


@dataclass(frozen=True)
class FiledFile:
    """One file as it landed in the Ready folder, with what beets read from the audio itself."""

    path: Path
    format: str
    """As beets names it: `FLAC`, `MP3`, `AAC`…"""
    bit_depth: int | None
    sample_rate: int | None


@dataclass(frozen=True)
class PathCollision:
    """A file already sat where one of ours was going; ours got beets' unique suffix.

    For cover art, existing art under the same name with another image extension clashes too:
    the two sit side by side.
    """

    existing: Path
    filed: Path


@dataclass(frozen=True)
class Filed:
    files: tuple[FiledFile, ...]
    collisions: tuple[PathCollision, ...] = ()
    left_in_staging: tuple[Path, ...] = ()
    """Imported files that could not be deleted from Staging. The Release is in Ready anyway."""
    duration_matched: bool = False
    """True when bare-filename untagged files were matched by track count and durations alone."""

    @property
    def paths(self) -> tuple[Path, ...]:
        return tuple(f.path for f in self.files)


@dataclass(frozen=True)
class StagedFolder:
    """What a staged folder holds, read in one pass over its audio files."""

    embedded_release_id: str | None
    """The unanimous non-empty `mb_albumid` of the audio files, else None."""
    durations: tuple[float, ...]
    """Durations (in seconds) of every readable audio file, in sorted path order."""
    has_audio: bool
    """Whether the folder or a subfolder holds an audio file."""


@dataclass(frozen=True)
class WeakMatch:
    """beets skipped the import: the files stay in Staging."""

    folder: Path
    reason: str
