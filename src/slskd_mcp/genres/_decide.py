"""Deciding a Release's Top-level genre: the first source with genres votes."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from slskd_mcp.domain import Genre, Release, TopLevelGenre
from slskd_mcp.genres._mapping import GenreMapping, normalise

TAG_GENRES = 3
"""How many specific genres the `genre` tag holds."""

Source = Literal["musicbrainz", "discogs", "artist", "suggestion"]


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
    top_genre: TopLevelGenre
    genres: tuple[str, ...]
    """The top specific genres by votes from `source`, for the `genre` tag."""
    source: Source | None
    """Where `genres` came from; None when no source had any."""


@dataclass(frozen=True)
class Unclear:
    """Nothing mapped, or Top-level genres tied: the user (or the model) picks one."""

    top_genres: tuple[TopLevelGenre, ...]
    """The tied Top-level genres, or every one when nothing mapped."""
    genres: tuple[str, ...]
    unmapped: tuple[str, ...]
    """The source's specific genres the mapping doesn't cover."""
    source: Source | None
    tied: bool = False
    """Some genres mapped, and Top-level genres tied; else nothing mapped."""

    def settle(self, top_genre: TopLevelGenre) -> Decided:
        return Decided(top_genre, self.genres, self.source)

    def fits(self, top_genre: TopLevelGenre) -> dict[str, TopLevelGenre]:
        """The learned mappings choosing `top_genre` confirms: the unmapped genres, when
        nothing mapped and they came from a real source. Breaking a tie says nothing about
        the unmapped genres, and the model's own suggestions are never learned."""
        if self.tied or self.source == "suggestion":
            return {}
        return dict.fromkeys(self.unmapped, top_genre)


GenreDecision = Decided | Unclear


def is_thin(genres: Iterable[Genre], min_votes: int) -> bool:
    """No genre has at least `min_votes` votes. No genres at all is thin."""
    return not any(g.count >= min_votes for g in genres)


def decide(sources: GenreSources, mapping: GenreMapping, *, thin_votes: int) -> GenreDecision:
    """Map the first source that has genres through the table and sum votes per Top-level
    genre; the highest total wins.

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

    votes: dict[TopLevelGenre, int] = {}
    for g in ranked:
        top = mapping.top_level_of(g.name)
        if top is not None:
            votes[top] = votes.get(top, 0) + g.count
    unmapped = tuple(g.name for g in ranked if mapping.top_level_of(g.name) is None)
    if not votes:
        return Unclear(mapping.top_levels, tag, unmapped, source)
    best = max(votes.values())
    winners = tuple(t for t in mapping.top_levels if votes.get(t) == best)
    winner, *tied = winners
    if tied:
        return Unclear(winners, tag, unmapped, source, tied=True)
    return Decided(winner, tag, source)


def _summed(genres: Iterable[Genre]) -> tuple[Genre, ...]:
    """One entry per normalised name, votes summed, first spelling kept, in first-seen order."""
    by_name: dict[str, Genre] = {}
    for g in genres:
        key = normalise(g.name)
        seen = by_name.get(key)
        by_name[key] = replace(seen, count=seen.count + g.count) if seen else g
    return tuple(by_name.values())
