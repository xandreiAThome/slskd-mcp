"""In-memory Filer: tags staged audio files into a pretend Ready folder, or holds them."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import anyio

from slskd_mcp.errors import FilingFailed
from slskd_mcp.filing import (
    Filed,
    FiledFile,
    PathCollision,
    StagedFolder,
    ToFile,
    WeakMatch,
)

_AUDIO_EXTENSIONS = frozenset(
    {
        "flac",
        "mp3",
        "m4a",
        "aac",
        "ogg",
        "opus",
        "wav",
        "ape",
        "wv",
        "alac",
        "aiff",
        "aif",
        "wma",
        "mpc",
        "asf",
        "dsf",
    }
)
"""What counts as audio, as `filing` reads it; local so the fake doesn't reach inside."""


class FakeFiler:
    def __init__(self, ready: Path) -> None:
        self.ready = ready
        self.calls: list[ToFile] = []
        self.inspected: list[Path] = []
        """Each folder passed to `inspect_staged`."""
        self._staged: dict[str, tuple[str | None, tuple[float, ...], bool | None]] = {}
        self._weak: str | None = None
        self._failure: str | None = None
        self._leftovers: tuple[Path, ...] = ()
        self.bit_depth = 16
        self.collide_first = False
        self.stuck_in_staging = False
        """The staged files would not leave Staging (slskd owns it)."""
        self.duration_matched = False
        self.weak_release_ids: set[str] = set()
        self.retags: list[tuple[tuple[Path, ...], tuple[str, ...]]] = []
        """(paths, genres) of each `retag_genre`."""
        self.retag_track_genres: list[dict[str, tuple[str, ...]]] = []
        """`track_genres` passed to each `retag_genre`."""
        self.retag_failure: str | None = None
        self.hold: anyio.Event | None = None
        """When set, filing waits for this event, as a slow beets import would."""
        self.entered: anyio.Event | None = None
        """When set, signalled as soon as `file` begins."""

    # --- Scenario setup -------------------------------------------------------------

    def weak_match(self, reason: str = "weak match (0.30): 1 Track(s) of the Release missing"):
        self._weak = reason

    def match(self) -> None:
        """Match confidently again, as after a retry pinned to the right Release."""
        self._weak = None

    def fail(self, message: str, *, leftovers: tuple[Path, ...] = ()) -> None:
        self._failure = message
        self._leftovers = leftovers

    def staged(
        self,
        folder: Path,
        *,
        embedded_release_id: str | None = None,
        durations: tuple[float, ...] = (),
        has_audio: bool | None = None,
    ) -> None:
        """Script what `inspect_staged` reads from `folder`. `has_audio` follows the files on
        disk unless scripted."""
        self._staged[str(folder)] = (embedded_release_id, durations, has_audio)

    # --- Filer ----------------------------------------------------------------------

    async def inspect_staged(self, folder: Path) -> StagedFolder:
        self.inspected.append(folder)
        embedded, durations, has_audio = self._staged.get(str(folder), (None, (), None))
        return StagedFolder(
            embedded,
            durations,
            _disk_has_audio(folder) if has_audio is None else has_audio,
        )

    async def retag_genre(
        self,
        paths: Sequence[Path],
        genres: Sequence[str],
        *,
        track_genres: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        if self.retag_failure:
            raise FilingFailed(self.retag_failure)
        self.retags.append((tuple(paths), tuple(genres)))
        self.retag_track_genres.append({k: tuple(v) for k, v in (track_genres or {}).items()})

    async def file(self, to_file: ToFile) -> Filed | WeakMatch:
        self.calls.append(to_file)
        release, folder = to_file.release, to_file.folder
        if self.entered:
            self.entered.set()
        if self.hold:
            await self.hold.wait()
        if self._failure:
            raise FilingFailed(self._failure, leftovers=self._leftovers)
        if self._weak or release.id in self.weak_release_ids:
            return WeakMatch(folder, self._weak or "weak match (0.40): tracks differ from Release")
        year = f" ({release.original_date[:4]})" if release.original_date else ""
        release_folder = self.ready / f"{release.artist} - {release.title}{year}"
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
        for f in files:
            f.path.parent.mkdir(parents=True, exist_ok=True)
            f.path.touch()
        if not self.stuck_in_staging and folder.is_dir():
            track_titles = tuple(t.title.lower() for t in tracks)
            for p in list(folder.iterdir()):
                if p.is_file() and any(title in p.name.lower() for title in track_titles):
                    p.unlink(missing_ok=True)
        stuck = tuple(folder / name for name in names) if self.stuck_in_staging else ()
        return Filed(files, collisions, stuck, duration_matched=self.duration_matched)


def _disk_has_audio(folder: Path) -> bool:
    """Whether `folder` or a subfolder holds a file with an audio extension, as on disk now."""
    if not folder.is_dir():
        return False
    return any(
        name.rpartition(".")[2].lower() in _AUDIO_EXTENSIONS
        for _, _, names in os.walk(folder)
        for name in names
    )
