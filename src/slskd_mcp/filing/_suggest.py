"""Suggest a Layout from the existing Library's top folder levels."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import anyio

from slskd_mcp.domain import Layout
from slskd_mcp.filing._layout import artist_dash_album_format

_YEAR_SUFFIX = re.compile(r"\(\d{4}\)\s*$")


@dataclass(frozen=True)
class LayoutSuggestion:
    layout: Layout
    custom_format: str | None
    """Set only when `layout` is `custom`: a format derived from the tree."""
    reason: str


async def suggest_layout(library: Path, top_genres: Iterable[str]) -> LayoutSuggestion | None:
    """The preset closest to how the Library is already laid out, or a `custom` format derived
    from it; None when the Library has no folders to go by.

    Reads the top two folder levels, and for a genre tree a third: the Release folders. A
    first level named after Top-level genres (`top_genres`) is a genre tree; Release folders
    whose names end in `(YYYY)` carry the year.
    """
    genres = list(top_genres)
    return await anyio.to_thread.run_sync(lambda: _suggest(library, genres))


def _suggest(library: Path, top_genres: list[str]) -> LayoutSuggestion | None:
    first = _folders(library)
    if not first:
        return None
    genres = {_normalize(g) for g in top_genres}
    named_for_genres = [f for f in first if _normalize(f.name) in genres]
    if _most(named_for_genres, first):
        genre_note = f"{len(named_for_genres)} of {len(first)} top folders are Top-level genres"
        releases = [
            f for genre in named_for_genres for artist in _folders(genre) for f in _folders(artist)
        ]
        if not releases:
            return LayoutSuggestion(
                Layout.GENRE_ARTIST_ALBUM,
                None,
                f"{genre_note}; no Release folders sit under them, so there is no year to keep",
            )
        dated = [f for f in releases if _YEAR_SUFFIX.search(f.name)]
        if _most(dated, releases):
            return LayoutSuggestion(
                Layout.GENRE_ARTIST_ALBUM_YEAR,
                None,
                f"{genre_note}; {len(dated)} of {len(releases)} Release folders end in a year",
            )
        return LayoutSuggestion(
            Layout.GENRE_ARTIST_ALBUM,
            None,
            f"{genre_note}; {len(releases) - len(dated)} of {len(releases)} Release folders "
            "have no year",
        )
    dashed = [f for f in first if " - " in f.name]
    if _most(dashed, first):
        with_year = _most([f for f in dashed if _YEAR_SUFFIX.search(f.name)], dashed)
        shape = "Artist - Album (Year)" if with_year else "Artist - Album"
        return LayoutSuggestion(
            Layout.CUSTOM,
            artist_dash_album_format(with_year),
            f"{len(dashed)} of {len(first)} top folders are named like `{shape}`, which no "
            "preset matches",
        )
    second = [f for parent in first for f in _folders(parent)]
    dated = [f for f in second if _YEAR_SUFFIX.search(f.name)]
    if not second:
        return LayoutSuggestion(
            Layout.ARTIST_ALBUM,
            None,
            f"none of the {len(first)} top folders holds a folder, so there is no year to keep",
        )
    if _most(dated, second):
        return LayoutSuggestion(
            Layout.ARTIST_ALBUM_YEAR,
            None,
            f"top folders are artists; {len(dated)} of {len(second)} Release folders end in a year",
        )
    return LayoutSuggestion(
        Layout.ARTIST_ALBUM,
        None,
        f"top folders are artists; {len(second) - len(dated)} of {len(second)} Release folders "
        "have no year",
    )


def _folders(parent: Path) -> list[Path]:
    """Visible subfolders; hidden ones and NAS metadata (`.stfolder`, `@eaDir`) are skipped."""
    try:
        entries = list(parent.iterdir())
    except OSError:
        return []
    return sorted(e for e in entries if e.is_dir() and not e.name.startswith((".", "@")))


def _normalize(name: str) -> str:
    return re.sub(r"[^0-9a-z]", "", name.casefold())


def _most(part: list[Path], whole: list[Path]) -> bool:
    return len(part) * 2 > len(whole)
