from __future__ import annotations

from slskd_mcp.domain import Genre
from slskd_mcp.genres import Decided, GenreSources, decide, is_thin


def mb(*genres: tuple[str, int]) -> tuple[Genre, ...]:
    return tuple(Genre(name, count) for name, count in genres)


def test_the_genre_tag_holds_the_top_three_specific_genres_by_votes():
    sources = GenreSources(
        release_group=mb(("indie rock", 2), ("art rock", 9)),
        release=mb(("alternative rock", 4), ("rock", 1)),
    )

    decision = decide(sources, thin_votes=2)

    assert decision == Decided(("art rock", "alternative rock", "indie rock"), "musicbrainz")


def test_votes_for_normalised_spellings_are_summed():
    sources = GenreSources(
        release_group=mb(("art-rock", 2), ("indie rock", 3)),
        release=mb(("Art Rock", 2)),
    )

    decision = decide(sources, thin_votes=2)

    assert decision == Decided(("art-rock", "indie rock"), "musicbrainz")


def test_thin_musicbrainz_genres_give_way_to_discogs():
    sources = GenreSources(
        release_group=mb(("techno", 1)),
        discogs=mb(("ambient", 1), ("idm", 1)),
        artist=mb(("art rock", 5)),
    )

    decision = decide(sources, thin_votes=2)

    assert decision == Decided(("ambient", "idm"), "discogs")


def test_thin_musicbrainz_genres_give_way_to_the_artist_genres():
    sources = GenreSources(
        release_group=mb(("techno", 1)), artist=mb(("art rock", 5), ("indie rock", 2))
    )

    decision = decide(sources, thin_votes=2)

    assert decision == Decided(("art rock", "indie rock"), "artist")


def test_thin_musicbrainz_genres_give_way_to_the_models_suggestion():
    sources = GenreSources(release_group=mb(("techno", 1)), suggested=("trap",))

    decision = decide(sources, thin_votes=2)

    assert decision == Decided(("trap",), "suggestion")


def test_thin_musicbrainz_genres_alone_are_not_used():
    decision = decide(GenreSources(release_group=mb(("techno", 1))), thin_votes=2)

    assert decision == Decided((), None)


def test_no_genres_from_any_source_returns_empty():
    decision = decide(GenreSources(), thin_votes=2)

    assert decision == Decided((), None)


def test_thin_means_no_genre_has_enough_votes():
    assert is_thin((), 2)
    assert is_thin(mb(("rock", 1), ("pop", 1)), 2)
    assert not is_thin(mb(("rock", 1), ("pop", 2)), 2)
