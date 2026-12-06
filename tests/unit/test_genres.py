from __future__ import annotations

from slskd_mcp.domain import Genre, Release, Track
from slskd_mcp.genres import (
    Decided,
    GenreSources,
    decide,
    is_thin,
    recording_genres_map,
    track_genres,
)


def mb(*genres: tuple[str, int]) -> tuple[Genre, ...]:
    return tuple(Genre(name, count) for name, count in genres)


def test_the_genre_tag_holds_every_voted_musicbrainz_genre_sorted_by_votes():
    sources = GenreSources(
        release_group=mb(("indie rock", 2), ("art rock", 9), ("britpop", 1)),
        release=mb(("alternative rock", 4), ("rock", 1)),
    )

    decision = decide(sources)

    assert decision == Decided(
        ("art rock", "alternative rock", "indie rock", "britpop", "rock"), "musicbrainz"
    )


def test_non_positive_votes_are_filtered_out():
    sources = GenreSources(
        release_group=mb(("art rock", 3), ("pop", 0), ("metal", -2)),
        release=mb(("rock", 0)),
    )

    decision = decide(sources)

    assert decision == Decided(("art rock",), "musicbrainz")


def test_votes_for_normalised_spellings_are_summed():
    sources = GenreSources(
        release_group=mb(("art-rock", 2), ("indie rock", 3)),
        release=mb(("Art Rock", 2)),
    )

    decision = decide(sources)

    assert decision == Decided(("art-rock", "indie rock"), "musicbrainz")


def test_one_voted_musicbrainz_genre_wins_for_the_tag_over_fallbacks():
    sources = GenreSources(
        release_group=mb(("techno", 1)),
        discogs=mb(("ambient", 1), ("idm", 1)),
        artist=mb(("art rock", 5)),
        suggested=("trap",),
    )

    decision = decide(sources)

    assert decision == Decided(("techno",), "musicbrainz")


def test_zero_voted_musicbrainz_genres_fall_back_to_discogs():
    sources = GenreSources(
        release_group=mb(("techno", 0)),
        discogs=mb(("ambient", 1), ("idm", 1), ("electronic", 1), ("downtempo", 1)),
        artist=mb(("art rock", 5)),
    )

    decision = decide(sources)

    assert decision == Decided(("ambient", "idm", "electronic", "downtempo"), "discogs")


def test_zero_voted_musicbrainz_genres_fall_back_to_artist_genres():
    sources = GenreSources(
        artist=mb(("art rock", 5), ("indie rock", 2), ("britpop", 1), ("post-rock", 1)),
    )

    decision = decide(sources)

    assert decision == Decided(("art rock", "indie rock", "britpop", "post-rock"), "artist")


def test_zero_voted_musicbrainz_genres_fall_back_to_the_models_suggestion():
    sources = GenreSources(suggested=("trap", "southern hip hop"))

    decision = decide(sources)

    assert decision == Decided(("trap", "southern hip hop"), "suggestion")


def test_no_genres_from_any_source_returns_empty():
    decision = decide(GenreSources())

    assert decision == Decided((), None)


def test_thin_counts_distinct_positively_voted_genres():
    assert is_thin((), 1)
    assert is_thin(mb(("rock", 0), ("pop", -1)), 1)
    assert is_thin(mb(("art rock", 10)), 1)
    assert is_thin(mb(("art-rock", 2), ("Art Rock", 3)), 1)
    assert not is_thin(mb(("rock", 1), ("pop", 1)), 1)
    assert not is_thin(mb(("rock", 1)), 0)


def test_track_genres_replaces_release_genres_when_recording_has_positive_votes():
    track = Track(
        medium=1,
        position=1,
        title="Airbag",
        length_ms=284400,
        recording_id="rec-1",
        genres=mb(("art-rock", 2), ("shoegaze", 3), ("Art Rock", 2), ("pop", 0), ("metal", -1)),
    )

    assert track_genres(track, ("alternative rock", "indie rock")) == ("art-rock", "shoegaze")


def test_track_genres_falls_back_to_release_genres_when_recording_has_no_positive_votes():
    empty = Track(1, 1, "Airbag", 284400, "rec-1", genres=())
    zero = Track(1, 2, "Paranoid Android", 383000, "rec-2", genres=mb(("rock", 0), ("pop", -1)))
    fallback = ("alternative rock", "art rock")

    assert track_genres(empty, fallback) == fallback
    assert track_genres(zero, fallback) == fallback


def test_recording_genres_map_includes_only_tracks_with_positively_voted_genres():
    release = Release(
        id="rel-1",
        title="OK Computer",
        artist="Radiohead",
        date="1997-07-01",
        country="US",
        release_group_id="rg-1",
        medium_count=1,
        tracks=(
            Track(1, 1, "Airbag", 284400, "rec-1", genres=mb(("shoegaze", 2), ("art rock", 5))),
            Track(1, 2, "Paranoid Android", 383000, "rec-2", genres=mb(("rock", 0))),
            Track(1, 3, "Subterranean", 267000, "rec-3"),
        ),
    )

    assert recording_genres_map(release) == {"rec-1": ("art rock", "shoegaze")}
