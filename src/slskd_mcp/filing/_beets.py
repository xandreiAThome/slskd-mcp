"""The embedded beets import. Everything here touches beets' process-wide state.

beets keeps its config, plugins and event listeners in globals. Each import resets them from
the generated config, under one lock, so a config reload takes effect on the next filing and
two filings never share state.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import anyio.to_thread
import beets
import beets.metadata_plugins
import beets.plugins
import beets.util
import mutagen
from beets.autotag import AlbumInfo, Recommendation, TrackInfo
from beets.autotag.match import AlbumMatch, TrackMatch
from beets.importer import (
    Action,
    ImportSession,
    ImportTask,
    SingletonImportTask,
)
from beets.library import Album, Item, Library
from beets.library.models import DefaultTemplateFunctions
from beets.metadata_plugins import MetadataSourcePlugin
from beets.util import FilesystemError, prune_dirs, samefile, sanitize_path, unique_path
from beets.util.functemplate import Template
from beetsplug.fetchart import IMAGE_EXTENSIONS
from mediafile import (  # pyright: ignore[reportMissingTypeStubs]
    ASFStorageStyle,
    FileTypeError,
    ListMediaField,
    ListStorageStyle,
    MediaFile,
    MP3ListDescStorageStyle,
    MP3ListPeopleStorageStyle,
    MP3ListStorageStyle,
    MP4ListStorageStyle,
    UnreadableFileError,
)
from mutagen._vorbis import VCommentDict
from mutagen.id3 import ID3, TMCL
from mutagen.mp4 import MP4, MP4FreeForm

from slskd_mcp.domain import (
    ArtistCredit,
    IndexedRelease,
    IndexedTrack,
    IndexHits,
    Release,
    Track,
)
from slskd_mcp.errors import FilingFailed
from slskd_mcp.filing._layout import (
    DISC_PREFIX_FIELD,
    LAYOUT_SETTINGS,
    READY_PATH_FORMAT,
    paths_config,
)
from slskd_mcp.filing._results import (
    Filed,
    FiledFile,
    PathCollision,
    ToFile,
    WeakMatch,
)

PLUGINS = ("fromfilename", "fetchart", "embedart")
"""All genre plugins (`lastgenre`, MusicBrainz `genres`) stay off: genres come from us."""
DATA_SOURCE = "MusicBrainz"

_ROLE_MEDIA_FIELDS: dict[str, ListMediaField] = {
    "producers": ListMediaField(
        MP3ListPeopleStorageStyle("TIPL", involvement="producer"),
        MP4ListStorageStyle("----:com.apple.iTunes:PRODUCER"),
        ListStorageStyle("PRODUCER"),
        ASFStorageStyle("WM/Producer"),
    ),
    "conductors": ListMediaField(
        MP3ListStorageStyle("TPE3"),
        MP4ListStorageStyle("----:com.apple.iTunes:CONDUCTOR"),
        ListStorageStyle("CONDUCTOR"),
        ASFStorageStyle("WM/Conductor"),
    ),
    "engineers": ListMediaField(
        MP3ListPeopleStorageStyle("TIPL", involvement="engineer"),
        MP4ListStorageStyle("----:com.apple.iTunes:ENGINEER"),
        ListStorageStyle("ENGINEER"),
        ASFStorageStyle("WM/Engineer"),
    ),
    "mixers": ListMediaField(
        MP3ListPeopleStorageStyle("TIPL", involvement="mix"),
        MP4ListStorageStyle("----:com.apple.iTunes:MIXER"),
        ListStorageStyle("MIXER"),
        ASFStorageStyle("WM/Mixer"),
    ),
    "directors": ListMediaField(
        MP3ListDescStorageStyle("DIRECTOR"),
        MP4ListStorageStyle("----:com.apple.iTunes:DIRECTOR"),
        ListStorageStyle("DIRECTOR"),
        ASFStorageStyle("WM/Director"),
    ),
}


def _register_role_fields() -> None:
    """Register standard role credit fields on `MediaFile` once per process."""
    for name, media_field in _ROLE_MEDIA_FIELDS.items():
        if not hasattr(MediaFile, name):
            MediaFile.add_field(name, media_field)  # pyright: ignore[reportUnknownMemberType]


_register_role_fields()


def _write_performers(path: Path, performers: tuple[tuple[str, str], ...]) -> None:
    """Write performer credits in Picard's format (Vorbis PERFORMER, ID3 TMCL, MP4 iTunes atom)."""
    audio = cast(Any, mutagen.File(path))  # pyright: ignore[reportUnknownMemberType, reportPrivateImportUsage]
    if audio is None or audio.tags is None:
        return
    formatted = [f"{artist} ({role})" if role else artist for role, artist in performers]
    tags = audio.tags
    if isinstance(tags, ID3):
        cast(Any, tags).setall(
            "TMCL",
            [TMCL(encoding=3, people=[[role, artist] for role, artist in performers])],
        )
    elif isinstance(audio, MP4):
        tags["----:com.apple.iTunes:PERFORMER"] = [
            MP4FreeForm(s.encode("utf-8")) for s in formatted
        ]
    elif isinstance(tags, VCommentDict):
        tags["performer"] = formatted
    else:
        return
    cast(Any, audio).save()


_lock = threading.Lock()


def generated_config(
    *,
    ready: Path,
    passthrough: Mapping[str, Any],
) -> dict[str, Any]:
    """The private beets config: ours first, then the `[beets]` passthrough merged over it."""
    ours: dict[str, Any] = {
        "directory": str(ready),
        "create_backup_before_migrations": False,
        "threaded": False,
        **LAYOUT_SETTINGS,
        "plugins": list(PLUGINS),
        "import": {
            # Copy, then empty Staging once the whole Release is in: a failure midway can be
            # undone, and Staging keeps every file until then.
            "move": False,
            "copy": True,
            "write": True,
            "quiet": True,
            "quiet_fallback": "skip",
            "resume": False,
            "incremental": False,
            "log": None,
        },
        "fetchart": {
            "sources": ["coverart", "filesystem", "itunes", "amazon", "albumart"],
        },
        # The import is pinned to the Release by MBID, so the edition is already chosen: a rip
        # tagged with another edition's album ID, year, country, label, catalogue number or media
        # is no weaker a match.
        "match": {
            "strong_rec_thresh": 0.15,
            "distance_weights": {
                "album_id": 0.0,
                "track_id": 0.0,
                "year": 0.0,
                "country": 0.0,
                "label": 0.0,
                "catalognum": 0.0,
                "media": 0.0,
            },
        },
        "paths": paths_config(),
    }
    return _merged(ours, passthrough)


def _merged(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _merged(merged[key], value)  # pyright: ignore[reportUnknownArgumentType]
        else:
            merged[key] = value
    return merged


def file_release(config: Mapping[str, Any], to_file: ToFile) -> Filed | WeakMatch:
    """Import the staged folder pinned to its Release into the Ready folder, using a fresh
    ephemeral beets DB for this run. Blocking: run it in a worker thread.

    Any failure undoes the copied files before `FilingFailed`. Once the whole Release is in,
    the imported files leave Staging, and the folder too if emptied.
    """
    with _lock, tempfile.TemporaryDirectory(prefix="slskd-mcp-beets-") as tmp:
        ephemeral = Path(tmp)
        run_config = {
            **config,
            "library": str(ephemeral / "beets.db"),
            "statefile": str(ephemeral / "beets-state.pickle"),
        }
        folder = to_file.folder
        run = _Run(
            to_file,
            ready=Path(str(run_config["directory"])),
            stash_dir=ephemeral / "replaced",
        )
        _reset_beets(run_config, run)
        lib = _Library(str(run_config["library"]), str(run_config["directory"]))
        try:
            session = _Session(lib, run, [str(folder).encode()])
            session.run()
            if run.weak_reason is None and run.files:
                run.copy_sidecars()
        except Exception as e:
            leftovers = run.undo(lib, _half_copied(e))
            reason = e.reason if isinstance(e, FilesystemError) else e
            raise FilingFailed(
                f"beets could not file the Release: {reason}", leftovers=leftovers
            ) from e
        finally:
            lib._close()  # pyright: ignore[reportPrivateUsage]
    left = run.empty_staging(folder) if run.weak_reason is None and run.files else ()
    return run.outcome(folder, left)


def retag_genre(
    paths: Sequence[Path],
    genres: Sequence[str],
    *,
    track_genres: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """Rewrite only the `genre` tag of files in place. Nothing else is written and nothing
    moves. Blocking: run it in a worker thread.

    Tracks whose embedded `mb_trackid` is in `track_genres` get their own genres; all others
    get `genres`.

    Raises FilingFailed naming the first file that couldn't be rewritten; those before it
    keep their new genres."""
    for path in paths:
        try:
            tags: Any = MediaFile(os.fsencode(path))
            rec_id = str(tags.mb_trackid).strip() if tags.mb_trackid else ""
            item_genres = (
                track_genres[rec_id] if track_genres and rec_id in track_genres else genres
            )
            tags.genres = list(item_genres)
            tags.save()  # pyright: ignore[reportUnknownMemberType]
        except (OSError, UnreadableFileError) as e:
            raise FilingFailed(f"could not rewrite the genre tag of {path}: {e}") from e


async def embedded_release_id(folder: Path) -> str | None:
    """The embedded MusicBrainz Release ID (`mb_albumid`) when every audio file in `folder`
    agrees on the same non-empty value; else None."""
    return await anyio.to_thread.run_sync(_embedded_release_id_sync, folder)


async def staged_audio_durations(folder: Path) -> tuple[float, ...]:
    """Durations (in seconds) of every readable audio file under `folder`, in sorted path order."""
    return await anyio.to_thread.run_sync(_staged_audio_durations_sync, folder)


def _staged_audio_durations_sync(folder: Path) -> tuple[float, ...]:
    if not folder.is_dir():
        return ()
    durations: list[float] = []
    for root, _, filenames in os.walk(folder):
        base = Path(root)
        for name in sorted(filenames):
            path = base / name
            try:
                tags: Any = MediaFile(os.fsencode(path))
            except (OSError, UnreadableFileError, FileTypeError):
                continue
            durations.append(float(tags.length or 0.0))
    return tuple(durations)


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


def has_audio_files(folder: Path) -> bool:
    """Whether `folder` (or any subdirectory) contains at least one audio file."""
    if not folder.is_dir():
        return False
    for _, _, filenames in os.walk(folder):
        for name in filenames:
            if name.rpartition(".")[2].lower() in _AUDIO_EXTENSIONS:
                return True
    return False


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _embedded_release_id_sync(folder: Path) -> str | None:
    if not folder.is_dir():
        return None
    found: str | None = None
    for root, _, filenames in os.walk(folder):
        base = Path(root)
        for name in sorted(filenames):
            path = base / name
            try:
                tags: Any = MediaFile(os.fsencode(path))
            except FileTypeError:
                if path.suffix.lstrip(".").lower() in _AUDIO_EXTENSIONS:
                    return None
                continue
            except (OSError, UnreadableFileError):
                return None
            raw = str(tags.mb_albumid).strip() if tags.mb_albumid else ""
            if not raw:
                return None
            mbid = raw.lower() if _UUID.match(raw) else raw
            if found is None:
                found = mbid
            elif found != mbid:
                return None
    return found


async def scan_ready(ready: Path) -> IndexHits:
    """Read audio tags of Releases currently sitting in the Ready folder, for duplicate
    detection. Unreadable or non-audio files are skipped."""
    return await anyio.to_thread.run_sync(_scan_ready_sync, ready)


def _scan_ready_sync(ready: Path) -> IndexHits:
    if not ready.is_dir():
        return IndexHits()
    releases: dict[str, IndexedRelease] = {}
    tracks: list[IndexedTrack] = []
    for root, _, filenames in os.walk(ready):
        folder = Path(root)
        folder_key = str(folder)
        for name in sorted(filenames):
            path = folder / name
            try:
                tags: Any = MediaFile(os.fsencode(path))
            except (OSError, UnreadableFileError):
                continue
            album = str(tags.album or "")
            albumartist = str(tags.albumartist or tags.artist or "")
            artist = str(tags.artist or albumartist)
            title = str(tags.title or path.stem)
            release_id = str(tags.mb_albumid) if tags.mb_albumid else None
            recording_id = str(tags.mb_trackid) if tags.mb_trackid else None
            year = int(tags.year) if tags.year else None
            if folder_key not in releases:
                releases[folder_key] = IndexedRelease(
                    id=folder_key,
                    title=album or folder.name,
                    artist=albumartist,
                    release_id=release_id,
                    year=year,
                    path=folder_key,
                    track_count=1,
                )
            else:
                prev = releases[folder_key]
                releases[folder_key] = IndexedRelease(
                    id=prev.id,
                    title=prev.title,
                    artist=prev.artist,
                    release_id=prev.release_id or release_id,
                    year=prev.year,
                    path=prev.path,
                    track_count=(prev.track_count or 0) + 1,
                )
            tracks.append(
                IndexedTrack(
                    id=str(path),
                    title=title,
                    artist=artist,
                    album_id=folder_key,
                    album=album or folder.name,
                    recording_id=recording_id,
                    path=str(path),
                )
            )
    return IndexHits(releases=tuple(releases.values()), tracks=tuple(tracks))


# --- One import ------------------------------------------------------------------------


@dataclass
class _Run:
    """What one import is about, and what it found."""

    to_file: ToFile
    ready: Path
    stash_dir: Path
    files: list[FiledFile] = field(default_factory=lambda: list[FiledFile]())
    collisions: list[PathCollision] = field(default_factory=lambda: list[PathCollision]())
    weak_reason: str | None = None
    duration_matched: bool = False
    copied: list[tuple[Path, Path]] = field(default_factory=lambda: list[tuple[Path, Path]]())
    """(Staging source, Ready destination) of every file copied so far."""
    stashed: list[tuple[Path, Path]] = field(default_factory=lambda: list[tuple[Path, Path]]())
    """(Backup path, Ready original) of partial same-Release files stashed before overwriting."""
    sidecars: list[tuple[Path, Path]] = field(default_factory=lambda: list[tuple[Path, Path]]())
    """(Staging source, Ready destination) of every matching `.lrc` sidecar copied so far."""
    written: set[Path] = field(default_factory=lambda: set[Path]())
    """Ready files whose tags beets wrote."""
    art: Path | None = None
    """The cover art this import wrote into the Ready folder."""
    task: ImportTask | None = None
    source: _ReleaseSource | None = None

    def outcome(self, folder: Path, left_in_staging: tuple[Path, ...]) -> Filed | WeakMatch:
        if self.weak_reason is not None or not self.files:
            return WeakMatch(folder, self.weak_reason or "beets imported nothing from the folder")
        return Filed(
            tuple(self.files),
            tuple(self.collisions),
            left_in_staging,
            duration_matched=self.duration_matched,
        )

    def copy_sidecars(self) -> None:
        """Copy matching `.lrc` lyrics sidecars beside each filed audio file."""
        cache: dict[Path, list[Path]] = {}
        matched = _match_lrcs(self.copied, cache)
        for source, dest in self.copied:
            sidecar = matched.get(source)
            if sidecar is None:
                continue
            intended = dest.with_suffix(".lrc")
            if os.path.lexists(intended):
                actual = _unique_sidecar(intended)
                self.collisions.append(PathCollision(intended, actual))
            else:
                actual = intended
            beets.util.copy(os.fsencode(sidecar), os.fsencode(actual))
            self.sidecars.append((sidecar, actual))

    def undo(self, lib: Library, half_copied: Path | None) -> tuple[Path, ...]:
        """Remove what this import put in the Library and beets.db; return the Library files
        that would not go."""
        leftovers: list[Path] = []
        album = self.task.album if self.task is not None else None
        targets = (
            [dest for _, dest in self.copied]
            + [dest for _, dest in self.sidecars]
            + [p for p in (half_copied, self.art) if p]
        )
        for target in targets:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                leftovers.append(target)
            else:
                prune_dirs(bytes(target.parent), lib.directory)
        for backup, original in self.stashed:
            with contextlib.suppress(OSError):
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(original))
        if album is not None and album.id is not None:
            # Rows left behind (beets.db locked, say) don't block a retry: beets replaces rows
            # whose path it re-imports, and beets.db is not the duplicate index.
            with contextlib.suppress(Exception):
                album.remove(delete=False, with_items=True)
        elif isinstance(self.task, SingletonImportTask) and self.task.item.id is not None:
            with contextlib.suppress(Exception):
                self.task.item.remove(delete=False)
        return tuple(leftovers)

    def empty_staging(self, folder: Path) -> tuple[Path, ...]:
        """Best effort: the Release is filed, so a file left in Staging is harmless. Return
        the imported files (and matching sidecars) that would not go (slskd owns Staging, say)."""
        left: list[Path] = []
        moved = [*self.copied, *self.sidecars]
        for source, _ in moved:
            try:
                source.unlink(missing_ok=True)
            except OSError:
                left.append(source)
        root = Path(os.path.normpath(os.path.abspath(folder)))
        parents = {source.parent for source, _ in moved}
        for parent in sorted(parents, key=lambda p: len(p.parts), reverse=True):
            curr = parent
            while curr.is_relative_to(root):
                try:
                    curr.rmdir()  # only if nothing else is left in it
                except OSError:
                    break
                curr = curr.parent
        return tuple(left)

    def _stash_partial_same_release(self) -> None:
        """When filing a full Release into a Ready subfolder that already holds a partial copy
        of the same Release, move those files aside so beets writes cleanly without collisions."""
        release = self.to_file.release
        dest_dir = self.ready / target_folder(release)
        if not dest_dir.is_dir():
            return
        same_release: list[Path] = []
        for entry in sorted(dest_dir.iterdir()):
            if not entry.is_file():
                continue
            try:
                tags: Any = MediaFile(os.fsencode(entry))
            except (OSError, UnreadableFileError):
                continue
            raw = str(tags.mb_albumid).strip() if tags.mb_albumid else ""
            if raw and raw.lower() == release.id.lower():
                same_release.append(entry)
        if not (0 < len(same_release) < len(release.tracks)):
            return
        self.stash_dir.mkdir(parents=True, exist_ok=True)
        for existing in same_release:
            backup = self.stash_dir / existing.name
            shutil.move(str(existing), str(backup))
            self.stashed.append((backup, existing))

    # beets event listeners

    def on_apply(self, session: ImportSession, task: ImportTask) -> None:
        self.task = task
        if self.to_file.track is None:
            self._stash_partial_same_release()
        if isinstance(task, SingletonImportTask) and isinstance(task.match, TrackMatch):
            # beets applies only a singleton's own fields; ours carries the Release's too, so
            # the Track lands in its Release's folder with the Release's tags.
            assert self.source is not None
            task.item.update(self.source.single_track_fields(task.match.info))
        for item in task.items:
            rec_id = str(item.mb_trackid or "")
            item.genres = list(self.to_file.track_genres.get(rec_id, self.to_file.genres))

    def on_copied(self, item: Item, source: bytes, destination: bytes) -> None:
        self.copied.append((_path(source), _path(destination)))
        intended = item.destination()
        if intended != destination:
            self.collisions.append(PathCollision(_path(intended), _path(destination)))

    def on_art_set(self, album: Album) -> None:
        """beets sends this only once it has written the art into the Library."""
        artpath = album.artpath
        if artpath is None:
            return
        art = self.art = _path(artpath)
        # Unbound, to skip `_Album`'s override: beets' own destination is where the art would
        # have gone, so any art already there under that name, whatever its extension, clashes.
        intended = _path(Album.art_destination(album, artpath))
        self.collisions += [
            PathCollision(existing, art)
            for existing in sorted(intended.parent.iterdir())
            if existing != art
            and existing.stem == intended.stem
            and existing.suffix.lower().lstrip(".").encode() in IMAGE_EXTENSIONS
        ]

    def on_write(self, item: Item, path: bytes, tags: dict[str, Any]) -> None:
        """Write multi-valued mediafile fields that beets' Item schema omits."""
        release = self.to_file.release
        if release.catalog_numbers:
            tags["catalognums"] = list(release.catalog_numbers)
        if release.languages:
            tags["languages"] = list(release.languages)
        track = _track_for_item(release, item)
        if track is not None:
            for field_name in _ROLE_MEDIA_FIELDS:
                values: tuple[str, ...] = getattr(track, field_name)
                if values:
                    tags[field_name] = list(values)

    def on_written(self, item: Item, path: bytes) -> None:
        file_path = _path(path)
        track = _track_for_item(self.to_file.release, item)
        if track is not None and track.performers:
            _write_performers(file_path, track.performers)
        self.written.add(file_path)

    def on_files(self, session: ImportSession, task: ImportTask) -> None:
        # beets logs a failed tag write and carries on; an untagged file is not filed.
        paths = [_path(item.path) for item in task.imported_items()]
        unwritten = [p for p in paths if p not in self.written]
        if unwritten:
            raise _TagsNotWritten(unwritten)
        for item in task.imported_items():
            self.files.append(
                FiledFile(
                    path=_path(item.path),
                    format=str(item.format),
                    bit_depth=int(item.bitdepth) or None,
                    sample_rate=int(item.samplerate) or None,
                )
            )


class _Library(Library):
    """A Library whose albums never overwrite existing cover art."""

    def add_album(self, items: Sequence[Item]) -> Album:
        # Swapping the class is enough only because fetchart sets the art through
        # `task.album`, the object returned here; an Album loaded from beets.db is a plain one.
        album = super().add_album(items)
        album.__class__ = _Album
        return album


class _Album(Album):
    """beets' `set_art` replaces whatever sits at the art's destination: a file already there
    makes the destination a unique one instead, as beets does for an audio clash."""

    def art_destination(self, image: bytes, item_dir: bytes | None = None) -> bytes:
        dest = super().art_destination(image, item_dir)
        if not os.path.exists(dest) or (self.artpath and samefile(self.artpath, dest)):
            return dest
        return unique_path(dest)


class _Session(ImportSession):
    """A quiet import that applies only a strong match, and records why it skipped."""

    def __init__(self, lib: Library, run: _Run, paths: list[bytes]) -> None:
        super().__init__(lib, None, paths)
        self._run = run

    def should_resume(self, path: bytes) -> bool:
        return False

    def choose_match(self, task: ImportTask) -> AlbumMatch | Action:
        candidates: Sequence[AlbumMatch] = task.candidates  # type: ignore[assignment]
        if task.rec == Recommendation.strong and candidates:
            return candidates[0]
        if candidates and _fromfilename_match(candidates[0]):
            return candidates[0]
        if candidates and _duration_only_match(candidates[0]):
            self._run.duration_matched = True
            return candidates[0]
        self._run.weak_reason = _weak_reason(candidates)
        return Action.SKIP

    def choose_item(self, task: SingletonImportTask) -> TrackMatch | Action:
        candidates: Sequence[TrackMatch] = task.candidates  # type: ignore[assignment]
        if task.rec == Recommendation.strong and candidates:
            return candidates[0]
        self._run.weak_reason = _weak_track_reason(candidates)
        return Action.SKIP


class _TagsNotWritten(Exception):
    def __init__(self, paths: Sequence[Path]) -> None:
        names = ", ".join(p.name for p in paths)
        super().__init__(f"the tags could not be written to {names} (see the server log)")


def _half_copied(error: Exception) -> Path | None:
    """The target of a copy that failed partway. beets checks that the target did not exist
    before copying, so a file there now is part of ours, never someone else's."""
    if (
        isinstance(error, FilesystemError)
        and error.verb == "copy"
        and isinstance(error.reason, OSError)  # not beets' own "file exists"
    ):
        return _path(error.paths[1])
    return None


def _fromfilename_match(match: AlbumMatch) -> bool:
    """When untagged files have no album tag, `fromfilename` still infers track numbers and
    titles from filenames. Accept when every track matches within `strong_rec_thresh`."""
    if match.extra_tracks or match.extra_items or not match.mapping:
        return False
    if not all(not (item.album or "").strip() for item in match.mapping):
        return False
    if any(_is_bare_title(item.title) for item in match.mapping):
        return False
    if not match.distance.tracks:
        return False
    thresh = float(beets.config["match"]["strong_rec_thresh"].as_number())
    return all(td.distance <= thresh for td in match.distance.tracks.values())


def _duration_tolerance(length_s: float) -> float:
    """Within 5 seconds, or 2% for tracks longer than 4 minutes (never stricter than 5s)."""
    return max(5.0, 0.02 * length_s)


def _is_bare_title(title: str | None) -> bool:
    """True when a file has no real title tag (empty or purely numeric track number)."""
    stripped = (title or "").strip()
    return not stripped or stripped.isdigit()


def _duration_only_match(match: AlbumMatch) -> bool:
    """Fallback for bare-filename untagged rips: exact track count and every known MusicBrainz
    track duration within tolerance."""
    if match.extra_tracks or match.extra_items or not match.mapping:
        return False
    if not all(_is_bare_title(item.title) for item in match.mapping):
        return False
    known = 0
    for item, track_info in match.mapping.items():
        if track_info.length is None or track_info.length <= 0:
            continue
        known += 1
        if abs(float(item.length) - float(track_info.length)) > _duration_tolerance(
            float(track_info.length)
        ):
            return False
    return known > 0


def _weak_reason(candidates: Sequence[AlbumMatch]) -> str:
    if not candidates:
        return "beets found nothing to match against the Release"
    best = candidates[0]
    parts: list[str] = []
    if best.extra_tracks:
        parts.append(f"{len(best.extra_tracks)} Track(s) of the Release missing")
    if best.extra_items:
        parts.append(f"{len(best.extra_items)} file(s) matching no Track")
    if not parts:
        parts.append("the files' tags and lengths differ from the Release")
    return f"weak match ({best.distance.distance:.2f}): {', '.join(parts)}"


def _weak_track_reason(candidates: Sequence[TrackMatch]) -> str:
    if not candidates:
        return "beets found nothing to match against the Track"
    best = candidates[0]
    return (
        f"weak match ({best.distance.distance:.2f}): the file's tags and length differ "
        "from the Track"
    )


# --- The Release as beets' metadata source -----------------------------------------------


class _ReleaseSource(MetadataSourcePlugin):
    """Serves the Download's Release, already looked up through our MusicBrainz client.

    So beets never calls MusicBrainz itself: all MusicBrainz traffic shares our 1 req/s queue.
    """

    data_source = DATA_SOURCE  # pyright: ignore[reportAssignmentType, reportIncompatibleVariableOverride]

    def __init__(self, release: Release, track: Track | None) -> None:
        super().__init__("slskd_mcp")  # pyright: ignore[reportUnknownMemberType]
        self._info = _album_info(release)
        self._track: TrackInfo | None = None
        self.track_id: str | None = None
        """The ID beets looks the single Track up by."""
        if track is not None:
            index = release.tracks.index(track)
            self._track = self._info.tracks[index]
            self.track_id = track.recording_id or f"{release.id}:{index}"

    def album_for_id(self, album_id: str) -> AlbumInfo | None:
        return self._info if album_id == self._info.album_id else None

    def track_for_id(self, track_id: str) -> TrackInfo | None:
        if self._track is not None and track_id == self.track_id:
            return self._track
        return None

    def single_track_fields(self, info: TrackInfo) -> dict[str, Any]:
        """The single Track's fields with the Release's, as an album import would write."""
        return info.merge_with_album(self._info)

    def candidates(
        self, items: Sequence[Item], artist: str, album: str, va_likely: bool
    ) -> list[AlbumInfo]:
        return []

    def item_candidates(self, item: Item, artist: str, title: str) -> list[TrackInfo]:
        return []


_DATE_FIELDS = ("year", "month", "day", "original_year", "original_month", "original_day")


def target_folder(release: Release) -> str:
    """The Ready-folder subfolder `release` lands in: what the Candidate choice shows before
    anything is downloaded."""
    return _render(READY_PATH_FORMAT.rpartition("/")[0], release)


def _render(path_format: str, release: Release) -> str:
    info = _album_info(release)
    values: dict[str, str] = {"albumartist": info.artist or ""}
    # beets renders an unknown year (or month, day) as 0, which `%if` reads as false.
    values.update(dict.fromkeys(_DATE_FIELDS, "0"))
    for key, value in info.items():
        if value is not None and not isinstance(value, list):
            values[key] = str(value)  # pyright: ignore[reportUnknownArgumentType]
    # Values never add folder levels: as beets does, a separator inside one is replaced.
    values = {k: v.replace("/", "_").replace(os.sep, "_") for k, v in values.items()}
    functions = DefaultTemplateFunctions(Album(), None).functions()
    rendered = Template(path_format).substitute(values, functions)
    return sanitize_path(rendered)


def _album_info(release: Release) -> AlbumInfo:
    per_medium: dict[int, int] = {}
    for t in release.tracks:
        per_medium[t.medium] = per_medium.get(t.medium, 0) + 1
    tracks = [
        TrackInfo(
            title=t.title,
            track_id=t.recording_id or None,
            release_track_id=t.release_track_id,
            # Under their library names too, for beets' duplicate check of a single Track,
            # which builds an Item from the match's raw fields (see `mb_albumid` below).
            mb_trackid=t.recording_id or None,
            mb_albumid=release.id,
            length=t.length_ms / 1000 if t.length_ms else None,
            index=i + 1,
            medium=t.medium,
            medium_index=t.position,
            medium_total=per_medium[t.medium],
            disctitle=t.disctitle,
            track_alt=t.track_alt,
            media=t.media,
            isrc=t.isrc,
            work=t.work,
            mb_workid=t.work_id,
            work_disambig=t.work_disambiguation,
            arrangers=list(t.arrangers) or None,
            composers=list(t.composers) or None,
            composer_sort=t.composer_sort,
            lyricists=list(t.lyricists) or None,
            remixers=list(t.remixers) or None,
            data_source=DATA_SOURCE,
            **_credit_fields(t.credit or release.credit, release.artist),
        )
        for i, t in enumerate(release.tracks)
    ]
    year, month, day = _date_parts(release.date)
    original_year, original_month, original_day = _date_parts(release.original_date)
    albumtypes = [t.lower() for t in (release.primary_type, *release.secondary_types) if t]
    return AlbumInfo(
        tracks,
        album=release.title,
        album_id=release.id,
        # Under its library name too: beets' duplicate check builds an Album from the match's
        # raw fields, where `album_id` alone would leave `mb_albumid` (the duplicate key) empty.
        mb_albumid=release.id,
        releasegroup_id=release.release_group_id or None,
        albumdisambig=release.disambiguation,
        releasegroupdisambig=release.release_group_disambiguation,
        asin=release.asin,
        country=release.country,
        mediums=release.medium_count,
        media=_media(release),
        year=year,
        month=month,
        day=day,
        original_year=original_year,
        original_month=original_month,
        original_day=original_day,
        label=release.label,
        catalognum=release.catalog_number,
        albumtype=albumtypes[0] if release.primary_type else None,
        albumtypes=albumtypes or None,
        albumstatus=release.status.lower() if release.status else None,
        barcode=release.barcode,
        script=release.script,
        language=release.language,
        va=release.artist.casefold() == "various artists",
        data_source=DATA_SOURCE,
        **_credit_fields(release.credit, release.artist),
    )


def _credit_fields(credit: ArtistCredit | None, artist: str) -> dict[str, Any]:
    """beets' artist fields; on an `AlbumInfo` they become the album artist's."""
    if credit is None:
        return {"artist": artist}
    return {
        "artist": credit.name,
        "artists": [a.name for a in credit.artists],
        "artist_id": credit.artist_ids[0],
        "artists_ids": list(credit.artist_ids),
        "artist_sort": credit.sort_name,
        "artists_sort": [a.sort_name for a in credit.artists],
    }


def _media(release: Release) -> str | None:
    """The media of every Track, or `Media` when any differ (an unknown one included), as
    beets' own MusicBrainz plugin."""
    media = {t.media for t in release.tracks}
    return media.pop() if len(media) == 1 else "Media"


def _date_parts(date: str | None) -> tuple[int | None, int | None, int | None]:
    parts = [int(p) if p.isdigit() else None for p in (date or "").split("-")]
    parts += [None] * (3 - len(parts))
    return parts[0], parts[1], parts[2]


# --- beets' globals ----------------------------------------------------------------------


def _reset_beets(config: Mapping[str, Any], run: _Run) -> None:
    """Load the generated config and a fresh set of plugins, plus our own."""
    beets.config.clear()
    beets.config.read(user=False, defaults=True)  # never the user's own beets config
    beets.config.set(dict(config))
    source = run.source = _ReleaseSource(run.to_file.release, run.to_file.track)
    if source.track_id is not None:
        # A single Track is imported on its own, pinned to the Track. Match on title, artist,
        # and duration regardless of which album or recording ID the file was tagged with.
        beets.config["import"]["singletons"] = True
        beets.config["import"]["search_ids"] = [source.track_id]
        beets.config["match"]["distance_weights"]["album"] = 0.0
        beets.config["match"]["distance_weights"]["track_id"] = 0.0
    else:
        beets.config["import"]["search_ids"] = [run.to_file.release.id]
    # One task for the whole staged folder, subfolders included, so the Release is filed or
    # held as a whole: never one subfolder filed and another held.
    beets.config["import"]["flat"] = True

    beets.plugins.BeetsPlugin.listeners.clear()
    beets.plugins.BeetsPlugin._raw_listeners.clear()  # pyright: ignore[reportPrivateUsage]
    beets.plugins._instances.clear()  # pyright: ignore[reportPrivateUsage]
    beets.metadata_plugins.find_metadata_source_plugins.cache_clear()
    beets.metadata_plugins.get_metadata_source.cache_clear()
    beets.metadata_plugins.get_penalty.cache_clear()
    beets.plugins.load_plugins()

    source.template_fields[DISC_PREFIX_FIELD] = _disc_prefix
    _listen(source, "import_task_apply", run.on_apply)
    _listen(source, "item_copied", run.on_copied)
    _listen(source, "write", run.on_write)
    _listen(source, "after_write", run.on_written)
    _listen(source, "art_set", run.on_art_set)
    _listen(source, "import_task_files", run.on_files)
    beets.plugins._instances.append(source)  # pyright: ignore[reportPrivateUsage]


def _listen(plugin: beets.plugins.BeetsPlugin, event: str, func: Callable[..., None]) -> None:
    """beets calls listeners with keyword arguments; its overloads don't type them."""
    plugin.register_listener(event, func)  # pyright: ignore[reportUnknownMemberType, reportCallIssue, reportArgumentType]


def _disc_prefix(item: Item) -> str:
    """`1-` on a Release with more than one disc, else nothing."""
    return f"{item.disc}-" if int(item.disctotal or 0) > 1 else ""


def _track_for_item(release: Release, item: Item) -> Track | None:
    """Find the `Track` on `release` corresponding to `item`."""
    rec_id = str(item.mb_trackid or "")
    if rec_id:
        for track in release.tracks:
            if track.recording_id == rec_id:
                return track
    disc = int(item.disc or 0)
    pos = int(item.track or 0)
    for track in release.tracks:
        if track.medium == disc and track.position == pos:
            return track
    return None


def _path(raw: bytes | str | Path) -> Path:
    return Path(os.fsdecode(raw))


def _dir_lrcs(directory: Path, cache: dict[Path, list[Path]]) -> list[Path]:
    if directory not in cache:
        cache[directory] = sorted(
            p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".lrc"
        )
    return cache[directory]


def _match_lrcs(
    copied: Sequence[tuple[Path, Path]], cache: dict[Path, list[Path]]
) -> dict[Path, Path]:
    """Match each imported audio file to a `.lrc` sidecar in its folder, preferring exact names
    across all files before case-insensitive fallbacks."""
    matched: dict[Path, Path] = {}
    seen: set[Path] = set()
    passes: tuple[tuple[bool, bool], ...] = (
        (False, False),  # exact stem == source.stem
        (True, False),  # exact stem == source.name
        (False, True),  # casefolded stem == source.stem
        (True, True),  # casefolded stem == source.name
    )
    for use_name, fold in passes:
        for source, _ in copied:
            if source in matched:
                continue
            target = source.name if use_name else source.stem
            if fold:
                target = target.casefold()
            for candidate in _dir_lrcs(source.parent, cache):
                if candidate in seen:
                    continue
                stem = candidate.stem.casefold() if fold else candidate.stem
                if stem == target:
                    matched[source] = candidate
                    seen.add(candidate)
                    break
    return matched


def _unique_sidecar(intended: Path) -> Path:
    suffix = 1
    candidate = intended.with_name(f"{intended.stem}.{suffix}{intended.suffix}")
    while os.path.lexists(candidate):
        suffix += 1
        candidate = intended.with_name(f"{intended.stem}.{suffix}{intended.suffix}")
    return candidate
