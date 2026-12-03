"""`write_layout`: the one config write the server makes, through tomlkit."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from slskd_mcp.config import Config, load, write_layout
from slskd_mcp.domain import Layout
from slskd_mcp.errors import ConfigError

COMMENTED = """\
# My slskd-mcp config. Hand-edited, keep the comments.
layout = 'artist-album'   # how the Library is laid out
auto_download = false

[slskd]
url = 'http://slskd.lan:5030'
api_key = 'from-file'     # or SLSKD_API_KEY

[paths]
slskd_downloads = '/music/unsorted'
library = '/music/library'

[opensubsonic]
url = 'http://navidrome.lan:4533'
user = 'listener'
password = 'subsonic-pass'

# beets passthrough
[beets]
[beets.ui]
color = false
"""


@pytest.fixture(autouse=True)
def no_env(monkeypatch: pytest.MonkeyPatch):
    for name in (
        "SLSKD_API_KEY",
        "SLSKD_MCP_CONFIG",
        "OPENSUBSONIC_PASSWORD",
        "OPENSUBSONIC_TOKEN",
        "DISCOGS_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)


def write(tmp_path: Path, text: str = COMMENTED) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_a_preset_changes_only_the_layout_line(tmp_path: Path):
    path = write(tmp_path)

    write_layout(path, Layout.GENRE_ARTIST_ALBUM_YEAR)

    expected = COMMENTED.replace(
        "layout = 'artist-album'   #", "layout = 'genre-artist-album-year'   #"
    )
    assert path.read_text() == expected
    config = load(path)
    assert isinstance(config, Config)
    assert config.layout is Layout.GENRE_ARTIST_ALBUM_YEAR


def test_a_config_without_a_layout_line_gets_one_and_keeps_the_rest(tmp_path: Path):
    text = COMMENTED.replace("layout = 'artist-album'   # how the Library is laid out\n", "")
    path = write(tmp_path, text)

    write_layout(path, Layout.ARTIST_ALBUM_YEAR)

    written = path.read_text()
    assert "layout = 'artist-album-year'" in written
    assert written.replace("layout = 'artist-album-year'\n", "") == text
    config = load(path)
    assert isinstance(config, Config)
    assert config.layout is Layout.ARTIST_ALBUM_YEAR


def test_custom_writes_the_format_as_a_literal_string_under_layout_custom(tmp_path: Path):
    path = write(tmp_path)
    fmt = r"$albumartist - $album\$track $title"

    write_layout(path, Layout.CUSTOM, fmt)

    config = load(path)
    assert isinstance(config, Config)
    assert config.layout is Layout.CUSTOM
    assert config.layout_custom is not None
    assert config.layout_custom.format == fmt
    written = path.read_text()
    assert f"format = '{fmt}'" in written
    assert "# My slskd-mcp config. Hand-edited, keep the comments." in written
    assert "# beets passthrough" in written


def test_custom_without_a_format_is_refused_and_the_file_is_untouched(tmp_path: Path):
    path = write(tmp_path)

    with pytest.raises(ConfigError) as caught:
        write_layout(path, Layout.CUSTOM, "  ")

    assert caught.value.key == "layout_custom.format"
    assert path.read_text() == COMMENTED


def test_a_config_that_would_not_load_is_not_written(tmp_path: Path):
    broken = COMMENTED.replace("auto_download = false", "auto_download = 'maybe'")
    path = write(tmp_path, broken)

    with pytest.raises(ConfigError) as caught:
        write_layout(path, Layout.ARTIST_ALBUM_YEAR)

    assert caught.value.key == "auto_download"
    assert path.read_text() == broken
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


def test_the_file_mode_is_kept(tmp_path: Path):
    path = write(tmp_path)
    path.chmod(0o600)

    write_layout(path, Layout.ARTIST_ALBUM_YEAR)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
