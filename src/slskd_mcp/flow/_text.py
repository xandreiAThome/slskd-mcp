"""Plain text, for Soulseek search text and for comparing titles; and MusicBrainz IDs."""

from __future__ import annotations

import re


def plain(text: str) -> str:
    """`text` with punctuation removed and spaces collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_MBID = re.compile(rf"^{UUID}$")


def is_mbid(text: str) -> bool:
    """`text` is a MusicBrainz ID (any entity's: they are all UUIDs)."""
    return _MBID.match(text) is not None
