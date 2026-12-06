"""Grouping search responses into Candidates, checking them, and ordering them."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from slskd_mcp.domain import (
    Candidate,
    Completeness,
    NearMiss,
    QualityTier,
    Ranking,
    RankingPrefs,
    Release,
    ReleaseGroup,
    SharedFile,
    Track,
    UserResponse,
)
from slskd_mcp.ranking._quality import file_quality, is_audio

ListFolder = Callable[[str, str], Awaitable[Sequence[SharedFile] | None]]
"""`(username, directory) -> every file in that folder`, or None when it can't be listed."""

LISTED_PER_TIER = 3

_DISC_FOLDER = re.compile(
    r"^(cd|disc|disk)\s*\d+(?:[\s._:\-–—(].*)?$",  # noqa: RUF001
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Folder:
    """One user's folder as seen so far, before it is judged."""

    user: UserResponse
    folder: str
    directories: tuple[str, ...]
    """The remote directories merged into this folder (one, or one per disc)."""
    files: tuple[SharedFile, ...]
    listed: bool = False


@dataclass(frozen=True)
class _Judged:
    folder: _Folder
    tier: QualityTier | None
    """None when some file's quality is not in the user's list."""
    quality: str
    bit_depth_unknown: bool
    release: Release
    completeness: Completeness
    complete: bool


async def rank(
    release_group: ReleaseGroup,
    release_id: str,
    responses: Sequence[UserResponse],
    prefs: RankingPrefs,
    list_folder: ListFolder,
) -> Ranking:
    """Rank `responses` as Candidates for Release `release_id` of `release_group`."""
    target = next(r for r in release_group.releases if r.id == release_id)
    editions = _editions(release_group, target, prefs)
    judged = [
        _judge(f, editions, prefs)
        for f in _folders(responses, merge_discs=any(r.medium_count > 1 for r in editions))
    ]

    judged = await _list_top_per_tier(judged, editions, prefs, list_folder)

    qualifying = sorted((j for j in judged if j.complete and j.tier), key=_order(prefs))
    if qualifying:
        return Ranking(tuple(_candidate(j, target) for j in qualifying), near_miss=None)
    return Ranking((), _near_miss(judged))


def unchecked(
    release: Release, responses: Sequence[UserResponse], prefs: RankingPrefs
) -> tuple[Candidate, ...]:
    """Folders holding audio in an accepted quality tier, best first, with no completeness
    check: for a missing-release override, where `release` is only what was requested."""
    judged: list[_Judged] = []
    for folder in _folders(responses, merge_discs=True):
        audio = [f for f in folder.files if is_audio(f)]
        if not audio:
            continue
        tier, quality, unknown = _folder_quality(audio, prefs)
        extras = tuple(f.basename for f in folder.files if not is_audio(f))
        completeness = Completeness(len(audio), 0, None, extras)
        judged.append(_Judged(folder, tier, quality, unknown, release, completeness, True))
    qualifying = sorted((j for j in judged if j.tier), key=_order(prefs))
    return tuple(_candidate(j, release) for j in qualifying)


def _editions(group: ReleaseGroup, target: Release, prefs: RankingPrefs) -> list[Release]:
    if prefs.exact_edition:
        return [target]
    return [target, *(r for r in group.releases if r.id != target.id)]


def _folders(responses: Iterable[UserResponse], *, merge_discs: bool) -> list[_Folder]:
    grouped: dict[tuple[str, str], tuple[UserResponse, set[str], list[SharedFile]]] = {}
    for response in responses:
        for f in response.files:
            directory = f.directory
            folder = directory
            parent, _, leaf = directory.rpartition("\\")
            if merge_discs and parent and _DISC_FOLDER.match(leaf.strip()):
                folder = parent
            _, dirs, files = grouped.setdefault((response.username, folder), (response, set(), []))
            dirs.add(directory)
            files.append(f)
    return [
        _Folder(user, folder, tuple(sorted(dirs)), tuple(files))
        for (_, folder), (user, dirs, files) in grouped.items()
    ]


def _judge(folder: _Folder, editions: Sequence[Release], prefs: RankingPrefs) -> _Judged:
    audio = sorted((f for f in folder.files if is_audio(f)), key=lambda f: _natural(f.filename))
    tier, quality, unknown = _folder_quality(audio, prefs)
    extras = tuple(f.basename for f in folder.files if not is_audio(f))

    best: tuple[Release, Completeness] | None = None
    for edition in editions:
        completeness = _completeness(audio, edition, prefs.duration_tolerance_s, extras)
        if _is_complete(completeness, len(audio)):
            return _Judged(folder, tier, quality, unknown, edition, completeness, complete=True)
        if best is None:
            best = (edition, completeness)
    assert best is not None
    return _Judged(folder, tier, quality, unknown, best[0], best[1], complete=False)


def _folder_quality(
    audio: Sequence[SharedFile], prefs: RankingPrefs
) -> tuple[QualityTier | None, str, bool]:
    """The folder's tier is its worst file by the user's order; any unlisted tier rejects it."""
    if not audio:
        return None, "no audio", False
    order = {tier: i for i, tier in enumerate(prefs.quality)}
    qualities = [file_quality(f) for f in audio]
    for q in qualities:
        if q.tier is None or q.tier not in order:
            return None, q.label, False
    worst = max(qualities, key=lambda q: (order[q.tier] if q.tier else 0, q.bit_depth_unknown))
    unknown = any(q.bit_depth_unknown and q.tier is worst.tier for q in qualities)
    return worst.tier, worst.label, unknown


def _completeness(
    audio: Sequence[SharedFile], release: Release, tolerance_s: int, extras: tuple[str, ...]
) -> Completeness:
    expected = release.track_count
    gaps = [
        gap
        for f, t in zip(audio, release.tracks, strict=False)
        if (gap := _length_gap_s(f, t)) is not None
    ]
    if len(audio) == expected:
        within = [
            (gap := _length_gap_s(f, t)) is None or gap <= tolerance_s
            for f, t in zip(audio, release.tracks, strict=True)
        ]
        matched = sum(within)
    else:
        matched = min(len(audio), expected)
    largest_gap = round(max(gaps)) if gaps else None
    return Completeness(matched, expected, largest_gap, extras)


def _length_gap_s(f: SharedFile, t: Track) -> float | None:
    """Seconds between a file's length and its Track's, when both are known."""
    if f.length_s is None or t.length_ms is None:
        return None
    return abs(f.length_s - t.length_ms / 1000)


def _is_complete(c: Completeness, audio_count: int) -> bool:
    return audio_count == c.expected and c.matched == c.expected


async def _list_top_per_tier(
    judged: list[_Judged],
    editions: Sequence[Release],
    prefs: RankingPrefs,
    list_folder: ListFolder,
) -> list[_Judged]:
    """Search shows only matching files, so list the top few folders of each tier in full."""
    result = {id(j): j for j in judged}
    for tier in prefs.quality:
        in_tier = sorted((j for j in judged if j.tier is tier), key=_order(prefs))
        for j in in_tier[:LISTED_PER_TIER]:
            listed = await _listed(j.folder, list_folder)
            if listed is None:
                del result[id(j)]  # the user is offline: nothing to download from
                continue
            relisted = _judge(listed, editions, prefs)
            result[id(j)] = relisted
            if relisted.complete and relisted.tier:
                # The best tier with a complete Candidate is found; listing lower tiers
                # would only cost remote users requests without changing the top pick.
                return list(result.values())
    return list(result.values())


async def _listed(folder: _Folder, list_folder: ListFolder) -> _Folder | None:
    files: list[SharedFile] = []
    for directory in folder.directories:
        listing = await list_folder(folder.user.username, directory)
        if listing is None:
            return None
        files.extend(listing)
    return replace(folder, files=tuple(files), listed=True)


def _order(
    prefs: RankingPrefs,
) -> Callable[[_Judged], tuple[int, bool, tuple[bool, int, int]]]:
    order = {tier: i for i, tier in enumerate(prefs.quality)}

    def key(j: _Judged) -> tuple[int, bool, tuple[bool, int, int]]:
        return (
            order[j.tier] if j.tier else len(order),
            j.bit_depth_unknown,
            j.folder.user.uploader_status.sort_key(),
        )

    return key


def _candidate(j: _Judged, target: Release) -> Candidate:
    assert j.tier is not None
    user = j.folder.user
    return Candidate(
        username=user.username,
        folder=j.folder.folder,
        files=j.folder.files,
        tier=j.tier,
        quality=j.quality,
        bit_depth_unknown=j.bit_depth_unknown,
        completeness=j.completeness,
        release=j.release,
        edition_switched=j.release.id != target.id,
        uploader_status=user.uploader_status,
    )


def _near_miss(judged: Sequence[_Judged]) -> NearMiss | None:
    complete_but_rejected = [j for j in judged if j.complete and j.tier is None]
    if complete_but_rejected:
        j = complete_but_rejected[0]
        return NearMiss(
            j.folder.user.username,
            j.folder.folder,
            f"complete, but its lowest quality is {j.quality}, which download.quality leaves out",
        )
    with_audio = [j for j in judged if j.completeness.matched > 0]
    if not with_audio:
        return None
    j = max(with_audio, key=lambda j: (j.completeness.matched, j.tier is not None))
    c = j.completeness
    audio_count = sum(1 for f in j.folder.files if is_audio(f))
    if audio_count > c.expected:
        reason = f"{audio_count} audio files for {c.expected} tracks"
    elif audio_count == c.expected:
        reason = f"{c.matched}/{c.expected} tracks within the duration tolerance"
    else:
        reason = f"{c.matched}/{c.expected} tracks"
    if j.tier is None:
        reason += f", {j.quality}"
    return NearMiss(j.folder.user.username, j.folder.folder, reason)


def track_file(candidate: Candidate, track: Track) -> SharedFile:
    """The file in a complete Candidate that holds `track` of the Candidate's Release, paired
    the way completeness pairs files with Tracks."""
    audio = sorted((f for f in candidate.files if is_audio(f)), key=lambda f: _natural(f.filename))
    return audio[candidate.release.tracks.index(track)]


def _natural(text: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]
