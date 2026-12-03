"""Suggesting a Layout from the existing Library's top folder levels."""

from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.domain import Layout
from slskd_mcp.filing import suggest_layout

pytestmark = pytest.mark.anyio

TOP_GENRES = ("Rock", "Electronic", "Hip Hop", "Jazz")


def tree(root: Path, *paths: str) -> Path:
    for p in paths:
        (root / p).mkdir(parents=True, exist_ok=True)
    return root


async def test_a_genre_artist_album_year_tree_suggests_that_preset(tmp_path: Path):
    library = tree(
        tmp_path / "library",
        "Rock/Radiohead/OK Computer (1997)",
        "Rock/Radiohead/Kid A (2000)",
        "Electronic/Aphex Twin/Selected Ambient Works 85-92 (1992)",
        "hip-hop/Nas/Illmatic (1994)",
    )

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.GENRE_ARTIST_ALBUM_YEAR
    assert suggestion.custom_format is None


async def test_a_genre_artist_album_tree_without_years_suggests_that_preset(tmp_path: Path):
    library = tree(
        tmp_path / "library",
        "Rock/Radiohead/OK Computer",
        "Rock/Radiohead/Kid A",
        "Electronic/Aphex Twin/Selected Ambient Works 85-92",
        "hip-hop/Nas/Illmatic",
    )

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.GENRE_ARTIST_ALBUM
    assert suggestion.custom_format is None
    assert "Release folders" in suggestion.reason


async def test_an_artist_album_tree_suggests_that_preset(tmp_path: Path):
    library = tree(
        tmp_path / "library",
        "Radiohead/OK Computer",
        "Radiohead/Kid A",
        "Aphex Twin/Selected Ambient Works 85-92",
        "Nas/Illmatic",
    )

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.ARTIST_ALBUM


async def test_an_artist_album_year_tree_suggests_that_preset(tmp_path: Path):
    library = tree(
        tmp_path / "library",
        "Radiohead/OK Computer (1997)",
        "Radiohead/Kid A (2000)",
        "Nas/Illmatic (1994)",
    )

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.ARTIST_ALBUM_YEAR
    assert suggestion.reason == "top folders are artists; 3 of 3 Release folders end in a year"


async def test_a_flat_artist_dash_album_tree_suggests_a_derived_custom_format(tmp_path: Path):
    library = tree(
        tmp_path / "library",
        "Radiohead - OK Computer (1997)",
        "Radiohead - Kid A (2000)",
        "Nas - Illmatic (1994)",
    )
    (library / "Nas - Illmatic (1994)" / "01 The Genesis.flac").write_bytes(b"")

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.CUSTOM
    assert suggestion.custom_format == (
        "$albumartist - $album%if{$original_year, ($original_year)}%aunique{}"
        "/$disc_prefix$track $title"
    )


async def test_hidden_folders_and_loose_files_are_ignored(tmp_path: Path):
    library = tree(tmp_path / "library", "Radiohead/OK Computer", ".stfolder/x", "@eaDir/y")
    (library / "cover.jpg").write_bytes(b"")

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.ARTIST_ALBUM


async def test_an_empty_or_missing_library_has_no_suggestion(tmp_path: Path):
    assert await suggest_layout(tmp_path / "missing", TOP_GENRES) is None
    assert await suggest_layout(tree(tmp_path / "empty"), TOP_GENRES) is None


async def test_artist_folders_without_subfolders_suggest_artist_album_and_say_why(
    tmp_path: Path,
):
    library = tree(tmp_path / "library", "Radiohead", "Nas")
    (library / "Nas" / "01 The Genesis.flac").write_bytes(b"")

    suggestion = await suggest_layout(library, TOP_GENRES)

    assert suggestion is not None
    assert suggestion.layout is Layout.ARTIST_ALBUM
    assert suggestion.reason == (
        "none of the 2 top folders holds a folder, so there is no year to keep"
    )
