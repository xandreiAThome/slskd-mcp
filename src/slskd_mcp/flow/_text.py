"""MusicBrainz IDs: the ID shape and its URL form."""

from __future__ import annotations

import re

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_MBID = re.compile(rf"^{UUID}$")


def is_mbid(text: str) -> bool:
    """`text` is a MusicBrainz ID (any entity's: they are all UUIDs)."""
    return _MBID.match(text) is not None
