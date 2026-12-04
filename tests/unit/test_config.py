from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.config import CONFIG_TEMPLATE, Config, Retired, default_config_path, load
from slskd_mcp.domain import QualityTier
from slskd_mcp.errors import ConfigError
from tests.fakes.config import MINIMAL


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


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
    assert config.ready == Path("/music/unsorted/ready")
    assert config.data_folder.name == "slskd-mcp"


def test_env_secret_wins_over_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SLSKD_API_KEY", "from-env")

    config = load(write(tmp_path, MINIMAL))

    assert isinstance(config, Config)
    assert config.slskd.api_key == "from-env"


def test_the_discogs_token_is_optional_and_may_come_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = load(write(tmp_path, MINIMAL))
    assert isinstance(config, Config)
    assert config.discogs.token == ""

    monkeypatch.setenv("DISCOGS_TOKEN", "from-env")
    config = load(write(tmp_path, MINIMAL + "\n[discogs]\ntoken = 'from-file'\n"))

    assert isinstance(config, Config)
    assert config.discogs.token == "from-env"
    assert "from-env" not in repr(config)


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


def test_a_missing_file_is_a_config_error_at_its_path(tmp_path: Path):
    error = load(tmp_path / "nope.toml")

    assert isinstance(error, ConfigError)
    assert error.file == str(tmp_path / "nope.toml")
    assert error.problem == "config file not found"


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
[discogs]
token = ''

[beets]
asciify_paths = true
"""
    config = load(write(tmp_path, MINIMAL + later))

    assert isinstance(config, Config)


def test_the_opensubsonic_section_is_required(tmp_path: Path):
    text = MINIMAL[: MINIMAL.index("[opensubsonic]")]

    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert error.key == "opensubsonic"


def test_the_opensubsonic_password_may_come_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENSUBSONIC_PASSWORD", "from-env")

    config = load(write(tmp_path, MINIMAL))

    assert isinstance(config, Config)
    assert config.opensubsonic.password == "from-env"
    assert config.opensubsonic.user == "listener"


def test_an_opensubsonic_token_from_env_stands_in_for_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENSUBSONIC_TOKEN", "api-key")
    text = MINIMAL.replace("user = 'listener'\npassword = 'subsonic-pass'\n", "")

    config = load(write(tmp_path, text))

    assert isinstance(config, Config)
    assert config.opensubsonic.token == "api-key"
    assert config.opensubsonic.password == ""


def test_opensubsonic_needs_a_password_or_a_token(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL.replace("password = 'subsonic-pass'\n", "")))

    assert isinstance(error, ConfigError)
    assert error.key == "opensubsonic.password"
    assert "OPENSUBSONIC_PASSWORD" in error.problem
    assert "OPENSUBSONIC_TOKEN" in error.problem


def test_an_opensubsonic_password_needs_a_user(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL.replace("user = 'listener'\n", "")))

    assert isinstance(error, ConfigError)
    assert error.key == "opensubsonic.user"


def test_the_opensubsonic_password_never_appears_in_an_error(tmp_path: Path):
    text = MINIMAL.replace("url = 'http://navidrome.lan:4533'", "url = 5")

    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert "subsonic-pass" not in error.problem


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


def test_data_dir_moves_the_data_folder(tmp_path: Path):
    config = load(write(tmp_path, "data_dir = '/srv/slskd-mcp'\n" + MINIMAL))

    assert isinstance(config, Config)
    assert config.data_folder == Path("/srv/slskd-mcp")


def test_ready_defaults_to_ready_under_slskd_downloads_and_can_be_overridden(tmp_path: Path):
    config = load(write(tmp_path, MINIMAL + "\n"))
    assert isinstance(config, Config)
    assert config.ready == Path("/music/unsorted/ready")

    custom = MINIMAL.replace(
        "slskd_downloads = '/music/unsorted'",
        "slskd_downloads = '/music/unsorted'\nready = '/music/ready'",
    )
    overridden = load(write(tmp_path, custom))
    assert isinstance(overridden, Config)
    assert overridden.ready == Path("/music/ready")


@pytest.mark.parametrize(
    ("staging_subdir", "ready"),
    [
        ("slskd-mcp", "/music/unsorted/slskd-mcp"),
        ("slskd-mcp", "/music/unsorted/slskd-mcp/ready"),
        ("slskd-mcp", "/music/unsorted"),
        ("ready", None),
    ],
)
def test_ready_and_staging_must_not_overlap(tmp_path: Path, staging_subdir: str, ready: str | None):
    extra = f"staging_subdir = '{staging_subdir}'"
    if ready is not None:
        extra += f"\nready = '{ready}'"
    text = MINIMAL.replace(
        "slskd_downloads = '/music/unsorted'",
        f"slskd_downloads = '/music/unsorted'\n{extra}",
    )

    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert error.key == "paths"
    assert "overlap" in error.problem


def test_a_symlink_into_staging_still_overlaps_ready(tmp_path: Path):
    downloads = tmp_path / "downloads"
    (downloads / "slskd-mcp" / "out").mkdir(parents=True)
    (tmp_path / "ready").symlink_to(downloads / "slskd-mcp" / "out")
    text = MINIMAL.replace(
        "slskd_downloads = '/music/unsorted'",
        f"slskd_downloads = '{downloads}'\nready = '{tmp_path / 'ready'}'",
    )

    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert error.key == "paths"


def test_paths_are_absolute_with_home_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    text = MINIMAL.replace(
        "slskd_downloads = '/music/unsorted'",
        "slskd_downloads = '~/downloads'\nready = 'ready'",
    )

    config = load(write(tmp_path, "data_dir = '~/data'\n" + text))

    assert isinstance(config, Config)
    assert config.slskd_downloads == tmp_path.resolve() / "downloads"
    assert config.ready == tmp_path.resolve() / "ready"
    assert config.data_folder == tmp_path.resolve() / "data"


@pytest.mark.parametrize(
    ("extra", "key"),
    [
        ("layout = 'genre-artist-album-year'\n", "layout"),
        ("\n[layout_custom]\nformat = '$album/$title'\n", "layout_custom"),
        ("\n[genres]\nRock = ['rock']\n", "genres"),
    ],
)
def test_dropped_v1_keys_are_rejected(tmp_path: Path, extra: str, key: str):
    text = (extra + MINIMAL) if not extra.startswith("\n") else (MINIMAL + extra)
    error = load(write(tmp_path, text))

    assert isinstance(error, ConfigError)
    assert error.key == key


def test_beets_passthrough_takes_keys_slskd_mcp_does_not_own(tmp_path: Path):
    allowed = """
[beets]
replace = { '[\\\\/]' = '_' }
asciify_paths = true
art_filename = 'folder'

[beets.fetchart]
sources = ['filesystem', 'coverart']

[beets.embedart]
maxwidth = 1000
"""
    config = load(write(tmp_path, MINIMAL + allowed))

    assert isinstance(config, Config)
    assert config.beets["asciify_paths"] is True


@pytest.mark.parametrize(
    ("table", "key"),
    [
        ("[beets]\nlibrary = '/x.db'", "beets.library"),
        ("[beets]\ndirectory = '/x'", "beets.directory"),
        ("[beets]\nplugins = ['lastgenre']", "beets.plugins"),
        ("[beets.paths]\ndefault = '$album'", "beets.paths"),
        ("[beets.import]\nmove = false", "beets.import.move"),
        ("[beets.import]\nquiet_fallback = 'asis'", "beets.import.quiet_fallback"),
        ("[beets.import]\nsearch_ids = ['x']", "beets.import.search_ids"),
        ("[beets.import]\nflat = false", "beets.import.flat"),
        ("[beets.lastgenre]\nsource = 'album'", "beets.lastgenre"),
        ("[beets.musicbrainz]\ngenres = true", "beets.musicbrainz.genres"),
        ("[beets.match]\nstrong_rec_thresh = 0.5", "beets.match"),
        ("[beets]\nmatch = { max_rec = { missing_tracks = 'strong' } }", "beets.match"),
    ],
)
def test_beets_keys_slskd_mcp_owns_are_refused(tmp_path: Path, table: str, key: str):
    error = load(write(tmp_path, MINIMAL + "\n" + table + "\n"))

    assert isinstance(error, ConfigError)
    assert error.key == key


def test_stall_thresholds_default_to_thirty_minutes_and_six_hours(tmp_path: Path):
    config = load(write(tmp_path, MINIMAL))

    assert isinstance(config, Config)
    assert config.download.stall_after_s == 30 * 60
    assert config.download.queue_stall_after_s == 6 * 3600


def test_stall_thresholds_take_a_duration(tmp_path: Path):
    text = MINIMAL + "\n[download]\nstall_after = '45s'\nqueue_stall_after = '2d'\n"

    config = load(write(tmp_path, text))

    assert isinstance(config, Config)
    assert (config.download.stall_after_s, config.download.queue_stall_after_s) == (45, 172_800)


def test_a_stall_threshold_that_is_not_a_duration_is_an_error(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[download]\nstall_after = 'half an hour'\n"))

    assert isinstance(error, ConfigError)
    assert error.key == "download.stall_after"


def test_a_typoed_key_suggests_the_key_it_resembles(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[download]\nqualty = ['flac']\n"))

    assert isinstance(error, ConfigError)
    assert error.key == "download.qualty"
    assert "did you mean `download.quality`?" in error.problem


def test_a_typoed_section_suggests_the_section(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[downlaod]\nshortlist_size = 3\n"))

    assert isinstance(error, ConfigError)
    assert error.key == "downlaod"
    assert "did you mean `download`?" in error.problem


def test_a_typoed_required_key_is_reported_as_the_typo_not_the_missing_key(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL.replace("url = 'http://slskd", "ulr = 'http://slskd")))

    assert isinstance(error, ConfigError)
    assert error.key == "slskd.ulr"
    assert "did you mean `slskd.url`?" in error.problem


def test_an_unknown_key_like_nothing_known_gets_no_suggestion(tmp_path: Path):
    error = load(write(tmp_path, MINIMAL + "\n[download]\nzzzzzz = 1\n"))

    assert isinstance(error, ConfigError)
    assert error.problem == "unknown key"


def test_a_renamed_key_names_its_replacement_and_is_not_accepted(tmp_path: Path):
    retired = {"download.shortlist": Retired(since="0.4", replacement="download.shortlist_size")}

    error = load(write(tmp_path, MINIMAL + "\n[download]\nshortlist = 3\n"), retired=retired)

    assert isinstance(error, ConfigError)
    assert error.key == "download.shortlist"
    assert error.problem == (
        "`download.shortlist` was renamed to `download.shortlist_size` in 0.4; update your config"
    )


def test_a_removed_key_says_it_was_removed(tmp_path: Path):
    retired = {"download.parallel": Retired(since="0.5")}

    error = load(write(tmp_path, MINIMAL + "\n[download]\nparallel = 3\n"), retired=retired)

    assert isinstance(error, ConfigError)
    assert error.problem == "`download.parallel` was removed in 0.5; delete it from your config"


def test_a_retired_key_never_rewrites_the_config(tmp_path: Path):
    path = write(tmp_path, MINIMAL + "\n[download]\nshortlist = 3\n")
    before = path.read_text()

    load(path, retired={"download.shortlist": Retired("0.4", "download.shortlist_size")})

    assert path.read_text() == before


def test_the_template_with_its_blanks_filled_in_loads_to_the_documented_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("SLSKD_API_KEY", "key")
    monkeypatch.setenv("OPENSUBSONIC_PASSWORD", "pass")
    filled = CONFIG_TEMPLATE.replace("user = ''", "user = 'me'", 1)

    config = load(write(tmp_path, filled))

    assert isinstance(config, Config)
    assert config.auto_download is False
    assert config.ready == Path("/music/unsorted/ready")
    assert config.download.quality == (
        QualityTier.FLAC,
        QualityTier.FLAC_24,
        QualityTier.MP3_320,
        QualityTier.MP3_V0,
    )
    assert config.download.stall_after == "30m"
    assert config.download.queue_stall_after == "6h"
    assert config.musicbrainz.thin_genre_max == 1
    assert config.beets == {}


@pytest.mark.parametrize(
    "key",
    [
        "data_dir", "auto_download",
        "[slskd]", "url", "api_key",
        "[paths]", "slskd_downloads", "staging_subdir", "ready",
        "[opensubsonic]", "user", "password", "token",
        "[musicbrainz]", "contact", "thin_genre_max",
        "[discogs]",
        "[download]", "quality", "duration_tolerance", "shortlist_size", "stall_after",
        "queue_stall_after", "retry_failed_files", "max_fallbacks",
        "[beets]",
    ],
)  # fmt: skip
def test_the_template_mentions_every_key(key: str):
    assert key in CONFIG_TEMPLATE
