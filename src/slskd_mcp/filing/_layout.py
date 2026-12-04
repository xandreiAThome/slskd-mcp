"""The fixed Ready-folder path format for embedded beets.

Names here, and the `_album_info` in `_beets`, say "album" where the glossary says Release:
they mirror beets' own fields (`$album`, `AlbumInfo`) at the edge where we speak beets.
"""

from __future__ import annotations

from typing import Any

DISC_PREFIX_FIELD = "disc_prefix"

LAYOUT_SETTINGS: dict[str, Any] = {"per_disc_numbering": True}
"""beets settings, beside `paths:`, that decide where a Track lands."""

# The album artist as credited, not the sort name. The year is the Release group's original
# year, dropped cleanly when unknown (beets renders an unknown year as 0, which %if treats
# as false).
_YEAR = "%if{$original_year, ($original_year)}"
_TRACK = f"${DISC_PREFIX_FIELD}$track $title"

READY_PATH_FORMAT = f"$albumartist - $album{_YEAR}/{_TRACK}"
"""The single folder and filename shape inside the Ready folder, for both Releases and Tracks."""


def paths_config() -> dict[str, str]:
    """The beets `paths:` config for the Ready folder.

    Every kind of Release uses the same format: compilations land under their credited album
    artist (`Various Artists`), and singles and EPs are tagged like albums.
    """
    return {
        "default": READY_PATH_FORMAT,
        "comp": READY_PATH_FORMAT,
        "singleton": READY_PATH_FORMAT,
    }
