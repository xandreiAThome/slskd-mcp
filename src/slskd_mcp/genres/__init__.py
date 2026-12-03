"""Top-level genres: the mapping, the source chain and the vote. Pure: no I/O, no config."""

from slskd_mcp.genres._decide import (
    Decided,
    GenreDecision,
    GenreSources,
    Source,
    Unclear,
    decide,
    is_thin,
)
from slskd_mcp.genres._mapping import DEFAULT_TABLE, GenreMapping, normalise

__all__ = [
    "DEFAULT_TABLE",
    "Decided",
    "GenreDecision",
    "GenreMapping",
    "GenreSources",
    "Source",
    "Unclear",
    "decide",
    "is_thin",
    "normalise",
]
