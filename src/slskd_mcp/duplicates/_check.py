"""Which copies of a wanted Release the Library, Staging and Downloads already hold."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Protocol

from slskd_mcp.domain import (
    DUPLICATE_KINDS,
    Duplicate,
    DuplicateKind,
    IndexCapabilities,
    IndexedRelease,
    IndexedTrack,
    IndexHits,
    IndexMode,
    Release,
    ReleaseGroup,
    Track,
)
from slskd_mcp.filing import scan_ready
from slskd_mcp.state import Store


class LibraryIndexPort(Protocol):
    """The OpenSubsonic server, as the duplicate check asks it."""

    async def capabilities(self) -> IndexCapabilities: ...
    async def search(self, query: str) -> IndexHits: ...


async def check(
    index: LibraryIndexPort,
    store: Store,
    release: Release,
    group: ReleaseGroup,
    track: Track | None = None,
    *,
    ready: Path | None = None,
) -> list[Duplicate]:
    """Every Duplicate of `release` (or of `track` on it), strongest first: the Library index
    by the capability probe's path, Releases sitting in the Ready folder, then the Downloads
    and blocking Flags in state.db.

    `group` carries the other Release IDs of its Release group, as already fetched; a Release
    requested by MBID has only itself there, so its other editions aren't looked for.
    """
    library = await in_library(index, release, group, track)
    ready_hits = await in_ready(ready, release, group, track)
    found = [
        *library,
        *ready_hits,
        *_downloading(store, release, track),
        *_held(store, release, track),
    ]
    return sorted(found, key=lambda d: DUPLICATE_KINDS.index(d.kind))


async def in_ready(
    ready: Path | None,
    release: Release,
    group: ReleaseGroup | None = None,
    track: Track | None = None,
) -> list[Duplicate]:
    """Copies of `release` (or its other editions / `track`) currently sitting in the Ready
    folder, matched by embedded MusicBrainz IDs or by artist and title."""
    if ready is None:
        return []
    hits = await scan_ready(ready)
    others = [r.id for r in (group.releases if group else ()) if r.id != release.id]
    partial_same = _partial_same_release_ids(hits.releases, release)
    found = _releases(hits.releases, release, others, by_name=True)
    if track is not None:
        found += _tracks(hits.tracks, release, track, partial_same_release_ids=partial_same)
    return _strongest_per_album(found)


async def in_library(
    index: LibraryIndexPort,
    release: Release,
    group: ReleaseGroup | None = None,
    track: Track | None = None,
) -> list[Duplicate]:
    """The Library's copies of `release`, of its other editions in `group`, and of `track`;
    at most one per album, its strongest kind. Without `group`, only the Release itself (and
    possible matches by name) are looked for."""
    others = [r.id for r in (group.releases if group else ()) if r.id != release.id]
    capabilities = await index.capabilities()
    found: list[Duplicate] = []
    partial_same: set[str] = set()
    if capabilities.mode is IndexMode.FAST:
        for release_id in [release.id, *others]:
            hits = await index.search(release_id)
            partial_same |= _partial_same_release_ids(hits.releases, release)
            found += _releases(hits.releases, release, others, by_name=False)
    else:
        hits = await index.search(release.title)
        partial_same |= _partial_same_release_ids(hits.releases, release)
        found += _releases(hits.releases, release, others, by_name=True)
    if track is not None:
        by_id = capabilities.mode is IndexMode.FAST and capabilities.recording_id_search
        query = track.recording_id if by_id and track.recording_id else track.title
        hits = await index.search(query)
        found += _tracks(
            hits.tracks, release, track, partial_same_release_ids=frozenset(partial_same)
        )
    return _strongest_per_album(found)


def _is_partial(r: IndexedRelease, release: Release) -> bool:
    return r.track_count is not None and r.track_count < len(release.tracks)


def _partial_same_release_ids(hits: tuple[IndexedRelease, ...], release: Release) -> frozenset[str]:
    return frozenset(r.id for r in hits if r.release_id == release.id and _is_partial(r, release))


def _releases(
    hits: tuple[IndexedRelease, ...], release: Release, others: list[str], *, by_name: bool
) -> list[Duplicate]:
    found: list[Duplicate] = []
    for r in hits:
        if _is_partial(r, release):
            continue
        if r.release_id == release.id:
            found.append(_library("same-release", r))
        elif r.release_id is not None and r.release_id in others:
            found.append(_library("other-edition", r))
        elif by_name and r.release_id is None and _named(r.artist, r.title, release):
            found.append(_library("possible", r))
    return found


def _tracks(
    hits: tuple[IndexedTrack, ...],
    release: Release,
    track: Track,
    *,
    partial_same_release_ids: frozenset[str] = frozenset(),
) -> list[Duplicate]:
    found: list[Duplicate] = []
    for t in hits:
        if track.recording_id and t.recording_id == track.recording_id:
            kind: DuplicateKind = "track-elsewhere"
        elif t.recording_id is None and _same(t.title, track.title) and _artist(t, release):
            kind = "possible"
        else:
            continue
        if t.album_id is not None and t.album_id in partial_same_release_ids:
            found.append(
                Duplicate(
                    "same-release",
                    t.artist,
                    t.album,
                    release_id=release.id,
                    album_id=t.album_id,
                    track=t.title,
                    path=t.path,
                )
            )
        else:
            found.append(
                Duplicate(kind, t.artist, t.album, album_id=t.album_id, track=t.title, path=t.path)
            )
    return found


def _strongest_per_album(found: list[Duplicate]) -> list[Duplicate]:
    best: dict[str | None, Duplicate] = {}
    for d in sorted(found, key=lambda d: DUPLICATE_KINDS.index(d.kind)):
        best.setdefault(d.album_id, d)
    return list(best.values())


def _downloading(store: Store, release: Release, track: Track | None) -> list[Duplicate]:
    """Active Downloads of the Release group, settled ones not yet filed included."""
    found = [
        Duplicate(
            "downloading",
            d.release.artist,
            d.release.title,
            d.release.id,
            track=d.track.title if d.track else None,
            download_id=d.id,
            same_release=d.release.id == release.id,
        )
        for d in store.downloads_of(release.release_group_id)
        if d.missing_flag_id is None and _covers(d.track, track)
    ]
    return sorted(found, key=lambda d: not d.same_release)


def _held(store: Store, release: Release, track: Track | None) -> list[Duplicate]:
    """Releases of the Release group held in Staging under a blocking Flag."""
    found = [
        Duplicate(
            "held",
            f.release.artist,
            f.release.title,
            f.release.id,
            track=f.track.title if f.track else None,
            flag_id=f.id,
            flag=f.kind,
            same_release=f.release.id == release.id,
        )
        for f in store.flags()
        if f.blocking
        and f.staging_subfolder is not None
        and f.release is not None
        and f.release.release_group_id == release.release_group_id
        and _covers(f.track, track)
    ]
    return sorted(found, key=lambda d: not d.same_release)


def _covers(held: Track | None, wanted: Track | None) -> bool:
    """A whole Release covers any Track of it; a single Track covers only itself."""
    return held is None or wanted is None or held.recording_id == wanted.recording_id


def _library(kind: DuplicateKind, r: IndexedRelease) -> Duplicate:
    return Duplicate(kind, r.artist, r.title, r.release_id, r.id, path=r.path)


def _named(artist: str, title: str, release: Release) -> bool:
    return _same(title, release.title) and _same(artist, release.artist)


def _artist(t: IndexedTrack, release: Release) -> bool:
    return _same(t.artist, release.artist)


_NOT_WORD = re.compile(r"[\W_]+")


def _same(a: str, b: str) -> bool:
    """Equal names, ignoring case, accents and punctuation."""
    return _key(a) == _key(b)


def _key(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _NOT_WORD.sub(" ", plain.casefold()).strip()
