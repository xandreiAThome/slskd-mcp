"""Releases shared by flow and tool tests."""

from __future__ import annotations

from slskd_mcp.domain import Genre, Release, Track

US = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
JP = "1834eae1-741b-3c03-9ca5-0df3decb43ea"
GENRES = (Genre("alternative rock", 28), Genre("art rock", 15), Genre("electronic", 2))
"""OK Computer's Release group genres: Rock, clearly, in the shipped table."""
TRACKS = (("Airbag", 284), ("Paranoid Android", 383), ("Subterranean Homesick Alien", 267))


def ok_computer(rid: str = US, tracks: tuple[tuple[str, int], ...] = TRACKS) -> Release:
    return Release(
        id=rid,
        title="OK Computer",
        artist="Radiohead",
        date="1997-07-01",
        country="US",
        release_group_id="b1392450-e666-3926-a536-22c65f834433",
        medium_count=1,
        tracks=tuple(
            Track(1, i + 1, name, length * 1000, f"rec-{i}")
            for i, (name, length) in enumerate(tracks)
        ),
        release_group_genres=GENRES,
    )
