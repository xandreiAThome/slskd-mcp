"""Search texts: the ordered queries a Release is searched for on Soulseek, and plain text."""

from __future__ import annotations

from dataclasses import replace

import pytest

from slskd_mcp.domain import Release, Track
from slskd_mcp.search import override_search_texts, plain, search_texts
from tests.fakes.releases import ok_computer

OK_COMPUTER = ok_computer()
PARANOID_ANDROID = OK_COMPUTER.tracks[1]

CLASSICAL = replace(
    OK_COMPUTER,
    title="Préludes, Livres I et II / Deux arabesques / L'isle joyeuse / Pour le piano",
    artist="Claude Debussy; Jean-Yves Thibaudet",
    date="1996-11-19",
    release_group_title="Complete Works for Solo Piano, Vol. 1",
)
CLASSICAL_TEXTS = [
    # The classical title is long, so the last Search text is its short form.
    "Claude Debussy Jean Yves Thibaudet Préludes Livres I et II Deux arabesques "
    "L isle joyeuse Pour le piano",
    "Préludes Livres I et II Deux arabesques L isle joyeuse Pour le piano 1996",
    "Claude Debussy Jean Yves Thibaudet Complete Works for Solo Piano Vol 1",
    "Complete Works for Solo Piano Vol 1 1996",
    "Debussy Thibaudet Complete Works Solo",
]

MIXED = replace(OK_COMPUTER, artist="Hoyo", title="原神 La vaguelette", date="2022-01-01")

SAW_VOL_2 = replace(
    OK_COMPUTER, artist="Aphex Twin", title="Selected Ambient Works Vol 2", date="1994-11-07"
)

CREEP = replace(
    OK_COMPUTER,
    title="Creep",
    date="1992-09-21",
    tracks=(Track(1, 1, "Creep", 238_000, "rec-creep"),),
)

SEARCH_ROWS: list[tuple[str, Release, Track | None, str | None, list[str]]] = [
    ("a Release alone", OK_COMPUTER, None, None, ["Radiohead OK Computer", "OK Computer 1997"]),
    (
        "no year adds no year Search text",
        replace(OK_COMPUTER, date=None),
        None,
        None,
        ["Radiohead OK Computer"],
    ),
    (
        "a Track is searched before its Release",
        OK_COMPUTER,
        PARANOID_ANDROID,
        None,
        ["Radiohead Paranoid Android", "Radiohead OK Computer", "OK Computer 1997"],
    ),
    (
        "a Release group title the same as the Release is searched once",
        OK_COMPUTER,
        PARANOID_ANDROID,
        "OK Computer",
        ["Radiohead Paranoid Android", "Radiohead OK Computer", "OK Computer 1997"],
    ),
    (
        "a different Release group title, then mixed-script and short texts",
        CLASSICAL,
        None,
        "Complete Works for Solo Piano, Vol. 1",
        CLASSICAL_TEXTS,
    ),
    (
        "a mixed-script title adds its Latin-only text",
        MIXED,
        None,
        None,
        ["Hoyo 原神 La vaguelette", "原神 La vaguelette 2022", "La vaguelette"],
    ),
    (
        "stopwords are left out of the short text",
        SAW_VOL_2,
        None,
        None,
        [
            "Aphex Twin Selected Ambient Works Vol 2",
            "Selected Ambient Works Vol 2 1994",
            "Twin Selected Ambient Works",
        ],
    ),
    (
        "a repeated Search text is dropped",
        CREEP,
        CREEP.tracks[0],
        None,
        ["Radiohead Creep", "Creep 1992"],
    ),
]


@pytest.mark.parametrize(
    ("release", "track", "group_title", "expected"),
    [
        pytest.param(release, track, group_title, expected, id=case)
        for case, release, track, group_title, expected in SEARCH_ROWS
    ],
)
def test_search_texts_runs_from_most_specific_to_least(
    release: Release, track: Track | None, group_title: str | None, expected: list[str]
):
    assert search_texts(release, track, group_title=group_title) == expected


PLAIN_ROWS = [
    pytest.param("AC/DC: Back in Black", "AC DC Back in Black", id="punctuation becomes spaces"),
    pytest.param("Préludes, Livres 原神", "Préludes Livres 原神", id="accents and CJK are kept"),
    pytest.param("  A  B\tC\nD  ", "A B C D", id="runs of whitespace collapse"),
    pytest.param("", "", id="an empty string stays empty"),
]


OVERRIDE_ROWS = [
    pytest.param(
        "Nobody", "Nothing", ["Nobody Nothing"], id="a short request has only the full text"
    ),
    pytest.param(
        "Claude Debussy; Jean-Yves Thibaudet",
        "Complete Works for Solo Piano, Vol. 1",
        [
            "Claude Debussy Jean Yves Thibaudet Complete Works for Solo Piano Vol 1",
            "Debussy Thibaudet Complete Works Solo",
        ],
        id="a long request adds the short text",
    ),
    pytest.param(
        "",
        "Complete Works for Solo Piano Vol 1 Extraordinary",
        [
            "Complete Works for Solo Piano Vol 1 Extraordinary",
            "Complete Works Solo",
        ],
        id="no artist still gets a short text from a long query",
    ),
    pytest.param(
        "Edward Wren, feat. Someone Else & Another Person",
        "Northern Lights Symphony",
        [
            "Edward Wren feat Someone Else Another Person Northern Lights Symphony",
            "Wren Else Person Northern Lights Symphony",
        ],
        id="surnames split on commas, feat. and &",
    ),
    pytest.param(
        "Aaaa Bbbb",
        "I II IV",
        ["Aaaa Bbbb I II IV"],
        id="no distinctive title words means no short text",
    ),
]


@pytest.mark.parametrize(("artist", "title", "expected"), OVERRIDE_ROWS)
def test_override_search_texts_is_the_full_text_then_the_short_one(
    artist: str, title: str, expected: list[str]
):
    assert override_search_texts(artist, title) == expected


@pytest.mark.parametrize(("text", "expected"), PLAIN_ROWS)
def test_plain_removes_punctuation_and_collapses_spaces(text: str, expected: str):
    assert plain(text) == expected
