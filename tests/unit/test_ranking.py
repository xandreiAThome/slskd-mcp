from __future__ import annotations

from collections.abc import Sequence

import pytest

from slskd_mcp.domain import (
    QualityTier,
    RankingPrefs,
    Release,
    ReleaseGroup,
    SharedFile,
    Track,
    UploaderStatus,
    UserResponse,
)
from slskd_mcp.ranking import rank, unaccepted_tier, unchecked

pytestmark = pytest.mark.anyio

LENGTHS = [200, 180, 240]


def release(
    rid: str = "r-us", lengths: Sequence[int] = LENGTHS, mediums: Sequence[int] | None = None
) -> Release:
    media = list(mediums) if mediums else [1] * len(lengths)
    tracks = tuple(
        Track(
            medium=m, position=i + 1, title=f"T{i + 1}", length_ms=s * 1000, recording_id=f"rec{i}"
        )
        for i, (s, m) in enumerate(zip(lengths, media, strict=True))
    )
    return Release(
        id=rid,
        title="Album",
        artist="Artist",
        date="1997-05-21",
        country="GB",
        release_group_id="rg",
        medium_count=max(media),
        tracks=tracks,
    )


def group(*releases: Release) -> ReleaseGroup:
    return ReleaseGroup(id="rg", title="Album", artist="Artist", releases=releases)


def flac(folder: str, n: int, length: int | None, depth: int | None = 16) -> SharedFile:
    return SharedFile(
        filename=f"{folder}\\{n:02d} - Song.flac",
        size=30_000_000,
        extension="flac",
        bit_depth=depth,
        sample_rate=44100,
        length_s=length,
    )


def mp3(folder: str, n: int, length: int | None, bitrate: int, vbr: bool = False) -> SharedFile:
    return SharedFile(
        filename=f"{folder}\\{n:02d} - Song.mp3",
        size=8_000_000,
        extension="mp3",
        bit_rate=bitrate,
        length_s=length,
        is_variable_bit_rate=vbr,
    )


def flac_folder(folder: str, lengths: Sequence[int | None] = LENGTHS, depth: int | None = 16):
    return [flac(folder, i + 1, s, depth) for i, s in enumerate(lengths)]


def mp3_folder(folder: str, bitrate: int, vbr: bool = False, lengths: Sequence[int] = LENGTHS):
    return [mp3(folder, i + 1, s, bitrate, vbr) for i, s in enumerate(lengths)]


def user(
    name: str,
    files: Sequence[SharedFile],
    *,
    free: bool = True,
    queue: int = 0,
    speed: int = 1_000_000,
) -> UserResponse:
    return UserResponse(
        username=name,
        uploader_status=UploaderStatus(free, queue, speed),
        files=tuple(files),
    )


def shares(*responses: UserResponse, hidden: Sequence[tuple[str, SharedFile]] = ()):
    """A folder listing that returns what each user shares: their search files plus `hidden`
    ones search didn't show. Users not in `responses` are offline."""
    by_user: dict[str, list[SharedFile]] = {r.username: list(r.files) for r in responses}
    for username, f in hidden:
        by_user[username].append(f)
    calls: list[tuple[str, str]] = []

    async def list_folder(username: str, directory: str) -> list[SharedFile] | None:
        calls.append((username, directory))
        if username not in by_user:
            return None
        return [f for f in by_user[username] if f.directory == directory]

    list_folder.calls = calls  # type: ignore[attr-defined]
    return list_folder


def prefs(*tiers: str, exact_edition: bool = False) -> RankingPrefs:
    return RankingPrefs(
        quality=tuple(QualityTier(t) for t in tiers or ("flac", "flac-24", "mp3-320", "mp3-v0")),
        exact_edition=exact_edition,
    )


async def test_a_complete_flac_folder_is_the_recommended_candidate():
    target = release()
    responses = [user("bob", flac_folder("@@x\\Music\\Album"))]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert ranking.near_miss is None
    [top] = ranking.candidates
    assert top.username == "bob"
    assert top.folder == "@@x\\Music\\Album"
    assert top.tier is QualityTier.FLAC
    assert top.quality == "FLAC 16-bit / 44.1 kHz"
    assert (top.completeness.matched, top.completeness.expected) == (3, 3)
    assert top.release == target
    assert not top.edition_switched


# --- Quality tiers ---------------------------------------------------------------


async def test_quality_order_comes_first_even_over_a_free_slot():
    target = release()
    responses = [
        user("mp3fan", mp3_folder("a\\Album", 320), free=True, speed=9_000_000),
        user("flacfan", flac_folder("b\\Album"), free=False, queue=40, speed=10),
    ]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert [c.username for c in ranking.candidates] == ["flacfan", "mp3fan"]
    assert [c.tier for c in ranking.candidates] == [QualityTier.FLAC, QualityTier.MP3_320]


async def test_list_order_is_the_users_preference():
    target = release()
    responses = [
        user("cd", flac_folder("a\\Album", depth=16)),
        user("hires", [*flac_folder("b\\Album", depth=24)]),
    ]

    best_available = await rank(
        group(target), target.id, responses, prefs("flac-24", "flac"), shares(*responses)
    )
    cd_first = await rank(
        group(target), target.id, responses, prefs("flac", "flac-24"), shares(*responses)
    )

    assert [c.username for c in best_available.candidates] == ["hires", "cd"]
    assert [c.username for c in cd_first.candidates] == ["cd", "hires"]


async def test_a_tier_left_out_of_the_list_is_rejected():
    target = release()
    responses = [user("hires", flac_folder("b\\Album", depth=24))]

    ranking = await rank(group(target), target.id, responses, prefs("flac"), shares(*responses))

    assert ranking.candidates == ()


async def test_a_candidates_tier_is_its_worst_file():
    target = release()
    files = [*flac_folder("a\\Album", LENGTHS[:2]), mp3("a\\Album", 3, LENGTHS[2], 320)]
    responses = [user("mixed", files)]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    [top] = ranking.candidates
    assert top.tier is QualityTier.MP3_320
    assert top.quality == "MP3 320 CBR"


@pytest.mark.parametrize(
    ("bitrate", "vbr", "tier"),
    [(320, False, "mp3-320"), (245, True, "mp3-v0"), (256, False, "mp3-256")],
)
async def test_mp3_tiers(bitrate: int, vbr: bool, tier: str):
    target = release()
    responses = [user("u", mp3_folder("a\\Album", bitrate, vbr))]
    every_tier = prefs("mp3-320", "mp3-v0", "mp3-256")

    ranking = await rank(group(target), target.id, responses, every_tier, shares(*responses))

    assert ranking.candidates[0].tier == QualityTier(tier)


async def test_flac_with_unknown_bit_depth_counts_as_flac_and_ranks_below_known():
    target = release()
    responses = [
        user("unknown", flac_folder("a\\Album", depth=None), free=True, speed=9_000_000),
        user("known", flac_folder("b\\Album", depth=16), free=False, queue=10),
    ]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert [c.username for c in ranking.candidates] == ["known", "unknown"]
    unknown = ranking.candidates[1]
    assert unknown.tier is QualityTier.FLAC
    assert unknown.quality == "FLAC ?-bit"
    assert unknown.bit_depth_unknown


async def test_the_full_listing_can_reveal_an_unknown_bit_depth():
    target = release()
    searched = user("u", flac_folder("a\\Album", depth=None))
    listing_user = user("u", flac_folder("a\\Album", depth=24))

    ranking = await rank(
        group(target), target.id, [searched], prefs("flac-24", "flac"), shares(listing_user)
    )

    [top] = ranking.candidates
    assert top.tier is QualityTier.FLAC_24
    assert not top.bit_depth_unknown


# --- Order within a tier ---------------------------------------------------------


async def test_within_a_tier_free_slot_then_queue_then_speed():
    target = release()
    responses = [
        user("slow-free", flac_folder("a\\Album"), free=True, queue=0, speed=10),
        user("fast-busy", flac_folder("b\\Album"), free=False, queue=1, speed=9_000_000),
        user("long-queue", flac_folder("c\\Album"), free=False, queue=50, speed=9_000_000),
        user("fast-free", flac_folder("d\\Album"), free=True, queue=0, speed=5_000_000),
    ]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert [c.username for c in ranking.candidates] == [
        "fast-free",
        "slow-free",
        "fast-busy",
        "long-queue",
    ]


# --- Completeness ----------------------------------------------------------------


async def test_a_file_outside_the_duration_tolerance_disqualifies():
    target = release()
    responses = [user("u", flac_folder("a\\Album", [200, 186, 240]))]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert ranking.candidates == ()
    assert ranking.near_miss is not None
    assert "2/3" in ranking.near_miss.reason


async def test_files_without_a_length_are_allowed():
    target = release()
    responses = [user("u", flac_folder("a\\Album", [200, None, 243]))]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    [top] = ranking.candidates
    assert top.completeness.largest_gap_s == 3


async def test_non_audio_files_are_fine_but_extra_audio_disqualifies():
    target = release()
    with_art = [
        *flac_folder("a\\Album"),
        SharedFile("a\\Album\\cover.jpg", 100, "jpg"),
        SharedFile("a\\Album\\rip.log", 100, "log"),
    ]
    with_bonus = [*flac_folder("b\\Album"), flac("b\\Album", 4, 100)]
    responses = [user("art", with_art), user("bonus", with_bonus)]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    [top] = ranking.candidates
    assert top.username == "art"
    assert set(top.completeness.extras) == {"cover.jpg", "rip.log"}
    assert len(top.files) == 5


async def test_the_full_listing_finds_tracks_search_missed():
    target = release()
    searched = user("u", flac_folder("a\\Album")[:2])
    missing = flac_folder("a\\Album")[2]

    ranking = await rank(
        group(target), target.id, [searched], prefs(), shares(searched, hidden=[("u", missing)])
    )

    [top] = ranking.candidates
    assert len(top.files) == 3


async def test_the_full_listing_finds_extra_audio_search_missed():
    target = release()
    searched = user("u", flac_folder("a\\Album"))
    bonus = flac("a\\Album", 4, 100)

    ranking = await rank(
        group(target), target.id, [searched], prefs(), shares(searched, hidden=[("u", bonus)])
    )

    assert ranking.candidates == ()


async def test_listing_stops_at_the_first_complete_candidate_in_a_tier():
    target = release()
    responses = [user(f"u{i}", flac_folder(f"d{i}\\Album"), queue=i) for i in range(5)]
    listing = shares(*responses)

    await rank(group(target), target.id, responses, prefs(), listing)

    assert listing.calls == [("u0", "d0\\Album")]  # type: ignore[attr-defined]


async def test_an_offline_user_is_dropped():
    target = release()
    online = user("online", flac_folder("a\\Album"), queue=5)
    offline = user("offline", flac_folder("b\\Album"), queue=0)

    ranking = await rank(group(target), target.id, [offline, online], prefs(), shares(online))

    assert [c.username for c in ranking.candidates] == ["online"]


async def test_disc_subfolders_merge_under_their_parent_for_a_multi_disc_release():
    target = release(lengths=[200, 180, 240, 210], mediums=[1, 1, 2, 2])
    files = [
        flac("u\\Album\\CD1", 1, 200),
        flac("u\\Album\\CD1", 2, 180),
        flac("u\\Album\\CD2", 1, 240),
        flac("u\\Album\\CD2", 2, 210),
    ]
    responses = [user("u", files)]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    [top] = ranking.candidates
    assert top.folder == "u\\Album"
    assert top.completeness.matched == 4


# --- Editions --------------------------------------------------------------------


async def test_a_folder_that_fits_another_edition_switches_the_target():
    target = release("r-us", [200, 180, 240])
    japan = release("r-jp", [200, 180, 240, 150])
    responses = [user("u", flac_folder("a\\Album", [200, 180, 240, 150]))]

    ranking = await rank(group(target, japan), target.id, responses, prefs(), shares(*responses))

    [top] = ranking.candidates
    assert top.release.id == "r-jp"
    assert top.edition_switched


async def test_a_named_edition_must_match_exactly():
    target = release("r-us", [200, 180, 240])
    japan = release("r-jp", [200, 180, 240, 150])
    responses = [user("u", flac_folder("a\\Album", [200, 180, 240, 150]))]

    ranking = await rank(
        group(target, japan), target.id, responses, prefs(exact_edition=True), shares(*responses)
    )

    assert ranking.candidates == ()


# --- Near-miss -------------------------------------------------------------------


async def test_near_miss_names_the_rejected_quality_of_a_complete_folder():
    target = release()
    responses = [user("u", mp3_folder("a\\Album", 192))]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert ranking.candidates == ()
    assert ranking.near_miss is not None
    assert ranking.near_miss.username == "u"
    assert "MP3 192 CBR" in ranking.near_miss.reason


async def test_near_miss_names_the_most_complete_folder():
    target = release(lengths=[200] * 14)
    responses = [
        user("few", flac_folder("a\\Album", [200] * 5)),
        user("most", flac_folder("b\\Album", [200] * 11)),
    ]

    ranking = await rank(group(target), target.id, responses, prefs(), shares(*responses))

    assert ranking.near_miss is not None
    assert ranking.near_miss.username == "most"
    assert ranking.near_miss.reason == "11/14 tracks"


async def test_no_responses_is_no_candidates_and_no_near_miss():
    target = release()

    ranking = await rank(group(target), target.id, [], prefs(), shares())

    assert ranking == ranking.__class__((), None)


async def test_lower_tiers_are_not_listed_once_a_better_tier_has_a_complete_candidate():
    target = release()
    responses = [user("flac", flac_folder("a\\Album")), user("mp3", mp3_folder("b\\Album", 320))]
    listing = shares(*responses)

    ranking = await rank(group(target), target.id, responses, prefs(), listing)

    assert listing.calls == [("flac", "a\\Album")]  # type: ignore[attr-defined]
    assert [c.username for c in ranking.candidates] == ["flac", "mp3"]


FLAC_ONLY = (QualityTier.FLAC,)


@pytest.mark.parametrize(
    ("fmt", "bit_depth", "accepted", "expected"),
    [
        ("FLAC", 24, FLAC_ONLY, QualityTier.FLAC_24),
        ("FLAC", 16, (QualityTier.FLAC_24,), QualityTier.FLAC),
        ("flac", 24, FLAC_ONLY, QualityTier.FLAC_24),
        ("FLAC", 24, (QualityTier.FLAC, QualityTier.FLAC_24), None),
        ("FLAC", 16, FLAC_ONLY, None),
        ("FLAC", None, (QualityTier.MP3_320,), None),
        ("FLAC", 0, (QualityTier.MP3_320,), None),
        ("MP3", 24, FLAC_ONLY, None),
    ],
)
def test_unaccepted_tier_names_the_real_flac_tier_only_when_not_accepted(
    fmt: str, bit_depth: int | None, accepted: tuple[QualityTier, ...], expected: QualityTier | None
):
    assert unaccepted_tier(fmt, bit_depth, accepted) == expected


def test_unchecked_merges_disc_subfolders_under_shared_parent():
    placeholder = release()
    files = flac_folder("music\\OST\\CD1", [200, 180]) + flac_folder("music\\OST\\CD2", [240, 210])
    responses = [user("u", files)]

    candidates = unchecked(placeholder, responses, prefs())

    assert len(candidates) == 1
    assert candidates[0].folder == "music\\OST"
    assert len(candidates[0].files) == 4
    assert candidates[0].completeness.matched == 4


@pytest.mark.parametrize(
    ("disc1", "disc2"),
    [
        ("Disc 1 - Sakura and Violet Thunder", "Disc 2 - Stories of the Floating World"),
        ("CD 1 — First", "CD 2 — Second"),
        ("Disc 01. Opening", "Disc 02. Ending"),
        ("CD1 (Bonus)", "CD2 (Live)"),
    ],
)
async def test_titled_disc_subfolders_merge_in_rank_and_unchecked(disc1: str, disc2: str):
    target = release(lengths=[200, 180, 240, 210], mediums=[1, 1, 2, 2])
    files = flac_folder(f"music\\OST\\{disc1}", [200, 180]) + flac_folder(
        f"music\\OST\\{disc2}", [240, 210]
    )
    responses = [user("u", files)]

    ranked = await rank(group(target), target.id, responses, prefs(), shares(*responses))
    assert len(ranked.candidates) == 1
    assert ranked.candidates[0].folder == "music\\OST"
    assert len(ranked.candidates[0].files) == 4

    override = unchecked(target, responses, prefs())
    assert len(override) == 1
    assert override[0].folder == "music\\OST"
    assert len(override[0].files) == 4


async def test_disc_subfolders_merge_when_alternate_edition_is_multi_disc():
    single_disc = release(rid="r-1", lengths=[200, 180])
    two_disc = release(rid="r-2", lengths=[200, 180, 240, 210], mediums=[1, 1, 2, 2])
    files = flac_folder("music\\Album\\Disc 1", [200, 180]) + flac_folder(
        "music\\Album\\Disc 2", [240, 210]
    )
    responses = [user("u", files)]

    ranked = await rank(
        group(single_disc, two_disc), single_disc.id, responses, prefs(), shares(*responses)
    )

    assert len(ranked.candidates) == 1
    assert ranked.candidates[0].release.id == "r-2"
    assert ranked.candidates[0].edition_switched is True
    assert ranked.candidates[0].folder == "music\\Album"
