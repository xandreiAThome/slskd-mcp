from __future__ import annotations

import hashlib
from typing import Any

import httpx
import pytest

from slskd_mcp.clients.subsonic import Subsonic
from slskd_mcp.domain import IndexCapabilities, IndexedRelease, IndexedTrack, IndexHits, IndexMode
from slskd_mcp.errors import AuthRejected, ServiceUnavailable
from tests.fakes.releases import US
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

PARANOID_RECORDING = "c3a9d3a4-9b1f-4d76-b2a0-4f4d4d7f2b11"

Reply = tuple[int, Any]


class Server:
    """Routes an endpoint ("ping", "search3"…) to a queue of replies and records requests."""

    def __init__(self, routes: dict[str, list[Reply]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        endpoint = request.url.path.removeprefix("/music/rest/").removesuffix(".view")
        replies = self.routes.get(endpoint)
        if not replies:
            return httpx.Response(404, text="not found")
        status, body = replies.pop(0) if len(replies) > 1 else replies[0]
        return httpx.Response(status, json=body)

    def params(self, endpoint: str) -> list[dict[str, str]]:
        return [
            dict(r.url.params)
            for r in self.requests
            if r.url.path.removesuffix(".view").endswith("/" + endpoint)
        ]


def ok(name: str) -> list[Reply]:
    return [(200, fixture("subsonic", name))]


def navidrome() -> Server:
    return Server(
        {"ping": ok("ping-navidrome"), "getOpenSubsonicExtensions": ok("extensions-navidrome")}
    )


def subsonic(server: Server, *, password: str = "sesame", token: str = "") -> Subsonic:
    return Subsonic.create(
        url="http://navidrome.lan:4533/music/",
        user="listener",
        password=password,
        token=token,
        transport=httpx.MockTransport(server),
    )


async def test_server_info_reports_the_server_and_its_extensions():
    server = navidrome()

    info = await subsonic(server).server_info()

    assert info.open_subsonic
    assert info.server_type == "navidrome"
    assert info.server_version == "0.57.0 (4c2f1a3)"
    assert info.extensions == ("transcodeOffset", "formPost", "songLyrics")


async def test_requests_carry_a_salted_token_never_the_password():
    server = navidrome()

    await subsonic(server).server_info()

    [params] = server.params("ping")
    assert params["u"] == "listener"
    assert params["f"] == "json"
    assert params["c"] == "slskd-mcp"
    assert params["t"] == hashlib.md5(("sesame" + params["s"]).encode()).hexdigest()
    assert "p" not in params
    assert "sesame" not in str(server.requests[0].url)


async def test_a_token_is_sent_as_an_api_key_without_the_user():
    server = navidrome()

    await subsonic(server, password="", token="api-key").server_info()

    [params] = server.params("ping")
    assert params["apiKey"] == "api-key"
    assert "u" not in params
    assert "t" not in params


async def test_a_server_that_refuses_tokens_gets_the_password_hex_encoded():
    server = Server(
        {
            "ping": [
                (200, fixture("subsonic", "error-token-auth-not-supported")),
                (200, fixture("subsonic", "ping-navidrome")),
            ],
            "getOpenSubsonicExtensions": ok("extensions-navidrome"),
        }
    )
    client = subsonic(server)

    await client.server_info()
    await client.server_info()

    first, *rest = server.params("ping")
    assert "t" in first
    assert all(p["p"] == "enc:" + b"sesame".hex() and "t" not in p for p in rest)
    assert len(rest) == 2


async def test_a_plain_subsonic_server_is_not_asked_for_extensions():
    server = Server({"ping": ok("ping-plain-subsonic")})

    info = await subsonic(server).server_info()

    assert not info.open_subsonic
    assert info.extensions == ()
    assert server.params("getOpenSubsonicExtensions") == []


async def test_wrong_credentials_are_rejected():
    server = Server({"ping": ok("error-wrong-credentials")})

    with pytest.raises(AuthRejected) as raised:
        await subsonic(server).server_info()

    assert "Wrong username or password" in raised.value.detail


async def test_an_unreachable_server_is_unavailable():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = Subsonic.create(
        url="http://navidrome.lan:4533",
        user="u",
        password="p",
        token="",
        transport=httpx.MockTransport(refuse),
    )

    with pytest.raises(ServiceUnavailable):
        await client.server_info()


async def test_a_non_subsonic_answer_is_unavailable():
    server = Server({"ping": [(200, {"hello": "world"})]})

    with pytest.raises(ServiceUnavailable):
        await subsonic(server).server_info()


async def test_an_http_error_is_unavailable():
    server = Server({"ping": [(502, {})]})

    with pytest.raises(ServiceUnavailable):
        await subsonic(server).server_info()


# --- Library index: search and album Tracks ------------------------------------------


async def test_search_returns_tracks_with_their_recording_ids():
    server = Server({"search3": ok("search-recording-id-paranoid-android")})

    hits = await subsonic(server).search("Paranoid Android")

    assert hits.tracks == (
        IndexedTrack(
            id="tr-paranoid",
            title="Paranoid Android",
            artist="Radiohead",
            album_id="al-okc",
            album="OK Computer",
            recording_id=PARANOID_RECORDING,
            path="Radiohead/OK Computer/02 - Paranoid Android.flac",
        ),
    )
    assert hits.releases == ()
    [params] = server.params("search3")
    assert params["query"] == "Paranoid Android"
    assert params["artistCount"] == "0"


async def test_search_returns_releases_with_their_release_ids():
    server = Server({"search3": ok("search-release-id-ok-computer")})

    hits = await subsonic(server).search(US)

    assert hits.releases == (
        IndexedRelease(
            id="al-okc",
            title="OK Computer",
            artist="Radiohead",
            release_id=US,
            year=1997,
            track_count=3,
        ),
    )


async def test_album_tracks_treat_an_empty_musicbrainz_id_as_none():
    server = Server({"getAlbum": ok("album-ok-computer")})

    tracks = await subsonic(server).album_tracks("al-okc")

    assert tracks is not None
    assert [(t.title, t.recording_id) for t in tracks] == [
        ("Airbag", None),
        ("Paranoid Android", PARANOID_RECORDING),
    ]
    assert server.params("getAlbum")[0]["id"] == "al-okc"


async def test_an_unknown_album_has_no_tracks():
    server = Server({"getAlbum": ok("error-album-not-found")})

    assert await subsonic(server).album_tracks("al-gone") is None


async def test_an_empty_search_finds_nothing():
    server = Server({"search3": ok("search-empty")})

    assert await subsonic(server).search("xyzzy") == IndexHits()


# --- Capability probe --------------------------------------------------------------


async def test_ids_that_search3_matches_are_the_fast_path():
    server = Server(
        {
            "getAlbumList2": ok("album-list-with-ids"),
            "search3": [
                (200, fixture("subsonic", "search-release-id-ok-computer")),
                (200, fixture("subsonic", "search-recording-id-paranoid-android")),
            ],
            "getAlbum": ok("album-ok-computer"),
        }
    )

    capabilities = await subsonic(server).probe()

    assert capabilities == IndexCapabilities(
        mode=IndexMode.FAST, sampled=3, with_release_id=2, recording_id_search=True
    )
    [sample] = server.params("getAlbumList2")
    assert sample["size"] == "50"
    assert [p["query"] for p in server.params("search3")] == [US, PARANOID_RECORDING]


async def test_ids_that_search3_does_not_match_are_the_portable_path():
    server = Server({"getAlbumList2": ok("album-list-with-ids"), "search3": ok("search-empty")})

    capabilities = await subsonic(server).probe()

    assert capabilities == IndexCapabilities(mode=IndexMode.PORTABLE, sampled=3, with_release_id=2)


async def test_a_release_id_search_without_recording_ids_is_still_the_fast_path():
    server = Server(
        {
            "getAlbumList2": ok("album-list-with-ids"),
            "search3": [
                (200, fixture("subsonic", "search-release-id-ok-computer")),
                (200, fixture("subsonic", "search-empty")),
            ],
            "getAlbum": ok("album-ok-computer"),
        }
    )

    capabilities = await subsonic(server).probe()

    assert capabilities.mode is IndexMode.FAST
    assert not capabilities.recording_id_search


async def test_no_ids_on_any_sampled_album_is_name_only():
    server = Server({"getAlbumList2": ok("album-list-without-ids")})

    capabilities = await subsonic(server).probe()

    assert capabilities == IndexCapabilities(mode=IndexMode.NAME_ONLY, sampled=2, with_release_id=0)
    assert server.params("search3") == []


async def test_an_empty_library_is_name_only_with_nothing_sampled():
    server = Server({"getAlbumList2": ok("album-list-empty")})

    capabilities = await subsonic(server).probe()

    assert capabilities == IndexCapabilities(mode=IndexMode.NAME_ONLY, sampled=0, with_release_id=0)


async def test_the_open_subsonic_flag_does_not_decide_the_mode():
    server = Server(
        {
            "ping": ok("ping-plain-subsonic"),
            "getAlbumList2": ok("album-list-with-ids"),
            "search3": [
                (200, fixture("subsonic", "search-release-id-ok-computer")),
                (200, fixture("subsonic", "search-empty")),
            ],
            "getAlbum": ok("album-ok-computer"),
        }
    )
    client = subsonic(server)

    assert not (await client.server_info()).open_subsonic
    assert (await client.probe()).mode is IndexMode.FAST


async def test_capabilities_probe_once_and_reuse_the_outcome():
    server = Server({"getAlbumList2": ok("album-list-without-ids")})
    client = subsonic(server)

    first = await client.capabilities()
    second = await client.capabilities()

    assert first == second
    assert len(server.params("getAlbumList2")) == 1


async def test_an_empty_library_is_probed_again_next_time():
    server = Server(
        {
            "getAlbumList2": [
                (200, fixture("subsonic", "album-list-empty")),
                (200, fixture("subsonic", "album-list-without-ids")),
            ]
        }
    )
    client = subsonic(server)

    await client.capabilities()
    again = await client.capabilities()

    assert again.sampled == 2


async def test_probe_refreshes_what_capabilities_reuses():
    server = Server(
        {
            "getAlbumList2": [
                (200, fixture("subsonic", "album-list-without-ids")),
                (200, fixture("subsonic", "album-list-with-ids")),
            ],
            "search3": ok("search-empty"),
        }
    )
    client = subsonic(server)

    await client.capabilities()
    await client.probe()

    assert (await client.capabilities()).mode is IndexMode.PORTABLE
