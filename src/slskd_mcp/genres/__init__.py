"""Top-level genres: the mapping, the source chain and the vote. Pure: no I/O, no config."""

from slskd_mcp.genres._decide import (
    Decided,
    GenreDecision,
    GenreSources,
    Unclear,
    decide,
    is_thin,
)
from slskd_mcp.genres._mapping import DEFAULT_TABLE, GenreMapping

__all__ = [
    "DEFAULT_TABLE",
    "Decided",
    "GenreDecision",
    "GenreMapping",
    "GenreSources",
    "Unclear",
    "decide",
    "is_thin",
]
