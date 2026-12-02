from __future__ import annotations

from typing import Any

import httpx
import pytest

from slskd_mcp.clients.musicbrainz import MusicBrainz
from slskd_mcp.errors import ServiceUnavailable
from tests.fakes.clock import FakeClock
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

US = "0b6b4ba0-d36f-47bd-b4ea-6a5b91842d29"
RG = "b1392450-e666-3926-a536-22c65f834433"


class Server:
    """Answers each path from a queue of (status, body) replies; records request times."""

    def __init__(self, clock: FakeClock, replies: dict[str, list[tuple[int, Any]]]) -> None:
        self.clock = clock
        self.replies = replies
        self.requests: list[tuple[float, httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((self.clock.monotonic(), request))
        key = request.url.path
        if "offset" in request.url.params:
            key += f"@{request.url.params['offset']}"
        status, body = self.replies[key].pop(0)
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
    assert release.original_year == 1997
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
            "/ws/2/release@0": [(200, fixture("musicbrainz", "browse-ok-computer-page-1"))],
            "/ws/2/release@3": [(200, fixture("musicbrainz", "browse-ok-computer-page-2"))],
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


async def test_never_more_than_one_request_per_second():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)] * 4})
    mb = client(server, clock)

    for _ in range(4):
        await mb.lookup_release(US)

    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert len(gaps) == 3
    assert all(gap >= 1.0 for gap in gaps)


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


async def test_a_503_that_never_clears_is_service_unavailable_not_not_found():
    clock = FakeClock()
    busy = fixture("musicbrainz", "busy")
    server = Server(clock, {f"/ws/2/release/{US}": [(503, busy)] * 20})

    with pytest.raises(ServiceUnavailable) as raised:
        await client(server, clock).lookup_release(US)

    assert raised.value.service == "musicbrainz"


async def test_user_agent_names_the_project_and_appends_the_contact():
    clock = FakeClock()
    body = fixture("musicbrainz", "release-ok-computer-us")
    server = Server(clock, {f"/ws/2/release/{US}": [(200, body)]})

    await client(server, clock, contact="me@example.org").lookup_release(US)

    agent = server.requests[0][1].headers["user-agent"]
    assert agent.startswith("slskd-mcp/")
    assert "( https://github.com/xandreiAThome/slskd-mcp )" in agent
    assert agent.endswith("me@example.org")
