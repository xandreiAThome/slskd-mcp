"""In-memory Filer: files every staged audio file into a pretend Library, or holds it."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import anyio

from slskd_mcp.errors import FilingFailed
from slskd_mcp.filing import AlreadyFiled, Filed, FiledFile, PathCollision, ToFile, WeakMatch


class FakeFiler:
    def __init__(self, library: Path) -> None:
        self.library = library
        self.calls: list[ToFile] = []
        self._weak: str | None = None
        self._failure: str | None = None
        self._leftovers: tuple[Path, ...] = ()
        self._filed: tuple[Path, ...] = ()
        self.bit_depth = 16
        self.collide_first = False
        self.stuck_in_staging = False
        """The staged files would not leave Staging (slskd owns it)."""
        self.retags: list[tuple[tuple[Path, ...], tuple[str, ...]]] = []
        """(paths, genres) of each `retag_genre`."""
        self.hold: anyio.Event | None = None
        """When set, filing waits for this event, as a slow beets import would."""

    # --- Scenario setup -------------------------------------------------------------

    def weak_match(self, reason: str = "weak match (0.30): 1 Track(s) of the Release missing"):
        self._weak = reason

    def already_filed(self, *existing: Path) -> None:
        """beets.db already has the Release, filed at `existing`."""
        self._filed = existing

    def match(self) -> None:
        """Match confidently again, as after a retry pinned to the right Release."""
        self._weak = None

    def fail(self, message: str, *, leftovers: tuple[Path, ...] = ()) -> None:
        self._failure = message
        self._leftovers = leftovers

    # --- Filer ----------------------------------------------------------------------

    async def retag_genre(self, paths: Sequence[Path], genres: Sequence[str]) -> None:
        self.retags.append((tuple(paths), tuple(genres)))

    async def file(self, to_file: ToFile) -> Filed | WeakMatch | AlreadyFiled:
        self.calls.append(to_file)
        release, folder = to_file.release, to_file.folder
        if self.hold:
            await self.hold.wait()
        if self._failure:
            raise FilingFailed(self._failure, leftovers=self._leftovers)
        if self._weak:
            return WeakMatch(folder, self._weak)
        if self._filed and not to_file.allow_duplicate:
            return AlreadyFiled(folder, self._filed)
        release_folder = self.library / to_file.top_genre / release.artist / release.title
        tracks = (to_file.track,) if to_file.track else release.tracks
        names = [f"{t.position:02d} {t.title}.flac" for t in tracks]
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
