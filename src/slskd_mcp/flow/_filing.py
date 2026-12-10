"""Filing one staged folder: edition adoption, the duplicate check, genres, beets, the Edition
fallback, and the effects of a filed Release.

A Download's filing and a Flag retry both come through `file_staged`, so they follow one set of
rules. The DownloadTracker keeps a Download's bookkeeping (its record, `filing_attempts` and
final reports); raising or clearing Flags stays here and in `Flow`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from slskd_mcp.domain import Duplicate, QualityTier, Release, Track
from slskd_mcp.duplicates import in_library, in_ready
from slskd_mcp.errors import AuthRejected, FilingFailed, ServiceUnavailable
from slskd_mcp.filing import Filed as BeetFiled
from slskd_mcp.filing import ToFile
from slskd_mcp.filing import WeakMatch as BeetWeakMatch
from slskd_mcp.flow._genre import SaveGenres, fresh_genres, settle_thin_genre
from slskd_mcp.flow._resolve import release_preference_key, track_on
from slskd_mcp.flow._results import FilingNote, ThinGenre
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._staging import (
    prune_empty_ancestors,
    remove_staging_dir,
    staging_dir_exists,
    staging_leftover_notes,
)
from slskd_mcp.genres import recording_genres_map, track_genres
from slskd_mcp.ranking import unaccepted_tier

ENRICH_TIMEOUT = 10.0
EDITION_FALLBACK_LIMIT = 5


@dataclass(frozen=True)
class StagedFiling:
    """One staged folder to file, and what is already known about it."""

    folder: Path
    release: Release
    """The Release to file it as, before adoption."""
    wanted: Release
    """The Release the user was offered: the one an adopted edition replaces, for the note."""
    track: Track | None = None
    pinned_edition: bool = False
    """The user explicitly pinned `release` by MBID, so neither adoption nor the fallback runs."""
    allow_duplicate: bool = False
    """File it even when it is already in the Library or the Ready folder."""
    genres: tuple[str, ...] = ()
    """The genres decided earlier: the fallback when MusicBrainz has no fresh ones."""
    exclude_download_id: str | None = None
    """A Download that stops following `folder` once this filing succeeds: its own reference
    must not keep the emptied Staging folder from being removed."""


@dataclass(frozen=True)
class Filed:
    """The folder reached the Ready folder."""

    release: Release
    track: Track | None
    genres: tuple[str, ...]
    """What the files were tagged with: the Track's genres for a single Track."""
    paths: tuple[Path, ...]
    notes: tuple[FilingNote, ...]
    thin_genre: ThinGenre | None = None


@dataclass(frozen=True)
class HeldDuplicate:
    """It is already filed: in the Library, in the Ready folder, or as an edition the fallback
    tried."""

    release: Release
    track: Track | None
    genres: tuple[str, ...]
    duplicates: tuple[Duplicate, ...]


@dataclass(frozen=True)
class WeakMatch:
    """beets could not match the files to the Release, and no other edition fitted either."""

    release: Release
    track: Track | None
    genres: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Failed:
    """The filing could not be made. `leftovers` are files the undo left in the Ready folder,
    which filing again would collide with."""

    release: Release
    track: Track | None
    genres: tuple[str, ...]
    reason: str
    leftovers: tuple[Path, ...] = ()


FilingOutcome = Filed | HeldDuplicate | WeakMatch | Failed


async def file_staged(
    s: Services, staged: StagedFiling, *, save_genres: SaveGenres
) -> FilingOutcome:
    """File `staged`'s folder once, by the rules in docs/spec/filing.md, Filing a succeeded
    Download. `save_genres` rewrites a still-queued Download's genres once its Release group
    is no longer thin (the DownloadTracker's, the one writer of that field)."""
    folder = staged.folder
    try:
        release, track, adopted = await _adopt_release(
            s, folder, staged.release, staged.track, pinned_edition=staged.pinned_edition
        )
    except ServiceUnavailable as e:
        return _failed(
            staged, f"MusicBrainz could not be reached to look up embedded Release ID: {e}"
        )
    if not staged.allow_duplicate:
        # The duplicate check again: the Release may have been filed or tagged since it was
        # queued (or adopted from embedded tags).
        try:
            same = await _same_release_duplicates(s, release, track)
        except (ServiceUnavailable, AuthRejected) as e:
            return _failed(
                staged,
                f"the Library index could not be checked for duplicates: {e}",
                release,
                track,
            )
        if same:
            return HeldDuplicate(release, track, staged.genres, same)
    adopted_from = adopted
    if adopted_from is None and not staged.pinned_edition and release.id != staged.wanted.id:
        # Adopted on an earlier attempt, before the record was saved: the note still applies.
        adopted_from = staged.wanted
    if adopted is None:
        release, track = await _enrich_release(s, release, track)
    genres = fresh_genres(s, release, staged.genres)
    staging_dir_exists(folder)
    try:
        filed = await s.filer.file(
            ToFile(
                release=release,
                folder=folder,
                genres=genres,
                track_genres=recording_genres_map(release),
                track=track,
            )
        )
    except FilingFailed as e:
        return Failed(release, track, _effective_genres(track, genres), str(e), e.leftovers)
    if isinstance(filed, BeetWeakMatch):
        fallback = await _try_edition_fallback(
            s, staged, release, genres, already_adopted=adopted_from is not None
        )
        match fallback:
            case _FallbackDuplicate(release=edition, duplicates=duplicates):
                return HeldDuplicate(edition, None, _effective_genres(track, genres), duplicates)
            case _FallbackFiled(release=edition, filed=fallback_filed):
                notes, thin = await _filed_effects(
                    s,
                    folder,
                    edition,
                    adopted_from or release,
                    fallback_filed,
                    exclude_download_id=staged.exclude_download_id,
                    save_genres=save_genres,
                )
                return Filed(edition, None, genres, fallback_filed.paths, notes, thin)
            case None:
                return WeakMatch(release, track, _effective_genres(track, genres), filed.reason)
    notes, thin = await _filed_effects(
        s,
        folder,
        release,
        adopted_from,
        filed,
        exclude_download_id=staged.exclude_download_id,
        save_genres=save_genres,
    )
    return Filed(release, track, _effective_genres(track, genres), filed.paths, notes, thin)


def _failed(
    staged: StagedFiling,
    reason: str,
    release: Release | None = None,
    track: Track | None = None,
) -> Failed:
    return Failed(
        release if release is not None else staged.release,
        staged.track if track is None else track,
        staged.genres,
        reason,
    )


def _effective_genres(track: Track | None, genres: tuple[str, ...]) -> tuple[str, ...]:
    """What a single Track's files are tagged with: its own genres when it has any."""
    return track_genres(track, genres) if track is not None else genres


async def _same_release_duplicates(
    s: Services, release: Release, track: Track | None
) -> tuple[Duplicate, ...]:
    """Copies of `release` already filed: in the Library index or in the Ready folder."""
    found = await in_library(s.library_index, release, track=track)
    found += await in_ready(s.config.ready, release, track=track)
    return tuple(d for d in found if d.kind == "same-release")


async def _adopt_release(
    s: Services,
    folder: Path,
    release: Release,
    track: Track | None,
    *,
    pinned_edition: bool,
) -> tuple[Release, Track | None, Release | None]:
    """Adopt an official same-group Release named by every staged audio file's `mb_albumid`.

    Returns `(release, track, original)` where `original` is set only when adopted.
    """
    if pinned_edition or not release.id or not staging_dir_exists(folder):
        return release, track, None
    embedded = (await s.filer.inspect_staged(folder)).embedded_release_id
    if embedded is None or embedded.casefold() == release.id.casefold():
        return release, track, None
    adopted = await s.musicbrainz.lookup_release(embedded)
    if adopted is None:
        return release, track, None
    if (
        adopted.release_group_id != release.release_group_id
        or (adopted.status or "").casefold() != "official"
    ):
        return release, track, None
    preferred = s.config.musicbrainz.preferred_countries
    if release_preference_key(adopted, preferred) > release_preference_key(release, preferred):
        return release, track, None
    if track is not None:
        ids = {track.recording_id} if track.recording_id else ()
        adopted_track = track_on(adopted, ids, track.title)
        if adopted_track is None:
            return release, track, None
        return adopted, adopted_track, release
    return adopted, None, release


def _duration_fit_score(release: Release, staged_durations: tuple[float, ...]) -> float:
    """Lower is a better tracklist/duration fit between staged audio files and `release`."""
    score = 0.0
    for actual_s, track in zip(staged_durations, release.tracks, strict=True):
        if track.length_ms and track.length_ms > 0:
            score += abs(actual_s - track.length_ms / 1000.0)
        else:
            score += 10.0
    return score


@dataclass(frozen=True)
class _FallbackFiled:
    release: Release
    filed: BeetFiled


@dataclass(frozen=True)
class _FallbackDuplicate:
    release: Release
    duplicates: tuple[Duplicate, ...]


async def _try_edition_fallback(
    s: Services,
    staged: StagedFiling,
    release: Release,
    genres: tuple[str, ...],
    *,
    already_adopted: bool,
) -> _FallbackFiled | _FallbackDuplicate | None:
    """When an unpinned full-Release filing fails as `weak-match` without embedded `mb_albumid`
    adoption, try up to 5 other official Releases in the same Release group with matching track
    count, ordered by best tracklist/duration fit."""
    if (
        staged.pinned_edition
        or already_adopted
        or staged.track is not None
        or not release.release_group_id
    ):
        return None
    folder = staged.folder
    staged_durations = (await s.filer.inspect_staged(folder)).durations
    if not staged_durations:
        return None
    try:
        all_editions = await s.musicbrainz.release_group_releases(release.release_group_id)
    except ServiceUnavailable:
        return None
    editions = [
        r
        for r in all_editions
        if r.id != release.id
        and (r.status or "").casefold() == "official"
        and len(r.tracks) == len(staged_durations)
    ]
    preferred = s.config.musicbrainz.preferred_countries
    editions.sort(
        key=lambda r: (
            _duration_fit_score(r, staged_durations),
            release_preference_key(r, preferred),
        )
    )
    for edition in editions[:EDITION_FALLBACK_LIMIT]:
        if not staged.allow_duplicate:
            try:
                same = await _same_release_duplicates(s, edition, None)
            except (ServiceUnavailable, AuthRejected):
                continue
            if same:
                return _FallbackDuplicate(edition, same)
        enriched, _ = await _enrich_release(s, edition, None)
        try:
            outcome = await s.filer.file(
                ToFile(
                    release=enriched,
                    folder=folder,
                    genres=genres,
                    track_genres=recording_genres_map(enriched),
                    track=None,
                )
            )
        except FilingFailed:
            continue
        if isinstance(outcome, BeetFiled):
            return _FallbackFiled(enriched, outcome)
    return None


async def _enrich_release(
    s: Services, release: Release, track: Track | None
) -> tuple[Release, Track | None]:
    """Fetch full MusicBrainz metadata for `release` right before tagging, falling back to the
    stored `release` when MusicBrainz cannot be reached or no longer has it."""
    if not release.id:
        return release, track
    try:
        rich = await s.musicbrainz.lookup_release(
            release.id, retries=False, request_timeout=ENRICH_TIMEOUT
        )
    except ServiceUnavailable:
        return release, track
    if rich is None:
        return release, track
    if track is None:
        return rich, None
    rich_track = track_on(rich, {track.recording_id}, track.title)
    if rich_track is None:
        return release, track
    return rich, rich_track


async def _filed_effects(
    s: Services,
    folder: Path,
    release: Release,
    adopted_from: Release | None,
    filed: BeetFiled,
    *,
    exclude_download_id: str | None,
    save_genres: SaveGenres,
) -> tuple[tuple[FilingNote, ...], ThinGenre | None]:
    """Clear blocking Flags, clean up Staging if unreferenced and audio-free, build notes,
    and attach Library paths to any thin-genre Flag."""
    subfolder = _staging_subfolder(folder, s.config.staging)
    s.store.clear_blocking_flags(release.id, subfolder)
    if adopted_from is not None:
        s.store.clear_blocking_flags(adopted_from.id, subfolder)
    leftover: Path | None = None
    if not s.store.staging_subfolder_in_use(subfolder, exclude_download_id=exclude_download_id):
        if staging_dir_exists(folder):
            if not (await s.filer.inspect_staged(folder)).has_audio:
                _, leftover = remove_staging_dir(folder, staging_root=s.config.staging)
        else:
            prune_empty_ancestors(folder, s.config.staging)
    adopted = (adopted_from, release) if adopted_from is not None else None
    notes = (
        *_filing_notes(filed, s.config.download.quality, adopted=adopted),
        *staging_leftover_notes(leftover),
    )
    thin, thin_notes = await settle_thin_genre(s, release, filed.paths, save_genres=save_genres)
    return (*notes, *thin_notes), thin


def _staging_subfolder(folder: Path, staging: Path) -> str:
    """`folder`'s path relative to the Staging root, as records store it."""
    return folder.relative_to(staging).as_posix()


def _filing_notes(
    filed: BeetFiled,
    accepted: tuple[QualityTier, ...],
    *,
    adopted: tuple[Release, Release] | None = None,
) -> tuple[FilingNote, ...]:
    """Every note the report of a filed Release carries."""
    notes: list[FilingNote] = []
    if adopted is not None:
        original, target = adopted
        notes.append(
            FilingNote(
                "edition-adopted",
                f"Adopted {target.display_name} ({target.id}) "
                f"instead of pre-chosen {original.display_name} ({original.id})",
                (),
            )
        )
    rejected = [
        (f, tier) for f in filed.files if (tier := unaccepted_tier(f.format, f.bit_depth, accepted))
    ]
    if rejected:
        # The real bit depth beets read falls in a tier the user didn't accept.
        depths = sorted({f"{f.bit_depth}-bit ({tier})" for f, tier in rejected})
        notes.append(
            FilingNote(
                "quality-mismatch",
                f"The files are FLAC {', '.join(depths)}, a quality tier not in "
                "download.quality. They were filed anyway.",
                tuple(f.path for f, _ in rejected),
            )
        )
    notes += [
        FilingNote(
            "path-collision",
            f"{c.existing.name} was already in the Library; this one was filed as {c.filed.name}",
            (c.existing, c.filed),
        )
        for c in filed.collisions
    ]
    if filed.duration_matched:
        notes.append(
            FilingNote(
                "duration-matched",
                "Untagged bare-filename files were matched to the Release by track count and "
                "durations alone",
                (),
            )
        )
    if filed.left_in_staging:
        notes.append(
            FilingNote(
                "staging-leftover",
                f"{len(filed.left_in_staging)} filed file(s) could not be deleted from the "
                "Staging folder; remove them by hand",
                filed.left_in_staging,
            )
        )
    return tuple(notes)
