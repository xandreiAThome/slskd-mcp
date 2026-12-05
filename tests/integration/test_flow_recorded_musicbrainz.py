"""Requests resolved by the real MusicBrainz client against responses recorded from the live
service, for the cases a live check got wrong.

MusicBrainz normalises scores so a search's best match is always 100, and its looser searches
nearly always return something: these tests hold the flow to what the responses really said.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from slskd_mcp.clients.musicbrainz import MusicBrainz
from slskd_mcp.config import Config, DownloadConfig, OpenSubsonicConfig, PathsConfig, SlskdConfig
from slskd_mcp.flow import (
    Flagged,
    Flow,
    ItemResult,
    NeedsReleaseGroupChoice,
    RequestItem,
    Services,
    UnavailableItem,
)
from slskd_mcp.state import Store
from tests.fakes.clock import FakeClock
from tests.fakes.filer import FakeFiler
from tests.fakes.slskd import FakeSlskd
from tests.fakes.subsonic import FakeSubsonic
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

OK_COMPUTER = "b1392450-e666-3926-a536-22c65f834433"
NEVERMIND = "1b022e01-4da6-387b-8658-8678046e4cef"
A_NIGHT_AT_THE_OPERA = "6b47c9a0-b9e1-3df9-a5e8-50a6ce0dbdbd"
BACK_IN_BLACK = "d3bc1a64-7561-3787-b680-0003aa50f8f1"
GENESIS = "48bb31b2-1b07-38ec-9ef2-3bb52c1f9411"

NO_ARTISTS: dict[str, Any] = {"count": 0, "offset": 0, "artists": []}
"""Not recorded: what an artist search that finds nobody would answer."""
NO_RELEASES: dict[str, Any] = {"release-count": 0, "release-offset": 0, "releases": []}
"""Not recorded: what browsing a Release group with no Releases would answer."""


def recorded(name: str) -> Any:
    return fixture("musicbrainz", f"recorded-{name}")


@dataclass
class RecordedMusicBrainz:
    """Answers each kind of request with its recorded response; any other request fails the
    test, so a request the flow shouldn't make shows up."""

    answers: dict[str, Any]
    asked: list[str] = field(default_factory=lambda: list[str]())

    def __call__(self, request: httpx.Request) -> httpx.Response:
        label = _label(request)
        self.asked.append(label)
        if label not in self.answers:
            raise AssertionError(f"no recorded response for {label}")
        return httpx.Response(200, json=self.answers[label])


ARTIST_GENRES = {"genres": [{"name": "rock", "count": 5}]}
"""Hand-written: an artist lookup with `inc=genres`, trimmed to what the genre needs."""


def _label(request: httpx.Request) -> str:
    """e.g. "release exact", "recording dismax", "browse <id> @0", "artist search"."""
    path = request.url.path.removeprefix("/ws/2/")
    params = request.url.params
    if "release-group" in params:
        return f"browse {params['release-group']} @{params.get('offset', '0')}"
    if path == "artist":
        return "artist search"
    if path.startswith("artist/"):
        return "artist genres"
    if params.get("dismax") == "true":
        return f"{path} dismax"
    query = params["query"]
    if query.startswith("("):
        return f"{path} free text"
    return f"{path} {'exact' if ':"' in query else 'unquoted'}"


async def request(tmp_path: Path, item: RequestItem, answers: dict[str, Any]) -> ItemResult:
    """`item` resolved through MusicBrainz as recorded; nobody shares anything on Soulseek,
    so a resolved request ends UnavailableItem, naming the Release (and Track) it settled on."""
    result, _ = await request_asking(tmp_path, item, answers)
    return result


async def request_asking(
    tmp_path: Path, item: RequestItem, answers: dict[str, Any]
) -> tuple[ItemResult, list[str]]:
    clock = FakeClock()
    downloads = tmp_path / "downloads"
    downloads.mkdir(parents=True)
    filer = FakeFiler(tmp_path / "ready")
    # A browse lists no genres for these Releases, so the artist's are looked up; any clear
    # fit lets the request go on to Soulseek.
    server = RecordedMusicBrainz({"artist genres": ARTIST_GENRES, **answers})
    mb = MusicBrainz.create(contact="", clock=clock, transport=httpx.MockTransport(server))
    config = Config(
        slskd=SlskdConfig(url="http://slskd", api_key="k"),
        opensubsonic=OpenSubsonicConfig(url="http://navidrome", user="u", password="p"),
        data_dir=str(tmp_path / "data"),
        paths=PathsConfig(slskd_downloads=str(downloads), ready=str(filer.ready)),
        download=DownloadConfig(),
    )
    services = Services(
        config=config,
        slskd=FakeSlskd(downloads, clock),
        musicbrainz=mb,
        filer=filer,
        clock=clock,
        store=Store.open(config.state_db),
        library_index=FakeSubsonic(),
    )
    [result] = await Flow(lambda: services).request([item])
    await mb.aclose()
    services.store.close()
    return result, server.asked


# --- Single Tracks: the album recording, not the live one or the compilation -----------


async def test_karma_police_resolves_to_ok_computer_not_a_compilation(tmp_path: Path):
    # Twelve live, karaoke and compilation recordings score 100; the studio recording, on
    # 153 Releases, scores 99. The one at 100 on an official album is a Various Artists
    # compilation.
    result = await request(
        tmp_path,
        RequestItem(artist="Radiohead", track="Karma Police"),
        {
            "recording exact": recorded("search-recordings-karma-police"),
            f"browse {OK_COMPUTER} @0": recorded("browse-ok-computer-page-1"),
            f"browse {OK_COMPUTER} @3": recorded("browse-ok-computer-page-2"),
        },
    )

    assert isinstance(result, UnavailableItem)
    assert result.release.release_group_id == OK_COMPUTER
    assert result.track is not None and result.track.title == "Karma Police"


async def test_smells_like_teen_spirit_resolves_to_nevermind_not_a_live_album(tmp_path: Path):
    # A live recording at 100 sits on In Utero's deluxe edition; asking In Utero or
    # Nevermind would offer the wrong album for the song.
    result = await request(
        tmp_path,
        RequestItem(artist="Nirvana", track="Smells Like Teen Spirit"),
        {
            "recording exact": recorded("search-recordings-smells-like-teen-spirit"),
            f"browse {NEVERMIND} @0": recorded("browse-nevermind"),
        },
    )

    assert isinstance(result, UnavailableItem)
    assert result.release.release_group_id == NEVERMIND
    assert result.track is not None and result.track.title == "Smells Like Teen Spirit"


async def test_bohemian_rhapsody_resolves_to_a_night_at_the_opera(tmp_path: Path):
    result = await request(
        tmp_path,
        RequestItem(artist="Queen", track="Bohemian Rhapsody"),
        {
            "recording exact": recorded("search-recordings-bohemian-rhapsody"),
            f"browse {A_NIGHT_AT_THE_OPERA} @0": recorded("browse-a-night-at-the-opera"),
        },
    )

    assert isinstance(result, UnavailableItem)
    assert result.release.release_group_id == A_NIGHT_AT_THE_OPERA


# --- Releases: a loose search's best match isn't a match -----------------------------


async def test_a_release_musicbrainz_lacks_is_flagged_not_swapped_for_its_best_guess(
    tmp_path: Path,
):
    # The unquoted search answered with Barry Guy's "all this this here" at 100. The dismax
    # answer wasn't recorded; the unquoted one stands in for the same kind of junk.
    junk = recorded("search-releases-xyzzy-unquoted")
    result = await request(
        tmp_path,
        RequestItem(artist="Xyzzy Nonexistent Band", release="Nothing Here At All"),
        {
            "release exact": recorded("search-releases-empty"),
            "release unquoted": junk,
            "release dismax": junk,
            "artist search": NO_ARTISTS,
        },
    )

    assert isinstance(result, Flagged)
    assert result.flag == "missing-release"


async def test_a_misspelt_release_is_not_swapped_for_whatever_dismax_ranks_first(
    tmp_path: Path,
):
    # dismax answered "Radiohed OK Computr" with The Bombhappies' "Ok ok ok ok ok ok ok".
    result, asked = await request_asking(
        tmp_path,
        RequestItem(artist="Radiohed", release="OK Computr"),
        {
            "release exact": recorded("search-releases-empty"),
            "release unquoted": recorded("search-releases-empty"),
            "release dismax": recorded("search-releases-radiohed-dismax"),
            "artist search": NO_ARTISTS,
        },
    )

    assert isinstance(result, Flagged)
    assert "artist search" in asked, "the artist browse still runs after dismax"


async def test_a_free_text_query_with_stray_syntax_finds_the_release_it_names(tmp_path: Path):
    # Even escaped, the query puts albums titled "AC/DC" at 100 (including AC/DC's own
    # self-titled compilation), and AC/DC's Back in Black at 68. Non-AC/DC "AC/DC" albums
    # are dropped; only Release groups matching both artist and title in the query remain.
    acdc_compilation = "301900ef-42b8-41d2-bce8-031411d574f7"
    result = await request(
        tmp_path,
        RequestItem(query="AC/DC: Back in Black [Remastered]"),
        {
            "release free text": recorded("search-releases-acdc-free-text"),
            f"browse {acdc_compilation} @0": recorded("browse-back-in-black"),
        },
    )

    assert isinstance(result, UnavailableItem)
    assert result.release.release_group_id == acdc_compilation


async def test_same_titled_release_groups_by_one_artist_are_asked_about(tmp_path: Path):
    result = await request(
        tmp_path,
        RequestItem(artist="Weezer", release="Weezer"),
        {"release exact": recorded("search-releases-weezer")},
    )

    assert isinstance(result, NeedsReleaseGroupChoice)
    assert [c.release_group.disambiguation for c in result.choices] == [
        "Red Album",
        "White Album",
        "Teal Album",
        "Black Album",
        "Green Album",
        "Blue Album",
        "Gold Album",
    ]


async def test_an_exact_search_offers_only_the_release_groups_that_name_the_request(
    tmp_path: Path,
):
    # Four Release groups tied at 100: Génesis's "Génesis" twice, Genesis's "From Genesis to
    # Revelation", and the one asked for. Only Genesis's "Genesis" names the request, so it
    # is picked and browsed, not asked about.
    _, asked = await request_asking(
        tmp_path,
        RequestItem(artist="Genesis", release="Genesis"),
        {
            "release exact": recorded("search-releases-genesis"),
            f"browse {GENESIS} @0": NO_RELEASES,
        },
    )

    assert asked == ["release exact", f"browse {GENESIS} @0"]
