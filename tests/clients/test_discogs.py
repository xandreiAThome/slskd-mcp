from __future__ import annotations

from itertools import pairwise
from typing import Any

import httpx
import pytest

from slskd_mcp.clients.discogs import Discogs
from slskd_mcp.domain import SearchTerms
from slskd_mcp.errors import AuthRejected
from tests.fakes.clock import FakeClock
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

OK_COMPUTER = SearchTerms(artist="Radiohead", release="OK Computer")
NOTHING = SearchTerms(artist="Nobody", release="Nothing")


class Server:
    """Answers each request from a queue of (status, body) replies, keyed by path, and by
    `type` for a search; records the requests and when they came."""

    def __init__(self, clock: FakeClock, replies: dict[str, list[tuple[int, Any]]]) -> None:
        self.clock = clock
        self.replies = replies
        self.requests: list[tuple[float, httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((self.clock.monotonic(), request))
        key = request.url.path
        if "type" in request.url.params:
            key += f"?type={request.url.params['type']}"
        status, body = self.replies[key].pop(0)
        return httpx.Response(status, json=body)

    @property
    def params(self) -> list[dict[str, str]]:
        return [dict(r.url.params) for _, r in self.requests]


def client(server: Server, clock: FakeClock, token: str = "tok") -> Discogs:
    return Discogs.create(token=token, clock=clock, transport=httpx.MockTransport(server))


async def test_a_master_hit_points_at_its_main_release():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [
                (200, fixture("discogs", "search-masters-ok-computer"))
            ],
            "/masters/21491": [(200, fixture("discogs", "master-ok-computer"))],
        },
    )

    hit = await client(server, clock).find(OK_COMPUTER)

    assert hit is not None
    assert hit.release_id == "1859740"
    assert hit.url == "https://www.discogs.com/release/1859740"
    assert hit.master_id == "21491"
    assert hit.title == "Radiohead - OK Computer"
    assert hit.year == "1997"
    assert hit.genres == ("Electronic", "Rock")
    assert hit.styles == ("Alternative Rock", "Art Rock")
    search = server.params[0]
    assert (search["artist"], search["release_title"]) == ("Radiohead", "OK Computer")
    assert "track" not in search


async def test_the_token_and_a_unique_user_agent_go_with_every_request():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [(200, fixture("discogs", "search-empty"))],
            "/database/search?type=release": [(200, fixture("discogs", "search-empty"))],
        },
    )

    await client(server, clock, token="s3cret").find(OK_COMPUTER)

    for _, request in server.requests:
        assert request.headers["Authorization"] == "Discogs token=s3cret"
        assert request.headers["User-Agent"].startswith("slskd-mcp/")
        assert "token" not in request.url.params, "kept out of URLs and logs"


async def test_with_no_master_the_release_search_runs_and_unofficial_releases_are_dropped():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [(200, fixture("discogs", "search-empty"))],
            "/database/search?type=release": [
                (200, fixture("discogs", "search-releases-nobody-nothing"))
            ],
        },
    )

    hit = await client(server, clock).find(NOTHING)

    assert hit is not None
    assert hit.release_id == "4950798"
    assert hit.url == "https://www.discogs.com/release/4950798"
    assert hit.master_id is None
    assert (hit.year, hit.country) == ("2014", "Philippines")
    assert hit.formats == ("Vinyl", '7"', "Single")
    assert (hit.label, hit.catalog_number) == ("Tiny Records", "TINY-007")
    assert [p["type"] for p in server.params] == ["master", "release"]


async def test_nothing_official_on_discogs_is_none():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [(200, fixture("discogs", "search-empty"))],
            "/database/search?type=release": [(200, fixture("discogs", "search-empty"))],
        },
    )

    assert await client(server, clock).find(NOTHING) is None


async def test_a_track_is_searched_by_tracklist():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [
                (200, fixture("discogs", "search-masters-ok-computer"))
            ],
            "/masters/21491": [(200, fixture("discogs", "master-ok-computer"))],
        },
    )

    await client(server, clock).find(SearchTerms(artist="Radiohead", track="Karma Police"))

    search = server.params[0]
    assert (search["artist"], search["track"]) == ("Radiohead", "Karma Police")
    assert "release_title" not in search


async def test_a_rejected_token_is_auth_rejected():
    clock = FakeClock()
    server = Server(
        clock, {"/database/search?type=master": [(401, fixture("discogs", "unauthorized"))]}
    )

    with pytest.raises(AuthRejected) as raised:
        await client(server, clock).find(OK_COMPUTER)

    assert raised.value.service == "discogs"


async def test_requests_are_kept_to_one_a_second():
    clock = FakeClock()
    server = Server(
        clock,
        {
            "/database/search?type=master": [(200, fixture("discogs", "search-empty"))] * 2,
            "/database/search?type=release": [(200, fixture("discogs", "search-empty"))] * 2,
        },
    )
    discogs = client(server, clock)

    await discogs.find(OK_COMPUTER)
    await discogs.find(NOTHING)

    times = [t for t, _ in server.requests]
    assert [b - a for a, b in pairwise(times)] == [1.0, 1.0, 1.0]
