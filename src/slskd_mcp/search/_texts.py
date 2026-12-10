"""The Search texts themselves, and the plain text they are built from.

Ordered from most specific to least. The mixed-script and short texts are what finds a
Release whose uploader wrote its title differently from MusicBrainz.
"""

from __future__ import annotations

import re
import unicodedata

from slskd_mcp.domain import Release, Track


def plain(text: str) -> str:
    """`text` with punctuation removed and spaces collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def _is_latin_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L") and "LATIN" in unicodedata.name(ch, "")


def _is_non_latin_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L") and "LATIN" not in unicodedata.name(ch, "")


def latin_text(text: str) -> str | None:
    """For mixed non-Latin/Latin text, return its Latin-word portion if non-trivial."""
    cleaned = plain(text)
    if not any(_is_non_latin_letter(ch) for ch in cleaned):
        return None
    words = [w for w in cleaned.split() if any(_is_latin_letter(ch) for ch in w)]
    joined = " ".join(words)
    if sum(1 for ch in joined if _is_latin_letter(ch)) < 4:
        return None
    return joined


_SHORT_STOPWORDS = frozenset(
    {
        "the",
        "for",
        "and",
        "with",
        "from",
        "les",
        "des",
        "der",
        "die",
        "das",
        "und",
        "von",
        "del",
        "della",
        "vol",
        "nos",
    }
)
_ARTIST_SPLIT = re.compile(r"\s*(?:;|,|/|&|\bfeat\.?|\bwith\b)\s*", re.IGNORECASE)


def short_text(artist: str, title: str) -> str | None:
    """Compact text (artist surnames + up to 3 distinctive title words) for long queries."""
    surnames: list[str] = []
    for segment in _ARTIST_SPLIT.split(artist):
        words = plain(segment).split()
        if words:
            surnames.append(words[-1])
    title_words = [
        w for w in plain(title).split() if len(w) >= 3 and w.casefold() not in _SHORT_STOPWORDS
    ][:3]
    parts = list(dict.fromkeys([*surnames[:3], *title_words]))
    full_words = plain(f"{artist} {title}").split()
    if len(full_words) < 5 or len(parts) < 2 or len(parts) >= len(full_words):
        return None
    return " ".join(parts)


def override_search_texts(artist: str, title: str) -> list[str]:
    """Search texts for the missing-release override: the full text, then the short one
    for long queries. There is no Release to take a Release group or year from, and no
    Latin-only text: the override's shortlist is inspected by the user, so breadth is safe."""
    texts = [plain(f"{artist} {title}")]
    if short := short_text(artist, title):
        texts.append(short)
    return list(dict.fromkeys(texts))


def search_texts(
    release: Release, track: Track | None = None, *, group_title: str | None = None
) -> list[str]:
    """Search texts in decreasing specificity: Track (if any), Release, Release group,
    mixed-script Latin texts, and a short text for long artist+title queries."""
    texts = [plain(f"{release.artist} {track.title}")] if track else []
    texts.append(plain(f"{release.artist} {release.title}"))
    if release.year:
        texts.append(plain(f"{release.title} {release.year}"))
    if group_title:
        texts.append(plain(f"{release.artist} {group_title}"))
        if release.year:
            texts.append(plain(f"{group_title} {release.year}"))
    if track and (latin_track := latin_text(track.title)):
        texts.append(latin_track)
    if latin_release := latin_text(release.title):
        texts.append(latin_release)
    if group_title and (latin_group := latin_text(group_title)):
        texts.append(latin_group)
    if short := short_text(release.artist, group_title or release.title):
        texts.append(short)
    return list(dict.fromkeys(texts))
