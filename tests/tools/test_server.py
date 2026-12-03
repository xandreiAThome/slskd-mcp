from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from slskd_mcp.__main__ import main
from slskd_mcp.config import Config, DiscogsConfig, OpenSubsonicConfig, PathsConfig, SlskdConfig
from slskd_mcp.domain import DiscogsHit, Genre, IndexedRelease, TransferPhase
from slskd_mcp.errors import ConfigError, ServiceUnavailable
from slskd_mcp.flow import Services
from slskd_mcp.server import App, build_server, create_app
from slskd_mcp.state import LearnedGenres, Store
from tests.fakes.clock import FakeClock
from tests.fakes.config import save_config
from tests.fakes.discogs import FakeDiscogs
from tests.fakes.filer import FakeFiler
from tests.fakes.migrations import add_revision, copy_of_migrations
from tests.fakes.musicbrainz import FakeMusicBrainz
from tests.fakes.releases import JP as KID_A
from tests.fakes.releases import TRACKS, US, ok_computer
from tests.fakes.slskd import FakeSlskd, folder_of
from tests.fakes.subsonic import FakeSubsonic, ok_computer_in_library

pytestmark = pytest.mark.anyio

KID_A_IN_LIBRARY = IndexedRelease(
    id="al-kida", title="Kid A", artist="Radiohead", release_id="kid-a-release-id"
)


class Fakes:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = FakeClock()
        self.downloads = tmp_path / "downloads"
        self.downloads.mkdir()
        self.slskd = FakeSlskd(self.downloads, self.clock)
        self.subsonic = FakeSubsonic()
        # Something else is in the Library, tagged: the fast path, and no duplicate of the
        # Releases these tests request.
        self.subsonic.add(KID_A_IN_LIBRARY)
        self.mb = FakeMusicBrainz()
        self.mb.add(ok_computer())
        self.filer = FakeFiler(tmp_path / "library")
        self.discogs = FakeDiscogs()
        self.config: Config | ConfigError = Config(
            data_dir=str(tmp_path / "data"),
            slskd=SlskdConfig(url="http://slskd", api_key="sekrit-key"),
            opensubsonic=OpenSubsonicConfig(
                url="http://navidrome", user="u", password="sekrit-pass"
            ),
            paths=PathsConfig(slskd_downloads=str(self.downloads), library=str(self.filer.library)),
        )

    def app(self) -> App:
        return App(
            load_config=lambda: self.config,
            build_services=lambda c: Services(
                c,
                self.slskd,
                self.mb,
                self.filer,
                self.clock,
                Store.open(c.state_db),
                LearnedGenres.in_folder(c.data_folder),
                self.subsonic,
                self.discogs,
            ),
            health_slskd=lambda c: self.slskd,
            subsonic=lambda c: self.subsonic,
        )


async def call(client: Client, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await client.call_tool(tool, args or {})
    assert not result.is_error, result.content
    assert result.content, "every result carries a short text summary"
    assert isinstance(result.structured_content, dict)
    return result.structured_content


async def test_request_choose_and_watch_a_download_get_filed(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})
        [item] = requested["results"]
        assert item["status"] == "needs_choice"
        assert item["kind"] == "candidate"
        assert item["release"]["title"] == "OK Computer"
        [choice] = item["choices"]
        assert choice["recommended"] is True
        assert choice["uploader"]["username"] == "flacfan"
        assert choice["quality"] == "FLAC 16-bit / 44.1 kHz"
        assert choice["completeness"]["tracks"] == "3/3"
        assert item["top_genre"] == "Rock"
        assert item["target"] == "Rock/Radiohead/OK Computer"

        chosen = await call(client, "choose", {"choice_id": choice["choice_id"]})
        assert chosen["result"]["status"] == "queued"
        assert chosen["result"]["download"]["top_genre"] == "Rock"
        assert chosen["result"]["download"]["genres"] == [
            "alternative rock",
            "art rock",
            "electronic",
        ]
        download_id = chosen["result"]["download"]["download_id"]
        assert download_id.startswith("dl-")

        progress = await call(client, "check_downloads")
        [report] = progress["downloads"]
        assert report["download_id"] == download_id
        assert report["state"] == "in_progress"

        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        done = await call(client, "check_downloads", {"download_ids": [download_id]})
        [report] = done["downloads"]
        assert report["state"] == "filed"
        assert report["staging_folder"] == str(
            fakes.downloads / "slskd-mcp" / "Radiohead - OK Computer (1997)"
        )
        album = fakes.filer.library / "Rock" / "Radiohead" / "OK Computer"
        assert report["library_paths"][0] == str(album / "01 Airbag.flac")
        assert report["notes"] == []
        assert report["flag"] is None


async def test_a_failed_file_being_retried_is_reported_as_retrying(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        await call(client, "request_release", {"items": [{"mbid": US}], "auto_download": True})
        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        fakes.slskd.fail(
            batch, "02 - Paranoid Android.flac", TransferPhase.TIMED_OUT, "Inactivity timeout"
        )

        result = await client.call_tool("check_downloads", {})

    assert isinstance(result.structured_content, dict)
    [report] = result.structured_content["downloads"]
    assert report["state"] == "retrying"
    assert report["failures"] == [
        {"filename": "02 - Paranoid Android.flac", "reason": "timed out: Inactivity timeout"}
    ]
    assert "retrying" in str(result.content)


async def test_filing_notes_and_a_weak_match_flag_are_reported(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.filer.collide_first = True
    for user in ("first", "second"):
        fakes.slskd.share(
            user, folder_of(*TRACKS, folder=f"@@{user}\\Radiohead\\OK Computer (1997)")
        )

    async with Client(build_server(fakes.app())) as client:
        ids = []
        for _ in range(2):
            # Two copies of one Release: the second goes past the duplicate check.
            requested = await call(
                client,
                "request_release",
                {"items": [{"mbid": US}], "auto_download": True, "allow_duplicate": True},
            )
            ids.append(requested["results"][0]["download"]["download_id"])
        first, second = fakes.slskd.queued
        fakes.slskd.complete(first)
        progress = await call(client, "check_downloads", {"download_ids": [ids[0]]})
        [filed] = progress["downloads"]
        fakes.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")
        fakes.slskd.complete(second)
        [flagged] = (await call(client, "check_downloads"))["downloads"]

    [note] = filed["notes"]
    assert note["kind"] == "path-collision"
    assert len(note["paths"]) == 2
    assert flagged["state"] == "flagged"
    assert flagged["flag"] == "weak-match"
    assert "missing" in flagged["detail"]
    assert flagged["library_paths"] == []


def text_of(result: Any) -> str:
    return "\n".join(c.text for c in result.content)


async def test_a_weak_match_is_listed_by_list_pending_retried_and_dismissed(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(*TRACKS, folder="@@u\\Radiohead\\OK Computer (1997)"))
    fakes.filer.weak_match("weak match (0.30): 1 Track(s) of the Release missing")

    async with Client(build_server(fakes.app())) as client:
        await call(client, "request_release", {"items": [{"mbid": US}], "auto_download": True})
        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        [flagged] = (await call(client, "check_downloads"))["downloads"]
        flag_id = flagged["flag_id"]

        listed = await call(client, "list_pending", {"kind": "weak-match"})
        retried = await call(client, "manage_pending", {"action": "retry", "ids": [flag_id]})
        dismissed = await client.call_tool(
            "manage_pending", {"action": "dismiss", "ids": [flag_id], "delete_files": True}
        )
        empty = await client.call_tool("list_pending", {})

    assert flag_id.startswith("fl-")
    [flag] = listed["flags"]
    assert flag["flag_id"] == flag_id
    assert flag["kind"] == "weak-match"
    assert flag["blocking"] is True
    assert flag["staging_folder"] == str(
        fakes.downloads / "slskd-mcp" / "Radiohead - OK Computer (1997)"
    )
    assert flag["release"]["title"] == "OK Computer"
    assert listed["counts"]["weak-match"] == 1
    [row] = retried["results"]
    assert (row["entry_id"], row["result"]["status"]) == (flag_id, "flagged")
    assert row["result"]["flag"] == "weak-match"
    assert isinstance(dismissed.structured_content, dict)
    [row] = dismissed.structured_content["results"]
    assert row["result"]["status"] == "dismissed"
    assert row["result"]["deleted_folder"] is not None
    assert "waiting" not in text_of(dismissed)
    assert isinstance(empty.structured_content, dict)
    assert empty.structured_content["flags"] == []


async def test_every_response_ends_with_the_counts_of_what_is_waiting(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("half", folder_of(*TRACKS[:2], folder="@@half\\Radiohead\\OK Computer"))

    async with Client(build_server(fakes.app())) as client:
        await call(
            client,
            "request_release",
            {"items": [{"mbid": US}, {"artist": "Nobody", "release": "Nothing"}]},
        )
        checked = await client.call_tool("check_downloads", {})
        setup = await client.call_tool("check_setup", {})
        failed = await client.call_tool("check_downloads", {"download_ids": ["dl-nope"]})

    for result in (checked, setup, failed):
        assert text_of(result).endswith("1 Flag, 1 Unavailable waiting")


async def test_retried_unavailables_share_one_combined_table(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add(ok_computer(KID_A))

    async with Client(build_server(fakes.app())) as client:
        await call(client, "request_release", {"items": [{"mbid": US}, {"mbid": KID_A}]})
        listed = await call(client, "list_pending", {})
        assert len(listed["unavailables"]) == 2
        fakes.slskd.share("u", folder_of(*TRACKS, folder="@@u\\Radiohead\\OK Computer (1997)"))
        retried = await call(client, "manage_pending", {"action": "retry", "kind": "unavailable"})

    assert [r["result"]["status"] for r in retried["results"]] == ["needs_choice"] * 2
    assert retried["table"] is not None
    assert len(retried["table"]["rows"]) == 2


async def test_a_missing_release_carries_its_flag_and_the_override_choice(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(("Song", 200), folder="@@u\\Nobody\\Nothing"))

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"artist": "Nobody", "release": "Nothing"}]}
        )
        [item] = requested["results"]
        offered = await call(client, "choose", {"choice_id": item["override_choice_id"]})

    assert item["flag_id"].startswith("fl-")
    result = offered["result"]
    assert (result["status"], result["kind"]) == ("needs_choice", "missing_release_override")
    [choice] = result["choices"]
    assert choice["folder"] == "@@u\\Nobody\\Nothing"
    assert choice["audio_files"] == 1


async def test_an_override_nobody_shares_is_reported_unavailable(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"artist": "Nobody", "release": "Nothing"}]}
        )
        [item] = requested["results"]
        offered = await call(client, "choose", {"choice_id": item["override_choice_id"]})

    result = offered["result"]
    assert result["status"] == "unavailable"
    assert result["flag_id"] == item["flag_id"]
    assert "unavailable_id" not in result


async def test_an_unavailable_release_reports_its_near_miss(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("half", folder_of(*TRACKS[:2], folder="@@half\\Radiohead\\OK Computer"))

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})

    [item] = requested["results"]
    assert item["status"] == "unavailable"
    assert item["near_miss"]["reason"] == "2/3 tracks"


async def test_a_multi_item_request_returns_one_combined_table(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add_group(ok_computer())
    kid_a_tracks = (("Everything in Its Right Place", 251), ("Kid A", 284), ("Idioteque", 309))
    kid_a = replace(
        ok_computer(KID_A, tracks=kid_a_tracks),
        title="Kid A",
        release_group_id="b8aef8b7-0000-4000-8000-0000000000b1",
    )
    fakes.mb.add_group(kid_a)
    for user in ("first", "second"):
        fakes.slskd.share(
            user, folder_of(*TRACKS, folder=f"@@{user}\\Radiohead\\OK Computer (1997)")
        )
    fakes.slskd.share(
        "half", folder_of(*kid_a_tracks[:2], folder="@@half\\Radiohead\\Kid A (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool(
            "request_release",
            {
                "items": [
                    {"mbid": US},
                    {"artist": "Radiohead", "track": "Paranoid Android"},
                    {"artist": "Radiohead", "release": "Kid A"},
                ]
            },
        )

    assert isinstance(result.structured_content, dict)
    requested = result.structured_content
    assert [r["status"] for r in requested["results"]] == [
        "needs_choice",
        "needs_choice",
        "unavailable",
    ]
    table = requested["table"]
    assert [(row["item"], row["release"]["title"]) for row in table["rows"]] == [
        (0, "OK Computer"),
        (1, "OK Computer"),
    ]
    assert table["rows"][1]["track"]["title"] == "Paranoid Android"
    assert all(row["recommended"]["recommended"] for row in table["rows"])
    # A Track search shows one file per folder, and listing stops at the first complete one.
    assert [row["other_choices"] for row in table["rows"]] == [1, 0]
    [missing] = table["unavailable"]
    assert missing["item"] == 2
    assert missing["near_miss"]["reason"] == "2/3 tracks"
    text = str(result.content)
    assert "Paranoid Android" in text and "Kid A" in text


async def test_the_combined_table_is_confirmed_in_one_choice(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add_group(ok_computer())
    for user in ("first", "second"):
        fakes.slskd.share(
            user, folder_of(*TRACKS, folder=f"@@{user}\\Radiohead\\OK Computer (1997)")
        )

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client,
            "request_release",
            {"items": [{"mbid": US}, {"artist": "Radiohead", "track": "Paranoid Android"}]},
        )
        table = requested["table"]
        chosen = await call(client, "choose", {"choice_id": table["confirm_id"]})

    confirmed = chosen["result"]
    assert confirmed["status"] == "confirmed"
    assert [r["choice_id"] for r in confirmed["results"]] == [
        row["recommended"]["choice_id"] for row in table["rows"]
    ]
    assert [r["result"]["status"] for r in confirmed["results"]] == ["queued", "queued"]
    assert confirmed["results"][1]["result"]["download"]["track"]["title"] == "Paranoid Android"


async def test_a_single_item_has_no_combined_table(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(*TRACKS, folder="@@u\\Radiohead\\OK Computer (1997)"))

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})

    assert requested["table"] is None


async def test_a_release_group_choice_continues_to_the_candidates(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add_group(ok_computer(), disambiguation="original")
    fakes.mb.add_group(
        replace(ok_computer(KID_A), release_group_id="0f0f0f0f-1111-4222-8333-444444444444")
    )
    fakes.slskd.share("u", folder_of(*TRACKS, folder="@@u\\Radiohead\\OK Computer (1997)"))

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client,
            "request_release",
            {"items": [{"artist": "Radiohead", "release": "OK Computer"}]},
        )
        [item] = requested["results"]
        assert item["kind"] == "release_group"
        first = item["choices"][0]
        assert first["title"] == "OK Computer"
        assert first["artist"] == "Radiohead"
        assert first["disambiguation"] == "original"
        assert first["first_release_date"] is None, "a search knows no first release"
        chosen = await call(client, "choose", {"choice_id": first["choice_id"]})

    assert chosen["result"]["status"] == "needs_choice"
    assert chosen["result"]["kind"] == "candidate"


async def test_a_release_missing_from_musicbrainz_is_flagged(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client,
            "request_release",
            {"items": [{"artist": "Nobody", "release": "Nothing"}]},
        )

    [item] = requested["results"]
    assert item["status"] == "flagged"
    assert item["flag"] == "missing-release"
    assert "web" in item["hint"]


async def test_a_release_found_on_discogs_shows_the_link_with_attribution(tmp_path: Path):
    fakes = Fakes(tmp_path)
    assert isinstance(fakes.config, Config)
    fakes.config = fakes.config.model_copy(
        update={"discogs": DiscogsConfig(token="discogs-sekrit")}
    )
    fakes.discogs.add(
        "Nobody",
        "Nothing",
        DiscogsHit("4950798", "Nobody - Nothing", year="2014", formats=("Vinyl",)),
    )

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"artist": "Nobody", "release": "Nothing"}]}
        )
        [item] = requested["results"]
        listed = await call(client, "list_pending", {})

    assert item["discogs"]["url"] == "https://www.discogs.com/release/4950798"
    assert item["discogs"]["attribution"] == "Data provided by Discogs"
    assert item["discogs"]["year"] == "2014"
    [flag] = listed["flags"]
    assert flag["discogs_url"] == "https://www.discogs.com/release/4950798"


async def test_list_pending_exposes_discogs_url_on_unavailables(tmp_path: Path):
    fakes = Fakes(tmp_path)
    assert isinstance(fakes.config, Config)
    fakes.config = fakes.config.model_copy(
        update={"discogs": DiscogsConfig(token="discogs-sekrit")}
    )
    hit = DiscogsHit("1859740", "Radiohead - OK Computer")
    fakes.discogs.add("Radiohead", "OK Kompooter", hit)
    from slskd_mcp.domain import UrlLinks

    fakes.mb.links[hit.url] = UrlLinks(release_ids=(US,))

    async with Client(build_server(fakes.app())) as client:
        await call(
            client,
            "request_release",
            {"items": [{"artist": "Radiohead", "release": "OK Kompooter"}]},
        )
        listed = await call(client, "list_pending", {})

    [unavailable] = listed["unavailables"]
    assert unavailable["discogs_url"] == hit.url


async def test_set_elsewhere_url_saves_a_web_link_on_the_flag(tmp_path: Path):
    fakes = Fakes(tmp_path)
    url = "https://nobody.bandcamp.com/album/nothing"

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"artist": "Nobody", "release": "Nothing"}]}
        )
        [item] = requested["results"]
        managed = await call(
            client,
            "manage_pending",
            {"action": "set_elsewhere_url", "ids": [item["flag_id"]], "url": url},
        )
        listed = await call(client, "list_pending", {})

    [row] = managed["results"]
    assert row["result"] == {"status": "elsewhere_url_set", "flag_id": item["flag_id"], "url": url}
    [flag] = listed["flags"]
    assert flag["elsewhere_url"] == url


async def test_an_expired_choice_says_to_rerun_the_request(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        chosen = await call(client, "choose", {"choice_id": "c-gone"})

    assert chosen["result"]["status"] == "expired"


async def test_a_broken_config_is_the_shared_error_shape_except_for_check_setup(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.config = ConfigError("unknown key", file="/c/config.toml", key="download.qualty")

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool("request_release", {"items": [{"mbid": US}]})
        setup = await call(client, "check_setup")

    assert result.is_error
    assert result.structured_content == {
        "error": {
            "kind": "config",
            "message": "unknown key; run `slskd-mcp setup` to create or fix it",
            "file": "/c/config.toml",
            "key": "download.qualty",
            "service": None,
        }
    }
    [config_check] = setup["checks"]
    assert config_check["status"] == "fail"


async def test_a_data_folder_that_cannot_be_written_is_the_shared_error_shape(tmp_path: Path):
    (tmp_path / "data").write_text("a file where the data folder should be")
    config = tmp_path / "config.toml"
    config.write_text(
        f"data_dir = '{tmp_path / 'data'}'\n"
        "[slskd]\nurl = 'http://slskd'\napi_key = 'k'\n"
        "[opensubsonic]\nurl = 'http://navidrome'\nuser = 'u'\npassword = 'p'\n"
        f"[paths]\nslskd_downloads = '{tmp_path / 'downloads'}'\n"
        f"library = '{tmp_path / 'library'}'\n"
    )

    async with Client(build_server(create_app(config))) as client:
        result = await client.call_tool("check_downloads", {})

    assert result.is_error
    assert isinstance(result.structured_content, dict)
    error = result.structured_content["error"]
    assert error["kind"] == "config"
    assert error["key"] == "data_dir"


async def test_an_unknown_download_id_is_a_not_found_error(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool("check_downloads", {"download_ids": ["dl-nope"]})

    assert result.is_error
    assert isinstance(result.structured_content, dict)
    assert result.structured_content["error"]["kind"] == "not_found"


async def test_check_setup_reports_slskd(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        setup = await call(client, "check_setup")

    assert {c["name"]: c["status"] for c in setup["checks"]}["slskd.probe_file"] == "ok"
    assert "sekrit-key" not in str(setup)


async def test_check_setup_reports_the_probe_and_warns_on_name_only(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.subsonic = FakeSubsonic()
    fakes.subsonic.add(ok_computer_in_library(None))

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool("check_setup", {})

    assert isinstance(result.structured_content, dict)
    statuses = {c["name"]: c["status"] for c in result.structured_content["checks"]}
    assert statuses["opensubsonic.library_index"] == "warn"
    assert "fail" not in statuses.values()
    assert text_of(result).startswith("all checks passed; warnings: opensubsonic.library_index")


async def test_check_setup_never_echoes_the_opensubsonic_password(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.subsonic.error = ServiceUnavailable("opensubsonic", "refused p=sekrit-pass")

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool("check_setup", {})

    assert "sekrit-pass" not in str(result)


async def test_the_library_index_is_probed_when_the_server_starts(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        await client.list_tools()

    assert fakes.subsonic.probes == 1


async def test_a_failed_probe_at_start_does_not_stop_the_server(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.subsonic.error = ServiceUnavailable("opensubsonic", "can't reach it")

    async with Client(build_server(fakes.app())) as client:
        setup = await call(client, "check_setup")

    statuses = {c["name"]: c["status"] for c in setup["checks"]}
    assert statuses["opensubsonic.reachable"] == "fail"


async def test_a_broken_config_skips_the_probe_at_start(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.config = ConfigError("unknown key", file="/c/config.toml", key="download.qualty")

    async with Client(build_server(fakes.app())) as client:
        await client.list_tools()

    assert fakes.subsonic.probes == 0


async def test_tools_publish_output_schemas_and_annotations(tmp_path: Path):
    async with Client(build_server(Fakes(tmp_path).app())) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    assert set(tools) == {
        "request_release",
        "choose",
        "check_downloads",
        "check_setup",
        "list_pending",
        "manage_pending",
        "manage_download",
        "preview_layout",
    }
    assert all(t.output_schema for t in tools.values())
    assert all(t.annotations is not None for t in tools.values())
    assert tools["check_setup"].annotations.read_only_hint is True  # type: ignore[union-attr]
    assert tools["request_release"].annotations.read_only_hint is False  # type: ignore[union-attr]
    assert tools["list_pending"].annotations.read_only_hint is True  # type: ignore[union-attr]
    assert tools["manage_pending"].annotations.destructive_hint is True  # type: ignore[union-attr]
    assert tools["manage_download"].annotations.destructive_hint is True  # type: ignore[union-attr]
    assert tools["preview_layout"].annotations.read_only_hint is False  # type: ignore[union-attr]
    assert tools["preview_layout"].annotations.destructive_hint is False  # type: ignore[union-attr]


async def test_a_per_item_error_never_echoes_the_secret(tmp_path: Path):
    fakes = Fakes(tmp_path)

    async def leaky_search(text: str):
        raise ServiceUnavailable("slskd", "rejected key sekrit-key")

    fakes.slskd.search = leaky_search  # type: ignore[method-assign]

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})

    [item] = requested["results"]
    assert item["status"] == "error"
    assert "sekrit-key" not in str(requested)


async def test_downloads_survive_a_server_restart(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )
    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"mbid": US}], "auto_download": True}
        )
    download_id = requested["results"][0]["download"]["download_id"]
    [batch] = fakes.slskd.queued
    fakes.slskd.complete(batch)

    async with Client(build_server(fakes.app())) as client:
        done = await call(client, "check_downloads")

    [report] = done["downloads"]
    assert report["download_id"] == download_id
    assert report["state"] == "filed"


def write_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        f"data_dir = '{tmp_path / 'data'}'\n"
        "[slskd]\nurl = 'http://slskd'\napi_key = 'k'\n"
        "[opensubsonic]\nurl = 'http://navidrome'\nuser = 'u'\npassword = 'p'\n"
        f"[paths]\nslskd_downloads = '{tmp_path / 'downloads'}'\n"
        f"library = '{tmp_path / 'library'}'\n"
    )
    return config


def newer_state_db(tmp_path: Path) -> None:
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(tmp_path / "data" / "state.db", migrations=newer).close()


def test_a_state_db_from_a_newer_build_stops_the_server_starting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    newer_state_db(tmp_path)

    code = main(["--config", str(write_config(tmp_path))])

    assert code != 0
    assert (
        "state.db was written by a newer slskd-mcp (revision ffff00000009); "
        "upgrade, or restore a backup"
    ) in capsys.readouterr().err


def test_a_refused_state_db_stops_the_server_before_it_writes_to_the_data_folder(
    tmp_path: Path,
):
    newer_state_db(tmp_path)

    main(["--config", str(write_config(tmp_path))])

    assert sorted(p.name for p in (tmp_path / "data").iterdir()) == ["state.db"]


async def test_check_setup_fails_a_state_db_from_a_newer_build(tmp_path: Path):
    fakes = Fakes(tmp_path)
    newer_state_db(tmp_path)

    async with Client(build_server(fakes.app())) as client:
        setup = await call(client, "check_setup")

    [state] = [c for c in setup["checks"] if c["name"] == "data.state_db"]
    assert state["status"] == "fail"
    assert "newer slskd-mcp" in state["reason"]


async def test_an_unclear_genre_is_asked_and_the_choice_is_remembered(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add(replace(ok_computer(), release_group_genres=(Genre("hyperpop", 7),)))
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})
        [item] = requested["results"]
        assert item["status"] == "needs_choice"
        assert item["kind"] == "genre"
        assert item["genres"] == ["hyperpop"]
        assert item["release"]["title"] == "OK Computer"
        electronic = next(c for c in item["choices"] if c["top_genre"] == "Electronic")

        chosen = await call(
            client, "choose", {"choice_id": electronic["choice_id"], "remember": True}
        )
        assert chosen["result"]["kind"] == "candidate"
        assert chosen["result"]["target"] == "Electronic/Radiohead/OK Computer"

        again = await call(client, "request_release", {"items": [{"mbid": US}]})
        assert again["results"][0]["top_genre"] == "Electronic"


async def test_auto_download_says_when_it_took_the_suggested_genre(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add(replace(ok_computer(), release_group_genres=(Genre("hyperpop", 7),)))
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        result = await client.call_tool(
            "request_release",
            {"items": [{"mbid": US, "genre": "Electronic"}], "auto_download": True},
        )

    assert isinstance(result.structured_content, dict)
    [item] = result.structured_content["results"]
    assert item["status"] == "queued"
    assert item["genre_suggested"] is True
    assert item["download"]["top_genre"] == "Electronic"
    assert "suggested" in str(result.content)


async def test_a_thin_genre_is_shown_listed_overridden_and_the_override_removed(tmp_path: Path):
    fakes = Fakes(tmp_path)
    group = ok_computer().release_group_id
    fakes.mb.add(replace(ok_computer(), release_group_genres=(Genre("art rock", 1),)))
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )
    voting_url = f"https://musicbrainz.org/release-group/{group}/tags"

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"mbid": US, "genres": ["art rock"]}]}
        )
        [item] = requested["results"]
        assert item["thin_genre"]["voting_url"] == voting_url
        assert item["thin_genre"]["suggested_genres"] == ["art rock"]
        assert item["thin_genre"]["flag_id"] is None

        chosen = await call(client, "choose", {"choice_id": item["choices"][0]["choice_id"]})
        flag_id = chosen["result"]["thin_genre"]["flag_id"]
        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        [report] = (await call(client, "check_downloads"))["downloads"]
        assert report["thin_genre"]["flag_id"] == flag_id

        [flag] = (await call(client, "list_pending", {"kind": "thin-genre"}))["flags"]
        assert flag["flag_id"] == flag_id
        assert flag["blocking"] is False
        assert flag["voting_url"] == voting_url
        assert flag["suggested_genres"] == ["art rock"]
        assert flag["library_paths"] == report["library_paths"]

        retried = await call(client, "manage_pending", {"action": "retry", "ids": [flag_id]})
        assert retried["results"][0]["result"]["status"] == "thin_genre"

        overridden = await call(
            client, "manage_pending", {"action": "override_genre", "ids": [flag_id]}
        )
        [row] = overridden["results"]
        assert row["result"] == {
            "status": "overridden",
            "release_group_mbid": group,
            "name": "Radiohead - OK Computer",
        }
        listed = await call(client, "list_pending", {})
        assert listed["flags"] == []
        assert listed["genre_overrides"][0]["release_group_mbid"] == group

        removed = await call(
            client, "manage_pending", {"action": "remove_override", "ids": [group]}
        )
        assert removed["results"][0]["result"]["status"] == "override_removed"
        assert (await call(client, "list_pending", {}))["genre_overrides"] == []


async def test_a_thin_genre_retry_once_voted_reports_the_retagged_files(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.mb.add(replace(ok_computer(), release_group_genres=(Genre("art rock", 1),)))
    fakes.slskd.share(
        "flacfan", folder_of(*TRACKS, folder="@@flacfan\\Radiohead\\OK Computer (1997)")
    )

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client,
            "request_release",
            {"items": [{"mbid": US, "genres": ["art rock"]}], "auto_download": True},
        )
        flag_id = requested["results"][0]["thin_genre"]["flag_id"]
        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        [report] = (await call(client, "check_downloads"))["downloads"]
        fakes.mb.add(replace(ok_computer(), release_group_genres=(Genre("art rock", 4),)))

        retried = await call(client, "manage_pending", {"action": "retry", "ids": [flag_id]})

    result = retried["results"][0]["result"]
    assert result["status"] == "retagged"
    assert result["genres"] == ["art rock"]
    assert result["library_paths"] == report["library_paths"]


def share_ok_computer(fakes: Fakes, *users: str) -> None:
    for i, user in enumerate(users):
        fakes.slskd.share(
            user,
            folder_of(*TRACKS, folder=f"@@{user}\\Radiohead\\OK Computer (1997)"),
            queue=i,
        )


async def test_a_failed_download_offers_a_fallback_shortlist_to_choose_from(tmp_path: Path):
    fakes = Fakes(tmp_path)
    share_ok_computer(fakes, "first", "second")

    async with Client(build_server(fakes.app())) as client:
        requested = await call(client, "request_release", {"items": [{"mbid": US}]})
        first = requested["results"][0]["choices"][0]["choice_id"]
        await call(client, "choose", {"choice_id": first})
        [batch] = fakes.slskd.queued
        fakes.slskd.complete(batch)
        fakes.slskd.fail(batch, "02 - Paranoid Android.flac", TransferPhase.REJECTED, "Banned")

        [report] = (await call(client, "check_downloads"))["downloads"]

        assert report["state"] == "awaiting_fallback"
        assert report["actions"] == ["cancel"]
        fallback = report["fallback"]
        assert fallback["kind"] == "fallback"
        [choice] = fallback["choices"]
        assert choice["uploader"]["username"] == "second"
        chosen = await call(client, "choose", {"choice_id": choice["choice_id"]})
        assert chosen["result"]["status"] == "queued"


async def test_a_stalled_download_says_which_threshold_and_what_can_be_done(tmp_path: Path):
    fakes = Fakes(tmp_path)
    share_ok_computer(fakes, "first")

    async with Client(build_server(fakes.app())) as client:
        await call(client, "request_release", {"items": [{"mbid": US}], "auto_download": True})
        fakes.clock.advance(7 * 3600)

        [report] = (await call(client, "check_downloads"))["downloads"]

    assert report["state"] == "stalled"
    assert report["stall"] == {"threshold": "queue_stall_after", "seconds": 7 * 3600}
    assert report["actions"] == ["wait", "cancel", "switch"]


async def test_manage_download_cancels_or_switches(tmp_path: Path):
    fakes = Fakes(tmp_path)
    share_ok_computer(fakes, "first", "second")

    async with Client(build_server(fakes.app())) as client:
        requested = await call(
            client, "request_release", {"items": [{"mbid": US}], "auto_download": True}
        )
        download_id = requested["results"][0]["download"]["download_id"]

        switched = await call(
            client, "manage_download", {"download_id": download_id, "action": "switch"}
        )
        cancelled = await call(
            client, "manage_download", {"download_id": download_id, "action": "cancel"}
        )
        unknown = await client.call_tool(
            "manage_download", {"download_id": download_id, "action": "cancel"}
        )

    assert switched["result"]["status"] == "needs_choice"
    assert switched["result"]["kind"] == "fallback"
    assert [c["uploader"]["username"] for c in switched["result"]["choices"]] == ["second"]
    assert cancelled["result"]["status"] == "cancelled"
    assert cancelled["result"]["download_id"] == download_id
    assert unknown.is_error
    assert isinstance(unknown.structured_content, dict)
    assert unknown.structured_content["error"]["kind"] == "not_found"


# --- Duplicates ----------------------------------------------------------------------

OK_COMPUTER_FOLDER = "@@u\\Radiohead\\OK Computer (1997)"


async def test_a_release_in_the_library_is_stopped_unless_allow_duplicate(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.subsonic.add(ok_computer_in_library(US))
    fakes.slskd.share("u", folder_of(*TRACKS, folder=OK_COMPUTER_FOLDER))

    async with Client(build_server(fakes.app())) as client:
        stopped = await call(client, "request_release", {"items": [{"mbid": US}]})
        anyway = await call(
            client, "request_release", {"items": [{"mbid": US}], "allow_duplicate": True}
        )

    [item] = stopped["results"]
    assert item["status"] == "duplicate_stopped"
    [dup] = item["duplicates"]
    assert (dup["kind"], dup["mbid"], dup["album_id"]) == ("same-release", US, "al-okc")
    assert "allow_duplicate" in item["hint"]
    assert fakes.slskd.searches == ["Radiohead OK Computer"], "searched only the second time"
    assert anyway["results"][0]["kind"] == "candidate"


async def test_a_release_already_downloading_is_a_duplicate_choice(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(*TRACKS, folder=OK_COMPUTER_FOLDER))

    async with Client(build_server(fakes.app())) as client:
        await call(client, "request_release", {"items": [{"mbid": US}], "auto_download": True})
        again = await call(client, "request_release", {"items": [{"mbid": US}]})
        [item] = again["results"]
        [choice] = item["choices"]
        chosen = await call(client, "choose", {"choice_id": choice["choice_id"]})

    assert (item["status"], item["kind"]) == ("needs_choice", "duplicate")
    assert [d["kind"] for d in item["duplicates"]] == ["downloading"]
    assert choice["action"] == "download_anyway"
    assert chosen["result"]["kind"] == "candidate"


async def held_as_duplicate(client: Client, fakes: Fakes) -> dict[str, Any]:
    """Queue OK Computer; it reaches the Library meanwhile, then the batch settles."""
    await call(client, "request_release", {"items": [{"mbid": US}], "auto_download": True})
    fakes.subsonic.add(ok_computer_in_library(US))
    [batch] = fakes.slskd.queued
    fakes.slskd.complete(batch)
    [report] = (await call(client, "check_downloads"))["downloads"]
    return report


async def test_a_duplicate_download_is_reported_and_can_be_discarded(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(*TRACKS, folder=OK_COMPUTER_FOLDER))

    async with Client(build_server(fakes.app())) as client:
        report = await held_as_duplicate(client, fakes)
        discarded = await call(
            client,
            "manage_download",
            {"download_id": report["download_id"], "action": "discard"},
        )
        after = await call(client, "check_downloads")

    assert report["state"] == "duplicate"
    assert [d["kind"] for d in report["duplicates"]] == ["same-release"]
    assert report["actions"] == ["discard", "file_anyway"]
    assert discarded["result"]["status"] == "discarded"
    assert discarded["result"]["deleted_folder"] == report["staging_folder"]
    assert after["downloads"] == []


async def test_a_duplicate_download_can_be_filed_anyway(tmp_path: Path):
    fakes = Fakes(tmp_path)
    fakes.slskd.share("u", folder_of(*TRACKS, folder=OK_COMPUTER_FOLDER))

    async with Client(build_server(fakes.app())) as client:
        report = await held_as_duplicate(client, fakes)
        filed = await call(
            client,
            "manage_download",
            {"download_id": report["download_id"], "action": "file_anyway"},
        )

    assert filed["result"]["state"] == "filed"
    assert filed["result"]["library_paths"]


def layout_config(tmp_path: Path, layout: str = "artist-album") -> Path:
    """A real config file, for the one tool that writes it."""
    (tmp_path / "library").mkdir(exist_ok=True)
    config = tmp_path / "config.toml"
    config.write_text(
        "# hand-written; keep this comment\n"
        f"data_dir = '{tmp_path / 'data'}'\n"
        f"layout = '{layout}'  # the Library's shape\n"
        "[slskd]\nurl = 'http://127.0.0.1:9'\napi_key = 'sekrit-key'\n"
        "[opensubsonic]\nurl = 'http://127.0.0.1:9'\nuser = 'u'\npassword = 'sekrit-pass'\n"
        f"[paths]\nslskd_downloads = '{tmp_path / 'downloads'}'\n"
        f"library = '{tmp_path / 'library'}'\n"
    )
    return config


async def test_preview_layout_renders_each_preset_and_suggests_one_from_the_library(
    tmp_path: Path,
):
    config = layout_config(tmp_path)
    for folder in ("Rock/Radiohead/OK Computer (1997)", "Electronic/Aphex Twin/Drukqs (2001)"):
        (tmp_path / "library" / folder).mkdir(parents=True)

    async with Client(build_server(create_app(config))) as client:
        preview = await call(client, "preview_layout")

    assert {p["layout"]: p["example_paths"] for p in preview["presets"]} == {
        "genre-artist-album-year": ["Rock/Radiohead/OK Computer (1997)/01 Airbag.flac"],
        "genre-artist-album": ["Rock/Radiohead/OK Computer/01 Airbag.flac"],
        "artist-album-year": ["Radiohead/OK Computer (1997)/01 Airbag.flac"],
        "artist-album": ["Radiohead/OK Computer/01 Airbag.flac"],
    }
    assert preview["current"]["layout"] == "artist-album"
    assert preview["suggestion"]["layout"] == "genre-artist-album-year"
    assert preview["suggestion"]["example_paths"] == [
        "Rock/Radiohead/OK Computer (1997)/01 Airbag.flac"
    ]
    assert preview["beets_config"]["paths"]["default"] == (
        "$albumartist/$album%aunique{}/$disc_prefix$track $title"
    ), "the current Layout's, when nothing is chosen"
    assert preview["applied"] is False


async def test_preview_layout_renders_a_custom_format_without_writing_it(tmp_path: Path):
    config = layout_config(tmp_path)
    before = config.read_text()

    async with Client(build_server(create_app(config))) as client:
        preview = await call(client, "preview_layout", {"custom": "$albumartist - $album/$title"})

    assert preview["custom"]["example_paths"] == ["Radiohead - OK Computer/Airbag.flac"]
    assert preview["beets_config"]["paths"]["default"] == "$albumartist - $album/$title"
    assert preview["suggestion"] is None, "the Library is empty"
    assert config.read_text() == before


async def test_preview_layout_apply_writes_the_layout_and_keeps_the_comments(tmp_path: Path):
    config = layout_config(tmp_path)

    async with Client(build_server(create_app(config))) as client:
        applied = await call(
            client, "preview_layout", {"preset": "genre-artist-album-year", "apply": True}
        )
        after = await call(client, "preview_layout")

    assert applied["applied"] is True
    assert applied["current"]["layout"] == "genre-artist-album-year"
    assert after["current"]["layout"] == "genre-artist-album-year", "the config reloads"
    written = config.read_text()
    assert "# hand-written; keep this comment" in written
    assert "layout = 'genre-artist-album-year'  # the Library's shape" in written
    assert "sekrit" not in str(applied)


async def test_preview_layout_apply_needs_a_choice_and_refuses_an_empty_custom_format(
    tmp_path: Path,
):
    config = layout_config(tmp_path)
    before = config.read_text()

    async with Client(build_server(create_app(config))) as client:
        nothing = await client.call_tool("preview_layout", {"apply": True})
        empty = await client.call_tool("preview_layout", {"custom": " ", "apply": True})
        both = await client.call_tool(
            "preview_layout", {"preset": "artist-album", "custom": "$album/$title"}
        )

    assert nothing.is_error
    assert empty.is_error
    assert isinstance(empty.structured_content, dict)
    assert empty.structured_content["error"]["kind"] == "error", "a bad argument, not the config"
    assert both.is_error
    assert config.read_text() == before


async def test_preview_layout_apply_refuses_a_custom_format_that_does_not_render(
    tmp_path: Path,
):
    config = layout_config(tmp_path)
    before = config.read_text()

    async with Client(build_server(create_app(config))) as client:
        refused = await client.call_tool(
            "preview_layout", {"custom": "$albumartist/%left{$album}/$title", "apply": True}
        )

    assert refused.is_error
    assert isinstance(refused.structured_content, dict)
    assert "%left" in refused.structured_content["error"]["message"]
    assert config.read_text() == before


def config_file(tmp_path: Path, extra: str = "") -> str:
    return (
        extra + f"data_dir = '{tmp_path / 'data'}'\n"
        "[slskd]\nurl = 'http://slskd'\napi_key = 'sekrit-key'\n"
        "[opensubsonic]\nurl = 'http://navidrome'\nuser = 'u'\npassword = 'sekrit-pass'\n"
        f"[paths]\nslskd_downloads = '{tmp_path / 'downloads'}'\n"
        f"library = '{tmp_path / 'library'}'\n"
    )


async def test_a_missing_config_file_points_to_setup_once(tmp_path: Path):
    path = tmp_path / "config.toml"

    async with Client(build_server(create_app(path))) as client:
        result = await client.call_tool("list_pending", {})

    assert isinstance(result.structured_content, dict)
    error = result.structured_content["error"]
    assert error["file"] == str(path)
    assert error["message"] == ("config file not found; run `slskd-mcp setup` to create or fix it")


async def test_editing_the_config_between_tool_calls_takes_effect_without_a_restart(
    tmp_path: Path,
):
    path = tmp_path / "config.toml"
    save_config(path, config_file(tmp_path))

    async with Client(build_server(create_app(path))) as client:
        before = await client.call_tool("list_pending", {})
        save_config(path, config_file(tmp_path, "auto_downlaod = true\n"))
        broken = await client.call_tool("list_pending", {})
        save_config(path, config_file(tmp_path, "auto_download = true\n"))
        fixed = await client.call_tool("list_pending", {})

    assert not before.is_error
    assert broken.is_error
    assert isinstance(broken.structured_content, dict)
    error = broken.structured_content["error"]
    assert error["kind"] == "config"
    assert error["key"] == "auto_downlaod"
    assert "did you mean `auto_download`?" in error["message"]
    assert "slskd-mcp setup" in error["message"]
    assert not fixed.is_error
    assert "sekrit" not in str(broken) + str(fixed)


EVERY_TOOL: dict[str, dict[str, Any]] = {
    "request_release": {"items": [{"mbid": US}]},
    "choose": {"choice_id": "c-any"},
    "check_downloads": {},
    "manage_download": {"download_id": "dl-any", "action": "cancel"},
    "check_setup": {},
    "list_pending": {},
    "manage_pending": {"action": "retry", "kind": "unavailable"},
    "preview_layout": {"preset": "artist-album", "apply": True},
}


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(
            "[discogs]\ntoken = 'sekrit-token'\ntokn = 'sekrit-token'\n", id="unknown-key"
        ),
        pytest.param("[discogs]\ntoken = ['sekrit-token']\n", id="secret-of-wrong-type"),
        pytest.param("[discogs]\ntoken = 'sekrit-token\n", id="invalid-toml-on-a-secret"),
        pytest.param("[discogs]\ntoken = 'sekrit-token'\n[beets]\ngenre = 1\n", id="owned-beets"),
    ],
)
async def test_no_secret_appears_in_any_tool_output_when_the_config_is_invalid(
    tmp_path: Path, broken: str
):
    path = tmp_path / "config.toml"
    save_config(path, config_file(tmp_path) + broken)

    async with Client(build_server(create_app(path))) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        results = {name: await client.call_tool(name, args) for name, args in EVERY_TOOL.items()}

    assert tools == set(EVERY_TOOL)
    for name, result in results.items():
        assert name == "check_setup" or result.is_error, name
        assert "sekrit" not in f"{result.content} {result.structured_content}", name
