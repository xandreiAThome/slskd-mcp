"""Plain text, for Soulseek search text and for comparing titles."""

from __future__ import annotations

import re


def plain(text: str) -> str:
    """`text` with punctuation removed and spaces collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())
