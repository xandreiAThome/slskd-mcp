"""In-memory Filer: files every staged audio file into a pretend Library, or holds it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import anyio

from slskd_mcp.domain import Release
from slskd_mcp.errors import FilingFailed
from slskd_mcp.filing import Filed, FiledFile, PathCollision, WeakMatch


@dataclass(frozen=True)
class FileCall:
    release: Release
    folder: Path
    top_genre: str
    genres: tuple[str, ...]


class FakeFiler:
    def __init__(self, library: Path) -> None:
        self.library = library
        self.calls: list[FileCall] = []
        self._weak: str | None = None
        self._failure: str | None = None
        self._leftovers: tuple[Path, ...] = ()
        self.bit_depth = 16
        self.collide_first = False
        self.stuck_in_staging = False
        """The staged files would not leave Staging (slskd owns it)."""
        self.hold: anyio.Event | None = None
        """When set, filing waits for this event, as a slow beets import would."""

    # --- Scenario setup -------------------------------------------------------------

    def weak_match(self, reason: str = "weak match (0.30): 1 Track(s) of the Release missing"):
        self._weak = reason

    def fail(self, message: str, *, leftovers: tuple[Path, ...] = ()) -> None:
        self._failure = message
        self._leftovers = leftovers

    # --- Filer ----------------------------------------------------------------------

    async def file(
        self, release: Release, folder: Path, *, top_genre: str, genres: Sequence[str]
    ) -> Filed | WeakMatch:
        self.calls.append(FileCall(release, folder, top_genre, tuple(genres)))
        if self.hold:
            await self.hold.wait()
        if self._failure:
            raise FilingFailed(self._failure, leftovers=self._leftovers)
        if self._weak:
            return WeakMatch(folder, self._weak)
        release_folder = self.library / top_genre / release.artist / release.title
        names = [f"{t.position:02d} {t.title}.flac" for t in release.tracks]
        files = tuple(
            FiledFile(release_folder / name, "FLAC", self.bit_depth, 44100) for name in names
        )
        collisions: tuple[PathCollision, ...] = ()
        if self.collide_first:
            existing = files[0].path
            filed = existing.with_name(existing.stem + ".1.flac")
            files = (FiledFile(filed, "FLAC", self.bit_depth, 44100), *files[1:])
            collisions = (PathCollision(existing, filed),)
        stuck = tuple(folder / name for name in names) if self.stuck_in_staging else ()
        return Filed(files, collisions, stuck)
