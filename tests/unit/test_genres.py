from __future__ import annotations

from slskd_mcp.domain import Genre, TopLevelGenre
from slskd_mcp.genres import (
    DEFAULT_TABLE,
    Decided,
    GenreMapping,
    GenreSources,
    Unclear,
    decide,
    is_thin,
)

ROCK, ELECTRONIC, HIP_HOP = (TopLevelGenre(t) for t in ("Rock", "Electronic", "Hip Hop"))
TABLE = {
    "Rock": ["alternative rock", "art rock", "indie rock"],
    "Electronic": ["techno", "house", "ambient", "idm"],
    "Hip Hop": ["trap", "boom bap"],
}


def mb(*genres: tuple[str, int]) -> tuple[Genre, ...]:
    return tuple(Genre(name, count) for name, count in genres)


def test_votes_are_summed_per_top_level_genre_and_the_highest_total_wins():
    # Electronic has the single biggest genre, but Rock's genres add up to more.
    sources = GenreSources(
        release_group=mb(("techno", 5), ("art rock", 3), ("alternative rock", 3), ("indie rock", 1))
    )

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert decision == Decided(ROCK, ("techno", "art rock", "alternative rock"), "musicbrainz")


def test_the_genre_tag_holds_the_top_three_specific_genres_by_votes():
    sources = GenreSources(
        release_group=mb(("indie rock", 2), ("art rock", 9)),
        release=mb(("alternative rock", 4), ("rock", 1)),
    )

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert isinstance(decision, Decided)
    assert decision.genres == ("art rock", "alternative rock", "indie rock")


def test_a_tie_between_top_level_genres_is_unclear():
    sources = GenreSources(release_group=mb(("techno", 3), ("art rock", 3)))

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert isinstance(decision, Unclear)
    assert set(decision.top_genres) == {"Rock", "Electronic"}
    assert decision.genres == ("techno", "art rock")


def test_nothing_mapping_is_unclear_and_offers_every_top_level_genre():
    sources = GenreSources(release_group=mb(("hyperpop", 7), ("bubblegum bass", 3)))

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert isinstance(decision, Unclear)
    assert decision.top_genres == ("Rock", "Electronic", "Hip Hop")
    assert decision.unmapped == ("hyperpop", "bubblegum bass")


def test_choosing_a_top_level_genre_settles_an_unclear_fit():
    unclear = decide(
        GenreSources(release_group=mb(("hyperpop", 7))), GenreMapping(TABLE), thin_votes=2
    )
    assert isinstance(unclear, Unclear)

    assert unclear.settle(ELECTRONIC) == Decided(ELECTRONIC, ("hyperpop",), "musicbrainz")


def test_names_match_normalised_ignoring_case_hyphens_and_spaces():
    sources = GenreSources(release_group=mb(("Hip-Hop", 1), ("Boom-Bap", 4), ("TRAP", 2)))

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert isinstance(decision, Decided)
    assert decision.top_genre == "Hip Hop"


def test_a_top_level_genre_name_maps_to_itself():
    decision = decide(
        GenreSources(release_group=mb(("electronic", 4))), GenreMapping(TABLE), thin_votes=2
    )

    assert isinstance(decision, Decided)
    assert decision.top_genre == "Electronic"


def test_learned_mappings_cover_what_the_table_does_not():
    mapping = GenreMapping(TABLE, learned={"hyperpop": "Electronic"})

    decision = decide(GenreSources(release_group=mb(("hyperpop", 7))), mapping, thin_votes=2)

    assert isinstance(decision, Decided)
    assert decision.top_genre == "Electronic"


def test_config_entries_take_precedence_over_learned_ones():
    mapping = GenreMapping(TABLE, learned={"art-rock": "Electronic"})

    assert mapping.top_level_of("art rock") == "Rock"


def test_a_learned_mapping_to_a_top_level_genre_no_longer_configured_is_ignored():
    mapping = GenreMapping(TABLE, learned={"hyperpop": "Pop"})

    assert mapping.top_level_of("hyperpop") is None


def test_thin_musicbrainz_genres_give_way_to_the_artist_genres():
    sources = GenreSources(
        release_group=mb(("techno", 1)), artist=mb(("art rock", 5), ("indie rock", 2))
    )

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert decision == Decided(ROCK, ("art rock", "indie rock"), "artist")


def test_thin_musicbrainz_genres_give_way_to_the_models_suggestion():
    sources = GenreSources(release_group=mb(("techno", 1)), suggested=("trap",))

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert decision == Decided(HIP_HOP, ("trap",), "suggestion")


def test_thin_musicbrainz_genres_alone_are_not_used():
    decision = decide(
        GenreSources(release_group=mb(("techno", 1))), GenreMapping(TABLE), thin_votes=2
    )

    assert isinstance(decision, Unclear)
    assert decision.genres == ()
    assert decision.source is None


def test_the_models_suggested_genres_come_last():
    sources = GenreSources(suggested=("trap",))

    decision = decide(sources, GenreMapping(TABLE), thin_votes=2)

    assert decision == Decided(HIP_HOP, ("trap",), "suggestion")


def test_no_genres_from_any_source_is_unclear_with_no_specific_genres():
    decision = decide(GenreSources(), GenreMapping(TABLE), thin_votes=2)

    assert isinstance(decision, Unclear)
    assert decision.genres == ()
    assert decision.top_genres == ("Rock", "Electronic", "Hip Hop")


def test_thin_means_no_genre_has_enough_votes():
    assert is_thin((), 2)
    assert is_thin(mb(("rock", 1), ("pop", 1)), 2)
    assert not is_thin(mb(("rock", 1), ("pop", 2)), 2)


def test_a_top_level_genre_is_found_by_its_normalised_name():
    mapping = GenreMapping(TABLE)

    assert mapping.top_level("hip-hop") == "Hip Hop"
    assert mapping.top_level("Polka") is None


def test_the_default_table_maps_common_genres():
    mapping = GenreMapping(DEFAULT_TABLE)

    assert mapping.top_level_of("alternative rock") == "Rock"
    assert mapping.top_level_of("techno") == "Electronic"
    assert mapping.top_level_of("hip hop") == "Hip Hop"


def test_choosing_a_fit_when_nothing_mapped_learns_the_unmapped_genres():
    unclear = decide(
        GenreSources(release_group=mb(("hyperpop", 7), ("bubblegum bass", 3))),
        GenreMapping(TABLE),
        thin_votes=2,
    )
    assert isinstance(unclear, Unclear)

    assert unclear.fits(ELECTRONIC) == {"hyperpop": "Electronic", "bubblegum bass": "Electronic"}


def test_breaking_a_tie_learns_nothing_about_the_unmapped_genres():
    unclear = decide(
        GenreSources(release_group=mb(("techno", 3), ("art rock", 3), ("hyperpop", 2))),
        GenreMapping(TABLE),
        thin_votes=2,
    )
    assert isinstance(unclear, Unclear)

    assert unclear.fits(ROCK) == {}


def test_the_models_own_suggested_genres_are_never_learned():
    unclear = decide(GenreSources(suggested=("hyperpop",)), GenreMapping(TABLE), thin_votes=2)
    assert isinstance(unclear, Unclear)

    assert unclear.fits(ELECTRONIC) == {}
