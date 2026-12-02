from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.config import Config, default_config_path, load
from slskd_mcp.domain import QualityTier
from slskd_mcp.errors import ConfigError

MINIMAL = """
[slskd]
url = 'http://slskd.lan:5030'
api_key = 'from-file'

[paths]
slskd_downloads = '/music/unsorted'
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def no_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SLSKD_API_KEY", raising=False)
    monkeypatch.delenv("SLSKD_MCP_CONFIG", raising=False)


def test_minimal_config_gets_the_documented_defaults(tmp_path: Path):
    config = load(write(tmp_path, MINIMAL))

    assert isinstance(config, Config)
    assert config.slskd.url == "http://slskd.lan:5030"
    assert config.slskd.api_key == "from-file"
    assert config.paths.staging_subdir == "slskd-mcp"
    assert config.staging == Path("/music/unsorted/slskd-mcp")
    assert config.auto_download is False
    assert config.download.quality == (
        QualityTier.FLAC,
        QualityTier.FLAC_24,
        QualityTier.MP3_320,
        QualityTier.MP3_V0,
    )
    assert config.download.duration_tolerance == 5
    assert config.download.shortlist_size == 5
    assert config.musicbrainz.contact == ""


def test_env_secret_wins_over_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SLSKD_API_KEY", "from-env")

    config = load(write(tmp_path, MINIMAL))

    assert isinstance(config, Config)
    assert config.slskd.api_key == "from-env"


def test_the_key_may_come_from_env_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SLSKD_API_KEY", "from-env")
    text = MINIMAL.replace("api_key = 'from-file'\n", "")

    config = load(write(tmp_path, text))

    assert isinstance(config, Config)
    assert config.slskd.api_key == "from-env"


def test_a_missing_key_says_where_to_set_it(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL.replace("api_key = 'from-file'\n", "")))

    assert isinstance(error, ConfigError)
    assert error.key == "slskd.api_key"
    assert "SLSKD_API_KEY" in error.problem


def test_a_missing_file_points_to_setup(tmp_path: Path):
    error = load(tmp_path / "nope.toml")

    assert isinstance(error, ConfigError)
    assert error.file == str(tmp_path / "nope.toml")
    assert "slskd-mcp setup" in error.problem


def test_invalid_toml_is_a_config_error(tmp_path: Path):
    error = load(write(tmp_path, "[slskd\n"))

    assert isinstance(error, ConfigError)


def test_an_unknown_key_in_a_section_names_the_key(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[download]\nqualty = ['flac']\n"))

    assert isinstance(error, ConfigError)
    assert error.key == "download.qualty"


def test_an_unknown_top_level_key_names_the_key(tmp_path: Path):
    error = load(write(tmp_path, "auto_downlaod = true\n" + MINIMAL))

    assert isinstance(error, ConfigError)
    assert error.key == "auto_downlaod"


def test_sections_later_slices_read_still_load(tmp_path: Path):
    later = """
[opensubsonic]
url = 'http://navidrome.lan:4533'

[discogs]
token = ''

[layout_custom]
format = '$albumartist/$album'

[genres]
Rock = ['rock']

[beets]
threaded = true
"""
    config = load(write(tmp_path, MINIMAL + later))

    assert isinstance(config, Config)


def test_an_unknown_quality_tier_is_an_error(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[download]\nquality = ['flac', 'wav']\n"))

    assert isinstance(error, ConfigError)
    assert error.key is not None
    assert error.key.startswith("download.quality")


def test_the_secret_never_appears_in_an_error(tmp_path: Path):
    text = MINIMAL.replace("url = 'http://slskd.lan:5030'", "url = 5")

    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert "from-file" not in error.problem


def test_config_path_flag_wins_over_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SLSKD_MCP_CONFIG", str(tmp_path / "env.toml"))

    assert default_config_path(str(tmp_path / "flag.toml")) == tmp_path / "flag.toml"
    assert default_config_path(None) == tmp_path / "env.toml"


def test_config_path_defaults_to_the_platform_config_folder():
    path = default_config_path(None)

    assert path.name == "config.toml"
    assert path.parent.name == "slskd-mcp"
