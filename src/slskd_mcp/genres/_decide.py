"""Deciding a Release's specific genres: the first source with genres wins."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from slskd_mcp.domain import Genre, Release, Track

Source = Literal["musicbrainz", "discogs", "artist", "suggestion"]

_SEPARATORS = re.compile(r"[\s\-_/]+")


def _normalise(name: str) -> str:
    return _SEPARATORS.sub(" ", name.strip().lower())


@dataclass(frozen=True)
class GenreSources:
    """Every genre source for one Release, in the order they are tried."""

    release_group: tuple[Genre, ...] = ()
    release: tuple[Genre, ...] = ()
    discogs: tuple[Genre, ...] = ()
    """Discogs genres and styles, only when a token is set."""
    artist: tuple[Genre, ...] = ()
    """The artist's MusicBrainz genres; only needed when the Release's are thin."""
    suggested: tuple[str, ...] = ()
    """The model's suggested specific genres."""

    @classmethod
    def of(cls, release: Release, suggested: tuple[str, ...] = ()) -> GenreSources:
        """`release`'s own MusicBrainz sources, and the model's suggestion."""
        return cls(release.release_group_genres, release.genres, suggested=suggested)

    @property
    def musicbrainz(self) -> tuple[Genre, ...]:
        """The Release group's and the Release's positively voted genres, votes summed by name."""
        return _summed((*self.release_group, *self.release))

    @property
    def without_musicbrainz(self) -> GenreSources:
        """The fallback sources only: Discogs, Artist, and the model suggestion."""
        return replace(self, release_group=(), release=())

    def musicbrainz_thin(self, max_genres: int) -> bool:
        """At most `max_genres` distinct MusicBrainz genres have at least 1 positive vote."""
        return is_thin((*self.release_group, *self.release), max_genres)


@dataclass(frozen=True)
class Decided:
    genres: tuple[str, ...]
    """Every voted specific genre from `source`, sorted by votes, for the `genre` tag."""
    source: Source | None
    """Where `genres` came from; None when no source had any."""


def is_thin(genres: Iterable[Genre], max_genres: int) -> bool:
    """At most `max_genres` distinct genres have a positive vote (`count >= 1`)."""
    return len(_summed(genres)) <= max_genres


def decide(sources: GenreSources) -> Decided:
    """Pick all positively voted specific genres from the first source that has any.

    MusicBrainz's Release group and Release genres come first whenever at least one genre has a
    positive vote; otherwise Discogs, then the artist's genres, and last the model's suggestion."""
    chain: list[tuple[Source, Sequence[Genre]]] = [
        ("musicbrainz", sources.musicbrainz),
        ("discogs", _summed(sources.discogs)),
        ("artist", _summed(sources.artist)),
        ("suggestion", _summed(Genre(g) for g in sources.suggested)),
    ]
    found = [entry for entry in chain if entry[1]]
    source: Source | None = found[0][0] if found else None
    genres: Sequence[Genre] = found[0][1] if found else ()
    ranked = sorted(genres, key=lambda g: -g.count)
    tag = tuple(g.name for g in ranked)
    return Decided(tag, source)


def track_genres(track: Track, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """The Track's own positively voted recording genres (replacing `fallback`), or `fallback`
    when the recording has none."""
    voted = _summed(track.genres)
    if not voted:
        return fallback
    ranked = sorted(voted, key=lambda g: -g.count)
    return tuple(g.name for g in ranked)


def recording_genres_map(release: Release) -> dict[str, tuple[str, ...]]:
    """Map each Track's recording ID (or synthetic fallback ID) to its own positively voted
    recording genres. Tracks without positively voted genres are omitted."""
    result: dict[str, tuple[str, ...]] = {}
    for index, track in enumerate(release.tracks):
        voted = track_genres(track, ())
        if voted:
            key = track.recording_id or f"{release.id}:{index}"
            result[key] = voted
    return result


def _summed(genres: Iterable[Genre]) -> tuple[Genre, ...]:
    """One entry per normalised name for positively voted genres, votes summed, first spelling
    kept, in first-seen order."""
    by_name: dict[str, Genre] = {}
    for g in genres:
        if g.count < 1:
            continue
        key = _normalise(g.name)
        if not key:
            continue
        seen = by_name.get(key)
        by_name[key] = replace(seen, count=seen.count + g.count) if seen else g
    return tuple(by_name.values())
