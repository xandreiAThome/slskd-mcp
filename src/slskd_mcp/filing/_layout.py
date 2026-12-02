"""Layouts compiled to beets path formats.

Names here, and the `_album_info` in `_beets`, say "album" where the glossary says Release:
they mirror beets' own fields (`$album`, `AlbumInfo`) at the edge where we speak beets.
"""

from __future__ import annotations

from slskd_mcp.domain import Layout

TOP_GENRE_FIELD = "top_genre"
DISC_PREFIX_FIELD = "disc_prefix"

# The album artist as credited, not the sort name. The year is the Release group's original
# year, dropped cleanly when unknown (beets renders an unknown year as 0, which %if treats
# as false).
_ALBUM = "$albumartist/$album"
_YEAR = "%if{$original_year, ($original_year)}"
_UNIQUE = "%aunique{}"
_TRACK = f"${DISC_PREFIX_FIELD}$track $title"

_PRESETS = {
    Layout.GENRE_ARTIST_ALBUM_YEAR: f"${TOP_GENRE_FIELD}/{_ALBUM}{_YEAR}{_UNIQUE}/{_TRACK}",
    Layout.GENRE_ARTIST_ALBUM: f"${TOP_GENRE_FIELD}/{_ALBUM}{_UNIQUE}/{_TRACK}",
    Layout.ARTIST_ALBUM_YEAR: f"{_ALBUM}{_YEAR}{_UNIQUE}/{_TRACK}",
    Layout.ARTIST_ALBUM: f"{_ALBUM}{_UNIQUE}/{_TRACK}",
}


def paths_config(layout: Layout, custom_format: str | None = None) -> dict[str, str]:
    """The beets `paths:` config for a Layout.

    Every kind of Release uses the same format: compilations land under their credited album
    artist (`Various Artists`), and singles and EPs are filed like albums.
    """
    if layout is Layout.CUSTOM:
        if not custom_format:
            raise ValueError("the custom Layout needs a format")
        path_format = custom_format
    else:
        path_format = _PRESETS[layout]
    return {"default": path_format, "comp": path_format, "singleton": path_format}
