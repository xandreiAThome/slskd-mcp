"""The genre steps of the flow: deciding a Release's genre from its sources, and the
thin-genre Flag with its retry and overrides. See docs/spec/genres.md."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path

from slskd_mcp.domain import Flag, Genre, GenreOverride, Release, SearchTerms
from slskd_mcp.errors import (
    AuthRejected,
    FilingFailed,
    InvalidArguments,
    NotFound,
    ServiceUnavailable,
)
from slskd_mcp.flow._elsewhere import discogs_of
from slskd_mcp.flow._results import (
    FilingNote,
    GenreOverridden,
    NotFoundItem,
    OverrideRemoved,
    PendingKind,
    PendingOutcome,
    Retagged,
    StillThin,
    ThinGenre,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._text import is_mbid
from slskd_mcp.genres import Decided, GenreSources, decide, recording_genres_map, track_genres
from slskd_mcp.ids import new_id

SaveGenres = Callable[[Services, str, tuple[str, ...]], None]
"""Rewrite one Download's `genres`: the DownloadTracker's, the one writer of that field."""


@dataclass(frozen=True)
class GenreFit:
    """The specific genres a Release is queued under, decided before download."""

    decided: Decided
    thin: ThinGenre | None = None
    """The thin-genre advisory, saved as a Flag once the Download is queued."""
    fallback: tuple[str, ...] = ()
    """Suggested genres from the fallback chain (Discogs, Artist, suggestion) for thin Flags."""


async def decide_genre(s: Services, release: Release, suggested: tuple[str, ...] = ()) -> GenreFit:
    """The source chain for `release`. Discogs (with a token), then the artist's genres, are
    looked up only when the Release's own are thin, each only while no earlier source has
    any."""
    sources = GenreSources.of(release, suggested)
    if not _is_thin(s, release):
        decided = decide(sources)
        return GenreFit(decided, None)
    sources = replace(sources, discogs=await _discogs_genres(s, release))
    if not sources.discogs and release.credit is not None and release.credit.artist_ids:
        artist = await s.musicbrainz.artist_genres(release.credit.artist_ids[0])
        sources = replace(sources, artist=artist)
    decided = decide(sources)
    fallback = decide(sources.without_musicbrainz).genres
    return GenreFit(decided, _thin_genre(s, release, fallback), fallback)


def refresh_thin(s: Services, release: Release, genre: GenreFit) -> GenreFit:
    """Re-evaluate the thin-genre advisory against current overrides, keeping fallback genres."""
    return replace(genre, thin=_thin_genre(s, release, genre.fallback))


async def _discogs_genres(s: Services, release: Release) -> tuple[Genre, ...]:
    """The Discogs styles, then genres, of `release`; none without a token, or when Discogs
    can't be reached (the next source takes over)."""
    discogs = discogs_of(s)
    if discogs is None:
        return ()
    try:
        hit = await discogs.find(SearchTerms(artist=release.artist, release=release.title))
    except (ServiceUnavailable, AuthRejected):
        return ()
    # Styles are the specific ones ("Art Rock"); genres are broad ("Rock").
    return tuple(Genre(name) for name in (*hit.styles, *hit.genres)) if hit else ()


def _is_thin(s: Services, release: Release) -> bool:
    """MusicBrainz has at most `thin_genre_max` distinct positively voted genres for `release`."""
    return GenreSources.of(release).musicbrainz_thin(s.config.musicbrainz.thin_genre_max)


def _thin_genre(s: Services, release: Release, suggested: tuple[str, ...]) -> ThinGenre | None:
    """The thin-genre advisory for `release`: computed from MusicBrainz alone, whatever source
    filled the gap, unless the user accepted its Release group's genres with an override."""
    if not _is_thin(s, release) or s.store.has_genre_override(release.release_group_id):
        return None
    return ThinGenre(release.release_group_id, suggested)


def raise_thin_genre(s: Services, release: Release, thin: ThinGenre) -> ThinGenre:
    """Save the thin-genre Flag on the Release group, one for all its editions."""
    limit = s.config.musicbrainz.thin_genre_max
    noun = "genre" if limit == 1 else "genres"
    flag = s.store.raise_flag(
        Flag(
            id=new_id("fl"),
            kind="thin-genre",
            subject=thin.release_group_id,
            reason=f"MusicBrainz has at most {limit} voted {noun} for {release.display_name}",
            raised_at=s.clock.now(),
            release=release,
            genres=thin.suggested,
        )
    )
    return replace(thin, flag_id=flag.id)


async def queued_under(
    s: Services, release: Release, genre: GenreFit, *, save_genres: SaveGenres
) -> ThinGenre | None:
    """A Download of `release` is queued: its thin-genre Flag is raised, or, when MusicBrainz
    has enough votes now, any earlier one clears."""
    if genre.thin is not None:
        return raise_thin_genre(s, release, genre.thin)
    if not _is_thin(s, release):
        # A file that can't be retagged leaves the Flag; retrying it rewrites the tags.
        with suppress(FilingFailed):
            await _no_longer_thin(s, release, genre.decided.genres, save_genres=save_genres)
    return None


def fresh_genres(s: Services, release: Release, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """Fresh MusicBrainz genres from `release` when it is no longer thin; otherwise `fallback`."""
    if _is_thin(s, release):
        return fallback
    return decide(GenreSources.of(release)).genres


def _attach_to_thin_genre(s: Services, release: Release, paths: Sequence[Path]) -> ThinGenre | None:
    """A Release was filed: its Library paths join its Release group's thin-genre Flag, if
    any, so a retry can rewrite their `genre` tag."""
    flag = s.store.thin_genre_flag(release.release_group_id)
    if flag is None:
        return None
    s.store.raise_flag(replace(flag, library_paths=tuple(str(p) for p in paths)))
    return ThinGenre(release.release_group_id, flag.genres, flag.id)


async def settle_thin_genre(
    s: Services, release: Release, paths: Sequence[Path], *, save_genres: SaveGenres
) -> tuple[ThinGenre | None, tuple[FilingNote, ...]]:
    """After a Release is filed: attach its paths to any open thin-genre Flag if still thin,
    or clear the Flag when MusicBrainz now has enough votes."""
    if _is_thin(s, release):
        return _attach_to_thin_genre(s, release, paths), ()
    flag = s.store.thin_genre_flag(release.release_group_id)
    if flag is None:
        return None, ()
    genres = decide(GenreSources.of(release)).genres
    try:
        retagged = await _no_longer_thin(s, release, genres, save_genres=save_genres)
    except FilingFailed as e:
        note = FilingNote(
            "retag-failed",
            f"Could not retag earlier files with fresh genres: {e}",
            (),
        )
        return None, (note,)
    if not retagged:
        note = FilingNote(
            "thin-genre-cleared",
            f"Cleared thin-genre Flag {flag.id}; tagged with fresh MusicBrainz genres: "
            f"{', '.join(genres)}",
            (),
        )
        return None, (note,)
    note = FilingNote(
        "genres-retagged",
        f"Cleared thin-genre Flag {flag.id} and retagged {len(retagged)} earlier file(s) "
        f"with fresh genres: {', '.join(genres)}",
        retagged,
    )
    return None, (note,)


async def retry_thin_genre(
    s: Services, flag: Flag, *, save_genres: SaveGenres
) -> Retagged | StillThin | NotFoundItem:
    """Fetch the votes again. No longer thin: the Flag clears and only the `genre` tag is
    rewritten, on the filed files and on any Download of the Release group still to be
    filed. The Top-level genre, and so the folder, stays."""
    if flag.release is None:
        return NotFoundItem(flag.subject, "this Flag has no Release to fetch the votes of")
    release = await s.musicbrainz.lookup_release(flag.release.id)
    if release is None:
        return NotFoundItem(flag.subject, "MusicBrainz no longer has this Release")
    if _is_thin(s, release):
        return StillThin(release, ThinGenre(flag.subject, flag.genres, flag.id))
    genres = decide(GenreSources.of(release)).genres
    paths = await _no_longer_thin(s, release, genres, save_genres=save_genres)
    return Retagged(release, genres, paths)


async def override_genres(
    s: Services, ids: Sequence[str] | None, kind: PendingKind | None, every: bool
) -> list[tuple[str, PendingOutcome]]:
    """Accept the current genres of the Release groups named by `ids` (Release group MBIDs,
    or thin-genre Flag IDs), or of every thin-genre Flag's, with a genre override."""
    if sum((ids is not None, kind is not None, every)) != 1:
        raise InvalidArguments("name the Release groups by exactly one of ids, kind or all")
    if kind is not None and kind != "thin-genre":
        raise InvalidArguments("override_genre takes thin-genre Flags or Release group MBIDs")
    if ids is None:
        flags = [f for f in s.store.flags() if f.kind == "thin-genre"]
        named = [_Named(f.id, f.subject, f) for f in flags]
    else:
        named = [_named_release_group(s, i) for i in dict.fromkeys(ids)]
    return [(n.entry, await _override_genre(s, n)) for n in named]


def remove_overrides(
    s: Services, ids: Sequence[str] | None, kind: PendingKind | None, every: bool
) -> list[tuple[str, PendingOutcome]]:
    """Remove the genre overrides of the Release groups `ids`, or all of them."""
    if sum((ids is not None, kind is not None, every)) != 1:
        raise InvalidArguments("name the overrides by exactly one of ids, kind or all")
    if kind is not None and kind != "genre-override":
        raise InvalidArguments("remove_override removes genre overrides only")
    saved = [o.release_group_id for o in s.store.genre_overrides()]
    if ids is not None:
        unknown = [i for i in ids if i not in saved]
        if unknown:
            raise NotFound(f"no genre override for Release group {', '.join(unknown)}")
        saved = list(dict.fromkeys(ids))
    for release_group_id in saved:
        s.store.delete_genre_override(release_group_id)
    return [(i, OverrideRemoved(i)) for i in saved]


def _ready_paths(raw_paths: tuple[str, ...], ready: Path) -> tuple[Path, ...]:
    return tuple(
        p for raw in raw_paths if (p := Path(raw)).exists() and p.resolve().is_relative_to(ready)
    )


async def _no_longer_thin(
    s: Services, release: Release, genres: tuple[str, ...], *, save_genres: SaveGenres
) -> tuple[Path, ...]:
    """The Release group has enough votes now: its thin-genre Flag, if any, clears, and only
    the `genre` tag of files still sitting in the Ready folder is rewritten (a Download not
    yet tagged will be tagged with `genres`, preserving recording genres on Tracks that have
    them). Files already moved to the Library are never touched. Returns the files retagged."""
    flag = s.store.thin_genre_flag(release.release_group_id)
    if flag is None:
        return ()
    per_track = recording_genres_map(release)
    paths = _ready_paths(flag.library_paths, s.config.ready)
    if paths:
        await s.filer.retag_genre(paths, genres, track_genres=per_track)
    for d in s.store.downloads_of(release.release_group_id):
        if d.track is not None:
            effective = per_track.get(d.track.recording_id) or track_genres(d.track, genres)
        else:
            effective = genres
        save_genres(s, d.id, effective)
    s.store.delete_flag(flag.id)
    return paths


@dataclass(frozen=True)
class _Named:
    """A Release group named for an override: by `entry`, an ID the user gave."""

    entry: str
    release_group_id: str
    flag: Flag | None
    """Its thin-genre Flag, if one is raised."""


def _named_release_group(s: Services, entry: str) -> _Named:
    flag = s.store.flag(entry)
    if flag is not None:
        if flag.kind != "thin-genre":
            raise InvalidArguments(
                f"only a thin-genre Flag or a Release group MBID takes a genre override, "
                f"not {entry}"
            )
        return _Named(entry, flag.subject, flag)
    if not is_mbid(entry):
        raise NotFound(f"no thin-genre Flag or Release group MBID {entry}")
    release_group_id = entry.lower()
    return _Named(entry, release_group_id, s.store.thin_genre_flag(release_group_id))


async def _override_genre(s: Services, named: _Named) -> GenreOverridden:
    """Accept the Release group's current genres as enough: any thin-genre Flag on it clears,
    and none is raised for its Releases again. No tags or folders change."""
    release = named.flag.release if named.flag is not None else None
    if release is None:
        releases = await s.musicbrainz.release_group_releases(named.release_group_id)
        if not releases:
            raise NotFound(f"MusicBrainz has no Release group {named.release_group_id}")
        release = releases[0]
    name = f"{release.artist} - {release.title}"
    s.store.save_genre_override(GenreOverride(named.release_group_id, name, s.clock.now()))
    if named.flag is not None:
        s.store.delete_flag(named.flag.id)
    return GenreOverridden(named.release_group_id, name)
