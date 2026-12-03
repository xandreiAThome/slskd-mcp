"""What filing takes and returns."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from slskd_mcp.domain import Release, TopLevelGenre, Track


@dataclass(frozen=True, kw_only=True)
class ToFile:
    """What to file: a staged folder, the Release it holds, and the genres it is filed under."""

    release: Release
    folder: Path
    """The staging subfolder holding the Release's files."""
    top_genre: TopLevelGenre
    """The Top-level genre: the first folder level when the Layout includes genre."""
    genres: tuple[str, ...] = ()
    """Up to three specific genres, written to the files' genre tag."""
    track: Track | None = None
    """Set for a single Track: the folder holds only its file, filed into the Release's
    folder like the rest of the Release would be."""
    allow_duplicate: bool = False
    """File it even when beets.db already has the Release; `%aunique{}` keeps the copies
    apart."""


@dataclass(frozen=True)
class FiledFile:
    """One file as it landed in the Library, with what beets read from the audio itself."""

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
    """Imported files that could not be deleted from Staging. The Release is filed anyway."""

    @property
    def paths(self) -> tuple[Path, ...]:
        return tuple(f.path for f in self.files)


@dataclass(frozen=True)
class AlreadyFiled:
    """beets.db already has this Release (or Track of it), so beets skipped the import: the
    files stay in Staging."""

    folder: Path
    existing: tuple[Path, ...]
    """The folders of the copies already filed."""


@dataclass(frozen=True)
class WeakMatch:
    """beets skipped the import: the files stay in Staging."""

    folder: Path
    reason: str
