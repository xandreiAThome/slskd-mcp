from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from slskd_mcp.clients.slskd import Access
from slskd_mcp.clients.subsonic import ServerInfo
from slskd_mcp.config import (
    Config,
    DiscogsConfig,
    OpenSubsonicConfig,
    PathsConfig,
    SlskdConfig,
)
from slskd_mcp.errors import AuthRejected, ConfigError, ServiceUnavailable
from slskd_mcp.health import Check, check_setup
from slskd_mcp.state import LearnedGenres, Store
from tests.fakes.clock import FakeClock
from tests.fakes.migrations import add_revision, copy_of_migrations
from tests.fakes.releases import US
from tests.fakes.slskd import FakeSlskd
from tests.fakes.subsonic import FakeSubsonic, ok_computer_in_library

pytestmark = pytest.mark.anyio


def setup(tmp_path: Path) -> tuple[Config, FakeSlskd]:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    config = Config(
        data_dir=str(tmp_path / "data"),
        slskd=SlskdConfig(url="http://slskd", api_key="secret"),
        opensubsonic=OpenSubsonicConfig(url="http://navidrome", user="u", password="p"),
        paths=PathsConfig(slskd_downloads=str(downloads), library=str(tmp_path / "library")),
    )
    return config, FakeSlskd(downloads, FakeClock())


def library(**settings: Any) -> FakeSubsonic:
    """A Navidrome whose Library holds OK Computer, tagged with its Release ID."""
    subsonic = FakeSubsonic(**settings)
    subsonic.add(ok_computer_in_library(US))
    return subsonic


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


async def test_a_working_setup_passes_every_check(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert {n: c.status for n, c in checks.items()} == {
        "config": "ok",
        "data.folder": "ok",
        "data.state_db": "ok",
        "data.learned_genres": "ok",
        "slskd.api_key": "ok",
        "slskd.reachable": "ok",
        "slskd.key_role": "ok",
        "slskd.probe_file": "ok",
        "opensubsonic.secret": "ok",
        "opensubsonic.reachable": "ok",
        "opensubsonic.credentials": "ok",
        "opensubsonic.supported": "ok",
        "opensubsonic.library_index": "ok",
        "discogs.token": "ok",
    }
    assert checks["slskd.api_key"].reason == "set"
    assert checks["opensubsonic.secret"].reason == "password set"


async def test_the_probe_file_is_deleted_afterwards(tmp_path: Path):
    config, slskd = setup(tmp_path)

    await check_setup(config, lambda _: slskd, lambda _: library())

    [(subdir, name)] = slskd.probed
    assert subdir == "slskd-mcp"
    assert not (config.staging / name).exists()


async def test_a_nested_staging_subdir_is_probed_under_slskds_downloads(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config = config.model_copy(
        update={"paths": config.paths.model_copy(update={"staging_subdir": "incoming/slskd-mcp"})}
    )

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["slskd.probe_file"].status == "ok"
    [(subdir, name)] = slskd.probed
    assert subdir == "incoming/slskd-mcp"
    assert not (config.staging / name).exists()


async def test_a_downloads_path_that_isnt_slskds_fails_the_probe(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.sees_downloads_dir = tmp_path / "elsewhere"

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    probe = checks["slskd.probe_file"]
    assert probe.status == "fail"
    assert probe.fix is not None
    assert "paths.slskd_downloads" in probe.fix


async def test_a_missing_downloads_folder_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config = config.model_copy(
        update={
            "paths": PathsConfig(
                slskd_downloads=str(tmp_path / "missing"), library=str(tmp_path / "library")
            )
        }
    )

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["slskd.probe_file"].status == "fail"
    assert "doesn't exist" in checks["slskd.probe_file"].reason


async def test_a_read_only_key_fails_the_role_check(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = Access.READ_ONLY

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["slskd.reachable"].status == "ok"
    assert checks["slskd.key_role"].status == "fail"
    assert "ReadWrite" in checks["slskd.key_role"].reason


async def test_a_rejected_key(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = AuthRejected("slskd", "401: API key not accepted")

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["slskd.key_role"].status == "fail"
    assert "401" in checks["slskd.key_role"].reason
    assert "slskd.probe_file" not in checks


async def test_an_unreachable_slskd(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = ServiceUnavailable("slskd", "can't reach slskd (ConnectError)")

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["slskd.reachable"].status == "fail"
    assert "slskd.key_role" not in checks


async def test_a_broken_config_is_reported_and_slskd_is_skipped(tmp_path: Path):
    error = ConfigError("unknown key", file="/x/config.toml", key="download.qualty")

    checks = by_name(
        await check_setup(
            error,
            lambda _: pytest.fail("no slskd without config"),
            lambda _: pytest.fail("no OpenSubsonic without config"),
        )
    )

    config = checks["config"]
    assert config.status == "fail"
    assert "download.qualty" in config.reason
    assert config.fix is not None and "slskd-mcp setup" in config.fix
    assert set(checks) == {"config"}


async def test_no_check_echoes_the_secret(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = await check_setup(config, lambda _: slskd, lambda _: library())

    assert all("secret" not in f"{c.reason} {c.fix}" for c in checks)


async def test_a_state_db_from_a_newer_build_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(config.state_db, migrations=newer).close()

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    state = checks["data.state_db"]
    assert state.status == "fail"
    assert state.reason == (
        "state.db was written by a newer slskd-mcp (revision ffff00000009); "
        "upgrade, or restore a backup"
    )
    assert checks["slskd.probe_file"].status == "ok", "the other checks still run"


async def test_no_state_db_yet_is_fine_and_is_not_created(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["data.state_db"].status == "ok"
    assert not config.state_db.exists(), "check_setup is read-only"


async def test_a_state_db_that_isnt_a_database_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config.data_folder.mkdir()
    config.state_db.write_bytes(b"not a database, just some bytes" * 100)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    state = checks["data.state_db"]
    assert state.status == "fail"
    assert "can't be opened" in state.reason
    assert state.fix is not None and "state.db.bak-" in state.fix


async def test_a_missing_data_folder_is_created(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["data.folder"].status == "ok"
    assert config.data_folder.is_dir()
    assert list(config.data_folder.iterdir()) == [], "the write test leaves nothing behind"


async def test_a_data_folder_that_cant_be_written_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config.data_folder.write_text("a file where the data folder should be")

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    folder = checks["data.folder"]
    assert folder.status == "fail"
    assert str(config.data_folder) in folder.reason
    assert folder.fix is not None and "data_dir" in folder.fix
    assert checks["slskd.probe_file"].status == "ok", "the other checks still run"


async def test_learned_genre_mappings_at_a_newer_version_fail_and_are_left_alone(tmp_path: Path):
    config, slskd = setup(tmp_path)
    learned = LearnedGenres.in_folder(config.data_folder)
    learned.path.parent.mkdir(parents=True)
    learned.path.write_text("version = 2\n", encoding="utf-8")

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    check = checks["data.learned_genres"]
    assert check.status == "fail"
    assert "newer" in check.reason
    assert check.fix
    assert learned.path.read_text(encoding="utf-8") == "version = 2\n"


async def test_learned_genre_mappings_at_this_version_pass(tmp_path: Path):
    config, slskd = setup(tmp_path)
    LearnedGenres.in_folder(config.data_folder).remember({"hyperpop": "Electronic"})

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["data.learned_genres"].status == "ok"


# --- OpenSubsonic -----------------------------------------------------------------


async def test_the_fast_path_is_reported(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    index = checks["opensubsonic.library_index"]
    assert index.status == "ok"
    assert "fast path" in index.reason
    assert "1 of 1" in index.reason


async def test_the_portable_path_is_reported(tmp_path: Path):
    config, slskd = setup(tmp_path)
    subsonic = library(release_id_search=False)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: subsonic))

    index = checks["opensubsonic.library_index"]
    assert index.status == "ok"
    assert "portable path" in index.reason


async def test_name_only_is_a_warning_not_a_failure(tmp_path: Path):
    config, slskd = setup(tmp_path)
    subsonic = FakeSubsonic()
    subsonic.add(ok_computer_in_library(None))

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: subsonic))

    index = checks["opensubsonic.library_index"]
    assert index.status == "warn"
    assert "only match by name" in index.reason
    assert "`possible`" in index.reason
    assert index.fix


async def test_an_empty_library_warns_that_there_was_nothing_to_probe(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: FakeSubsonic()))

    index = checks["opensubsonic.library_index"]
    assert index.status == "warn"
    assert "no albums" in index.reason


async def test_check_setup_probes_again_every_time(tmp_path: Path):
    config, slskd = setup(tmp_path)
    subsonic = library()

    await check_setup(config, lambda _: slskd, lambda _: subsonic)
    await check_setup(config, lambda _: slskd, lambda _: subsonic)

    assert subsonic.probes == 2


async def test_an_unreachable_opensubsonic_server_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    subsonic = library(error=ServiceUnavailable("opensubsonic", "can't reach it (ConnectError)"))

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: subsonic))

    reachable = checks["opensubsonic.reachable"]
    assert reachable.status == "fail"
    assert reachable.fix is not None and "http://navidrome" in reachable.fix
    assert "opensubsonic.library_index" not in checks
    assert checks["slskd.probe_file"].status == "ok"


async def test_rejected_opensubsonic_credentials_fail(tmp_path: Path):
    config, slskd = setup(tmp_path)
    subsonic = library(error=AuthRejected("opensubsonic", "error 40: Wrong username or password"))

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: subsonic))

    assert checks["opensubsonic.reachable"].status == "ok"
    credentials = checks["opensubsonic.credentials"]
    assert credentials.status == "fail"
    assert "Wrong username or password" in credentials.reason
    assert credentials.fix is not None and "OPENSUBSONIC_PASSWORD" in credentials.fix


async def test_a_server_without_the_open_subsonic_flag_warns_but_still_probes(tmp_path: Path):
    config, slskd = setup(tmp_path)
    plain = ServerInfo(open_subsonic=False, server_type=None, server_version=None, extensions=())
    subsonic = library(info=plain)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: subsonic))

    assert checks["opensubsonic.supported"].status == "warn"
    assert checks["opensubsonic.library_index"].status == "ok"


async def test_a_token_is_reported_as_an_api_key(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config = config.model_copy(
        update={"opensubsonic": OpenSubsonicConfig(url="http://navidrome", token="key")}
    )

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    assert checks["opensubsonic.secret"].reason == "API key (token) set"


async def test_the_optional_discogs_token_is_reported_set_or_not_set(tmp_path: Path):
    config, slskd = setup(tmp_path)
    with_token = config.model_copy(update={"discogs": DiscogsConfig(token="discogs-secret")})

    without = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))
    with_ = by_name(await check_setup(with_token, lambda _: slskd, lambda _: library()))

    assert (without["discogs.token"].status, without["discogs.token"].reason) == ("ok", "not set")
    assert (with_["discogs.token"].status, with_["discogs.token"].reason) == ("ok", "set")
    assert all("discogs-secret" not in f"{c.reason} {c.fix}" for c in with_.values())


async def test_a_loaded_config_reports_what_loading_checked(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd, lambda _: library()))

    reason = checks["config"].reason
    for checked in ("parses", "no unknown keys", "[beets]", "overlap"):
        assert checked in reason
