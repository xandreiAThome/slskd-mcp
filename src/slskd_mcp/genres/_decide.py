"""Deciding a Release's specific genres: the first source with genres wins."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from slskd_mcp.domain import Genre, Release

TAG_GENRES = 3
"""How many specific genres the `genre` tag holds."""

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
        """The Release group's and the Release's genres, votes summed by name."""
        return _summed((*self.release_group, *self.release))

    def musicbrainz_thin(self, min_votes: int) -> bool:
        """No Release group or Release genre has at least `min_votes` votes."""
        return is_thin((*self.release_group, *self.release), min_votes)


@dataclass(frozen=True)
class Decided:
    genres: tuple[str, ...]
    """The top specific genres by votes from `source`, for the `genre` tag."""
    source: Source | None
    """Where `genres` came from; None when no source had any."""


def is_thin(genres: Iterable[Genre], min_votes: int) -> bool:
    """No genre has at least `min_votes` votes. No genres at all is thin."""
    return not any(g.count >= min_votes for g in genres)


def decide(sources: GenreSources, *, thin_votes: int) -> Decided:
    """Pick the top specific genres from the first source that has any.

    MusicBrainz's Release group and Release genres come first unless thin; then Discogs, the
    artist's genres, and last the model's suggestion."""
    chain: list[tuple[Source, Sequence[Genre]]] = [
        ("musicbrainz", () if sources.musicbrainz_thin(thin_votes) else sources.musicbrainz),
        ("discogs", _summed(sources.discogs)),
        ("artist", _summed(sources.artist)),
        ("suggestion", _summed(Genre(g) for g in sources.suggested)),
    ]
    found = [entry for entry in chain if entry[1]]
    source: Source | None = found[0][0] if found else None
    genres: Sequence[Genre] = found[0][1] if found else ()
    ranked = sorted(genres, key=lambda g: -g.count)
    tag = tuple(g.name for g in ranked[:TAG_GENRES])
    return Decided(tag, source)


def _summed(genres: Iterable[Genre]) -> tuple[Genre, ...]:
    """One entry per normalised name, votes summed, first spelling kept, in first-seen order."""
    by_name: dict[str, Genre] = {}
    for g in genres:
        key = _normalise(g.name)
        seen = by_name.get(key)
        by_name[key] = replace(seen, count=seen.count + g.count) if seen else g
    return tuple(by_name.values())
