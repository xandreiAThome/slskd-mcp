"""Specific genres: the source chain and thin-genre rule. Pure: no I/O, no config."""

from slskd_mcp.genres._decide import (
    Decided,
    GenreSources,
    decide,
    is_thin,
    recording_genres_map,
    track_genres,
)

__all__ = [
    "Decided",
    "GenreSources",
    "decide",
    "is_thin",
    "recording_genres_map",
    "track_genres",
]
