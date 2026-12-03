from __future__ import annotations

import os
from pathlib import Path

from slskd_mcp.config import Config, ConfigWatcher
from slskd_mcp.errors import ConfigError
from tests.fakes.config import MINIMAL, save_config


def test_an_edit_is_picked_up_on_the_next_call(tmp_path: Path):
    path = tmp_path / "config.toml"
    save_config(path, MINIMAL)
    watcher = ConfigWatcher(path)
    first = watcher.current()

    save_config(path, "auto_download = true\n" + MINIMAL)
    second = watcher.current()

    assert isinstance(first, Config) and first.auto_download is False
    assert isinstance(second, Config) and second.auto_download is True


def test_an_unchanged_file_is_not_read_again(tmp_path: Path):
    path = tmp_path / "config.toml"
    save_config(path, MINIMAL)
    watcher = ConfigWatcher(path)
    first = watcher.current()

    assert watcher.current() is first


def test_an_invalid_edit_is_reported_until_it_is_fixed(tmp_path: Path):
    path = tmp_path / "config.toml"
    save_config(path, MINIMAL)
    watcher = ConfigWatcher(path)
    assert isinstance(watcher.current(), Config)

    save_config(path, MINIMAL + "\n[download]\nqualty = ['flac']\n")
    broken = watcher.current()
    again = watcher.current()
    save_config(path, MINIMAL)
    fixed = watcher.current()

    assert isinstance(broken, ConfigError) and broken.key == "download.qualty"
    assert isinstance(again, ConfigError) and again.key == "download.qualty"
    assert isinstance(fixed, Config)


def test_an_edit_that_keeps_the_mtime_but_changes_the_size_is_picked_up(tmp_path: Path):
    path = tmp_path / "config.toml"
    save_config(path, MINIMAL)
    stamp = path.stat().st_mtime_ns
    watcher = ConfigWatcher(path)
    watcher.current()

    path.write_text("auto_download = true\n" + MINIMAL)
    os.utime(path, ns=(stamp, stamp))

    loaded = watcher.current()
    assert isinstance(loaded, Config) and loaded.auto_download is True


def test_a_deleted_file_is_reported_and_a_restored_one_loads(tmp_path: Path):
    path = tmp_path / "config.toml"
    save_config(path, MINIMAL)
    watcher = ConfigWatcher(path)
    watcher.current()

    path.unlink()
    missing = watcher.current()
    save_config(path, MINIMAL)
    restored = watcher.current()

    assert isinstance(missing, ConfigError) and missing.problem == "config file not found"
    assert isinstance(restored, Config)
