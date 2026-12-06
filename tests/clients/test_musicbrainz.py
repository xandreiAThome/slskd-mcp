from __future__ import annotations

from typing import Any

import httpx
import pytest

from slskd_mcp.clients.musicbrainz import SEARCH_LIMIT, MusicBrainz
from slskd_mcp.domain import Genre, SearchMode, SearchTerms, UrlLinks
from slskd_mcp.errors import ServiceUnavailable
from tests.fakes.clock import FakeClock
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

US = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
RG = "b1392450-e666-3926-a536-22c65f834433"


type Reply = tuple[int, Any] | httpx.Response | Exception


class Server:
    """Answers each path from a queue of (status, body) replies or whole responses, or raises
    a queued exception; records request times."""

    def __init__(
        self,
        clock: FakeClock,
        replies: dict[str, list[Reply]],
    ) -> None:
        self.clock = clock
        self.replies = replies
        self.requests: list[tuple[float, httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((self.clock.monotonic(), request))
        key = request.url.path
        if "offset" in request.url.params:
            key += f"@{request.url.params['offset']}"
        reply = self.replies[key].pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        status, body = reply
        return httpx.Response(status, json=body)

    @property
    def times(self) -> list[float]:
        return [t for t, _ in self.requests]


def client(server: Server, clock: FakeClock, contact: str = "") -> MusicBrainz:
    return MusicBrainz.create(contact=contact, clock=clock, transport=httpx.MockTransport(server))


async def test_lookup_release_returns_its_tracklist():
    clock = FakeClock()
    server = Server(
        clock, {f"/ws/2/release/{US}": [(200, fixture("musicbrainz", "release-ok-computer-us"))]}
    )

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert release.title == "OK Computer"
    assert release.artist == "Radiohead"
    assert release.date == "1997-07-01"
    assert release.country == "US"
    assert release.release_group_id == RG
    assert release.original_date == "1997-05-21"
    assert release.medium_count == 1
    assert release.track_count == 12
    first = release.tracks[0]
    assert (first.title, first.length_ms, first.medium, first.position) == ("Airbag", 284400, 1, 1)
    [(_, request)] = server.requests
    assert set(request.url.params["inc"].split(" ")) >= {
        "recordings",
        "media",
        "release-groups",
        "genres",
    }


MBDTF = "2fcfcaaa-6594-4291-b79f-2d354139e108"
KANYE = "164f0d73-1234-4e2c-8743-d77bf2191051"


async def test_lookup_release_carries_what_the_tags_need_in_one_request():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-my-beautiful-dark-twisted-fantasy-us")
    server = Server(clock, {f"/ws/2/release/{MBDTF}": [(200, body)]})

    release = await client(server, clock).lookup_release(MBDTF)

    assert release is not None
    assert release.label == "Roc\u2010A\u2010Fella Records"  # MusicBrainz spells it with U+2010
    assert release.catalog_number == "B0014695-02"
    assert release.barcode == "602527474465"
    assert release.status == "Official"
    assert (release.script, release.language) == ("Latn", "eng")
    assert (release.primary_type, release.secondary_types) == ("Album", ())
    assert release.credit is not None
    assert release.credit.artist_ids == (KANYE,)
    assert release.credit.sort_name == "Ye"
    gorgeous = release.tracks[1]
    assert gorgeous.media == "CD"
    assert gorgeous.credit is not None
    assert gorgeous.credit.name == "Kanye West feat. Kid Cudi & Raekwon"
    assert gorgeous.credit.sort_name == "Ye feat. Kid Cudi & Raekwon"
    assert gorgeous.credit.artist_ids[0] == KANYE
    assert len(gorgeous.credit.artist_ids) == 3
    [(_, request)] = server.requests
    assert "labels" in request.url.params["inc"].split(" ")


async def test_a_release_without_the_tag_fields_still_parses():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    for key in ("status", "barcode"):
        body.pop(key, None)
    body.pop("artist-credit")
    del body["release-group"]["primary-type"]
    for medium in body["media"]:
        medium.pop("format", None)
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert (release.label, release.catalog_number, release.barcode) == (None, None, None)
    assert (release.status, release.script, release.language) == (None, None, None)
    assert release.primary_type is None
    assert release.credit is None
    assert release.tracks[0].media is None


async def test_a_self_released_release_has_its_catalogue_number_but_no_label():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-my-beautiful-dark-twisted-fantasy-us")
    body["label-info"][0]["label"]["name"] = "[no label]"
    body["text-representation"] = {"script": "", "language": ""}
    server = Server(clock, {f"/ws/2/release/{MBDTF}": [(200, body)]})

    release = await client(server, clock).lookup_release(MBDTF)

    assert release is not None
    assert (release.label, release.catalog_number) == (None, "B0014695-02")
    assert (release.script, release.language) == (None, None)


async def test_lookup_release_parses_rich_metadata_and_relationships():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-my-beautiful-dark-twisted-fantasy-us")
    body["asin"] = "B00470326S"
    body["disambiguation"] = "deluxe edition"
    body["release-group"]["disambiguation"] = "explicit"
    body["label-info"].append({"catalog-number": "DEF-002", "label": {"name": "Def Jam"}})
    medium = body["media"][0]
    medium["title"] = "Disc One"
    track = medium["tracks"][0]
    track["id"] = "11111111-1111-1111-1111-111111111111"
    track["number"] = "A1"
    track["recording"]["isrcs"] = ["USUM71027274", "USUM71027275"]
    track["recording"]["relations"] = [
        {
            "type": "arranger",
            "target-type": "artist",
            "artist": {"id": "a1", "name": "Mike Dean", "sort-name": "Dean, Mike"},
        },
        {
            "type": "remixer",
            "target-type": "artist",
            "artist": {"id": "a2", "name": "DJ Premier", "sort-name": "DJ Premier"},
        },
        {
            "type": "producer",
            "target-type": "artist",
            "artist": {"id": "a3", "name": "Ignored Producer", "sort-name": "Producer, Ignored"},
        },
        {
            "type": "performance",
            "target-type": "work",
            "work": {
                "id": "22222222-2222-2222-2222-222222222222",
                "title": "Dark Fantasy",
                "disambiguation": "album version",
                "languages": ["eng", "fra"],
                "relations": [
                    {
                        "type": "composer",
                        "target-type": "artist",
                        "artist": {"id": "c1", "name": "Kanye West", "sort-name": "Ye"},
                    },
                    {
                        "type": "composer",
                        "target-type": "artist",
                        "artist": {"id": "c2", "name": "RZA", "sort-name": "RZA"},
                    },
                    {
                        "type": "lyricist",
                        "target-type": "artist",
                        "artist": {"id": "l1", "name": "Nicki Minaj", "sort-name": "Minaj, Nicki"},
                    },
                ],
            },
        },
    ]
    server = Server(clock, {f"/ws/2/release/{MBDTF}": [(200, body)]})

    release = await client(server, clock).lookup_release(MBDTF)

    assert release is not None
    assert release.asin == "B00470326S"
    assert release.disambiguation == "deluxe edition"
    assert release.release_group_disambiguation == "explicit"
    assert release.catalog_numbers == ("B0014695-02", "DEF-002")
    assert release.languages == ("eng", "fra")
    first = release.tracks[0]
    assert first.release_track_id == "11111111-1111-1111-1111-111111111111"
    assert first.disctitle == "Disc One"
    assert first.track_alt == "A1"
    assert first.isrc == "USUM71027274;USUM71027275"
    assert first.work == "Dark Fantasy"
    assert first.work_id == "22222222-2222-2222-2222-222222222222"
    assert first.work_disambiguation == "album version"
    assert first.arrangers == ("Mike Dean",)
    assert first.remixers == ("DJ Premier",)
    assert first.composers == ("Kanye West", "RZA")
    assert first.composer_sort == "Ye, RZA"
    assert first.lyricists == ("Nicki Minaj",)
    [(_, request)] = server.requests
    inc = set(request.url.params["inc"].split(" "))
    assert {"isrcs", "artist-rels", "recording-level-rels", "work-rels", "work-level-rels"} <= inc


async def test_browse_releases_keeps_inc_free_of_isrcs_and_relations():
    clock = FakeClock()
    server = Server(
        clock,
        {"/ws/2/release@0": [(200, fixture("musicbrainz", "recorded-browse-ok-computer-page-1"))]},
    )
    # Single page: set release-count to match page 1 length so it stops after one request.
    page = fixture("musicbrainz", "recorded-browse-ok-computer-page-1")
    page["release-count"] = len(page["releases"])
    server.replies["/ws/2/release@0"] = [(200, page)]

    await client(server, clock).release_group_releases(RG)

    [(_, request)] = server.requests
    inc = set(request.url.params["inc"].split(" "))
    assert "isrcs" not in inc
    assert not any(token.endswith("-rels") for token in inc)


@pytest.mark.parametrize("name,status", [("release-not-found", 404), ("release-invalid-mbid", 400)])
async def test_lookup_of_an_unknown_or_malformed_mbid_is_none(name: str, status: int):
    clock = FakeClock()
    server = Server(clock, {f"/ws/2/release/{US}": [(status, fixture("musicbrainz", name))]})

    assert await client(server, clock).lookup_release(US) is None


async def test_release_group_releases_pages_through_every_edition():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/ws/2/release@0": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-1"))
            ],
            "/ws/2/release@3": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-2"))
            ],
        },
    )

    releases = await client(server, clock).release_group_releases(RG)

    assert [r.date for r in releases] == [
        "1997-07-01",
        "2016-05-13",
        "1997",
        "2017-07-07",
        "2017-06-23",
    ]
    assert all(r.release_group_id == RG for r in releases)
    oknotok = releases[4]
    assert oknotok.medium_count == 3
    assert oknotok.track_count == 23
    assert oknotok.artist == "Radiohead"
    assert server.requests[0][1].url.params["release-group"] == RG


async def test_each_browsed_edition_carries_its_label_and_its_release_groups_first_release():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/ws/2/release@0": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-1"))
            ],
            "/ws/2/release@3": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-2"))
            ],
        },
    )

    releases = await client(server, clock).release_group_releases(RG)

    assert [(r.label, r.catalog_number) for r in releases] == [
        ("Capitol Records", "CDP 7243 8 55229 2 5"),
        ("XL Recordings", "XLCD781"),
        ("Parlophone", "PRL2-552294"),
        ("XL Recordings", "XLCD868"),
        ("XL Recordings", "XLLP868"),
    ]
    assert {r.original_date for r in releases} == {"1997-05-21"}
    assert {(r.primary_type, r.secondary_types) for r in releases} == {("Album", ())}
    assert {r.status for r in releases} == {"Official"}


async def test_requests_are_spaced_a_little_over_a_second_apart():
    # Live, a 1.0 s spacing drew a 503 on over a third of requests.
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)] * 4})
    mb = client(server, clock)

    for _ in range(4):
        await mb.lookup_release(US)

    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert len(gaps) == 3
    assert all(gap >= 1.1 for gap in gaps)


async def test_a_503_backs_off_and_retries():
    clock = FakeClock()
    busy = fixture("musicbrainz", "busy")
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [(503, busy), (503, busy), (200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    first_gap, second_gap = (b - a for a, b in zip(server.times, server.times[1:], strict=False))
    assert first_gap > 1.0
    assert second_gap > first_gap


async def test_four_503s_in_a_row_are_still_retried():
    clock = FakeClock()
    busy = fixture("musicbrainz", "busy")
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [*[(503, busy)] * 4, (200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert len(server.requests) == 5


async def test_a_503_that_never_clears_is_service_unavailable_not_not_found():
    clock = FakeClock()
    busy = fixture("musicbrainz", "busy")
    server = Server(clock, {f"/ws/2/release/{US}": [(503, busy)] * 20})

    with pytest.raises(ServiceUnavailable) as raised:
        await client(server, clock).lookup_release(US)

    assert raised.value.service == "musicbrainz"
    assert len(server.requests) == 5
    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert gaps == [pytest.approx(d) for d in (2.0, 4.0, 8.0, 16.0)]


async def test_a_connection_error_backs_off_and_retries_like_a_503():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    refused = httpx.ConnectError("connection refused")
    server = Server(clock, {f"/ws/2/release/{US}": [refused, refused, (200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    first_gap, second_gap = (b - a for a, b in zip(server.times, server.times[1:], strict=False))
    assert first_gap > 1.0
    assert second_gap > first_gap


async def test_a_connection_error_that_never_clears_is_service_unavailable():
    clock = FakeClock()
    server = Server(clock, {f"/ws/2/release/{US}": [httpx.ConnectError("refused")] * 20})

    with pytest.raises(ServiceUnavailable) as raised:
        await client(server, clock).lookup_release(US)

    assert raised.value.service == "musicbrainz"
    assert "ConnectError" in str(raised.value)


async def test_lookup_release_without_retries_makes_one_attempt_with_custom_timeout():
    clock = FakeClock()
    busy = fixture("musicbrainz", "busy")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(503, json=busy)

    mb = MusicBrainz.create(
        contact="test@example.com", clock=clock, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ServiceUnavailable) as raised:
        await mb.lookup_release(US, retries=False, request_timeout=10.0)

    assert raised.value.service == "musicbrainz"
    assert len(seen) == 1
    assert seen[0].extensions["timeout"]["read"] == 10.0


async def test_lookup_release_without_retries_does_not_retry_timeout():
    clock = FakeClock()
    server = Server(
        clock,
        {f"/ws/2/release/{US}": [httpx.ReadTimeout("timed out"), httpx.ReadTimeout("timed out")]},
    )

    with pytest.raises(ServiceUnavailable) as raised:
        await client(server, clock).lookup_release(US, retries=False, request_timeout=10.0)

    assert raised.value.service == "musicbrainz"
    assert len(server.requests) == 1


def busy_for(seconds: int) -> httpx.Response:
    return httpx.Response(
        503, headers={"Retry-After": str(seconds)}, json=fixture("musicbrainz", "busy")
    )


async def test_a_503_waits_at_least_as_long_as_retry_after_asks():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [busy_for(30), (200, body)]})

    await client(server, clock).lookup_release(US)

    [gap] = (b - a for a, b in zip(server.times, server.times[1:], strict=False))
    assert gap >= 30


async def test_user_agent_names_the_project_and_appends_the_contact():
    import tomllib
    from pathlib import Path

    pyproject = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())
    expected_version = pyproject["project"]["version"]

    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    await client(server, clock, contact="me@example.org").lookup_release(US)

    agent = server.requests[0][1].headers["user-agent"]
    assert agent == (
        f"slskd-mcp/{expected_version} ( https://github.com/xandreiAThome/slskd-mcp ) "
        "me@example.org"
    )


# --- Search ---------------------------------------------------------------------------

RADIOHEAD = "a74b1b7f-71a5-4011-9441-d0b5e4122711"


def empty_search() -> list[Reply]:
    return [(200, fixture("musicbrainz", "recorded-search-releases-empty"))]


WEEZER_GROUPS = [
    ("9b8af98f-8214-32ee-9b05-96b8c557f7f0", "Red Album"),
    ("18fa1fe1-1cfd-431f-906d-a335f245d220", "White Album"),
    ("c27987a9-d3bb-4929-8526-d3507e92a041", "Teal Album"),
    ("1a5ae023-9cd4-431d-8176-d93515e63549", "Black Album"),
    ("923d5ba6-7eee-3bce-bcb2-c913b2bd69d4", "Green Album"),
    ("c7b245c9-8099-32ea-af95-893acedde2cf", "Blue Album"),
    ("171245fd-a5ff-4551-857c-710ce0967f8f", "Gold Album"),
]


async def test_a_searched_release_group_has_no_first_release_date():
    # A search lists Releases, not their Release group's first release: the earliest
    # matching Release's date would pass a reissue off as the album's year.
    clock = FakeClock()
    body = fixture("musicbrainz", "recorded-search-releases-weezer")
    server = Server(clock, {"/ws/2/release": [(200, body)]})

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="Weezer", release="Weezer"), SearchMode.EXACT
    )

    assert {g.first_release_date for g in groups} == {None}


async def test_release_search_keeps_official_albums_including_secondary_types():
    clock = FakeClock()
    body = fixture("musicbrainz", "recorded-search-releases-acdc-free-text")
    server = Server(clock, {"/ws/2/release": [(200, body)]})

    groups = await client(server, clock).search_releases(
        SearchTerms(query="AC/DC: Back in Black [Remastered]"), SearchMode.EXACT
    )

    # Official albums (including secondary types like compilations) are kept; Decoy's three
    # Releases count once, at their best score.
    assert [(g.title, g.artist, g.score) for g in groups][:5] == [
        ("AC/DC", "Cabal", 100),
        ("AC/DC", "Sentieri Selvaggi", 100),
        ("AC / DC", "Decoy with Joe McPhee", 100),
        ("AC/DC", "AC/DC", 100),
        ("Box Set", "AC/DC", 100),
    ]


async def test_release_search_and_artist_browse_include_soundtrack_and_live_albums():
    clock = FakeClock()
    soundtrack_title = "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)"
    search_body = {
        "count": 2,
        "offset": 0,
        "releases": [
            {
                "id": "11111111-1111-4111-8111-111111111111",
                "score": 100,
                "status": "Official",
                "title": soundtrack_title,
                "artist-credit": [
                    {
                        "name": "Yu-Peng Chen & HOYO-MiX",
                        "joinphrase": "",
                        "artist": {
                            "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                            "name": "Yu-Peng Chen & HOYO-MiX",
                            "sort-name": "Yu-Peng Chen & HOYO-MiX",
                        },
                    }
                ],
                "release-group": {
                    "id": "22222222-2222-4222-8222-222222222222",
                    "title": soundtrack_title,
                    "primary-type": "Album",
                    "secondary-types": ["Soundtrack"],
                },
            },
            {
                "id": "33333333-3333-4333-8333-333333333333",
                "score": 90,
                "status": "Official",
                "title": "Live in Tokyo",
                "artist-credit": [
                    {
                        "name": "HOYO-MiX",
                        "joinphrase": "",
                        "artist": {
                            "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                            "name": "HOYO-MiX",
                            "sort-name": "HOYO-MiX",
                        },
                    }
                ],
                "release-group": {
                    "id": "44444444-4444-4444-8444-444444444444",
                    "title": "Live in Tokyo",
                    "primary-type": "Album",
                    "secondary-types": ["Live"],
                },
            },
        ],
    }
    browse_body = {
        "release-group-count": 2,
        "release-group-offset": 0,
        "release-groups": [
            {
                "id": "22222222-2222-4222-8222-222222222222",
                "title": "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)",
                "primary-type": "Album",
                "secondary-types": ["Soundtrack"],
                "first-release-date": "2021-09-22",
                "artist-credit": [
                    {
                        "name": "Yu-Peng Chen & HOYO-MiX",
                        "joinphrase": "",
                        "artist": {
                            "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                            "name": "Yu-Peng Chen & HOYO-MiX",
                            "sort-name": "Yu-Peng Chen & HOYO-MiX",
                        },
                    }
                ],
            },
            {
                "id": "44444444-4444-4444-8444-444444444444",
                "title": "Live in Tokyo",
                "primary-type": "Album",
                "secondary-types": ["Live"],
                "first-release-date": "2022-01-01",
                "artist-credit": [
                    {
                        "name": "HOYO-MiX",
                        "joinphrase": "",
                        "artist": {
                            "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                            "name": "HOYO-MiX",
                            "sort-name": "HOYO-MiX",
                        },
                    }
                ],
            },
        ],
    }
    server = Server(
        clock,
        {
            "/ws/2/release": [(200, search_body)],
            "/ws/2/release-group@0": [(200, browse_body)],
        },
    )
    mb = client(server, clock)

    searched = await mb.search_releases(
        SearchTerms(release="Realm of Tranquil Eternity"), SearchMode.UNQUOTED
    )
    assert [(g.title, g.secondary_types) for g in searched] == [
        (
            "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)",
            ("Soundtrack",),
        ),
        ("Live in Tokyo", ("Live",)),
    ]

    browsed = await mb.artist_release_groups("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    assert [(g.title, g.secondary_types) for g in browsed] == [
        (
            "Genshin Impact - Realm of Tranquil Eternity (Original Game Soundtrack)",
            ("Soundtrack",),
        ),
        ("Live in Tokyo", ("Live",)),
    ]


async def test_release_groups_tied_at_score_100_count_once_told_apart_by_disambiguation():
    clock = FakeClock()
    body = fixture("musicbrainz", "recorded-search-releases-weezer")
    server = Server(clock, {"/ws/2/release": [(200, body)]})

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="Weezer", release="Weezer"), SearchMode.EXACT
    )

    assert [(g.id, g.disambiguation) for g in groups] == WEEZER_GROUPS
    assert {(g.title, g.artist, g.score) for g in groups} == {("Weezer", "Weezer", 100)}
    [(_, request)] = server.requests
    query = request.url.params["query"]
    assert 'release:"Weezer"' in query
    assert 'artist:"Weezer"' in query
    assert 'status:(official OR "pseudo-release")' in query
    assert "primarytype:(album OR ep OR single)" in query
    assert "dismax" not in request.url.params


async def test_an_empty_search_is_an_empty_list():
    clock = FakeClock()
    server = Server(clock, {"/ws/2/release": empty_search()})

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="Radiohead", release="OK Computr"), SearchMode.EXACT
    )

    assert groups == []


async def test_looser_searches_drop_the_quotes_then_use_dismax():
    clock = FakeClock()
    server = Server(clock, {"/ws/2/release": empty_search() * 2})
    mb = client(server, clock)
    terms = SearchTerms(artist="Radiohead", release="OK Computer")

    await mb.search_releases(terms, SearchMode.UNQUOTED)
    await mb.search_releases(terms, SearchMode.DISMAX)

    unquoted, dismax = (r.url.params for _, r in server.requests)
    assert "release:(OK Computer)" in unquoted["query"]
    assert "artist:(Radiohead)" in unquoted["query"]
    assert 'release:"' not in unquoted["query"]
    assert 'artist:"' not in unquoted["query"]
    assert dismax["dismax"] == "true"
    assert dismax["query"] == "Radiohead OK Computer"


async def test_a_free_text_query_is_searched_as_words_with_the_official_album_filter():
    # MusicBrainz answers stray Lucene syntax with a 200 of junk, not a 400: "AC/DC:" read
    # as a field brought back albums titled "AC/DC". Escaped, every character is a word.
    clock = FakeClock()
    server = Server(clock, {"/ws/2/release": empty_search()})

    await client(server, clock).search_releases(
        SearchTerms(query="AC/DC: Back in Black [Remastered] OR NOT"), SearchMode.EXACT
    )

    [(_, request)] = server.requests
    query = request.url.params["query"]
    assert query.startswith('(AC\\/DC\\: Back in Black \\[Remastered\\] "OR" "NOT") AND ')
    assert 'status:(official OR "pseudo-release")' in query
    assert "primarytype:(album OR ep OR single)" in query


async def test_lucene_special_characters_are_escaped():
    clock = FakeClock()
    server = Server(clock, {"/ws/2/release": empty_search()})

    await client(server, clock).search_releases(
        SearchTerms(artist="AC/DC", release='Back in "Black"'), SearchMode.EXACT
    )

    [(_, request)] = server.requests
    assert 'artist:"AC\\/DC"' in request.url.params["query"]
    assert 'release:"Back in \\"Black\\""' in request.url.params["query"]


async def test_recording_search_keeps_the_official_album_release_groups_of_each_recording():
    clock = FakeClock()
    body = fixture("musicbrainz", "search-recordings-paranoid-android")
    server = Server(clock, {"/ws/2/recording": [(200, body)]})

    recordings = await client(server, clock).search_recordings(
        SearchTerms(artist="Radiohead", track="Paranoid Android"), SearchMode.EXACT
    )

    # Both the studio recording and the live recording (on a live album) are kept; singles
    # and bootlegs are dropped.
    assert len(recordings) == 2
    recording = recordings[0]
    assert recording.id == "9f9cf187-d6f9-437f-9d98-d59cdbd52757"
    assert recording.score == 100
    assert (RG, "OK Computer", "Radiohead") in [
        (g.id, g.title, g.artist) for g in recording.release_groups
    ]
    assert recording.release_groups[0].first_release_date is None
    [(_, request)] = server.requests
    assert 'recording:"Paranoid Android"' in request.url.params["query"]


async def test_a_found_recording_tells_what_kind_of_recording_it_is_and_how_widely_released():
    clock = FakeClock()
    body = fixture("musicbrainz", "recorded-search-recordings-karma-police")
    server = Server(clock, {"/ws/2/recording": [(200, body)]})

    recordings = await client(server, clock).search_recordings(
        SearchTerms(artist="Radiohead", track="Karma Police"), SearchMode.EXACT
    )

    by_id = {r.id[:8]: r for r in recordings}
    studio, video = by_id["9e2ad5bc"], by_id["9e5f0044"]
    assert (studio.score, studio.disambiguation, studio.release_count) == (99, None, 153)
    assert (video.score, video.disambiguation, video.release_count) == (99, "music video", 5)
    # A Release group is credited to whoever its Release is credited to, not the recording's
    # artist: the Human Rights Concerts compilation is Various Artists'.
    concerts = by_id["f093711e"]
    assert [(g.title, g.artist) for g in concerts.release_groups] == [
        ("¡Released! The Human Rights Concerts 1986\u20131998", "Various Artists")
    ]
    assert ("OK Computer", "Radiohead") in [(g.title, g.artist) for g in studio.release_groups]


async def test_artist_search_lists_artists_by_score():
    clock = FakeClock()
    body = fixture("musicbrainz", "search-artists-radiohead")
    server = Server(clock, {"/ws/2/artist": [(200, body)]})

    artists = await client(server, clock).search_artists("Radiohead")

    assert [(a.id, a.name, a.score) for a in artists] == [
        (RADIOHEAD, "Radiohead", 100),
        ("44444444-5555-4666-8777-888888888801", "Radiohead Tribute Band", 61),
    ]


async def test_an_artists_release_groups_include_albums_with_secondary_types():
    clock = FakeClock()
    body = fixture("musicbrainz", "browse-release-groups-radiohead")
    server = Server(clock, {"/ws/2/release-group@0": [(200, body)]})

    groups = await client(server, clock).artist_release_groups(RADIOHEAD)

    assert [g.title for g in groups] == [
        "Pablo Honey",
        "OK Computer",
        "I Might Be Wrong: Live Recordings",
        "Kid A",
    ]
    assert all(g.artist == "Radiohead" for g in groups)
    [(_, request)] = server.requests
    assert request.url.params["artist"] == RADIOHEAD
    assert request.url.params["type"] == "album|ep|single"


async def test_a_release_group_browse_carries_what_the_tags_and_layout_need():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/ws/2/release@0": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-1"))
            ],
            "/ws/2/release@3": [
                (200, fixture("musicbrainz", "recorded-browse-ok-computer-page-2"))
            ],
        },
    )

    await client(server, clock).release_group_releases(RG)

    inc = set(server.requests[0][1].url.params["inc"].split(" "))
    assert inc >= {"recordings", "media", "artist-credits", "release-groups", "labels", "genres"}


async def test_a_malformed_search_is_empty_so_the_looser_searches_run_next():
    clock = FakeClock()
    error = {"error": "Invalid query"}
    server = Server(clock, {"/ws/2/release": [(400, error)], "/ws/2/recording": [(400, error)]})
    mb = client(server, clock)
    terms = SearchTerms(query='radiohead "ok computer')

    assert await mb.search_releases(terms, SearchMode.EXACT) == []
    assert await mb.search_recordings(terms, SearchMode.EXACT) == []


async def test_unquoted_search_reads_and_or_not_in_a_title_as_words():
    clock = FakeClock()
    server = Server(clock, {"/ws/2/release": empty_search()})

    await client(server, clock).search_releases(
        SearchTerms(artist="Simon AND Garfunkel", release="Love OR Hate NOT Me"),
        SearchMode.UNQUOTED,
    )

    [(_, request)] = server.requests
    query = request.url.params["query"]
    assert 'release:(Love "OR" Hate "NOT" Me)' in query
    assert 'artist:(Simon "AND" Garfunkel)' in query


def acdc_page(*, official: bool, total: int) -> dict[str, Any]:
    """A page of a recorded search: only its official albums, or only non-album releases."""
    body = fixture("musicbrainz", "recorded-search-releases-acdc-free-text")
    if official:
        keep = [
            r
            for r in body["releases"]
            if r.get("status") == "Official" and r["release-group"].get("primary-type") == "Album"
        ]
    else:
        keep = [
            {**r, "release-group": {**r["release-group"], "primary-type": "Broadcast"}}
            for r in body["releases"][:5]
        ]
    return {**body, "count": total, "releases": keep}


BACK_IN_BLACK = "d3bc1a64-7561-3787-b680-0003aa50f8f1"


async def test_dismax_pages_on_while_a_page_holds_no_official_album():
    clock = FakeClock()
    first = acdc_page(official=False, total=100)
    second = acdc_page(official=True, total=100)
    server = Server(
        clock,
        {
            "/ws/2/release": [(200, first)],
            f"/ws/2/release@{len(first['releases'])}": [(200, second)],
        },
    )

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="AC/DC", release="Back in Black"), SearchMode.DISMAX
    )

    assert BACK_IN_BLACK in [g.id for g in groups]
    assert len(server.requests) == 2


async def test_dismax_stops_paging_once_every_match_is_seen():
    clock = FakeClock()
    only = acdc_page(official=False, total=5)
    server = Server(clock, {"/ws/2/release": [(200, only)]})

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="AC/DC", release="Back in Black"), SearchMode.DISMAX
    )

    assert groups == []
    assert len(server.requests) == 1


async def test_artist_search_asks_for_as_many_as_the_other_searches():
    clock = FakeClock()
    body = fixture("musicbrainz", "search-artists-radiohead")
    server = Server(clock, {"/ws/2/artist": [(200, body)]})

    await client(server, clock).search_artists("Radiohead")

    [(_, request)] = server.requests
    assert request.url.params["limit"] == str(SEARCH_LIMIT)


async def test_a_looked_up_release_carries_its_own_and_its_release_groups_genres():
    clock = FakeClock()
    server = Server(
        clock, {f"/ws/2/release/{US}": [(200, fixture("musicbrainz", "release-ok-computer-us"))]}
    )

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert release.genres == (Genre("rock", 1),)
    by_name = {g.name: g.count for g in release.release_group_genres}
    assert by_name["alternative rock"] == 28
    assert by_name["art rock"] == 15
    assert len(by_name) == 14


async def test_artist_genres_come_from_an_artist_lookup():
    clock = FakeClock()
    server = Server(
        clock,
        {f"/ws/2/artist/{RADIOHEAD}": [(200, fixture("musicbrainz", "artist-radiohead-genres"))]},
    )

    genres = await client(server, clock).artist_genres(RADIOHEAD)

    assert genres == (
        Genre("electronic", 9),
        Genre("alternative rock", 31),
        Genre("art rock", 22),
    )
    [(_, request)] = server.requests
    assert request.url.params["inc"] == "genres"


async def test_an_unknown_artist_has_no_genres():
    clock = FakeClock()
    server = Server(clock, {f"/ws/2/artist/{RADIOHEAD}": [(404, {"error": "Not Found"})]})

    assert await client(server, clock).artist_genres(RADIOHEAD) == ()


async def test_a_url_lookup_lists_the_releases_linked_to_a_discogs_release():
    clock = FakeClock()
    server = Server(
        clock, {"/ws/2/url": [(200, fixture("musicbrainz", "url-discogs-release-ok-computer"))]}
    )

    links = await client(server, clock).url_lookup("https://www.discogs.com/release/1859740")

    assert links.release_ids == (US,)
    assert links.release_group_ids == ()
    [(_, request)] = server.requests
    assert request.url.params["resource"] == "https://www.discogs.com/release/1859740"
    assert set(request.url.params["inc"].split(" ")) == {"release-rels", "release-group-rels"}


async def test_a_url_lookup_lists_the_release_groups_linked_to_a_discogs_master():
    clock = FakeClock()
    server = Server(
        clock, {"/ws/2/url": [(200, fixture("musicbrainz", "url-discogs-master-ok-computer"))]}
    )

    links = await client(server, clock).url_lookup("https://www.discogs.com/master/21491")

    assert links.release_group_ids == (RG,)


async def test_a_url_musicbrainz_does_not_know_links_nothing():
    clock = FakeClock()
    server = Server(clock, {"/ws/2/url": [(404, fixture("musicbrainz", "release-not-found"))]})

    links = await client(server, clock).url_lookup("https://www.discogs.com/release/4950798")

    assert links == UrlLinks()


async def test_release_search_allows_album_ep_single_and_pseudo_release_only():
    clock = FakeClock()

    def _rel(
        rid: str, rgid: str, title: str, status: str, primary_type: str, score: int
    ) -> dict[str, Any]:
        return {
            "id": rid,
            "score": score,
            "status": status,
            "artist-credit": [{"name": "Artist", "artist": {"id": "a1", "sort-name": "Artist"}}],
            "release-group": {"id": rgid, "title": title, "primary-type": primary_type},
        }

    body = {
        "count": 8,
        "releases": [
            _rel("r1", "rg-album", "Title", "Official", "Album", 100),
            _rel("r2", "rg-ep", "Title", "Official", "EP", 99),
            _rel("r3", "rg-single", "Title", "Official", "Single", 98),
            _rel("r4", "rg-pseudo", "Title", "Pseudo-Release", "Album", 97),
            _rel("r5", "rg-broadcast", "Title", "Official", "Broadcast", 96),
            _rel("r6", "rg-other", "Title", "Official", "Other", 95),
            _rel("r7", "rg-bootleg", "Title", "Bootleg", "Album", 94),
            _rel("r8", "rg-promo", "Title", "Promotion", "Album", 93),
        ],
    }
    server = Server(clock, {"/ws/2/release": [(200, body)]})

    groups = await client(server, clock).search_releases(
        SearchTerms(artist="Artist", release="Title"), SearchMode.EXACT
    )

    assert [(g.id, g.primary_type) for g in groups] == [
        ("rg-album", "Album"),
        ("rg-ep", "EP"),
        ("rg-single", "Single"),
        ("rg-pseudo", "Album"),
    ]


async def test_recording_search_allows_album_ep_single_and_pseudo_release_only():
    clock = FakeClock()
    body = {
        "count": 1,
        "recordings": [
            {
                "id": "rec-1",
                "title": "Song",
                "score": 100,
                "artist-credit": [
                    {"name": "Artist", "artist": {"id": "a1", "sort-name": "Artist"}}
                ],
                "releases": [
                    {
                        "id": "r1",
                        "status": "Official",
                        "release-group": {"id": "rg-ep", "title": "Song EP", "primary-type": "EP"},
                    },
                    {
                        "id": "r2",
                        "status": "Pseudo-Release",
                        "release-group": {
                            "id": "rg-single",
                            "title": "Song",
                            "primary-type": "Single",
                        },
                    },
                    {
                        "id": "r3",
                        "status": "Official",
                        "release-group": {
                            "id": "rg-broadcast",
                            "title": "Radio",
                            "primary-type": "Broadcast",
                        },
                    },
                    {
                        "id": "r4",
                        "status": "Bootleg",
                        "release-group": {
                            "id": "rg-bootleg",
                            "title": "Boot",
                            "primary-type": "Album",
                        },
                    },
                ],
            }
        ],
    }
    server = Server(clock, {"/ws/2/recording": [(200, body)]})

    recs = await client(server, clock).search_recordings(
        SearchTerms(artist="Artist", track="Song"), SearchMode.EXACT
    )

    assert len(recs) == 1
    assert [(g.id, g.primary_type) for g in recs[0].release_groups] == [
        ("rg-ep", "EP"),
        ("rg-single", "Single"),
    ]


async def test_artist_release_groups_keeps_album_ep_single_and_drops_broadcast_other():
    clock = FakeClock()
    artist = [{"name": "Artist", "artist": {"id": "a1", "sort-name": "Artist"}}]
    body = {
        "release-group-count": 5,
        "release-groups": [
            {"id": "rg1", "title": "Alb", "primary-type": "Album", "artist-credit": artist},
            {"id": "rg2", "title": "Ep", "primary-type": "EP", "artist-credit": artist},
            {"id": "rg3", "title": "Sgl", "primary-type": "Single", "artist-credit": artist},
            {"id": "rg4", "title": "Bc", "primary-type": "Broadcast", "artist-credit": artist},
            {"id": "rg5", "title": "Oth", "primary-type": "Other", "artist-credit": artist},
        ],
    }
    server = Server(clock, {"/ws/2/release-group@0": [(200, body)]})

    groups = await client(server, clock).artist_release_groups("a1")

    assert [(g.id, g.primary_type) for g in groups] == [
        ("rg1", "Album"),
        ("rg2", "EP"),
        ("rg3", "Single"),
    ]


async def test_lookup_release_parses_embedded_recording_genres():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    body["media"][0]["tracks"][0]["recording"]["genres"] = [
        {"name": "alternative rock", "count": 4},
        {"name": "art rock", "count": 2},
    ]
    body["media"][0]["tracks"][1]["recording"]["genres"] = []
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert release.tracks[0].genres == (
        Genre("alternative rock", 4),
        Genre("art rock", 2),
    )
    assert release.tracks[1].genres == ()
    assert len(server.requests) == 1


async def test_lookup_release_broadens_arrangers_from_recording_and_work_relations():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    body["media"][0]["tracks"][0]["recording"]["relations"] = [
        {"type": "arranger", "artist": {"name": "Jonny Greenwood"}},
        {"type": "instrument arranger", "artist": {"name": "Nigel Godrich"}},
        {"type": "vocal arranger", "artist": {"name": "Thom Yorke"}},
        {
            "type": "performance",
            "work": {
                "id": "w1",
                "title": "Airbag",
                "relations": [
                    {"type": "arranger", "artist": {"name": "Jonny Greenwood"}},  # duplicate
                    {"type": "instrument arranger", "artist": {"name": "Colin Greenwood"}},
                    {"type": "vocal arranger", "artist": {"name": "Ed O'Brien"}},
                ],
            },
        },
    ]
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert release.tracks[0].arrangers == (
        "Jonny Greenwood",
        "Nigel Godrich",
        "Thom Yorke",
        "Colin Greenwood",
        "Ed O'Brien",
    )
    assert len(server.requests) == 1


async def test_lookup_release_extracts_role_credits_and_merges_release_relations():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    body["relations"] = [
        {"type": "producer", "artist": {"name": "Nigel Godrich"}},
        {"type": "producer", "artist": {"name": "Radiohead"}},
        {"type": "conductor", "artist": {"name": "Release Conductor"}},
        {"type": "mastering", "artist": {"name": "Chris Blair"}},
        {"type": "mix", "artist": {"name": "Nigel Godrich"}},
        {"type": "art direction", "artist": {"name": "Stanley Donwood"}},
        {"type": "arranger", "artist": {"name": "Release Arranger"}},
    ]
    body["media"][0]["tracks"][0]["recording"]["relations"] = [
        {"type": "producer", "artist": {"name": "Nigel Godrich"}},  # also on release
        {"type": "conductor", "artist": {"name": "Track Conductor"}},
        {"type": "engineer", "artist": {"name": "Jim Warren"}},
        {"type": "recording", "artist": {"name": "Nigel Godrich"}},
        {"type": "audio", "artist": {"name": "Audio Eng"}},
        {"type": "sound", "artist": {"name": "Sound Eng"}},
        {"type": "mix", "artist": {"name": "Track Mixer"}},
        {"type": "director", "artist": {"name": "Track Director"}},
        {"type": "arranger", "artist": {"name": "Track Arranger"}},
    ]
    body["media"][0]["tracks"][1]["recording"]["relations"] = []
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    t0 = release.tracks[0]
    assert t0.producers == ("Nigel Godrich", "Radiohead")
    assert t0.conductors == ("Track Conductor", "Release Conductor")
    assert t0.engineers == ("Jim Warren", "Nigel Godrich", "Audio Eng", "Sound Eng", "Chris Blair")
    assert t0.mixers == ("Track Mixer", "Nigel Godrich")
    assert t0.directors == ("Track Director", "Stanley Donwood")
    assert t0.arrangers == ("Track Arranger", "Release Arranger")

    t1 = release.tracks[1]
    assert t1.producers == ("Nigel Godrich", "Radiohead")
    assert t1.conductors == ("Release Conductor",)
    assert t1.engineers == ("Chris Blair",)
    assert t1.mixers == ("Nigel Godrich",)
    assert t1.directors == ("Stanley Donwood",)
    assert t1.arrangers == ("Release Arranger",)
    assert len(server.requests) == 1


async def test_lookup_release_extracts_performers_with_attributes_and_merges_release_relations():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    body["relations"] = [
        {
            "type": "performer",
            "artist": {"name": "London Philharmonic Orchestra"},
            "attributes": [],
        },
        {
            "type": "instrument",
            "artist": {"name": "Budapest Scoring"},
            "attributes": ["harp"],
        },
    ]
    body["media"][0]["tracks"][0]["recording"]["relations"] = [
        {
            "type": "instrument",
            "artist": {"name": "陈致逸"},
            "attributes": ["guitar", "piano"],
        },
        {
            "type": "instrument",
            "artist": {"name": "高胜寒"},
            "attributes": ["solo", "violin"],
        },
        {
            "type": "instrument",
            "artist": {"name": "Erhu Player"},
            "attributes": ["violin"],
            "attribute-credits": {"violin": "erhu"},
        },
        {
            "type": "vocal",
            "artist": {"name": "林禾"},
            "attributes": [],
        },
        {
            "type": "vocal",
            "artist": {"name": "Lead Singer"},
            "attributes": ["guest", "lead vocals"],
        },
        # Duplicate of release-level performer
        {
            "type": "performer",
            "artist": {"name": "London Philharmonic Orchestra"},
            "attributes": [],
        },
    ]
    body["media"][0]["tracks"][1]["recording"]["relations"] = []
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    release = await client(server, clock).lookup_release(US)

    assert release is not None
    assert release.tracks[0].performers == (
        ("guitar", "陈致逸"),
        ("piano", "陈致逸"),
        ("solo violin", "高胜寒"),
        ("erhu", "Erhu Player"),
        ("vocals", "林禾"),
        ("guest lead vocals", "Lead Singer"),
        ("", "London Philharmonic Orchestra"),
        ("harp", "Budapest Scoring"),
    )
    assert release.tracks[1].performers == (
        ("", "London Philharmonic Orchestra"),
        ("harp", "Budapest Scoring"),
    )
    assert len(server.requests) == 1
