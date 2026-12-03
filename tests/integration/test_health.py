from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.clients.slskd import Access
from slskd_mcp.config import Config, OpenSubsonicConfig, PathsConfig, SlskdConfig
from slskd_mcp.errors import AuthRejected, ConfigError, ServiceUnavailable
from slskd_mcp.health import Check, check_setup
from slskd_mcp.state import LearnedGenres, Store
from tests.fakes.clock import FakeClock
from tests.fakes.migrations import add_revision, copy_of_migrations
from tests.fakes.slskd import FakeSlskd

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


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


async def test_a_working_setup_passes_every_check(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert {n: c.status for n, c in checks.items()} == {
        "config": "ok",
        "data.folder": "ok",
        "data.state_db": "ok",
        "data.learned_genres": "ok",
        "slskd.api_key": "ok",
        "slskd.reachable": "ok",
        "slskd.key_role": "ok",
        "slskd.probe_file": "ok",
    }
    assert checks["slskd.api_key"].reason == "set"


async def test_the_probe_file_is_deleted_afterwards(tmp_path: Path):
    config, slskd = setup(tmp_path)

    await check_setup(config, lambda _: slskd)

    [(subdir, name)] = slskd.probed
    assert subdir == "slskd-mcp"
    assert not (config.staging / name).exists()


async def test_a_nested_staging_subdir_is_probed_under_slskds_downloads(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config = config.model_copy(
        update={"paths": config.paths.model_copy(update={"staging_subdir": "incoming/slskd-mcp"})}
    )

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["slskd.probe_file"].status == "ok"
    [(subdir, name)] = slskd.probed
    assert subdir == "incoming/slskd-mcp"
    assert not (config.staging / name).exists()


async def test_a_downloads_path_that_isnt_slskds_fails_the_probe(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.sees_downloads_dir = tmp_path / "elsewhere"

    checks = by_name(await check_setup(config, lambda _: slskd))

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

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["slskd.probe_file"].status == "fail"
    assert "doesn't exist" in checks["slskd.probe_file"].reason


async def test_a_read_only_key_fails_the_role_check(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = Access.READ_ONLY

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["slskd.reachable"].status == "ok"
    assert checks["slskd.key_role"].status == "fail"
    assert "ReadWrite" in checks["slskd.key_role"].reason


async def test_a_rejected_key(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = AuthRejected("slskd", "401: API key not accepted")

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["slskd.key_role"].status == "fail"
    assert "401" in checks["slskd.key_role"].reason
    assert "slskd.probe_file" not in checks


async def test_an_unreachable_slskd(tmp_path: Path):
    config, slskd = setup(tmp_path)
    slskd.access = ServiceUnavailable("slskd", "can't reach slskd (ConnectError)")

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["slskd.reachable"].status == "fail"
    assert "slskd.key_role" not in checks


async def test_a_broken_config_is_reported_and_slskd_is_skipped(tmp_path: Path):
    error = ConfigError("unknown key", file="/x/config.toml", key="download.qualty")

    checks = by_name(await check_setup(error, lambda _: pytest.fail("no slskd without config")))

    config = checks["config"]
    assert config.status == "fail"
    assert "download.qualty" in config.reason
    assert config.fix is not None and "slskd-mcp setup" in config.fix
    assert set(checks) == {"config"}


async def test_no_check_echoes_the_secret(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = await check_setup(config, lambda _: slskd)

    assert all("secret" not in f"{c.reason} {c.fix}" for c in checks)


async def test_a_state_db_from_a_newer_build_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    newer = copy_of_migrations(tmp_path)
    add_revision(newer, "ffff00000009")
    Store.open(config.state_db, migrations=newer).close()

    checks = by_name(await check_setup(config, lambda _: slskd))

    state = checks["data.state_db"]
    assert state.status == "fail"
    assert state.reason == (
        "state.db was written by a newer slskd-mcp (revision ffff00000009); "
        "upgrade, or restore a backup"
    )
    assert checks["slskd.probe_file"].status == "ok", "the other checks still run"


async def test_no_state_db_yet_is_fine_and_is_not_created(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["data.state_db"].status == "ok"
    assert not config.state_db.exists(), "check_setup is read-only"


async def test_a_state_db_that_isnt_a_database_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config.data_folder.mkdir()
    config.state_db.write_bytes(b"not a database, just some bytes" * 100)

    checks = by_name(await check_setup(config, lambda _: slskd))

    state = checks["data.state_db"]
    assert state.status == "fail"
    assert "can't be opened" in state.reason
    assert state.fix is not None and "state.db.bak-" in state.fix


async def test_a_missing_data_folder_is_created(tmp_path: Path):
    config, slskd = setup(tmp_path)

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["data.folder"].status == "ok"
    assert config.data_folder.is_dir()
    assert list(config.data_folder.iterdir()) == [], "the write test leaves nothing behind"


async def test_a_data_folder_that_cant_be_written_fails(tmp_path: Path):
    config, slskd = setup(tmp_path)
    config.data_folder.write_text("a file where the data folder should be")

    checks = by_name(await check_setup(config, lambda _: slskd))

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

    checks = by_name(await check_setup(config, lambda _: slskd))

    check = checks["data.learned_genres"]
    assert check.status == "fail"
    assert "newer" in check.reason
    assert check.fix
    assert learned.path.read_text(encoding="utf-8") == "version = 2\n"


async def test_learned_genre_mappings_at_this_version_pass(tmp_path: Path):
    config, slskd = setup(tmp_path)
    LearnedGenres.in_folder(config.data_folder).remember({"hyperpop": "Electronic"})

    checks = by_name(await check_setup(config, lambda _: slskd))

    assert checks["data.learned_genres"].status == "ok"
