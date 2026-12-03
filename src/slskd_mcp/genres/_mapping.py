"""Which Top-level genre a specific genre belongs under: the table, then learned mappings."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from slskd_mcp.domain import TopLevelGenre

DEFAULT_TABLE: Mapping[str, Sequence[str]] = {
    "Rock": [
        "rock",
        "alternative rock",
        "art rock",
        "indie rock",
        "post-punk",
        "punk",
        "punk rock",
        "hard rock",
        "grunge",
        "shoegaze",
        "britpop",
        "post-britpop",
        "post-rock",
        "progressive rock",
        "psychedelic rock",
        "garage rock",
        "noise rock",
        "math rock",
        "emo",
        "new wave",
        "experimental rock",
        "space rock",
        "stoner rock",
        "pop rock",
        "blues rock",
        "folk rock",
        "krautrock",
        "dream pop",
        "slowcore",
        "rock and roll",
    ],
    "Metal": [
        "metal",
        "heavy metal",
        "black metal",
        "death metal",
        "doom metal",
        "thrash metal",
        "sludge metal",
        "progressive metal",
        "metalcore",
        "nu metal",
        "power metal",
        "post-metal",
        "grindcore",
        "deathcore",
        "industrial metal",
    ],
    "Pop": [
        "pop",
        "synth-pop",
        "electropop",
        "dance-pop",
        "indie pop",
        "art pop",
        "k-pop",
        "j-pop",
        "teen pop",
        "chamber pop",
        "baroque pop",
        "power pop",
        "sophisti-pop",
        "city pop",
    ],
    "Electronic": [
        "electronic",
        "techno",
        "house",
        "deep house",
        "ambient",
        "idm",
        "trance",
        "drum and bass",
        "dubstep",
        "uk garage",
        "electro",
        "downtempo",
        "trip hop",
        "breakbeat",
        "industrial",
        "edm",
        "electronica",
        "synthwave",
        "vaporwave",
        "glitch",
        "minimal techno",
        "footwork",
        "jungle",
    ],
    "Hip Hop": [
        "hip hop",
        "rap",
        "trap",
        "boom bap",
        "conscious hip hop",
        "gangsta rap",
        "abstract hip hop",
        "east coast hip hop",
        "west coast hip hop",
        "southern hip hop",
        "drill",
        "grime",
        "cloud rap",
        "jazz rap",
        "pop rap",
    ],
    "R&B": [
        "r&b",
        "contemporary r&b",
        "soul",
        "neo soul",
        "funk",
        "disco",
        "motown",
        "alternative r&b",
        "new jack swing",
        "quiet storm",
    ],
    "Jazz": [
        "jazz",
        "bebop",
        "hard bop",
        "cool jazz",
        "free jazz",
        "jazz fusion",
        "modal jazz",
        "smooth jazz",
        "swing",
        "big band",
        "post-bop",
        "spiritual jazz",
        "vocal jazz",
    ],
    "Classical": [
        "classical",
        "baroque",
        "romantic",
        "opera",
        "chamber music",
        "symphony",
        "contemporary classical",
        "minimalism",
        "modern classical",
        "choral",
    ],
    "Folk": [
        "folk",
        "indie folk",
        "contemporary folk",
        "singer-songwriter",
        "americana",
        "folk pop",
        "freak folk",
        "chamber folk",
    ],
    "Country": ["country", "alt-country", "bluegrass", "country rock", "outlaw country"],
    "Blues": ["blues", "delta blues", "electric blues", "chicago blues"],
    "Reggae": ["reggae", "dub", "ska", "dancehall", "roots reggae", "rocksteady"],
    "Latin": [
        "latin",
        "reggaeton",
        "salsa",
        "bossa nova",
        "samba",
        "cumbia",
        "latin pop",
        "tango",
        "mpb",
    ],
    "Soundtrack": ["soundtrack", "film score", "video game music", "musical"],
}
"""The shipped table: each Top-level genre with the MusicBrainz genres under it. A `[genres]`
table in config replaces it entirely."""

_SEPARATORS = re.compile(r"[\s\-]+")


def normalise(name: str) -> str:
    """Lowercase, with hyphens and spaces treated the same."""
    return _SEPARATORS.sub(" ", name.strip().casefold())


class GenreMapping:
    """The table's entries first, then learned ones. A Top-level genre's own name maps to it,
    and a specific genre the table lists under several Top-level genres goes to the first."""

    def __init__(
        self, table: Mapping[str, Sequence[str]], learned: Mapping[str, str] | None = None
    ) -> None:
        self.top_levels = tuple(TopLevelGenre(t) for t in table)
        self._top_by_name = {normalise(t): t for t in self.top_levels}
        self._top_of: dict[str, TopLevelGenre] = {}
        for top, genres in zip(self.top_levels, table.values(), strict=True):
            for genre in (top, *genres):
                self._top_of.setdefault(normalise(genre), top)
        for genre, top in (learned or {}).items():
            # A learned fit to a Top-level genre the table no longer has is ignored.
            known = self.top_level(top)
            if known is not None:
                self._top_of.setdefault(normalise(genre), known)

    def top_level_of(self, genre: str) -> TopLevelGenre | None:
        """The Top-level genre a specific genre belongs under, if any."""
        return self._top_of.get(normalise(genre))

    def top_level(self, name: str) -> TopLevelGenre | None:
        """The configured Top-level genre named `name`, matched normalised."""
        return self._top_by_name.get(normalise(name))
