"""Layouts compiled to beets path formats.

Names here, and the `_album_info` in `_beets`, say "album" where the glossary says Release:
they mirror beets' own fields (`$album`, `AlbumInfo`) at the edge where we speak beets.
"""

from __future__ import annotations

from typing import Any

from slskd_mcp.domain import Layout

TOP_GENRE_FIELD = "top_genre"
DISC_PREFIX_FIELD = "disc_prefix"

LAYOUT_SETTINGS: dict[str, Any] = {"per_disc_numbering": True}
"""beets settings, beside `paths:`, that decide where a Track lands: shared by the generated
config and the export, so a plain beets run numbers Tracks as filing does."""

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
        if custom_format is None or not custom_format.strip():
            raise ValueError("the custom Layout needs a format")
        path_format = custom_format
    else:
        path_format = _PRESETS[layout]
    return {"default": path_format, "comp": path_format, "singleton": path_format}


def artist_dash_album_format(with_year: bool) -> str:
    """A `custom` format for a flat `Artist - Album` Library, one folder per Release."""
    year = _YEAR if with_year else ""
    return f"$albumartist - $album{year}{_UNIQUE}/{_TRACK}"


DISC_PREFIX_INLINE = 'f"{disc}-" if (disctotal or 0) > 1 else ""'
"""The disc prefix as an item field of beets' own `inline` plugin: the same rule as the one
slskd-mcp registers in process."""


def beets_export(layout: Layout, custom_format: str | None = None) -> dict[str, Any]:
    """The beets config a plain beets run needs to lay files out as the Layout does: the
    `paths:` it compiles to, per-disc Track numbers, and the disc prefix defined with beets'
    `inline` plugin.

    It is merged into the user's own beets config: `inline` joins their existing `plugins:`
    list. `$top_genre` is a per-Release field slskd-mcp sets from the Download record; a plain
    run sets it with `beet import --set top_genre=<genre>`, one genre for the whole run.
    """
    return {
        **LAYOUT_SETTINGS,
        "plugins": ["inline"],
        "item_fields": {DISC_PREFIX_FIELD: DISC_PREFIX_INLINE},
        "paths": paths_config(layout, custom_format),
    }
